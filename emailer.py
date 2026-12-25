"""Sends the daily result by email. Does nothing until EMAIL_TO is filled in."""
from email.message import EmailMessage
from logger_config import setup_logger
from dotenv import load_dotenv
import os
import smtplib
import ssl
import time

load_dotenv()
logger = setup_logger('emailer', 'logs/email.log')


def is_configured() -> bool:
    return bool(os.getenv("EMAIL_TO", "").strip())


def send_email(subject: str, body: str, tries: int = 3) -> bool:
    """Send one email. Never raises, because an email problem must not stop trading."""
    if not is_configured():
        logger.info(f"No EMAIL_TO in .env, not sending: {subject}")
        return False

    recipient = os.getenv("EMAIL_TO").strip()
    # Without a separate sender, the mailbox sends to itself
    sender = os.getenv("EMAIL_FROM", "").strip() or recipient
    # Google shows app passwords in groups of four letters, the spaces aren't part of them
    password = os.getenv("EMAIL_PASSWORD", "").replace(" ", "")
    host = os.getenv("EMAIL_HOST", "").strip() or "smtp.gmail.com"

    for attempt in range(1, tries + 1):
        try:
            message = EmailMessage()
            message["Subject"] = subject
            message["From"] = sender
            message["To"] = recipient
            message.set_content(body)
            with smtplib.SMTP_SSL(host, 465, timeout=15, context=ssl.create_default_context()) as server:
                server.login(sender, password)
                server.send_message(message)
            logger.info(f"Sent: {subject}")
            return True
        except Exception as e:
            logger.error(f"Email attempt {attempt} of {tries} failed: {e}")
            print(f"Email attempt {attempt} of {tries} failed: {e}")
            if attempt < tries:
                time.sleep(5)
    return False
