"""Gmail API mail transport using OAuth 2.0 refresh-token credentials.

The refresh token is a server-side secret and must be stored in a root-owned,
0600 environment file. Never expose it to browser code or logs.
"""
import base64
import logging
import os
from email.message import EmailMessage

import httpx

LOG = logging.getLogger("edge_tts.accounts")
TOKEN_URL = "https://oauth2.googleapis.com/token"
SEND_URL = "https://gmail.googleapis.com/gmail/v1/users/me/messages/send"


def gmail_api_mailer():
    client_id = os.environ.get("EDGE_TTS_GMAIL_CLIENT_ID", "").strip()
    client_secret = os.environ.get("EDGE_TTS_GMAIL_CLIENT_SECRET", "")
    refresh_token = os.environ.get("EDGE_TTS_GMAIL_REFRESH_TOKEN", "")
    sender = os.environ.get("EDGE_TTS_GMAIL_FROM", "").strip()
    if not all((client_id, client_secret, refresh_token, sender)):
        raise RuntimeError(
            "Gmail API mail requires client ID, client secret, refresh token and sender"
        )

    def send(address, purpose, token):
        message = EmailMessage()
        message["From"] = sender
        message["To"] = address
        message["Subject"] = (
            "Edge TTS account verification"
            if purpose == "verify"
            else "Edge TTS password recovery"
        )
        message.set_content(
            "Enter this one-time code on the Edge TTS account page:\n\n"
            + token
            + "\n\nThis code expires in one hour. If you did not request it, ignore this email."
        )
        raw = base64.urlsafe_b64encode(message.as_bytes()).decode("ascii").rstrip("=")

        try:
            with httpx.Client(timeout=20.0, follow_redirects=False) as client:
                token_response = client.post(
                    TOKEN_URL,
                    data={
                        "client_id": client_id,
                        "client_secret": client_secret,
                        "refresh_token": refresh_token,
                        "grant_type": "refresh_token",
                    },
                )
                token_response.raise_for_status()
                access_token = token_response.json().get("access_token")
                if not isinstance(access_token, str) or not access_token:
                    raise ValueError("Google OAuth token response omitted access token")
                response = client.post(
                    SEND_URL,
                    headers={"Authorization": "Bearer " + access_token},
                    json={"raw": raw},
                )
                response.raise_for_status()
        except (httpx.HTTPError, ValueError, KeyError):
            # Keep public responses generic and never log OAuth or message contents.
            LOG.warning("Gmail API account email delivery failed; review OAuth configuration")

    return send
