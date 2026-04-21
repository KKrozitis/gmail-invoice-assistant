from __future__ import annotations

import logging
from datetime import date, datetime, timedelta

from .config import AppConfig
from .gmail_client import GmailClient
from .models import InvoiceRecord, ParsedInvoice, SyncResult
from .notifier import REMINDER_FOOTER, REMINDER_SUBJECT_PREFIX
from .parser import calculate_status, extract_invoice_fields
from .pdf_utils import extract_text_from_pdf_bytes
from .storage import Storage

LOGGER = logging.getLogger(__name__)


class InvoiceSyncService:
    def __init__(self, config: AppConfig, storage: Storage, gmail_client: GmailClient) -> None:
        self._config = config
        self._storage = storage
        self._gmail_client = gmail_client

    def sync(self, lookback_days_override: int | None = None) -> SyncResult:
        result = SyncResult()
        last_sync = self._storage.get_last_sync()
        start_date = self._resolve_start_date(last_sync, lookback_days_override)

        query = self._config.build_gmail_query(after_date=start_date)
        result.query = query

        message_ids = self._gmail_client.list_message_ids(query)
        LOGGER.info("sync_start candidate_messages=%s", len(message_ids))

        for message_id in message_ids:
            try:
                message = self._gmail_client.fetch_message(message_id)
            except Exception as exc:
                LOGGER.warning("sync_message_fetch_failed message_id=%s error=%s", message_id, exc)
                result.failed += 1
                continue

            if self._is_app_reminder(message.subject, message.body_text):
                self._storage.delete_invoice_by_message_id(message.message_id)
                result.skipped += 1
                continue

            parsed, source_type = self._parse_message(message.subject, message.body_text, message.attachments)
            if parsed is None or parsed.signal_count == 0:
                self._storage.delete_invoice_by_message_id(message.message_id)
                result.skipped += 1
                continue

            status = calculate_status(
                parsed.due_date,
                due_soon_days=self._config.due_soon_days,
                paid_hint=parsed.paid_hint,
            )
            record = InvoiceRecord(
                gmail_message_id=message.message_id,
                thread_id=message.thread_id,
                sender=message.sender,
                received_at=message.received_at,
                invoice_number=parsed.invoice_number,
                amount=parsed.amount,
                currency=parsed.currency,
                due_date=parsed.due_date,
                status=status,
                source_type=source_type,
                confidence=parsed.confidence,
                notes=parsed.notes,
            )

            action = self._storage.upsert_invoice(record, due_soon_days=self._config.due_soon_days)
            if action == "inserted":
                result.inserted += 1
            else:
                result.updated += 1
            result.processed += 1

        self._storage.export_csv(self._config.csv_full_path)
        self._storage.set_last_sync(datetime.utcnow())
        LOGGER.info(
            "sync_finished processed=%s inserted=%s updated=%s skipped=%s failed=%s",
            result.processed,
            result.inserted,
            result.updated,
            result.skipped,
            result.failed,
        )
        return result

    def _resolve_start_date(self, last_sync: datetime | None, lookback_days_override: int | None) -> date:
        del last_sync
        baseline = date.today() - timedelta(days=self._config.lookback_days)

        if lookback_days_override is not None:
            requested = date.today() - timedelta(days=lookback_days_override)
            return max(requested, baseline)

        return baseline

    def _parse_message(self, subject: str, body_text: str, attachments: list) -> tuple[ParsedInvoice | None, str]:
        candidates: list[tuple[str, ParsedInvoice]] = []

        combined_text = f"{subject}\n{body_text}".strip()
        if combined_text:
            candidates.append(("email_body", extract_invoice_fields(combined_text)))

        for attachment in attachments:
            text = extract_text_from_pdf_bytes(attachment.data)
            if not text:
                continue
            parsed = extract_invoice_fields(f"{subject}\n{text}")
            candidates.append(("pdf_attachment", parsed))

        if not candidates:
            return None, "email_body"

        source, parsed = max(candidates, key=lambda item: (item[1].confidence, item[1].signal_count))
        return parsed, source

    @staticmethod
    def _is_app_reminder(subject: str, body_text: str) -> bool:
        subject_normalized = (subject or "").strip().lower()
        body_normalized = (body_text or "").lower()
        if subject_normalized.startswith(REMINDER_SUBJECT_PREFIX.lower()):
            return True
        return REMINDER_FOOTER.lower() in body_normalized
