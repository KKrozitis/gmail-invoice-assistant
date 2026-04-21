from __future__ import annotations

import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path

from gmail_invoice_assistant.models import InvoiceRecord
from gmail_invoice_assistant.storage import Storage, validate_invoice_updates


class StorageTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmpdir.name) / "invoices.db"
        self.csv_path = Path(self.tmpdir.name) / "invoices.csv"
        self.storage = Storage(self.db_path)
        self.storage.initialize()

    def tearDown(self) -> None:
        self.storage.close()
        self.tmpdir.cleanup()

    def _record(self, message_id: str | None = "msg-1", amount: float | None = 10.0) -> InvoiceRecord:
        return InvoiceRecord(
            gmail_message_id=message_id,
            thread_id="thread-1",
            sender="vendor@example.com",
            received_at=datetime(2026, 3, 27, 12, 0, 0),
            invoice_number="INV-1",
            amount=amount,
            currency="EUR",
            due_date=date(2026, 3, 30),
            status="Upcoming",
            source_type="email_body",
            confidence=0.9,
            notes="",
        )

    def test_upsert_by_message_id_updates_existing_record(self) -> None:
        first = self.storage.upsert_invoice(self._record(message_id="msg-1"))
        second = self.storage.upsert_invoice(self._record(message_id="msg-1", amount=20.0))
        invoices = self.storage.get_invoices(view="all")

        self.assertEqual(first, "inserted")
        self.assertEqual(second, "updated")
        self.assertEqual(len(invoices), 1)
        self.assertEqual(invoices[0]["amount"], 20.0)

    def test_fallback_dedup_without_message_id(self) -> None:
        inserted = self.storage.upsert_invoice(self._record(message_id=None, amount=15.0))
        updated = self.storage.upsert_invoice(self._record(message_id=None, amount=15.0))

        invoices = self.storage.get_invoices(view="all")
        self.assertEqual(inserted, "inserted")
        self.assertEqual(updated, "updated")
        self.assertEqual(len(invoices), 1)

    def test_dedup_by_invoice_number_and_sender(self) -> None:
        self.storage.upsert_invoice(self._record(message_id="msg-1", amount=15.0))
        updated = self.storage.upsert_invoice(self._record(message_id="msg-2", amount=18.0))
        invoices = self.storage.get_invoices(view="all")

        self.assertEqual(updated, "updated")
        self.assertEqual(len(invoices), 1)
        self.assertEqual(invoices[0]["gmail_message_id"], "msg-2")
        self.assertEqual(invoices[0]["amount"], 18.0)

    def test_upsert_respects_explicit_paid_status(self) -> None:
        paid_record = self._record(message_id="msg-paid", amount=15.0)
        paid_record.status = "Paid"
        paid_record.due_date = date(2026, 3, 1)
        self.storage.upsert_invoice(paid_record)

        invoices = self.storage.get_invoices(view="all")
        self.assertEqual(invoices[0]["status"], "Paid")

    def test_get_invoices_applies_received_lookback(self) -> None:
        old_record = self._record(message_id="msg-old", amount=11.0)
        old_record.received_at = datetime(2025, 1, 10, 8, 0, 0)
        self.storage.upsert_invoice(old_record)
        self.storage.upsert_invoice(self._record(message_id="msg-new", amount=12.0))

        invoices = self.storage.get_invoices(view="all", lookback_days=90)
        self.assertEqual(len(invoices), 1)
        self.assertEqual(invoices[0]["gmail_message_id"], "msg-new")

    def test_dashboard_counts_applies_received_lookback(self) -> None:
        old_record = self._record(message_id="msg-old-overdue", amount=11.0)
        old_record.received_at = datetime(2025, 1, 10, 8, 0, 0)
        old_record.due_date = date(2026, 3, 1)
        self.storage.upsert_invoice(old_record)

        recent_record = self._record(message_id="msg-recent-overdue", amount=12.0)
        recent_record.received_at = datetime(2026, 3, 27, 12, 0, 0)
        recent_record.due_date = date(2026, 3, 1)
        self.storage.upsert_invoice(recent_record)

        counts = self.storage.get_dashboard_counts(lookback_days=90)
        self.assertEqual(counts["total"], 1)
        self.assertEqual(counts["overdue"], 1)

    def test_export_csv(self) -> None:
        self.storage.upsert_invoice(self._record())
        self.storage.export_csv(self.csv_path)
        content = self.csv_path.read_text(encoding="utf-8")
        self.assertIn("gmail_message_id", content)
        self.assertIn("msg-1", content)

    def test_delete_invoice_by_message_id(self) -> None:
        self.storage.upsert_invoice(self._record(message_id="msg-delete"))
        removed = self.storage.delete_invoice_by_message_id("msg-delete")
        invoices = self.storage.get_invoices(view="all")

        self.assertEqual(removed, 1)
        self.assertEqual(len(invoices), 0)

    def test_validate_invoice_updates(self) -> None:
        cleaned = validate_invoice_updates({"amount": "12.50", "currency": "eur", "due_date": "2026-03-31"})
        self.assertEqual(cleaned["amount"], 12.5)
        self.assertEqual(cleaned["currency"], "EUR")
        self.assertEqual(cleaned["due_date"], date(2026, 3, 31))

        with self.assertRaises(ValueError):
            validate_invoice_updates({"currency": "EURO"})


if __name__ == "__main__":
    unittest.main()
