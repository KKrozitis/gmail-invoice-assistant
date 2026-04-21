from __future__ import annotations

import base64
import logging
import os
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from email.mime.text import MIMEText
from typing import Any, Callable

from .config import AppConfig

LOGGER = logging.getLogger(__name__)

GMAIL_SCOPES = [
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/gmail.send",
]


class GmailClientError(RuntimeError):
    """Raised when Gmail API operations fail."""


@dataclass
class GmailAttachment:
    filename: str
    data: bytes


@dataclass
class GmailMessage:
    message_id: str
    thread_id: str | None
    sender: str
    received_at: datetime
    subject: str
    body_text: str
    attachments: list[GmailAttachment]


class GmailClient:
    def __init__(
        self,
        config: AppConfig,
        service_factory: Callable[[], Any] | None = None,
    ) -> None:
        self._config = config
        self._service_factory = service_factory
        self._service: Any | None = None

    def list_message_ids(self, query: str) -> list[str]:
        service = self._get_service()
        results: list[str] = []
        page_token: str | None = None

        while True:
            response = (
                service.users()
                .messages()
                .list(userId="me", q=query, pageToken=page_token, maxResults=500)
                .execute()
            )
            for item in response.get("messages", []):
                message_id = item.get("id")
                if message_id:
                    results.append(message_id)

            page_token = response.get("nextPageToken")
            if not page_token:
                break

        LOGGER.info("gmail_list_messages count=%s", len(results))
        return results

    def fetch_message(self, message_id: str) -> GmailMessage:
        service = self._get_service()
        payload = (
            service.users().messages().get(userId="me", id=message_id, format="full").execute()
        )

        message_payload = payload.get("payload", {})
        headers = message_payload.get("headers", [])

        subject = self._header_value(headers, "Subject")
        sender = self._header_value(headers, "From") or "unknown"
        received_at = self._parse_internal_date(payload.get("internalDate"))

        plain_chunks: list[str] = []
        html_chunks: list[str] = []
        attachments: list[GmailAttachment] = []
        self._collect_parts(
            message_id=message_id,
            part=message_payload,
            plain_chunks=plain_chunks,
            html_chunks=html_chunks,
            attachments=attachments,
        )

        if plain_chunks:
            body_text = "\n".join(chunk for chunk in plain_chunks if chunk.strip()).strip()
        else:
            body_text = "\n".join(self._strip_html(chunk) for chunk in html_chunks if chunk.strip()).strip()

        return GmailMessage(
            message_id=message_id,
            thread_id=payload.get("threadId"),
            sender=sender,
            received_at=received_at,
            subject=subject,
            body_text=body_text,
            attachments=attachments,
        )

    def send_email(self, to_email: str, subject: str, body_text: str) -> dict[str, Any]:
        service = self._get_service()

        mime_message = MIMEText(body_text, _charset="utf-8")
        mime_message["to"] = to_email
        mime_message["subject"] = subject

        encoded_message = base64.urlsafe_b64encode(mime_message.as_bytes()).decode("utf-8")

        response = (
            service.users()
            .messages()
            .send(userId="me", body={"raw": encoded_message})
            .execute()
        )
        LOGGER.info("gmail_send_email message_id=%s", response.get("id"))
        return response

    def get_profile_email(self) -> str:
        service = self._get_service()
        response = service.users().getProfile(userId="me").execute()
        email = response.get("emailAddress")
        if not email:
            raise GmailClientError("Could not resolve Gmail profile email.")
        return email

    def _get_service(self) -> Any:
        if self._service is not None:
            return self._service

        if self._service_factory is not None:
            self._service = self._service_factory()
            return self._service

        try:
            from google.auth.exceptions import RefreshError
            from google.auth.transport.requests import Request
            from google.oauth2.credentials import Credentials
            from google_auth_oauthlib.flow import InstalledAppFlow
            from googleapiclient.discovery import build
        except Exception as exc:
            raise GmailClientError(
                "Google API dependencies are not installed. Run 'pip install -e .'."
            ) from exc

        credentials = None
        token_path = self._config.token_path
        credentials_path = self._config.credentials_path

        if token_path.exists():
            credentials = Credentials.from_authorized_user_file(str(token_path), GMAIL_SCOPES)

        if not credentials or not credentials.valid:
            if credentials and credentials.expired and credentials.refresh_token:
                try:
                    credentials.refresh(Request())
                except RefreshError as exc:
                    LOGGER.warning("gmail_token_refresh_failed token=%s error=%s", token_path, exc)
                    credentials = None
                    self._delete_token_file(token_path)

            if not credentials or not credentials.valid:
                if not credentials_path.exists():
                    raise GmailClientError(
                        f"Missing OAuth client file: {credentials_path}. "
                        "Create a Google OAuth Desktop app and download credentials.json."
                    )
                flow = InstalledAppFlow.from_client_secrets_file(str(credentials_path), GMAIL_SCOPES)
                credentials = flow.run_local_server(port=0)

            self._save_token(token_path, credentials)

        self._service = build("gmail", "v1", credentials=credentials, cache_discovery=False)
        return self._service

    @staticmethod
    def _save_token(token_path, credentials) -> None:
        token_path.parent.mkdir(parents=True, exist_ok=True)
        token_path.write_text(credentials.to_json(), encoding="utf-8")
        try:
            os.chmod(token_path, 0o600)
        except OSError:
            # File permission hardening best effort across platforms.
            pass

    @staticmethod
    def _delete_token_file(token_path) -> None:
        try:
            token_path.unlink()
        except FileNotFoundError:
            return
        except OSError:
            LOGGER.warning("gmail_token_delete_failed token=%s", token_path)

    def _collect_parts(
        self,
        *,
        message_id: str,
        part: dict[str, Any],
        plain_chunks: list[str],
        html_chunks: list[str],
        attachments: list[GmailAttachment],
    ) -> None:
        mime_type = (part.get("mimeType") or "").lower()
        filename = part.get("filename") or ""
        body = part.get("body") or {}

        data = body.get("data")
        attachment_id = body.get("attachmentId")

        if mime_type == "text/plain" and data:
            decoded = self._decode_b64(data)
            plain_chunks.append(decoded.decode("utf-8", errors="replace"))
        elif mime_type == "text/html" and data:
            decoded = self._decode_b64(data)
            html_chunks.append(decoded.decode("utf-8", errors="replace"))

        if filename.lower().endswith(".pdf"):
            blob = b""
            if data:
                blob = self._decode_b64(data)
            elif attachment_id:
                blob = self._fetch_attachment_bytes(message_id, attachment_id)

            if blob:
                attachments.append(GmailAttachment(filename=filename, data=blob))

        for nested in part.get("parts", []) or []:
            self._collect_parts(
                message_id=message_id,
                part=nested,
                plain_chunks=plain_chunks,
                html_chunks=html_chunks,
                attachments=attachments,
            )

    def _fetch_attachment_bytes(self, message_id: str, attachment_id: str) -> bytes:
        service = self._get_service()
        payload = (
            service.users()
            .messages()
            .attachments()
            .get(userId="me", messageId=message_id, id=attachment_id)
            .execute()
        )
        data = payload.get("data")
        if not data:
            return b""
        return self._decode_b64(data)

    @staticmethod
    def _header_value(headers: list[dict[str, str]], target_name: str) -> str:
        for header in headers:
            if (header.get("name") or "").lower() == target_name.lower():
                return header.get("value") or ""
        return ""

    @staticmethod
    def _decode_b64(value: str) -> bytes:
        padding = "=" * (-len(value) % 4)
        return base64.urlsafe_b64decode(value + padding)

    @staticmethod
    def _parse_internal_date(raw_internal_date: str | None) -> datetime:
        if not raw_internal_date:
            return datetime.now(tz=timezone.utc)
        try:
            milliseconds = int(raw_internal_date)
            return datetime.fromtimestamp(milliseconds / 1000.0, tz=timezone.utc)
        except ValueError:
            return datetime.now(tz=timezone.utc)

    @staticmethod
    def _strip_html(raw_html: str) -> str:
        without_tags = re.sub(r"<[^>]+>", " ", raw_html)
        collapsed = re.sub(r"\s+", " ", without_tags)
        return collapsed.strip()
