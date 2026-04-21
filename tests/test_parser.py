from __future__ import annotations

import unittest
from datetime import date

from gmail_invoice_assistant.models import STATUS_OVERDUE, STATUS_PAID, STATUS_UPCOMING
from gmail_invoice_assistant.parser import calculate_status, extract_invoice_fields


class ParserTests(unittest.TestCase):
    def test_extracts_invoice_fields_from_text(self) -> None:
        text = (
            "Invoice no: INV-2026-001\n"
            "Amount due: EUR 123.45\n"
            "Due date: 2026-04-15"
        )

        parsed = extract_invoice_fields(text)

        self.assertEqual(parsed.invoice_number, "INV-2026-001")
        self.assertEqual(parsed.amount, 123.45)
        self.assertEqual(parsed.currency, "EUR")
        self.assertEqual(parsed.due_date, date(2026, 4, 15))
        self.assertGreater(parsed.confidence, 0.8)

    def test_extracts_eu_amount_format(self) -> None:
        text = "Summa: 1 234,56 EUR"
        parsed = extract_invoice_fields(text)
        self.assertEqual(parsed.amount, 1234.56)
        self.assertEqual(parsed.currency, "EUR")

    def test_extracts_amount_with_currency_symbol(self) -> None:
        text = "Total amount: 49,90 EUR (or 49,90 €)"
        parsed = extract_invoice_fields(text)
        self.assertEqual(parsed.amount, 49.9)
        self.assertEqual(parsed.currency, "EUR")

    def test_invoice_reminder_text_does_not_create_fake_invoice_number(self) -> None:
        parsed = extract_invoice_fields("Invoice reminder: 2 overdue, 1 upcoming")
        self.assertIsNone(parsed.invoice_number)

    def test_extracts_paid_hint_from_confirmation_text(self) -> None:
        parsed = extract_invoice_fields("Payment received. Invoice status: PAID")
        self.assertTrue(parsed.paid_hint)

    def test_extracts_latvian_invoice_number_and_total(self) -> None:
        text = "Rekina summa ar PVN (EUR) 95.76 Rekina Nr. 437226729079"
        parsed = extract_invoice_fields(text)
        self.assertEqual(parsed.amount, 95.76)
        self.assertEqual(parsed.currency, "EUR")
        self.assertEqual(parsed.invoice_number, "437226729079")

    def test_extracts_due_date_when_amount_is_between_label_and_date(self) -> None:
        text = "Rekina apmaksas termins 95.76 31.03.2026"
        parsed = extract_invoice_fields(text)
        self.assertEqual(parsed.due_date, date(2026, 3, 31))

    def test_extracts_due_date_when_customer_number_is_between_label_and_date(self) -> None:
        text = "Apmaksat lidz 10555563 20.03.2026"
        parsed = extract_invoice_fields(text)
        self.assertEqual(parsed.due_date, date(2026, 3, 20))

    def test_ignores_huge_account_like_numbers_when_extracting_amount(self) -> None:
        text = "Summa (EUR) 37120171409 KOPA APMAKSAI: 28.24 EUR"
        parsed = extract_invoice_fields(text)
        self.assertEqual(parsed.amount, 28.24)
        self.assertEqual(parsed.currency, "EUR")

    def test_extracts_bill_style_payment_fields(self) -> None:
        text = (
            "Rekins Nr.0022015-2601 "
            "Pavisam apmaksai:34.47 "
            "Samaksat lidz: 31.03.2026."
        )
        parsed = extract_invoice_fields(text)
        self.assertEqual(parsed.invoice_number, "0022015-2601")
        self.assertEqual(parsed.amount, 34.47)
        self.assertEqual(parsed.due_date, date(2026, 3, 31))

    def test_status_calculation(self) -> None:
        today = date(2026, 3, 27)
        self.assertEqual(calculate_status(date(2026, 3, 26), today=today), STATUS_OVERDUE)
        self.assertEqual(calculate_status(date(2026, 3, 27), today=today), STATUS_UPCOMING)
        self.assertEqual(calculate_status(None, today=today), STATUS_UPCOMING)
        self.assertEqual(
            calculate_status(date(2026, 3, 1), today=today, current_status=STATUS_PAID),
            STATUS_PAID,
        )
        self.assertEqual(
            calculate_status(date(2026, 3, 1), today=today, paid_hint=True),
            STATUS_PAID,
        )


if __name__ == "__main__":
    unittest.main()
