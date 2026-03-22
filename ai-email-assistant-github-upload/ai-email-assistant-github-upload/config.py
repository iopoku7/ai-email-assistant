# config.py
import os
from dotenv import load_dotenv
import json

load_dotenv()  # Load environment variables from .env file


def _is_valid_account(account):
    email = (account.get("email") or "").strip().lower()
    password = (account.get("password") or "").strip()

    invalid_markers = {
        "your-icloud-email@icloud.com",
        "your-app-password",
        "your-email@gmail.com",
    }

    return bool(email and password and email not in invalid_markers and password not in invalid_markers)

def get_email_accounts():
    # Load user-added accounts from JSON file
    try:
        with open('user_accounts.json', 'r') as f:
            user_accounts = json.load(f)
    except FileNotFoundError:
        user_accounts = []

    base_accounts = [
        {
            "email": os.environ.get("EMAIL_1"),
            "password": os.environ.get("EMAIL_1_PASSWORD"),
            "imap_server": os.environ.get("EMAIL_1_IMAP", "imap.gmail.com"),
            "port": int(os.environ.get("EMAIL_1_PORT", 993))
        },
        {
            "email": os.environ.get("EMAIL_2"),
            "password": os.environ.get("EMAIL_2_PASSWORD"),
            "imap_server": os.environ.get("EMAIL_2_IMAP", "imap.mail.me.com"),
            "port": int(os.environ.get("EMAIL_2_PORT", 993))
        },
        {
            "email": os.environ.get("EMAIL_3"),
            "password": os.environ.get("EMAIL_3_PASSWORD"),
            "imap_server": os.environ.get("EMAIL_3_IMAP", "netsol-imap-oxcs.hostingplatform.com"),
            "port": int(os.environ.get("EMAIL_3_PORT", 993))
        }
    ]

    return [account for account in base_accounts + user_accounts if _is_valid_account(account)]

EMAIL_ACCOUNTS = get_email_accounts()