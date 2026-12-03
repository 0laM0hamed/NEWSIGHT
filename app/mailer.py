import logging
import os
from dataclasses import dataclass
from typing import Protocol

import resend
from dotenv import load_dotenv

logger = logging.getLogger(__name__)


class EmailProvider(Protocol):
    def send(self, to: str, subject: str, html: str, text: str | None = None) -> str:
        ...


@dataclass(frozen=True)
class MailConfig:
    from_address: str
    provider: str
    api_key: str | None
    demo_mode: bool
    demo_recipient: str | None


def _required(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise RuntimeError(f"Missing required environment variable: {name}")
    return value


def _parse_bool(name: str, default: bool = False) -> bool:
    value = os.environ.get(name)
    if value is None:
        return default
    normalized = value.strip().casefold()
    if normalized in {"true", "1", "yes", "on"}:
        return True
    if normalized in {"false", "0", "no", "off"}:
        return False
    raise RuntimeError(f"Invalid {name}: use true or false.")


load_dotenv()
MAIL_PROVIDER = os.environ.get("MAIL_PROVIDER", "resend").strip().casefold() or "resend"
MAIL_FROM = _required("MAIL_FROM")
MAIL_DEMO_MODE = _parse_bool("MAIL_DEMO_MODE")
DEMO_RECIPIENT = os.environ.get("DEMO_RECIPIENT", "").strip() or None

if MAIL_PROVIDER == "resend":
    RESEND_API_KEY = _required("RESEND_API_KEY")
else:
    raise RuntimeError(
        f"Unsupported MAIL_PROVIDER '{MAIL_PROVIDER}'. Supported providers: resend"
    )

if MAIL_DEMO_MODE and not DEMO_RECIPIENT:
    raise RuntimeError("Missing required environment variable: DEMO_RECIPIENT")

MAIL_CONFIG = MailConfig(
    from_address=MAIL_FROM,
    provider=MAIL_PROVIDER,
    api_key=RESEND_API_KEY if MAIL_PROVIDER == "resend" else None,
    demo_mode=MAIL_DEMO_MODE,
    demo_recipient=DEMO_RECIPIENT,
)


class ResendProvider:
    def __init__(self, api_key: str):
        self.api_key = api_key

    def send(self, to: str, subject: str, html: str, text: str | None = None) -> str:
        resend.api_key = self.api_key
        params = {"from": MAIL_CONFIG.from_address, "to": [to], "subject": subject, "html": html}
        if text:
            params["text"] = text

        try:
            result = resend.Emails.send(params)
            message_id = result.get("id") if isinstance(result, dict) else getattr(result, "id", None)
            if not message_id:
                return "FAILED: The email provider returned no message id."
            return str(message_id)
        except Exception as error:
            return _provider_error(error)


def _provider_error(error: Exception) -> str:
    status = getattr(error, "status_code", None)
    if status is None:
        status = getattr(getattr(error, "response", None), "status_code", None)

    message = str(error).casefold()
    exception_name = type(error).__name__.casefold()
    if isinstance(error, TimeoutError) or "timeout" in exception_name or "timeout" in message:
        return "FAILED: Email provider timeout."
    if isinstance(error, ConnectionError) or "network" in exception_name or "connection" in message:
        return "FAILED: Network error while contacting the email provider."
    if status == 403 or "403" in message or "domain" in message and "verified" in message:
        return "FAILED: Email sender domain is not verified (403)."
    if status == 429 or "429" in message or "rate limit" in message:
        return "FAILED: Email provider rate limit reached (429)."
    if status is not None:
        return f"FAILED: Email provider returned HTTP {status}."
    return "FAILED: Email provider request failed."


def _provider_for(config: MailConfig) -> EmailProvider:
    if config.provider == "resend":
        if not config.api_key:
            raise RuntimeError("Missing required environment variable: RESEND_API_KEY")
        return ResendProvider(config.api_key)
    raise RuntimeError(f"Unsupported MAIL_PROVIDER '{config.provider}'.")


EMAIL_PROVIDER = _provider_for(MAIL_CONFIG)


def recipient_domain(address: str) -> str:
    return address.rsplit("@", 1)[-1].strip().lower() or "unknown"


def is_email_send_success(result: str) -> bool:
    # Keep custom/synchronous senders compatible with the original interface,
    # where a successfully configured sender could return None.
    return bool(result) and not result.startswith("FAILED:")


def send_email(to: str, subject: str, html: str, text: str | None = None) -> str:
    actual_recipient = to
    actual_subject = subject
    if MAIL_CONFIG.demo_mode:
        actual_recipient = MAIL_CONFIG.demo_recipient or to
        actual_subject = f"[DEMO intended for {to}] {subject}"

    result = EMAIL_PROVIDER.send(actual_recipient, actual_subject, html, text)
    if is_email_send_success(result):
        logger.info(
            "Email sent recipient_domain=%s subject=%r message_id=%s",
            recipient_domain(actual_recipient),
            actual_subject,
            result,
        )
    else:
        logger.warning(
            "Email delivery failed recipient_domain=%s subject=%r message_id=%s",
            recipient_domain(actual_recipient),
            actual_subject,
            "none",
        )
    return result