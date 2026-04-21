from __future__ import annotations

import base64
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from gmail_invoice_assistant.config import AppConfig
from gmail_invoice_assistant.gmail_client import GmailClient


def b64(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).decode("utf-8")


class FakeRequest:
    def __init__(self, payload):
        self.payload = payload

    def execute(self):
        return self.payload


class FakeAttachments:
    def __init__(self, payloads):
        self.payloads = payloads

    def get(self, userId: str, messageId: str, id: str):
        return FakeRequest({"data": self.payloads[id]})


class FakeMessages:
    def __init__(self, list_pages, messages, attachments):
        self.list_pages = list_pages
        self.messages = messages
        self._attachments = FakeAttachments(attachments)

    def list(self, userId: str, q: str, pageToken=None, maxResults=500):
        key = pageToken or ""
        return FakeRequest(self.list_pages[key])

    def get(self, userId: str, id: str, format: str):
        return FakeRequest(self.messages[id])

    def attachments(self):
        return self._attachments

    def send(self, userId: str, body: dict):
        return FakeRequest({"id": "sent-1", "raw": body["raw"]})


class FakeUsers:
    def __init__(self, messages):
        self._messages = messages

    def messages(self):
        return self._messages

    def getProfile(self, userId: str):
        return FakeRequest({"emailAddress": "me@example.com"})


class FakeService:
    def __init__(self, users):
        self._users = users

    def users(self):
        return self._users


class GmailClientTests(unittest.TestCase):
    def setUp(self) -> None:
        list_pages = {
            "": {"messages": [{"id": "m1"}], "nextPageToken": "p2"},
            "p2": {"messages": [{"id": "m2"}]},
        }
        messages = {
            "m1": {
                "threadId": "t1",
                "internalDate": "1760000000000",
                "payload": {
                    "headers": [
                        {"name": "Subject", "value": "Invoice INV-1"},
                        {"name": "From", "value": "vendor@example.com"},
                    ],
                    "mimeType": "multipart/mixed",
                    "parts": [
                        {
                            "mimeType": "text/plain",
                            "body": {"data": b64(b"Amount due: EUR 12.50 Due date: 2026-03-31")},
                        },
                        {
                            "filename": "invoice.pdf",
                            "mimeType": "application/pdf",
                            "body": {"attachmentId": "att-1"},
                        },
                    ],
                },
            }
        }
        attachment_payloads = {"att-1": b64(b"%PDF-1.4 fake")}

        fake_service = FakeService(FakeUsers(FakeMessages(list_pages, messages, attachment_payloads)))
        self.config = AppConfig(
            root_dir=Path("."),
            credentials_file=Path("credentials.json"),
            token_file=Path(".secrets/token.json"),
            sqlite_path=Path("data/invoices.db"),
            csv_path=Path("data/invoices.csv"),
            timezone="Europe/Riga",
            lookback_days=90,
            due_soon_days=7,
            sync_time="03:00",
            reminder_email=None,
            query_keywords=["invoice"],
            log_level="INFO",
        )
        self.client = GmailClient(self.config, service_factory=lambda: fake_service)

    def test_list_message_ids_uses_pagination(self) -> None:
        message_ids = self.client.list_message_ids("invoice")
        self.assertEqual(message_ids, ["m1", "m2"])

    def test_fetch_message_and_send(self) -> None:
        message = self.client.fetch_message("m1")
        self.assertEqual(message.message_id, "m1")
        self.assertEqual(message.sender, "vendor@example.com")
        self.assertIn("Amount due", message.body_text)
        self.assertEqual(len(message.attachments), 1)

        response = self.client.send_email("me@example.com", "Test", "Body")
        self.assertEqual(response["id"], "sent-1")

        profile = self.client.get_profile_email()
        self.assertEqual(profile, "me@example.com")

    def test_refresh_error_falls_back_to_browser_auth(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            token_path = root / ".secrets" / "token.json"
            token_path.parent.mkdir(parents=True, exist_ok=True)
            token_path.write_text('{"token":"stale"}', encoding="utf-8")

            credentials_path = root / "credentials.json"
            credentials_path.write_text('{"installed":{}}', encoding="utf-8")

            config = AppConfig(
                root_dir=root,
                credentials_file=Path("credentials.json"),
                token_file=Path(".secrets/token.json"),
                sqlite_path=Path("data/invoices.db"),
                csv_path=Path("data/invoices.csv"),
                timezone="Europe/Riga",
                lookback_days=90,
                due_soon_days=7,
                sync_time="03:00",
                reminder_email=None,
                query_keywords=["invoice"],
                log_level="INFO",
            )

            client = GmailClient(config)

            class FakeRefreshError(Exception):
                pass

            class ExpiredCredentials:
                valid = False
                expired = True
                refresh_token = "refresh-token"

                @classmethod
                def from_authorized_user_file(cls, path: str, scopes: list[str]):
                    return cls()

                def refresh(self, request) -> None:
                    raise FakeRefreshError("token revoked")

                def to_json(self) -> str:
                    return '{"token":"stale"}'

            class FreshCredentials:
                valid = True
                expired = False
                refresh_token = "refresh-token"

                def to_json(self) -> str:
                    return '{"token":"fresh"}'

            fresh_credentials = FreshCredentials()

            class FakeInstalledAppFlow:
                @classmethod
                def from_client_secrets_file(cls, path: str, scopes: list[str]):
                    return cls()

                def run_local_server(self, port: int = 0):
                    return fresh_credentials

            built: dict[str, object] = {}

            def fake_build(name: str, version: str, credentials, cache_discovery: bool = False):
                built["credentials"] = credentials
                return "fake-service"

            fake_modules = {
                "google.auth.exceptions": SimpleNamespace(RefreshError=FakeRefreshError),
                "google.auth.transport.requests": SimpleNamespace(Request=object),
                "google.oauth2.credentials": SimpleNamespace(Credentials=ExpiredCredentials),
                "google_auth_oauthlib.flow": SimpleNamespace(InstalledAppFlow=FakeInstalledAppFlow),
                "googleapiclient.discovery": SimpleNamespace(build=fake_build),
            }

            with patch.dict("sys.modules", fake_modules):
                service = client._get_service()

            self.assertEqual(service, "fake-service")
            self.assertIs(built["credentials"], fresh_credentials)
            self.assertEqual(token_path.read_text(encoding="utf-8"), '{"token":"fresh"}')


if __name__ == "__main__":
    unittest.main()
