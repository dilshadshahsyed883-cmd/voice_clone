"""Account email transport selection. Credentials are never logged."""
import logging
import os
import smtplib
import ssl
from email.message import EmailMessage

LOG = logging.getLogger("edge_tts.accounts")


def smtp_mailer():
    provider = os.environ.get("EDGE_TTS_MAIL_PROVIDER", "smtp").strip().lower()
    if provider == "gmail_api":
        from .gmail_api_mailer import gmail_api_mailer
        return gmail_api_mailer()
    if provider != "smtp":
        raise RuntimeError("Unsupported account email provider")

    host = os.environ.get("EDGE_TTS_SMTP_HOST", "")
    sender = os.environ.get("EDGE_TTS_SMTP_FROM", "")
    username = os.environ.get("EDGE_TTS_SMTP_USER", "")
    password = os.environ.get("EDGE_TTS_SMTP_PASSWORD", "")
    try:
        port = int(os.environ.get("EDGE_TTS_SMTP_PORT", "465"))
    except ValueError as exc:
        raise RuntimeError("Invalid SMTP port") from exc
    if not host or not sender or not username or not password or port not in (465, 587):
        raise RuntimeError("Registered mode requires configured TLS SMTP delivery")

    def send(address, purpose, token):
        msg = EmailMessage()
        msg["From"] = sender
        msg["To"] = address
        msg["Subject"] = "Edge TTS account verification" if purpose == "verify" else "Edge TTS password recovery"
        msg.set_content(
            "Enter this one-time code on the Edge TTS account page:\n\n" + token +
            "\n\nThis code expires in one hour. If you did not request it, ignore this email."
        )
        try:
            context = ssl.create_default_context()
            if port == 465:
                with smtplib.SMTP_SSL(host, port, timeout=15, context=context) as smtp:
                    smtp.login(username, password)
                    smtp.send_message(msg)
            else:
                with smtplib.SMTP(host, port, timeout=15) as smtp:
                    smtp.ehlo()
                    smtp.starttls(context=context)
                    smtp.ehlo()
                    smtp.login(username, password)
                    smtp.send_message(msg)
        except (OSError, smtplib.SMTPException):
            LOG.warning("Account email delivery failed; review SMTP configuration")
    return send
