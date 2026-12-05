import os
import logging
from pathlib import Path
from dotenv import load_dotenv
import httpx

# Load .env
load_dotenv(Path(__file__).resolve().parent.parent / ".env")

logger = logging.getLogger(__name__)


def owner_email_settings() -> tuple[str, str]:
    return os.getenv("BREVO_API_KEY", "").strip(), os.getenv("BREVO_FROM_EMAIL", "").strip()


def send_owner_message_email(recipient: str, plate: str, message: str, api_key: str, sender: str) -> str:
    try:
        response = httpx.post(
            "https://api.brevo.com/v3/smtp/email",
            headers={"api-key": api_key},
            json={
                "sender": {"name": "Sampark", "email": sender},
                "to": [{"email": recipient}],
                "subject": f"Sampark message about vehicle {plate}",
                "textContent": f"A Sampark user sent this message about vehicle {plate}:\n\n{message}",
            },
            timeout=10,
        )
    except httpx.HTTPError as error:
        logger.warning("Brevo owner email request failed (%s).", type(error).__name__)
        return "failed"
    if response.is_success:
        return "submitted"

    try:
        detail = response.json()
    except ValueError:
        detail = {}
    reason = str(detail.get("message", "")).lower() if isinstance(detail, dict) else ""
    if response.status_code in (401, 403):
        if "ip address" in reason or "whitelist" in reason:
            logger.warning("Brevo rejected the deployment's outgoing IP.")
            return "ip_blocked"
        logger.warning("Brevo rejected owner email authorization (HTTP %s).", response.status_code)
        return "provider_authorization"
    logger.warning("Brevo rejected the owner email request (HTTP %s).", response.status_code)
    return "failed"
