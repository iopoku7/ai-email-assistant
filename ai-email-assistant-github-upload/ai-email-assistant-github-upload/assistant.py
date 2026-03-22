from flask import Flask, jsonify, render_template, request, session
from imapclient import IMAPClient
import email
from email.header import decode_header
from email.utils import parsedate_to_datetime
import webbrowser
import threading
import os
import uuid
import time
import base64
import hashlib
import copy
from datetime import datetime, timezone
import json
import re
import sqlite3
from urllib.parse import quote_plus
from dotenv import load_dotenv
from werkzeug.security import generate_password_hash, check_password_hash
from cryptography.fernet import Fernet, InvalidToken

load_dotenv()  # Load environment variables from .env if present

app = Flask(__name__)
app.secret_key = os.environ.get("FLASK_SECRET_KEY", "dev-secret-change-me")

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "assistant.db")
CACHE_TTL_SECONDS = int(os.environ.get("CACHE_TTL_SECONDS", "90"))

_CACHE_LOCK = threading.Lock()
_USER_CACHE = {}
_USER_SYNCING = set()


def _build_fernet_key() -> bytes:
    configured_key = os.environ.get("MAILBOX_ENCRYPTION_KEY", "").strip()
    if configured_key:
        key_bytes = configured_key.encode("utf-8")
        try:
            Fernet(key_bytes)
            return key_bytes
        except Exception:
            pass

    digest = hashlib.sha256(app.secret_key.encode("utf-8")).digest()
    return base64.urlsafe_b64encode(digest)


_CIPHER = Fernet(_build_fernet_key())


def encrypt_mailbox_password(password: str) -> str:
    return _CIPHER.encrypt((password or "").encode("utf-8")).decode("utf-8")


def decrypt_mailbox_password(stored_value: str) -> tuple:
    if not stored_value:
        return "", False

    try:
        decrypted = _CIPHER.decrypt(stored_value.encode("utf-8")).decode("utf-8")
        return decrypted, True
    except InvalidToken:
        # Backward compatibility for old plaintext rows.
        return stored_value, False


def get_db_connection():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            email TEXT NOT NULL UNIQUE,
            password_hash TEXT NOT NULL,
            created_at TEXT NOT NULL
        )
        """
    )
    cursor.execute(
        """
        CREATE TABLE IF NOT EXISTS email_accounts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            email TEXT NOT NULL,
            password TEXT NOT NULL,
            imap_server TEXT NOT NULL,
            port INTEGER NOT NULL,
            created_at TEXT NOT NULL,
            UNIQUE(user_id, email),
            FOREIGN KEY(user_id) REFERENCES users(id)
        )
        """
    )
    conn.commit()
    conn.close()


def get_current_user_id():
    return session.get("user_id")


def get_current_user_email():
    return session.get("user_email")


def get_user_accounts(user_id: int, include_password: bool = True) -> list:
    conn = get_db_connection()
    rows = conn.execute(
        "SELECT id, email, password, imap_server, port, created_at FROM email_accounts WHERE user_id = ? ORDER BY created_at DESC",
        (user_id,),
    ).fetchall()

    accounts = []
    for row in rows:
        account = {
            "id": int(row["id"]),
            "email": row["email"],
            "imap_server": row["imap_server"],
            "port": int(row["port"]),
            "created_at": row["created_at"],
        }

        if include_password:
            password, is_encrypted = decrypt_mailbox_password(row["password"])
            account["password"] = password

            # One-time migration path for old plaintext rows.
            if not is_encrypted and row["password"]:
                conn.execute(
                    "UPDATE email_accounts SET password = ? WHERE id = ?",
                    (encrypt_mailbox_password(password), int(row["id"])),
                )

        accounts.append(account)

    conn.commit()
    conn.close()
    return accounts


def clear_user_cache(user_id: int):
    with _CACHE_LOCK:
        _USER_CACHE.pop(user_id, None)


def _build_snapshot_from_emails(emails: list, successful_accounts: list) -> dict:
    emails_by_account = {}
    for item in emails:
        account = item.get("to", "")
        emails_by_account.setdefault(account, []).append(item)

    recent_emails = []
    for account_emails in emails_by_account.values():
        if account_emails:
            recent_emails.append(max(account_emails, key=lambda x: x.get("timestamp", 0)))

    recent_emails = sorted(recent_emails, key=lambda x: x.get("timestamp", 0), reverse=True)

    return {
        "emails": emails,
        "summary": generate_summary(emails),
        "recent": recent_emails,
        "reminders": build_email_reminders(emails),
        "successful_accounts": successful_accounts,
        "updated_at": time.time(),
        "error": "",
    }


def _refresh_user_snapshot(user_id: int, accounts: list):
    try:
        emails, successful_accounts = fetch_and_analyze_all(accounts)
        snapshot = _build_snapshot_from_emails(emails, successful_accounts)
    except Exception as exc:
        snapshot = {
            "emails": [],
            "summary": f"⚠️ Error: {exc}",
            "recent": [],
            "reminders": [],
            "successful_accounts": [],
            "updated_at": time.time(),
            "error": str(exc),
        }

    with _CACHE_LOCK:
        _USER_CACHE[user_id] = snapshot
        _USER_SYNCING.discard(user_id)


def _trigger_background_refresh(user_id: int, accounts: list, force: bool = False):
    with _CACHE_LOCK:
        if user_id in _USER_SYNCING:
            return

        snapshot = _USER_CACHE.get(user_id)
        is_stale = not snapshot or (time.time() - snapshot.get("updated_at", 0)) > CACHE_TTL_SECONDS
        if not force and not is_stale:
            return

        _USER_SYNCING.add(user_id)

    thread = threading.Thread(target=_refresh_user_snapshot, args=(user_id, copy.deepcopy(accounts)), daemon=True)
    thread.start()


def _get_cached_snapshot(user_id: int):
    with _CACHE_LOCK:
        snapshot = _USER_CACHE.get(user_id)
        syncing = user_id in _USER_SYNCING
    return snapshot, syncing


init_db()

# --------------------------------------------
# CLASSIFICATION CONFIG
# --------------------------------------------

URGENT_KEYWORDS = [
    "urgent", "asap", "immediately", "critical", "emergency",
    "action required", "deadline", "overdue", "important", "respond now"
]

IMPORTANT_KEYWORDS = [
    "invoice", "meeting", "schedule", "appointment", "payment",
    "contract", "proposal", "review", "confirm", "reminder",
    "follow up", "follow-up", "due", "report"
]

LOW_PRIORITY_KEYWORDS = [
    "unsubscribe", "newsletter", "promotion", "offer", "sale",
    "deal", "discount", "no-reply", "noreply", "marketing",
    "advertisement", "free", "win", "click here", "opt out"
]

SPAM_SENDERS = ["noreply@", "no-reply@", "mailer@", "newsletter@", "promo@"]


def decode_mime_header(header_value):
    """Decode MIME-encoded header values like subjects."""
    if not header_value:
        return ""
    
    decoded_parts = decode_header(header_value)
    decoded_string = ""
    
    for part, encoding in decoded_parts:
        if isinstance(part, bytes):
            # Decode bytes to string
            decoded_string += part.decode(encoding or 'utf-8', errors='replace')
        else:
            # Already a string
            decoded_string += str(part)
    
    return decoded_string


def parse_email_date(date_header):
    """Convert an email Date header into comparable timestamp data."""
    if not date_header:
        return "", 0

    try:
        parsed = parsedate_to_datetime(date_header)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.isoformat(), parsed.timestamp()
    except Exception:
        return "", 0


# --------------------------------------------
# 1. EMAIL INTELLIGENCE LAYER
# --------------------------------------------

def classify_email(email: dict) -> dict:
    """
    Classifies an email into: Urgent, Important, Normal, or Low Priority.
    Adds 'priority' and 'priority_score' keys to the email dict.
    """
    subject = (email.get("subject") or "").lower()
    snippet = (email.get("snippet") or "").lower()
    sender   = str(email.get("from") or "").lower()
    text     = subject + " " + snippet

    # Spam / low-priority sender check
    if any(spam in sender for spam in SPAM_SENDERS):
        email["priority"] = "Low Priority"
        email["priority_score"] = 1
        return email

    # Keyword scoring
    score = 5  # baseline (Normal)

    for kw in URGENT_KEYWORDS:
        if kw in text:
            score += 4

    for kw in IMPORTANT_KEYWORDS:
        if kw in text:
            score += 2

    for kw in LOW_PRIORITY_KEYWORDS:
        if kw in text:
            score -= 3

    # Map score → label
    if score >= 9:
        label = "Urgent"
    elif score >= 7:
        label = "Important"
    elif score <= 2:
        label = "Low Priority"
    else:
        label = "Normal"

    email["priority"] = label
    email["priority_score"] = max(score, 0)
    return email


# --------------------------------------------
# 2. ASSISTANT LOGIC MODULE
# --------------------------------------------

def analyze_email(email: dict) -> dict:
    """Full analysis pipeline for a single email."""
    email = classify_email(email)
    email["tasks"]     = extract_tasks_from_email(email)
    email["deadlines"] = extract_deadlines_from_email(email)
    return email


def extract_tasks_from_email(email: dict) -> list:
    """Extract likely action items from subject + snippet."""
    text    = f"{email.get('subject','')} {email.get('snippet','')}".lower()
    tasks   = []
    triggers = [
        "please", "kindly", "could you", "can you", "need you to",
        "required", "action", "complete", "submit", "send", "review",
        "approve", "confirm", "schedule", "book", "reply", "respond"
    ]
    for trigger in triggers:
        if trigger in text:
            tasks.append(f"Action triggered by '{trigger}' in: \"{email.get('subject','')}\"")
            break  # one task hint per email is enough
    return tasks


def extract_deadlines_from_email(email: dict) -> list:
    """Pull date-like strings that suggest a deadline."""
    text = f"{email.get('subject','')} {email.get('snippet','')}".lower()
    patterns = [
        r'\bby\s+\w+day\b',          # "by Monday"
        r'\bby\s+\d{1,2}[\/\-]\d{1,2}',  # "by 12/05"
        r'\bdeadline[:\s]+\w+',       # "deadline: Friday"
        r'\bdue\s+(on|by)?\s*\w+',    # "due on Friday"
        r'\b(today|tomorrow|tonight)\b',
        r'\bend of (day|week|month)\b',
    ]
    found = []
    for pat in patterns:
        matches = re.findall(pat, text)
        found.extend(matches)
    return found


def get_important_tasks(emails: list) -> list:
    """Return task hints from Urgent + Important emails only."""
    tasks = []
    for email in emails:
        if email.get("priority") in ("Urgent", "Important"):
            tasks.extend(email.get("tasks", []))
    return tasks


def categorize_reminder(email: dict, tasks: list, deadlines: list) -> str:
    """Map actionable emails into reminder groups for the dashboard."""
    priority = email.get("priority") or "Normal"
    deadline_text = " ".join(deadlines).lower()
    task_text = " ".join(tasks).lower()

    if priority == "Urgent" or any(word in deadline_text for word in ("today", "tomorrow", "tonight", "deadline")):
        return "due_now"

    follow_up_terms = ("reply", "respond", "follow up", "follow-up", "confirm", "schedule", "check")
    if priority == "Important" or any(term in task_text for term in follow_up_terms):
        return "follow_up"

    return "review"


def build_email_reminders(emails: list) -> list:
    """Create reminder cards from actionable emails, newest first."""
    reminders = []
    actionable_emails = sorted(
        [
            email for email in emails
            if email.get("priority") in ("Urgent", "Important")
            or (email.get("priority") != "Low Priority" and (email.get("tasks") or email.get("deadlines")))
        ],
        key=lambda email: email.get("timestamp", 0),
        reverse=True,
    )

    for email in actionable_emails[:8]:
        tasks = list(email.get("tasks") or [])
        deadlines = email.get("deadlines") or []

        if deadlines:
            tasks.extend([f"Check deadline: {deadline}" for deadline in deadlines])

        if not tasks:
            subject = email.get("subject") or "this email"
            tasks.append(f"Review this email: {subject}")

        received_at = email.get("date") or "Unknown time"
        sender = email.get("from") or "Unknown sender"
        subject = email.get("subject") or "(no subject)"
        priority = email.get("priority") or "Normal"
        reminder_id = f"{email.get('timestamp', 0)}::{sender}::{subject}"
        reminder_category = categorize_reminder(email, tasks, deadlines)

        reminders.append({
            "id": reminder_id,
            "category": reminder_category,
            "priority": priority,
            "timestamp": received_at,
            "summary": f"{priority} email from {sender}\nSubject: {subject}",
            "tasks": tasks,
            "link": email.get("link", ""),
        })

    return reminders


def generate_summary(emails: list) -> str:
    """
    Produces a plain-English summary of the inbox state
    without calling any external API.
    """
    total    = len(emails)
    urgent   = [e for e in emails if e.get("priority") == "Urgent"]
    important= [e for e in emails if e.get("priority") == "Important"]
    normal   = [e for e in emails if e.get("priority") == "Normal"]
    low      = [e for e in emails if e.get("priority") == "Low Priority"]

    lines = [
        f"📬 Inbox Snapshot — {datetime.now().strftime('%A, %d %b %Y %H:%M')}",
        f"Total emails scanned: {total}",
        f"  🔴 Urgent   : {len(urgent)}",
        f"  🟠 Important: {len(important)}",
        f"  🟢 Normal   : {len(normal)}",
        f"  ⚪ Low Pri  : {len(low)}",
    ]

    if urgent:
        lines.append("\n🔴 Urgent emails:")
        for e in urgent[:3]:
            lines.append(f"  • [{e.get('from','')}] {e.get('subject','(no subject)')}")

    if important:
        lines.append("\n🟠 Important emails:")
        for e in important[:3]:
            lines.append(f"  • [{e.get('from','')}] {e.get('subject','(no subject)')}")

    tasks = get_important_tasks(emails)
    if tasks:
        lines.append("\n📋 Action items detected:")
        for t in tasks[:5]:
            lines.append(f"  → {t}")

    return "\n".join(lines)


# --------------------------------------------
# 3. IMAP EMAIL FETCH (unchanged core, analysis added)
# --------------------------------------------

def fetch_emails(account: dict) -> list:
    emails = []
    if not account.get("email") or not account.get("password"):
        print(f"[IMAP] Skipping account with missing email or password")
        return emails
    try:
        def clean_message_id(raw_message_id: str) -> str:
            if not raw_message_id:
                return ""
            return raw_message_id.strip().strip("<>")

        def build_message_link(account_email: str, sender: str, subject: str, message_id: str) -> str:
            account_email = (account_email or "").strip()
            sender = (sender or "").strip()
            subject = (subject or "").strip()
            message_id = clean_message_id(message_id)

            domain = account_email.split('@')[-1].lower() if '@' in account_email else ''

            # Gmail supports searching by Message-ID, which opens the exact thread.
            if "gmail.com" in domain:
                if message_id:
                    return f"https://mail.google.com/mail/u/{quote_plus(account_email)}/#search/rfc822msgid%3A{quote_plus(message_id)}"
                search_text = " ".join(part for part in [subject, sender] if part)
                return f"https://mail.google.com/mail/u/{quote_plus(account_email)}/#search/{quote_plus(search_text)}"

            if "icloud.com" in domain or "me.com" in domain or "mac.com" in domain:
                return "https://www.icloud.com/mail"

            if any(name in domain for name in ("outlook.com", "hotmail.com", "live.com", "office365.com", "microsoft")):
                search_text = " ".join(part for part in [subject, sender] if part)
                return f"https://outlook.live.com/mail/0/search?q={quote_plus(search_text)}"

            return ""

        with IMAPClient(account["imap_server"], port=account["port"], ssl=True) as server:
            server.login(account["email"], account["password"])
            server.select_folder("INBOX")

            messages = server.search(['ALL'])
            messages = messages[-50:]

            response = server.fetch(messages, ['BODY[]'])

            for uid, message_data in response.items():
                raw_email = message_data[b'BODY[]']
                msg = email.message_from_bytes(raw_email)

                subject = decode_mime_header(msg.get('Subject', ''))
                message_id = msg.get('Message-ID', '')
                received_at, received_timestamp = parse_email_date(msg.get('Date', ''))
                from_header = msg.get('From', '')
                to_header = msg.get('To', '')
                # Parse from_header to get email
                from_email = ""
                if from_header:
                    # Simple parsing: extract email from <email>
                    import re
                    match = re.search(r'<([^>]+)>', from_header)
                    if match:
                        from_email = match.group(1)
                    else:
                        from_email = from_header.strip()

                to_email = ""
                if to_header:
                    match = re.search(r'<([^>]+)>', to_header)
                    if match:
                        to_email = match.group(1)
                    else:
                        to_email = to_header.strip()

                # Get body
                body = ""
                if msg.is_multipart():
                    for part in msg.walk():
                        if part.get_content_type() == "text/plain":
                            body = part.get_payload(decode=True).decode(part.get_content_charset() or 'utf-8', errors='replace')
                            break
                else:
                    body = msg.get_payload(decode=True).decode(msg.get_content_charset() or 'utf-8', errors='replace')

                emails.append({
                    "from"   : from_email,
                    "to"     : to_email,
                    "subject": subject,
                    "snippet": body[:100] + ("..." if len(body) > 100 else ""),
                    "date"   : received_at,
                    "timestamp": received_timestamp,
                    "link"   : build_message_link(account.get("email", ""), from_email, subject, message_id)
                })

    except Exception as e:
        print(f"[IMAP] Error fetching {account['email']}: {e}")

    return emails


def fetch_and_analyze_all(accounts: list) -> tuple:
    """Fetch from all accounts, run full analysis pipeline. Returns (emails, successful_accounts)"""
    all_emails = []
    successful_accounts = []
    for account in accounts:
        raw = fetch_emails(account)
        if raw:  # If emails were fetched, account was successful
            all_emails.extend(raw)
            successful_accounts.append(account["email"])
        # If raw is empty, it might be due to skip or error, but for now, assume if raw, success

    analyzed = [analyze_email(e) for e in all_emails]
    return analyzed, successful_accounts


# --------------------------------------------
# 4. HOURLY REMINDER SYSTEM
# --------------------------------------------

_reminder_store: list = []   # in-memory reminder log


def run_hourly_reminders():
    """
    Background thread: runs every 60 minutes.
    Fetches + analyzes emails, extracts tasks, stores reminders.
    """
    while True:
        print(f"\n[Reminder] ⏰ Running hourly scan — {datetime.now().strftime('%H:%M:%S')}")
        try:
            # Legacy reminder thread is retained for compatibility but does not
            # run cross-user scans in multi-user mode.
            emails, _ = fetch_and_analyze_all([])
            tasks   = get_important_tasks(emails)
            summary = generate_summary(emails)

            timestamp = datetime.now().strftime("%Y-%m-%d %H:%M")
            reminder  = {
                "timestamp": timestamp,
                "summary"  : summary,
                "tasks"    : tasks,
            }
            _reminder_store.append(reminder)

            # Keep only the last 24 reminders (24 hours)
            if len(_reminder_store) > 24:
                _reminder_store.pop(0)

            print(summary)
            if tasks:
                print("\n[Reminder] 📋 Tasks to action:")
                for t in tasks:
                    print(f"  → {t}")

        except Exception as e:
            print(f"[Reminder] Error: {e}")

        # Sleep 1 hour
        time.sleep(3600)


# --------------------------------------------
# 5. SMART FILTERING HELPERS
# --------------------------------------------

def filter_emails(emails: list, min_priority: str = "Normal") -> list:
    """
    Returns emails at or above the given priority tier.
    Tier order: Low Priority < Normal < Important < Urgent
    """
    tier = {"Low Priority": 1, "Normal": 2, "Important": 3, "Urgent": 4}
    cutoff = tier.get(min_priority, 2)
    return [e for e in emails if tier.get(e.get("priority", "Normal"), 2) >= cutoff]


# --------------------------------------------
# 6. ROUTES
# --------------------------------------------

@app.route("/")
def index():
    return render_template("index.html")


@app.route("/auth/register", methods=["POST"])
def register_user():
    data = request.get_json() or {}
    email = (data.get("email") or "").strip().lower()
    password = data.get("password") or ""

    if not email or not password:
        return jsonify({"error": "Email and password are required."}), 400

    if len(password) < 6:
        return jsonify({"error": "Password must be at least 6 characters."}), 400

    conn = get_db_connection()
    try:
        conn.execute(
            "INSERT INTO users (email, password_hash, created_at) VALUES (?, ?, ?)",
            (email, generate_password_hash(password), datetime.now(timezone.utc).isoformat()),
        )
        conn.commit()
    except sqlite3.IntegrityError:
        conn.close()
        return jsonify({"error": "An account with this email already exists."}), 400

    user = conn.execute("SELECT id, email FROM users WHERE email = ?", (email,)).fetchone()
    conn.close()

    session["user_id"] = int(user["id"])
    session["user_email"] = user["email"]

    return jsonify({"message": "Account created successfully.", "email": user["email"]})


@app.route("/auth/login", methods=["POST"])
def login_user():
    data = request.get_json() or {}
    email = (data.get("email") or "").strip().lower()
    password = data.get("password") or ""

    if not email or not password:
        return jsonify({"error": "Email and password are required."}), 400

    conn = get_db_connection()
    user = conn.execute("SELECT id, email, password_hash FROM users WHERE email = ?", (email,)).fetchone()
    conn.close()

    if not user or not check_password_hash(user["password_hash"], password):
        return jsonify({"error": "Invalid email or password."}), 401

    session["user_id"] = int(user["id"])
    session["user_email"] = user["email"]
    return jsonify({"message": "Login successful.", "email": user["email"]})


@app.route("/auth/logout", methods=["POST"])
def logout_user():
    session.clear()
    return jsonify({"message": "Logged out."})


@app.route("/auth/me")
def auth_me():
    user_id = get_current_user_id()
    if not user_id:
        return jsonify({"logged_in": False})
    return jsonify({"logged_in": True, "email": get_current_user_email()})


@app.route("/dashboard")
def dashboard():
    """
    Returns categorized emails + inbox summary.
    Query param: ?filter=Urgent|Important|Normal|Low Priority
    """
    user_id = get_current_user_id()
    if not user_id:
        return jsonify({"error": "Authentication required."}), 401

    min_priority = request.args.get("filter", "Normal")
    configured_accounts = get_user_accounts(user_id, include_password=True)

    if not configured_accounts:
        clear_user_cache(user_id)
        return jsonify({
            "summary": "Connect at least one email account to start scanning.",
            "categorized": {"urgent": [], "important": [], "normal": [], "low_priority": []},
            "raw_snippets": [],
            "total_fetched": 0,
            "total_displayed": 0,
            "setup_required": True,
            "configured_accounts": [],
            "connected_accounts": [],
            "scanned_accounts": [],
            "recent": [],
            "cache_syncing": False,
            "cache_updated_at": 0,
        })

    force_sync = request.args.get("force_sync", "0") == "1"
    if force_sync:
        _refresh_user_snapshot(user_id, configured_accounts)
    else:
        _trigger_background_refresh(user_id, configured_accounts)

    snapshot, syncing = _get_cached_snapshot(user_id)
    if not snapshot:
        _refresh_user_snapshot(user_id, configured_accounts)
        snapshot, syncing = _get_cached_snapshot(user_id)

    emails = snapshot.get("emails", []) if snapshot else []
    filtered = filter_emails(emails, min_priority=min_priority)

    categorized = {
        "urgent": sorted([e for e in filtered if e.get("priority") == "Urgent"], key=lambda x: x.get("timestamp", 0), reverse=True),
        "important": sorted([e for e in filtered if e.get("priority") == "Important"], key=lambda x: x.get("timestamp", 0), reverse=True),
        "normal": sorted([e for e in filtered if e.get("priority") == "Normal"], key=lambda x: x.get("timestamp", 0), reverse=True),
        "low_priority": sorted([e for e in filtered if e.get("priority") == "Low Priority"], key=lambda x: x.get("timestamp", 0), reverse=True),
    }

    connected_accounts = [
        {
            "id": account.get("id"),
            "email": account.get("email"),
            "imap_server": account.get("imap_server"),
            "port": account.get("port"),
        }
        for account in get_user_accounts(user_id, include_password=False)
    ]

    return jsonify({
        "summary": snapshot.get("summary", "No summary available.") if snapshot else "No summary available.",
        "categorized": categorized,
        "raw_snippets": filtered,
        "total_fetched": len(emails),
        "total_displayed": len(filtered),
        "setup_required": False,
        "configured_accounts": [account.get("email") for account in configured_accounts],
        "connected_accounts": connected_accounts,
        "scanned_accounts": snapshot.get("successful_accounts", []) if snapshot else [],
        "recent": snapshot.get("recent", []) if snapshot else [],
        "cache_syncing": syncing,
        "cache_updated_at": snapshot.get("updated_at", 0) if snapshot else 0,
    })


@app.route("/reminders")
def reminders():
    """Returns reminder cards from cached user snapshot."""
    user_id = get_current_user_id()
    if not user_id:
        return jsonify({"error": "Authentication required."}), 401

    configured_accounts = get_user_accounts(user_id, include_password=True)
    if not configured_accounts:
        clear_user_cache(user_id)
        return jsonify({"reminders": [], "cache_syncing": False, "cache_updated_at": 0})

    _trigger_background_refresh(user_id, configured_accounts)
    snapshot, syncing = _get_cached_snapshot(user_id)

    if not snapshot:
        _refresh_user_snapshot(user_id, configured_accounts)
        snapshot, syncing = _get_cached_snapshot(user_id)

    return jsonify({
        "reminders": snapshot.get("reminders", []) if snapshot else [],
        "cache_syncing": syncing,
        "cache_updated_at": snapshot.get("updated_at", 0) if snapshot else 0,
    })


@app.route("/sync/now", methods=["POST"])
def sync_now():
    user_id = get_current_user_id()
    if not user_id:
        return jsonify({"error": "Authentication required."}), 401

    accounts = get_user_accounts(user_id, include_password=True)
    if not accounts:
        clear_user_cache(user_id)
        return jsonify({"message": "No accounts to sync.", "updated_at": 0})

    _refresh_user_snapshot(user_id, accounts)
    snapshot, _ = _get_cached_snapshot(user_id)
    return jsonify({"message": "Sync completed.", "updated_at": snapshot.get("updated_at", 0) if snapshot else 0})


@app.route("/accounts", methods=["GET"])
def list_accounts():
    user_id = get_current_user_id()
    if not user_id:
        return jsonify({"error": "Authentication required."}), 401

    return jsonify({"accounts": get_user_accounts(user_id, include_password=False)})


@app.route("/accounts/<int:account_id>", methods=["PUT"])
def update_account(account_id: int):
    user_id = get_current_user_id()
    if not user_id:
        return jsonify({"error": "Authentication required."}), 401

    data = request.get_json() or {}
    email_value = (data.get("email") or "").strip()
    password_value = data.get("password")
    imap_server = (data.get("imap_server") or "").strip()
    port = int(data.get("port", 993))

    if not email_value or not imap_server:
        return jsonify({"error": "Email and IMAP server are required."}), 400

    conn = get_db_connection()
    existing = conn.execute(
        "SELECT id, password FROM email_accounts WHERE id = ? AND user_id = ?",
        (account_id, user_id),
    ).fetchone()

    if not existing:
        conn.close()
        return jsonify({"error": "Account not found."}), 404

    if password_value:
        stored_password = encrypt_mailbox_password(password_value)
    else:
        stored_password = existing["password"]

    try:
        conn.execute(
            "UPDATE email_accounts SET email = ?, password = ?, imap_server = ?, port = ? WHERE id = ? AND user_id = ?",
            (email_value, stored_password, imap_server, port, account_id, user_id),
        )
        conn.commit()
    except sqlite3.IntegrityError:
        conn.close()
        return jsonify({"error": "This email account already exists for your user."}), 400

    conn.close()
    clear_user_cache(user_id)
    return jsonify({"message": "Account updated successfully."})


@app.route("/accounts/<int:account_id>", methods=["DELETE"])
def delete_account(account_id: int):
    user_id = get_current_user_id()
    if not user_id:
        return jsonify({"error": "Authentication required."}), 401

    conn = get_db_connection()
    result = conn.execute(
        "DELETE FROM email_accounts WHERE id = ? AND user_id = ?",
        (account_id, user_id),
    )
    conn.commit()
    conn.close()

    if result.rowcount == 0:
        return jsonify({"error": "Account not found."}), 404

    clear_user_cache(user_id)
    return jsonify({"message": "Account removed successfully."})


@app.route("/ai-task", methods=["POST"])
def ai_task():
    if not get_current_user_id():
        return jsonify({"error": "Authentication required."}), 401

    data = request.get_json() or {}
    task = data.get("task", "")
    result = f"Task received: {task}"
    return jsonify({"result": result})


@app.route("/add-account", methods=["POST"])
def add_account():
    user_id = get_current_user_id()
    if not user_id:
        return jsonify({"error": "Authentication required."}), 401

    data = request.get_json() or {}
    email_value = (data.get("email") or "").strip()
    password = data.get("password")
    imap_server = (data.get("imap_server", "imap.gmail.com") or "").strip()
    port = int(data.get("port", 993))

    if not email_value or not password:
        return jsonify({"error": "Email and password are required."}), 400

    conn = get_db_connection()
    try:
        conn.execute(
            "INSERT INTO email_accounts (user_id, email, password, imap_server, port, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (
                user_id,
                email_value,
                encrypt_mailbox_password(password),
                imap_server,
                port,
                datetime.now(timezone.utc).isoformat(),
            ),
        )
        conn.commit()
    except sqlite3.IntegrityError:
        conn.close()
        return jsonify({"error": "This email account already exists for your user."}), 400

    conn.close()
    clear_user_cache(user_id)
    return jsonify({"message": "Account added successfully. You can now refresh the dashboard to see emails from this account."})


# --------------------------------------------
# FILE UPLOAD
# --------------------------------------------

UPLOAD_DIR = "uploads"
os.makedirs(UPLOAD_DIR, exist_ok=True)

@app.route("/upload", methods=["POST"])
def upload_file():
    if 'file' not in request.files:
        return jsonify({"error": "No file part."})
    file = request.files['file']
    if file.filename == '':
        return jsonify({"error": "No file selected."})
    filename = str(uuid.uuid4()) + "_" + file.filename
    filepath = os.path.join(UPLOAD_DIR, filename)
    file.save(filepath)
    return jsonify({"filepath": filepath})


# --------------------------------------------
# STARTUP
# --------------------------------------------

def open_browser():
    webbrowser.open("http://127.0.0.1:5000/")


if __name__ == "__main__":
    is_production = os.environ.get("RENDER") or os.environ.get("ENVIRONMENT", "").lower() == "production"
    debug_mode = os.environ.get("FLASK_DEBUG", "0").lower() in ("1", "true", "yes", "on")
    if is_production:
        debug_mode = False

    should_start_reminders = False
    if should_start_reminders:
        reminder_thread = threading.Thread(target=run_hourly_reminders, daemon=True)
        reminder_thread.start()

    if not is_production:
        threading.Timer(1, open_browser).start()

    app.run(debug=debug_mode, host="0.0.0.0", port=int(os.environ.get("PORT", 5000)))