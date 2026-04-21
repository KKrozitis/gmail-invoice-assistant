from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path


def _load_dotenv() -> None:
    try:
        from dotenv import load_dotenv

        load_dotenv()
    except Exception:
        # Dotenv is optional at runtime; env vars can still be set by shell.
        return


def _split_keywords(raw_value: str) -> list[str]:
    tokens = [token.strip() for token in raw_value.split(",")]
    return [token for token in tokens if token]


@dataclass
class AppConfig:
    root_dir: Path
    credentials_file: Path
    token_file: Path
    sqlite_path: Path
    csv_path: Path
    timezone: str
    lookback_days: int
    due_soon_days: int
    sync_time: str
    reminder_email: str | None
    query_keywords: list[str] = field(default_factory=list)
    log_level: str = "INFO"

    @classmethod
    def from_env(cls) -> "AppConfig":
        _load_dotenv()
        root = Path.cwd()

        default_keywords = [
            "invoice",
            "bill",
            "payment due",
            "payment received",
            "paid",
            "rekins",
            "rekina",
            "apmaksa",
            "maksajums",
            "samaksats",
            "apmaksats",
        ]
        configured_keywords = _split_keywords(os.getenv("GMAIL_QUERY_KEYWORDS", ""))

        config = cls(
            root_dir=root,
            credentials_file=Path(os.getenv("GOOGLE_CREDENTIALS_FILE", "credentials.json")),
            token_file=Path(os.getenv("GOOGLE_TOKEN_FILE", ".secrets/token.json")),
            sqlite_path=Path(os.getenv("SQLITE_PATH", "data/invoices.db")),
            csv_path=Path(os.getenv("CSV_PATH", "data/invoices.csv")),
            timezone=os.getenv("APP_TIMEZONE", "Europe/Riga"),
            lookback_days=int(os.getenv("LOOKBACK_DAYS", "90")),
            due_soon_days=int(os.getenv("DUE_SOON_DAYS", "7")),
            sync_time=os.getenv("SYNC_TIME", "03:00"),
            reminder_email=os.getenv("REMINDER_EMAIL") or None,
            query_keywords=configured_keywords or default_keywords,
            log_level=os.getenv("LOG_LEVEL", "INFO"),
        )
        config.ensure_directories()
        return config

    def ensure_directories(self) -> None:
        self.token_path.parent.mkdir(parents=True, exist_ok=True)
        self.sqlite_full_path.parent.mkdir(parents=True, exist_ok=True)
        self.csv_full_path.parent.mkdir(parents=True, exist_ok=True)

    @property
    def token_path(self) -> Path:
        return self._resolve_path(self.token_file)

    @property
    def credentials_path(self) -> Path:
        return self._resolve_path(self.credentials_file)

    @property
    def sqlite_full_path(self) -> Path:
        return self._resolve_path(self.sqlite_path)

    @property
    def csv_full_path(self) -> Path:
        return self._resolve_path(self.csv_path)

    def build_gmail_query(self, after_date: date | None = None) -> str:
        keyword_group = " OR ".join(self._quoted(term) for term in self.query_keywords)
        parts = [
            f"(({keyword_group}) OR (has:attachment filename:pdf))",
            "-in:trash",
            "-in:spam",
            "-category:social",
        ]
        if after_date is not None:
            parts.append(f"after:{after_date.strftime('%Y/%m/%d')}")
        return " ".join(parts)

    def _resolve_path(self, path: Path) -> Path:
        if path.is_absolute():
            return path
        return self.root_dir / path

    @staticmethod
    def _quoted(term: str) -> str:
        if " " in term:
            return f'"{term}"'
        return term

    @staticmethod
    def parse_time(value: str) -> tuple[int, int]:
        if len(value) != 5 or value[2] != ":":
            raise ValueError("time must match HH:MM")
        hour = int(value[0:2])
        minute = int(value[3:5])
        if hour < 0 or hour > 23 or minute < 0 or minute > 59:
            raise ValueError("time must be a valid 24h clock value")
        return hour, minute
