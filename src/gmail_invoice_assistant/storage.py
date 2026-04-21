from __future__ import annotations

import csv
import re
import sqlite3
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from .config import AppConfig
from .models import InvoiceRecord, UserSettings, VALID_STATUSES, STATUS_PAID, STATUS_UPCOMING
from .parser import calculate_status

INVOICE_COLUMNS = [
    "id",
    "gmail_message_id",
    "thread_id",
    "sender",
    "received_at",
    "invoice_number",
    "amount",
    "currency",
    "due_date",
    "status",
    "source_type",
    "confidence",
    "notes",
    "updated_at",
]

_ALLOWED_UPDATE_FIELDS = {
    "sender",
    "invoice_number",
    "amount",
    "currency",
    "due_date",
    "status",
    "notes",
}

_CURRENCY_RE = re.compile(r"^[A-Z]{3}$")


class Storage:
    def __init__(self, sqlite_path: Path) -> None:
        self._sqlite_path = Path(sqlite_path)
        self._sqlite_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self._sqlite_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row

    def initialize(self, default_timezone: str = "Europe/Riga") -> None:
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS invoices (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                gmail_message_id TEXT UNIQUE,
                thread_id TEXT,
                sender TEXT NOT NULL,
                received_at TEXT NOT NULL,
                invoice_number TEXT,
                amount REAL,
                currency TEXT,
                due_date TEXT,
                status TEXT NOT NULL,
                source_type TEXT NOT NULL,
                confidence REAL NOT NULL DEFAULT 0,
                notes TEXT,
                updated_at TEXT NOT NULL
            );

            CREATE UNIQUE INDEX IF NOT EXISTS idx_invoices_fallback
            ON invoices(invoice_number, amount, due_date, sender);

            CREATE TABLE IF NOT EXISTS sync_state (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS user_settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            """
        )
        self._conn.commit()

        self._set_setting_if_missing("user_settings", "reminder_time", "09:00")
        self._set_setting_if_missing("user_settings", "timezone", default_timezone)

    def close(self) -> None:
        self._conn.close()

    def upsert_invoice(self, record: InvoiceRecord, due_soon_days: int = 7) -> str:
        now_iso = datetime.utcnow().replace(microsecond=0).isoformat()

        existing = None
        if record.gmail_message_id:
            existing = self._conn.execute(
                "SELECT id, status, gmail_message_id FROM invoices WHERE gmail_message_id = ?",
                (record.gmail_message_id,),
            ).fetchone()

        if existing is None and self._fallback_identity_available(record):
            existing = self._conn.execute(
                """
                SELECT id, status, gmail_message_id
                FROM invoices
                WHERE invoice_number = ? AND amount = ? AND due_date = ? AND sender = ?
                """,
                (
                    record.invoice_number,
                    record.amount,
                    record.due_date.isoformat() if record.due_date else None,
                    record.sender,
                ),
            ).fetchone()

        if existing is None and record.invoice_number and record.sender:
            existing = self._conn.execute(
                """
                SELECT id, status, gmail_message_id
                FROM invoices
                WHERE invoice_number = ? AND sender = ?
                ORDER BY updated_at DESC
                LIMIT 1
                """,
                (record.invoice_number, record.sender),
            ).fetchone()

        effective_status = calculate_status(
            record.due_date,
            due_soon_days=due_soon_days,
            current_status=(existing["status"] if existing else None),
            paid_hint=(record.status == STATUS_PAID),
        )

        payload = {
            "gmail_message_id": record.gmail_message_id,
            "thread_id": record.thread_id,
            "sender": record.sender,
            "received_at": _to_iso_datetime(record.received_at),
            "invoice_number": record.invoice_number,
            "amount": record.amount,
            "currency": record.currency,
            "due_date": record.due_date.isoformat() if record.due_date else None,
            "status": effective_status,
            "source_type": record.source_type,
            "confidence": record.confidence,
            "notes": record.notes,
            "updated_at": now_iso,
        }

        if existing:
            existing_message_id = existing["gmail_message_id"]
            if payload["gmail_message_id"] is None:
                payload["gmail_message_id"] = existing_message_id

            self._conn.execute(
                """
                UPDATE invoices
                SET
                    gmail_message_id = :gmail_message_id,
                    thread_id = :thread_id,
                    sender = :sender,
                    received_at = :received_at,
                    invoice_number = :invoice_number,
                    amount = :amount,
                    currency = :currency,
                    due_date = :due_date,
                    status = :status,
                    source_type = :source_type,
                    confidence = :confidence,
                    notes = :notes,
                    updated_at = :updated_at
                WHERE id = :id
                """,
                {**payload, "id": existing["id"]},
            )
            self._conn.commit()
            return "updated"

        self._conn.execute(
            """
            INSERT INTO invoices (
                gmail_message_id,
                thread_id,
                sender,
                received_at,
                invoice_number,
                amount,
                currency,
                due_date,
                status,
                source_type,
                confidence,
                notes,
                updated_at
            ) VALUES (
                :gmail_message_id,
                :thread_id,
                :sender,
                :received_at,
                :invoice_number,
                :amount,
                :currency,
                :due_date,
                :status,
                :source_type,
                :confidence,
                :notes,
                :updated_at
            )
            """,
            payload,
        )
        self._conn.commit()
        return "inserted"

    def get_invoices(
        self,
        *,
        view: str = "all",
        due_soon_days: int = 7,
        sender_query: str | None = None,
        invoice_query: str | None = None,
        lookback_days: int | None = None,
    ) -> list[dict[str, Any]]:
        sql = "SELECT * FROM invoices"
        conditions: list[str] = []
        params: list[Any] = []

        today = date.today()
        horizon = today + timedelta(days=due_soon_days)
        if lookback_days is not None and lookback_days > 0:
            cutoff = (today - timedelta(days=lookback_days)).isoformat()
            # received_at is stored as ISO datetime; date prefix keeps filtering cheap in SQLite.
            conditions.append("substr(received_at, 1, 10) >= ?")
            params.append(cutoff)

        if view == "upcoming":
            conditions.append("status = ? AND due_date IS NOT NULL AND due_date >= ? AND due_date <= ?")
            params.extend([STATUS_UPCOMING, today.isoformat(), horizon.isoformat()])
        elif view == "overdue":
            conditions.append("status = ?")
            params.append("Overdue")
        elif view == "paid":
            conditions.append("status = ?")
            params.append("Paid")

        if sender_query:
            conditions.append("sender LIKE ?")
            params.append(f"%{sender_query.strip()}%")

        if invoice_query:
            conditions.append("invoice_number LIKE ?")
            params.append(f"%{invoice_query.strip()}%")

        if conditions:
            sql += " WHERE " + " AND ".join(conditions)

        sql += " ORDER BY CASE WHEN due_date IS NULL THEN 1 ELSE 0 END, due_date ASC, received_at DESC"

        rows = self._conn.execute(sql, tuple(params)).fetchall()
        return [dict(row) for row in rows]

    def get_due_for_notifications(
        self,
        due_soon_days: int = 7,
        lookback_days: int | None = None,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        overdue = self.get_invoices(
            view="overdue",
            due_soon_days=due_soon_days,
            lookback_days=lookback_days,
        )
        upcoming = self.get_invoices(
            view="upcoming",
            due_soon_days=due_soon_days,
            lookback_days=lookback_days,
        )
        return overdue, upcoming

    def update_invoice(self, record_id: int, updates: dict[str, Any], due_soon_days: int = 7) -> dict[str, Any]:
        existing = self._conn.execute("SELECT * FROM invoices WHERE id = ?", (record_id,)).fetchone()
        if not existing:
            raise ValueError(f"Invoice id={record_id} not found")

        cleaned = validate_invoice_updates(updates)
        if not cleaned:
            return dict(existing)

        existing_due = _parse_iso_date(existing["due_date"])
        effective_due = cleaned.get("due_date", existing_due)

        if "status" not in cleaned:
            cleaned["status"] = calculate_status(
                effective_due,
                due_soon_days=due_soon_days,
                current_status=existing["status"],
            )

        if "due_date" in cleaned and isinstance(cleaned["due_date"], date):
            cleaned["due_date"] = cleaned["due_date"].isoformat()

        cleaned["updated_at"] = datetime.utcnow().replace(microsecond=0).isoformat()

        assignments = ", ".join(f"{key} = :{key}" for key in cleaned)
        self._conn.execute(
            f"UPDATE invoices SET {assignments} WHERE id = :id",
            {**cleaned, "id": record_id},
        )
        self._conn.commit()

        row = self._conn.execute("SELECT * FROM invoices WHERE id = ?", (record_id,)).fetchone()
        return dict(row)

    def export_csv(self, csv_path: Path) -> None:
        target = Path(csv_path)
        target.parent.mkdir(parents=True, exist_ok=True)

        rows = self._conn.execute(
            """
            SELECT id, gmail_message_id, thread_id, sender, received_at, invoice_number,
                   amount, currency, due_date, status, source_type, confidence, notes, updated_at
            FROM invoices
            ORDER BY received_at DESC
            """
        ).fetchall()

        with target.open("w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=INVOICE_COLUMNS)
            writer.writeheader()
            for row in rows:
                writer.writerow(dict(row))

    def delete_invoice_by_message_id(self, message_id: str | None) -> int:
        if not message_id:
            return 0
        cursor = self._conn.execute(
            "DELETE FROM invoices WHERE gmail_message_id = ?",
            (message_id,),
        )
        self._conn.commit()
        return int(cursor.rowcount or 0)

    def get_last_sync(self) -> datetime | None:
        row = self._conn.execute(
            "SELECT value FROM sync_state WHERE key = ?",
            ("last_sync_at",),
        ).fetchone()
        if not row:
            return None
        try:
            return datetime.fromisoformat(row["value"])
        except ValueError:
            return None

    def set_last_sync(self, sync_time: datetime) -> None:
        self._set_setting("sync_state", "last_sync_at", _to_iso_datetime(sync_time))

    def get_user_settings(self, default_timezone: str = "Europe/Riga") -> UserSettings:
        reminder_time = self._get_setting("user_settings", "reminder_time") or "09:00"
        timezone_name = self._get_setting("user_settings", "timezone") or default_timezone
        return UserSettings(reminder_time=reminder_time, timezone=timezone_name)

    def update_user_settings(self, reminder_time: str, timezone_name: str) -> UserSettings:
        AppConfig.parse_time(reminder_time)
        ZoneInfo(timezone_name)

        self._set_setting("user_settings", "reminder_time", reminder_time)
        self._set_setting("user_settings", "timezone", timezone_name)

        return UserSettings(reminder_time=reminder_time, timezone=timezone_name)

    def get_dashboard_counts(self, due_soon_days: int = 7, lookback_days: int | None = None) -> dict[str, int]:
        today = date.today()
        cutoff = (today - timedelta(days=lookback_days)).isoformat() if lookback_days and lookback_days > 0 else None
        where_clause = "WHERE substr(received_at, 1, 10) >= ?" if cutoff else ""
        prefix_params: tuple[Any, ...] = (cutoff,) if cutoff else ()

        total = self._scalar(f"SELECT COUNT(*) FROM invoices {where_clause}", prefix_params)
        overdue = self._scalar(
            f"SELECT COUNT(*) FROM invoices {where_clause}{' AND' if where_clause else ' WHERE'} status = ?",
            (*prefix_params, "Overdue"),
        )
        paid = self._scalar(
            f"SELECT COUNT(*) FROM invoices {where_clause}{' AND' if where_clause else ' WHERE'} status = ?",
            (*prefix_params, "Paid"),
        )

        today_iso = today.isoformat()
        horizon = (today + timedelta(days=due_soon_days)).isoformat()
        upcoming_sql = """
            SELECT COUNT(*) FROM invoices
            WHERE status = ? AND due_date IS NOT NULL AND due_date >= ? AND due_date <= ?
        """
        upcoming_params: tuple[Any, ...] = ("Upcoming", today_iso, horizon)
        if cutoff:
            upcoming_sql += " AND substr(received_at, 1, 10) >= ?"
            upcoming_params = (*upcoming_params, cutoff)
        upcoming = self._scalar(upcoming_sql, upcoming_params)

        return {
            "total": total,
            "upcoming": upcoming,
            "overdue": overdue,
            "paid": paid,
        }

    def _scalar(self, sql: str, params: tuple[Any, ...] = ()) -> int:
        row = self._conn.execute(sql, params).fetchone()
        return int(row[0]) if row else 0

    def _fallback_identity_available(self, record: InvoiceRecord) -> bool:
        return (
            bool(record.invoice_number)
            and record.amount is not None
            and record.due_date is not None
            and bool(record.sender)
        )

    def _set_setting_if_missing(self, table: str, key: str, value: str) -> None:
        now_iso = datetime.utcnow().replace(microsecond=0).isoformat()
        self._conn.execute(
            f"INSERT OR IGNORE INTO {table}(key, value, updated_at) VALUES (?, ?, ?)",
            (key, value, now_iso),
        )
        self._conn.commit()

    def _set_setting(self, table: str, key: str, value: str) -> None:
        now_iso = datetime.utcnow().replace(microsecond=0).isoformat()
        self._conn.execute(
            f"""
            INSERT INTO {table}(key, value, updated_at)
            VALUES(?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET
                value = excluded.value,
                updated_at = excluded.updated_at
            """,
            (key, value, now_iso),
        )
        self._conn.commit()

    def _get_setting(self, table: str, key: str) -> str | None:
        row = self._conn.execute(
            f"SELECT value FROM {table} WHERE key = ?",
            (key,),
        ).fetchone()
        return row["value"] if row else None


def validate_invoice_updates(updates: dict[str, Any]) -> dict[str, Any]:
    cleaned: dict[str, Any] = {}

    for key, value in updates.items():
        if key not in _ALLOWED_UPDATE_FIELDS:
            continue

        if key in {"sender", "invoice_number", "notes"}:
            if value is None:
                cleaned[key] = None
            else:
                text = str(value).strip()
                cleaned[key] = text or None

        elif key == "amount":
            if value in (None, ""):
                cleaned[key] = None
            else:
                amount = float(value)
                if amount <= 0:
                    raise ValueError("Amount must be > 0")
                cleaned[key] = round(amount, 2)

        elif key == "currency":
            if value in (None, ""):
                cleaned[key] = None
            else:
                code = str(value).strip().upper()
                if not _CURRENCY_RE.match(code):
                    raise ValueError("Currency must be a 3-letter code, for example EUR")
                cleaned[key] = code

        elif key == "due_date":
            if value in (None, ""):
                cleaned[key] = None
            elif isinstance(value, date):
                cleaned[key] = value
            else:
                cleaned[key] = date.fromisoformat(str(value).strip())

        elif key == "status":
            if value is None:
                continue
            candidate = str(value).strip()
            if candidate not in VALID_STATUSES:
                raise ValueError(f"Status must be one of: {', '.join(VALID_STATUSES)}")
            cleaned[key] = candidate

    return cleaned


def _parse_iso_date(raw_date: str | None) -> date | None:
    if not raw_date:
        return None
    try:
        return date.fromisoformat(raw_date)
    except ValueError:
        return None


def _to_iso_datetime(value: datetime) -> str:
    if value.tzinfo is None:
        return value.replace(microsecond=0).isoformat()
    return value.astimezone().replace(microsecond=0).isoformat()
