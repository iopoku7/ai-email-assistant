# AI Email Assistant

This email assistant scans inboxes, sorts emails by priority and time, and builds reminder cards from actionable messages.

It now supports **multi-user login** with **private per-user email accounts**. Each person signs in with their own app account and only sees their own connected mailboxes, dashboard data, and reminders.

## Features

- **Email Classification**: Automatically categorizes emails by priority (Urgent, Important, Normal, Low Priority)
- **Task Extraction**: Detects likely action items and deadlines from email content without external AI services
- **Multi-User Private Accounts**: Each user signs in and stores their own mailbox connections
- **Encrypted Mailbox Password Storage**: Connected mailbox passwords are encrypted before being saved
- **Multi-Account Support**: Each user can connect, edit, and remove multiple email accounts
- **Background Sync + Cache**: Dashboard uses cached snapshots and refreshes in the background for faster loads
- **Modern Dashboard**: Beautiful web interface with real-time updates
- **Deadline Detection**: Identifies dates and deadlines from emails
- **Installable Web App**: Can be installed from a browser after deployment as a PWA

## Share With Another Person

Do not send your current `.env` file, because it can contain secrets.

Send these files and folders:

- `assistant.py`
- `requirements.txt`
- `.env.example`
- `templates/`
- `static/`
- `start.sh`
- `start.command`

Do not send these secrets:

- `.env`
- `token.json`
- `credentials.json`

Each person creates their own app login in the UI, then adds their own mailbox in the Add Account flow.

## Share As A Link

If you want other people to open one link and install it like an app, deploy it to a host like Render.

This project already includes:

- `render.yaml`
- `wsgi.py`
- `manifest.webmanifest`
- `service-worker.js`

### Render deployment steps

1. Push this project to GitHub.
2. Create a new Web Service on Render.
3. Connect the GitHub repository.
4. Render will detect `render.yaml`.
5. Add environment variables on Render:
    `FLASK_SECRET_KEY`
    Use a long random value (required for secure session cookies).
    `MAILBOX_ENCRYPTION_KEY` (optional but recommended)
    Generate with Python:
    `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`
    `CACHE_TTL_SECONDS` (optional, default `90`)
6. Deploy.
7. Share the generated Render URL.

After deployment on macOS, users can open the link in Chrome or Edge and use the install banner or the browser's `Install app` option. Safari support is more limited and may require manual install steps such as Add to Dock.

If they install the app and later open it while offline, the app will show a custom offline page instead of a blank browser error.

## Local Run

```bash
python assistant.py
```

## Test From GitHub (Windows)

After you push this repository to GitHub, another person can test it with these steps:

1. Clone the repository.
2. Create and activate a virtual environment.
3. Install dependencies.
4. Copy `.env.example` to `.env` and set values.
5. Run the app.

```powershell
git clone https://github.com/YOUR_USERNAME/YOUR_REPO.git
cd YOUR_REPO
py -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
copy .env.example .env
python assistant.py
```

Open `http://127.0.0.1:5000` in your browser.

## macOS Launcher

You can also start the app on macOS with:

```bash
bash start.sh
```

If you want a double-click launcher in Finder, use:

```bash
chmod +x start.command
```

Then double-click `start.command`.

## Configuration

Use `.env` for app-level settings (for example `FLASK_SECRET_KEY`, `MAILBOX_ENCRYPTION_KEY`, and optional `CACHE_TTL_SECONDS`).

Mailbox credentials are added by each logged-in user in the web UI, encrypted, and stored per user in SQLite (`assistant.db`).

## Requirements

- Python 3.8+
- Flask
- IMAPClient
- gunicorn (for deployment)

## Troubleshooting

**Emails not fetching?**
- Use app passwords for Gmail
- Check IMAP settings are enabled
- Verify credentials in Add Account modal

**Users cannot stay logged in?**
- Ensure `FLASK_SECRET_KEY` is set in deployment environment

**Port already in use?**
- Kill existing processes: `taskkill /f /im python.exe`
- Or change the port in assistant.py