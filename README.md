# Gmail Invoice Assistant (Python + Streamlit)

Local assistant that connects to Gmail with OAuth, extracts invoice information from emails and PDF attachments, stores data in SQLite + CSV, and shows due/overdue payments in Streamlit.

## Features
- Secure Gmail OAuth desktop authentication.
- Daily sync of invoice candidate emails (default lookback: 90 days).
- Extraction from email `subject/body` and text-based PDF attachments.
- SQLite storage with CSV export.
- Status handling: `Upcoming`, `Overdue`, `Paid`.
- Manual editing in Streamlit UI with validations.
- Email reminders using Gmail API.

## Quick start
1. Create a Google Cloud OAuth Desktop App and download `credentials.json`.
2. Place `credentials.json` in project root (or set env path).
3. Create virtualenv and install:
   - `python -m venv .venv`
   - `source .venv/bin/activate`
   - `pip install -e .`
4. Configure env:
   - `cp .env.example .env`
5. Initialize DB:
   - `gia init-db`
6. Run first sync (OAuth browser flow will open):
   - `gia sync`
7. Start Streamlit:
   - `streamlit run streamlit_app.py`

## CLI commands
- `gia init-db` - create SQLite schema and default settings.
- `gia sync` - fetch Gmail candidates, parse invoices, upsert DB, export CSV.
- `gia notify` - send due summary email.
- `gia cron-template` - print sample cron lines.

## Cron setup (example)
Use output from:
- `gia cron-template`

## Security notes
- OAuth token is stored locally (default `.secrets/token.json`).
- Keep `.env`, `credentials.json`, and `.secrets/` private.
- Logs avoid leaking full email or attachment contents.
