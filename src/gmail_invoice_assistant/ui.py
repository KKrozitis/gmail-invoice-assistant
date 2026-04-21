from __future__ import annotations

from datetime import date
from typing import Any

from .config import AppConfig
from .gmail_client import GmailClient
from .notifier import ReminderNotifier
from .parser import calculate_status
from .storage import Storage
from .sync_service import InvoiceSyncService


def run_app() -> None:
    import pandas as pd
    import streamlit as st

    config = AppConfig.from_env()
    storage = Storage(config.sqlite_full_path)
    storage.initialize(default_timezone=config.timezone)

    st.set_page_config(page_title="Gmail Invoice Assistant", layout="wide")
    st.title("Gmail Invoice Assistant")
    st.caption(
        f"Track invoice due dates from Gmail, with CSV + SQLite persistence. "
        f"Showing last {config.lookback_days} received days."
    )

    settings = storage.get_user_settings(default_timezone=config.timezone)
    counts = storage.get_dashboard_counts(
        due_soon_days=config.due_soon_days,
        lookback_days=config.lookback_days,
    )

    metric_cols = st.columns(4)
    metric_cols[0].metric("Total", counts["total"])
    metric_cols[1].metric(f"Upcoming <= {config.due_soon_days}d", counts["upcoming"])
    metric_cols[2].metric("Overdue", counts["overdue"])
    metric_cols[3].metric("Paid", counts["paid"])

    with st.sidebar:
        st.header("Filters")
        view_label = st.radio(
            "View",
            ["All", f"Upcoming (<= {config.due_soon_days} days)", "Overdue", "Paid"],
            index=0,
        )
        sender_query = st.text_input("Sender contains", value="")
        invoice_query = st.text_input("Invoice number contains", value="")

        st.divider()
        st.header("Reminder settings")
        reminder_time = st.text_input("Reminder time (HH:MM)", value=settings.reminder_time)
        timezone_name = st.text_input("Timezone", value=settings.timezone)
        if st.button("Save reminder settings", use_container_width=True):
            try:
                storage.update_user_settings(reminder_time, timezone_name)
                st.success("Reminder settings updated")
            except Exception as exc:
                st.error(f"Could not save settings: {exc}")

        st.divider()
        st.header("Actions")
        if st.button("Run sync now", use_container_width=True):
            try:
                service = InvoiceSyncService(config, storage, GmailClient(config))
                with st.spinner("Syncing Gmail messages..."):
                    result = service.sync()
                st.success(
                    "Sync complete "
                    f"processed={result.processed}, inserted={result.inserted}, updated={result.updated}, "
                    f"skipped={result.skipped}, failed={result.failed}"
                )
            except Exception as exc:
                st.error(f"Sync failed: {exc}")

        if st.button("Send reminder now", use_container_width=True):
            try:
                notifier = ReminderNotifier(config, storage, GmailClient(config))
                result = notifier.send_due_digest()
                if result.sent:
                    st.success(
                        f"Reminder sent to {result.recipient} "
                        f"(overdue={result.overdue_count}, upcoming={result.upcoming_count})"
                    )
                else:
                    st.info(result.reason)
            except Exception as exc:
                st.error(f"Reminder failed: {exc}")

    view_map = {
        "All": "all",
        f"Upcoming (<= {config.due_soon_days} days)": "upcoming",
        "Overdue": "overdue",
        "Paid": "paid",
    }
    invoices = storage.get_invoices(
        view=view_map[view_label],
        due_soon_days=config.due_soon_days,
        sender_query=sender_query or None,
        invoice_query=invoice_query or None,
        lookback_days=config.lookback_days,
    )

    last_sync = storage.get_last_sync()
    if last_sync:
        st.caption(f"Last sync: {last_sync.isoformat()}")

    if not invoices:
        st.info("No invoices found for current filters.")
        return

    data = pd.DataFrame(invoices)
    for col in [
        "invoice_number",
        "amount",
        "currency",
        "due_date",
        "notes",
        "source_type",
        "gmail_message_id",
    ]:
        if col not in data.columns:
            data[col] = None

    view_columns = [
        "id",
        "sender",
        "invoice_number",
        "amount",
        "currency",
        "due_date",
        "status",
        "notes",
        "received_at",
        "source_type",
        "confidence",
        "gmail_message_id",
    ]
    editor_frame = data[view_columns].copy()
    editor_frame["paid_marked"] = editor_frame["status"] == "Paid"
    st.markdown(
        (
            "<p style='font-size:1.15rem; margin: 0.25rem 0 0.75rem 0;'>"
            "Izmanto <strong>Apmaksāts?</strong> ķeksīti, lai manuāli atzīmētu rēķinu kā apmaksātu "
            "arī tad, ja nav saņemts apmaksas apstiprinājuma e-pasts."
            "</p>"
        ),
        unsafe_allow_html=True,
    )

    edited_frame = st.data_editor(
        editor_frame,
        use_container_width=True,
        hide_index=True,
        column_config={
            "paid_marked": st.column_config.CheckboxColumn(
                "Apmaksāts?",
                help="Ieķeksēts = apmaksāts manuāli. Noņemts = nav apmaksāts.",
            ),
            "status": st.column_config.SelectboxColumn(
                "status",
                options=["Upcoming", "Overdue", "Paid"],
                required=True,
            ),
            "amount": st.column_config.NumberColumn("amount", min_value=0.0, step=0.01),
        },
        disabled=["id", "status", "received_at", "source_type", "confidence", "gmail_message_id"],
        num_rows="fixed",
    )

    if st.button("Save table edits", type="primary"):
        updated_count = 0
        errors: list[str] = []

        original_rows = {int(row["id"]): row for row in editor_frame.to_dict(orient="records")}

        for record in edited_frame.to_dict(orient="records"):
            record_id = int(record["id"])
            before = original_rows[record_id]
            updates: dict[str, Any] = {}

            for field in ["sender", "invoice_number", "amount", "currency", "due_date", "notes"]:
                before_value = _normalize_cell(before.get(field), pd)
                after_value = _normalize_cell(record.get(field), pd)
                if before_value != after_value:
                    updates[field] = after_value

            before_paid = _normalize_checkbox(before.get("paid_marked"), pd)
            after_paid = _normalize_checkbox(record.get("paid_marked"), pd)
            if before_paid != after_paid:
                if after_paid:
                    updates["status"] = "Paid"
                else:
                    updates["status"] = calculate_status(
                        _normalize_to_date(record.get("due_date"), pd),
                        due_soon_days=config.due_soon_days,
                        current_status=None,
                        paid_hint=False,
                    )

            if not updates:
                continue

            try:
                storage.update_invoice(record_id, updates, due_soon_days=config.due_soon_days)
                updated_count += 1
            except Exception as exc:
                errors.append(f"id={record_id}: {exc}")

        if updated_count:
            st.success(f"Saved updates for {updated_count} invoice(s).")
        if errors:
            for err in errors:
                st.error(err)


def _normalize_cell(value: Any, pandas_module: Any) -> Any:
    if value is None:
        return None
    if pandas_module.isna(value):
        return None
    if hasattr(value, "isoformat"):
        return value.isoformat()
    if isinstance(value, float):
        return round(value, 2)
    if isinstance(value, str):
        stripped = value.strip()
        return stripped if stripped else None
    return value


def _normalize_checkbox(value: Any, pandas_module: Any) -> bool:
    if value is None:
        return False
    if pandas_module.isna(value):
        return False
    return bool(value)


def _normalize_to_date(value: Any, pandas_module: Any) -> date | None:
    normalized = _normalize_cell(value, pandas_module)
    if normalized is None:
        return None

    if isinstance(normalized, date):
        return normalized

    if isinstance(normalized, str):
        token = normalized.strip()
        if not token:
            return None
        try:
            return date.fromisoformat(token[:10])
        except ValueError:
            return None

    if hasattr(normalized, "date"):
        try:
            return normalized.date()
        except Exception:
            return None

    return None


if __name__ == "__main__":
    run_app()
