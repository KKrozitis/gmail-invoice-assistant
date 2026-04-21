from __future__ import annotations

import re
import unicodedata
from datetime import date, datetime

from .models import ParsedInvoice, STATUS_OVERDUE, STATUS_PAID, STATUS_UPCOMING

_DATE_TOKEN = r"\d{4}-\d{2}-\d{2}|\d{2}[./-]\d{2}[./-]\d{4}|\d{4}/\d{2}/\d{2}|\d{8}"
_CURRENCY_TOKEN = r"EUR|USD|GBP|CHF|AUD|CAD|SEK|NOK|DKK|PLN|CZK|JPY|CNY|INR|RUB|AED|€|\$|£"
_AMOUNT_TOKEN = r"\d[\d\s.,']*\d|\d"
_SIMPLE_AMOUNT_TOKEN = r"\d{1,6}(?:[.,]\d{2})?"
_DATE_PATTERN = re.compile(rf"\b({_DATE_TOKEN})\b")

_INVOICE_TOTAL_PATTERN = re.compile(
    rf"(?:invoice\s+total|amount\s+due|total\s+due|rekina\s+summa(?:\s+ar\s+pvn)?)\b[^\d]{{0,48}}?"
    rf"(?:(?:\()?(?P<currency>{_CURRENCY_TOKEN})(?:\))?\s*)?(?P<amount>{_AMOUNT_TOKEN})"
    rf"(?:\s*(?P<currency2>{_CURRENCY_TOKEN}))?",
    flags=re.IGNORECASE,
)

_PAYABLE_AMOUNT_PATTERN = re.compile(
    rf"(?:kopa\s+apmaksai|pavisam\s+apmaksai|summa\s+apmaksai|apmaksai|kopa\s+kartejais\s+rekins\s+eur)\s*[:=\-]?\s*"
    rf"(?:(?P<currency>{_CURRENCY_TOKEN})\s*)?(?P<amount>{_AMOUNT_TOKEN})(?:\s*(?P<currency2>{_CURRENCY_TOKEN}))?",
    flags=re.IGNORECASE,
)

_AMOUNT_LABEL_PATTERN = re.compile(
    rf"(?:total(?:\s+amount)?|amount(?:\s+due)?|sum|summa|invoice\s+total|payable|to\s+pay|jasamaksa|maksajums|apmaksa|apmaksai|pavisam\s+apmaksai|kopa\s+apmaksai|rekina\s+summa)\b[^\d]{{0,48}}?"
    rf"(?:(?:\()?(?P<currency>{_CURRENCY_TOKEN})(?:\))?\s*)?(?P<amount>{_AMOUNT_TOKEN})(?:\s*(?P<currency2>{_CURRENCY_TOKEN}))?",
    flags=re.IGNORECASE,
)

_CURRENCY_AMOUNT_PATTERN = re.compile(
    rf"(?P<currency>{_CURRENCY_TOKEN})\s*(?P<amount>{_AMOUNT_TOKEN})",
    flags=re.IGNORECASE,
)

_AMOUNT_CURRENCY_PATTERN = re.compile(
    rf"(?P<amount>{_AMOUNT_TOKEN})\s*(?P<currency>{_CURRENCY_TOKEN})",
    flags=re.IGNORECASE,
)

_DUE_LABEL_PATTERN = re.compile(
    rf"(?:due\s*date|payment\s*due|due|pay\s*by|due\s*on|deadline|samaksas\s*termins|apmaksas\s*termins|apmaksat\s*lidz|samaksat\s*lidz|jasamaksa\s*lidz|maksajuma\s*termins|termins)\s*[:=\-]?\s*(?:{_SIMPLE_AMOUNT_TOKEN}\s*)?(?P<date>{_DATE_TOKEN})",
    flags=re.IGNORECASE,
)

_DUE_LABEL_ANCHOR_PATTERN = re.compile(
    r"(?:due\s*date|payment\s*due|pay\s*by|due\s*on|deadline|samaksas\s*termins|apmaksas\s*termins|apmaksat\s*lidz|samaksat\s*lidz|jasamaksa\s*lidz|maksajuma\s*termins|termins)",
    flags=re.IGNORECASE,
)

_INVOICE_NUMBER_PATTERNS = (
    re.compile(
        r"(?:invoice|bill|rekins?|rekina?)\s*(?:no\.?|number|nr\.?|#)\s*[:\-]?\s*(?P<number>(?=[A-Z0-9\-/]*\d)[A-Z0-9][A-Z0-9\-/]{2,})",
        flags=re.IGNORECASE,
    ),
    re.compile(
        r"(?:invoice|bill|rekins?|rekina?)\s*[:#]\s*(?P<number>(?=[A-Z0-9\-/]*\d)[A-Z0-9][A-Z0-9\-/]{2,})",
        flags=re.IGNORECASE,
    ),
)

_PAID_POSITIVE_PATTERNS = (
    re.compile(r"\b(?:invoice|bill)?\s*paid\b"),
    re.compile(r"\bpayment\s+(?:received|completed|successful)\b"),
    re.compile(r"\bmaksajums\s+sanemts\b"),
    re.compile(r"\b(?:receipt|kvits?)\b"),
    re.compile(r"\bstatus\s*[:=\-]?\s*paid\b"),
    re.compile(r"\b(?:apmaksats|samaksats)\b"),
)

_PAID_NEGATIVE_PATTERNS = (
    re.compile(r"\bunpaid\b"),
    re.compile(r"\boverdue\b"),
    re.compile(r"\bpast\s+due\b"),
    re.compile(r"\bpayment\s+due\b"),
    re.compile(r"\bamount\s+due\b"),
    re.compile(r"\bplease\s+pay\b"),
    re.compile(r"\bto\s+pay\b"),
    re.compile(r"\bjasamaks[a-z]*\b"),
)


def normalize_whitespace(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _fold_ascii_lower(text: str) -> str:
    normalized = unicodedata.normalize("NFKD", text)
    return "".join(char for char in normalized if not unicodedata.combining(char)).lower()


def _normalize_currency(raw_currency: str | None) -> str | None:
    if not raw_currency:
        return None
    token = raw_currency.strip().upper()
    mapping = {
        "$": "USD",
        "€": "EUR",
        "£": "GBP",
        "EURO": "EUR",
    }
    return mapping.get(token, token)


def _parse_amount(raw_value: str | None) -> float | None:
    if raw_value is None:
        return None

    value = raw_value.strip().replace(" ", "").replace("'", "")
    if not value:
        return None

    if "," in value and "." in value:
        if value.rfind(",") > value.rfind("."):
            value = value.replace(".", "")
            value = value.replace(",", ".")
        else:
            value = value.replace(",", "")
    elif "," in value:
        parts = value.split(",")
        if len(parts) == 2 and len(parts[1]) == 2:
            value = parts[0].replace(".", "") + "." + parts[1]
        else:
            value = "".join(parts)
    elif "." in value:
        parts = value.split(".")
        if len(parts) == 2 and len(parts[1]) == 3 and len(parts[0]) <= 3:
            value = "".join(parts)
        elif len(parts) > 2:
            if len(parts[-1]) == 2:
                value = "".join(parts[:-1]) + "." + parts[-1]
            else:
                value = "".join(parts)

    try:
        amount = float(value)
    except ValueError:
        return None

    if amount <= 0 or amount > 1_000_000:
        return None
    return round(amount, 2)


def _parse_date(raw_value: str | None) -> date | None:
    if not raw_value:
        return None

    token = raw_value.strip()
    formats = [
        "%Y-%m-%d",
        "%Y/%m/%d",
        "%d.%m.%Y",
        "%d/%m/%Y",
        "%d-%m-%Y",
        "%Y%m%d",
    ]

    for fmt in formats:
        try:
            return datetime.strptime(token, fmt).date()
        except ValueError:
            continue

    return None


def extract_amount_currency(text: str) -> tuple[float | None, str | None]:
    matches: list[tuple[float, int, float, str | None]] = []
    patterns = (
        (_PAYABLE_AMOUNT_PATTERN, 1.35),
        (_INVOICE_TOTAL_PATTERN, 1.2),
        (_AMOUNT_LABEL_PATTERN, 1.0),
        (_CURRENCY_AMOUNT_PATTERN, 0.8),
        (_AMOUNT_CURRENCY_PATTERN, 0.75),
    )

    for pattern, base_score in patterns:
        for match in pattern.finditer(text):
            amount = _parse_amount(match.group("amount"))
            if amount is None:
                continue

            currency = _normalize_currency(
                match.groupdict().get("currency") or match.groupdict().get("currency2")
            )
            if not currency:
                local = text[max(0, match.start() - 20) : min(len(text), match.end() + 20)]
                if "eur" in local:
                    currency = "EUR"
            score = base_score + (0.1 if currency else 0.0)
            matches.append((score, match.start(), amount, currency))

    if matches:
        _, _, amount, currency = max(matches, key=lambda item: (item[0], item[1]))
        return amount, currency

    return None, None


def extract_due_date(text: str) -> date | None:
    for match in _DUE_LABEL_PATTERN.finditer(text):
        parsed = _parse_date(match.group("date"))
        if parsed:
            return parsed

    # OCR and some PDFs may insert account/client numbers between the due label and the date.
    for match in _DUE_LABEL_ANCHOR_PATTERN.finditer(text):
        window = text[match.end() : match.end() + 120]
        dates = [_parse_date(token) for token in _DATE_PATTERN.findall(window)]
        parsed_dates = [value for value in dates if value]
        if parsed_dates:
            return parsed_dates[-1]
    return None


def extract_invoice_number(text: str) -> str | None:
    for pattern in _INVOICE_NUMBER_PATTERNS:
        match = pattern.search(text)
        if not match:
            continue
        token = match.group("number").strip().upper().strip(".,;:")
        if token:
            return token
    return None


def extract_paid_hint(text: str) -> bool:
    folded = _fold_ascii_lower(text)
    positive = any(pattern.search(folded) for pattern in _PAID_POSITIVE_PATTERNS)
    if not positive:
        return False

    explicit_negative = any(pattern.search(folded) for pattern in _PAID_NEGATIVE_PATTERNS)
    return not explicit_negative


def _compute_confidence(parsed: ParsedInvoice) -> float:
    score = 0.0
    if parsed.amount is not None:
        score += 0.35
    if parsed.due_date is not None:
        score += 0.35
    if parsed.invoice_number:
        score += 0.2
    if parsed.currency:
        score += 0.1
    return round(min(score, 1.0), 2)


def extract_invoice_fields(text: str) -> ParsedInvoice:
    normalized = normalize_whitespace(text)
    folded = _fold_ascii_lower(normalized)

    amount, currency = extract_amount_currency(folded)
    due_date = extract_due_date(folded)
    invoice_number = extract_invoice_number(folded)
    paid_hint = extract_paid_hint(folded)

    parsed = ParsedInvoice(
        amount=amount,
        currency=currency,
        due_date=due_date,
        invoice_number=invoice_number,
        paid_hint=paid_hint,
    )
    parsed.confidence = _compute_confidence(parsed)

    missing_fields = []
    if parsed.amount is None:
        missing_fields.append("amount")
    if parsed.due_date is None:
        missing_fields.append("due_date")
    if not parsed.invoice_number:
        missing_fields.append("invoice_number")

    parsed.notes = "missing:" + ",".join(missing_fields) if missing_fields else ""
    return parsed


def calculate_status(
    due_date: date | None,
    *,
    due_soon_days: int = 7,
    today: date | None = None,
    current_status: str | None = None,
    paid_hint: bool = False,
) -> str:
    del due_soon_days  # Status taxonomy is fixed in v1.

    if current_status == STATUS_PAID or paid_hint:
        return STATUS_PAID

    reference = today or date.today()
    if due_date and due_date < reference:
        return STATUS_OVERDUE

    return STATUS_UPCOMING
