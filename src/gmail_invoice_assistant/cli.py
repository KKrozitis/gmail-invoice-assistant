from __future__ import annotations

import argparse
import shlex
import sys
from pathlib import Path

from .config import AppConfig
from .gmail_client import GmailClient, GmailClientError
from .logging_utils import configure_logging
from .notifier import ReminderNotifier
from .storage import Storage
from .sync_service import InvoiceSyncService


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Gmail invoice and due-date assistant")
    subparsers = parser.add_subparsers(dest="command", required=True)

    subparsers.add_parser("init-db", help="Initialize SQLite schema and default settings")

    sync_parser = subparsers.add_parser("sync", help="Sync invoices from Gmail")
    sync_parser.add_argument(
        "--lookback-days",
        type=int,
        default=None,
        help="Override initial lookback window in days",
    )

    subparsers.add_parser("notify", help="Send invoice reminder email")
    subparsers.add_parser("cron-template", help="Print sample cron entries")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    config = AppConfig.from_env()
    configure_logging(config.log_level)

    storage = Storage(config.sqlite_full_path)
    storage.initialize(default_timezone=config.timezone)

    if args.command == "init-db":
        print(f"Database ready: {config.sqlite_full_path}")
        return 0

    if args.command == "cron-template":
        _print_cron_template(config, storage)
        return 0

    gmail_client = GmailClient(config)

    try:
        if args.command == "sync":
            service = InvoiceSyncService(config, storage, gmail_client)
            result = service.sync(lookback_days_override=args.lookback_days)
            print(
                "sync completed "
                f"processed={result.processed} inserted={result.inserted} "
                f"updated={result.updated} skipped={result.skipped} failed={result.failed}"
            )
            print(f"query={result.query}")
            print(f"csv={config.csv_full_path}")
            return 0

        if args.command == "notify":
            notifier = ReminderNotifier(config, storage, gmail_client)
            result = notifier.send_due_digest()
            if result.sent:
                print(
                    "notification sent "
                    f"to={result.recipient} overdue={result.overdue_count} upcoming={result.upcoming_count}"
                )
            else:
                print(f"notification skipped reason={result.reason}")
            return 0
    except GmailClientError as exc:
        print(f"Gmail error: {exc}", file=sys.stderr)
        return 1

    parser.print_help()
    return 1


def _print_cron_template(config: AppConfig, storage: Storage) -> None:
    settings = storage.get_user_settings(default_timezone=config.timezone)
    sync_hour, sync_minute = AppConfig.parse_time(config.sync_time)
    reminder_hour, reminder_minute = AppConfig.parse_time(settings.reminder_time)

    root = str(config.root_dir)
    logs_dir = str(config.root_dir / "logs")
    src_dir = str(config.root_dir / "src")
    python_path = shlex.quote(sys.executable)
    root_q = shlex.quote(root)
    src_q = shlex.quote(src_dir)

    base = f"cd {root_q} && PYTHONPATH={src_q} {python_path} -m gmail_invoice_assistant.cli"

    print("# Sample cron entries")
    print(f"# mkdir -p {logs_dir}")
    print(
        f"{sync_minute} {sync_hour} * * * "
        f"{base} sync >> {shlex.quote(logs_dir + '/sync.log')} 2>&1"
    )
    print(
        f"{reminder_minute} {reminder_hour} * * * "
        f"{base} notify >> {shlex.quote(logs_dir + '/notify.log')} 2>&1"
    )


if __name__ == "__main__":
    raise SystemExit(main())
