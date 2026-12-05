import base64
import email
import os
import unittest
from unittest.mock import patch

from edge_tts import account_mail


class FakeResponse:
    def __init__(self, payload=None):
        self.payload = payload or {}

    def raise_for_status(self):
        return None

    def json(self):
        return self.payload


class FakeClient:
    instances = []

    def __init__(self, *args, **kwargs):
        self.posts = []
        self.__class__.instances.append(self)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def post(self, url, **kwargs):
        self.posts.append((url, kwargs))
        if url.endswith("/token"):
            return FakeResponse({"access_token": "test-access-token"})
        return FakeResponse({"id": "message-id"})


class GmailApiMailerTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, {
            "EDGE_TTS_MAIL_PROVIDER": "gmail_api",
            "EDGE_TTS_GMAIL_CLIENT_ID": "client-id",
            "EDGE_TTS_GMAIL_CLIENT_SECRET": "client-secret",
            "EDGE_TTS_GMAIL_REFRESH_TOKEN": "refresh-token",
            "EDGE_TTS_GMAIL_FROM": "sender@example.com",
        }, clear=False)
        self.env.start()
        FakeClient.instances.clear()

    def tearDown(self):
        self.env.stop()

    def test_gmail_api_sends_one_time_code_with_refreshed_access_token(self):
        with patch("edge_tts.gmail_api_mailer.httpx.Client", FakeClient):
            send = account_mail.smtp_mailer()
            send("recipient@example.com", "verify", "123456")

        self.assertEqual(len(FakeClient.instances), 1)
        posts = FakeClient.instances[0].posts
        self.assertEqual(posts[0][0], "https://oauth2.googleapis.com/token")
        self.assertEqual(posts[1][0], "https://gmail.googleapis.com/gmail/v1/users/me/messages/send")
        self.assertEqual(posts[1][1]["headers"]["Authorization"], "Bearer test-access-token")
        raw = posts[1][1]["json"]["raw"]
        decoded = base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4))
        message = email.message_from_bytes(decoded)
        self.assertEqual(message["To"], "recipient@example.com")
        self.assertIn("123456", message.get_payload())

    def test_gmail_api_provider_requires_all_oauth_credentials(self):
        with patch.dict(os.environ, {"EDGE_TTS_GMAIL_REFRESH_TOKEN": ""}):
            with self.assertRaises(RuntimeError):
                account_mail.smtp_mailer()

    def test_unknown_provider_is_rejected(self):
        with patch.dict(os.environ, {"EDGE_TTS_MAIL_PROVIDER": "unknown"}):
            with self.assertRaises(RuntimeError):
                account_mail.smtp_mailer()


if __name__ == "__main__":
    unittest.main()
