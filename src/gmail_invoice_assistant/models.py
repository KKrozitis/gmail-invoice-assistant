from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from typing import Optional

STATUS_UPCOMING = "Upcoming"
STATUS_OVERDUE = "Overdue"
STATUS_PAID = "Paid"
VALID_STATUSES = (STATUS_UPCOMING, STATUS_OVERDUE, STATUS_PAID)


@dataclass
class ParsedInvoice:
    amount: Optional[float] = None
    currency: Optional[str] = None
    due_date: Optional[date] = None
    invoice_number: Optional[str] = None
    paid_hint: bool = False
    confidence: float = 0.0
    notes: str = ""

    @property
    def signal_count(self) -> int:
        signals = [self.amount is not None, self.due_date is not None, self.invoice_number is not None]
        return sum(1 for signal in signals if signal)


@dataclass
class InvoiceRecord:
    gmail_message_id: Optional[str]
    thread_id: Optional[str]
    sender: str
    received_at: datetime
    invoice_number: Optional[str]
    amount: Optional[float]
    currency: Optional[str]
    due_date: Optional[date]
    status: str
    source_type: str
    confidence: float
    notes: str = ""
    id: Optional[int] = None
    updated_at: Optional[datetime] = None


@dataclass
class SyncResult:
    processed: int = 0
    inserted: int = 0
    updated: int = 0
    skipped: int = 0
    failed: int = 0
    query: str = ""


@dataclass
class NotificationResult:
    sent: bool
    recipient: Optional[str]
    overdue_count: int
    upcoming_count: int
    reason: str = ""


@dataclass
class UserSettings:
    reminder_time: str
    timezone: str
