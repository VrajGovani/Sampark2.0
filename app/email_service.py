import os
import base64
import logging
import re
from pathlib import Path
from dotenv import load_dotenv
import httpx
from .templates_engine import templates

# Load .env
load_dotenv(Path(__file__).resolve().parent.parent / ".env")

logger = logging.getLogger(__name__)


def email_setting(name: str) -> str:
    """Accept plain environment values and accidentally pasted enclosing quotes."""
    value = os.getenv(name, "").strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
        value = value[1:-1].strip()
    return value


def log_account_email_failure(response) -> None:
    """Log actionable categories without exposing provider payloads or addresses."""
    try:
        detail = response.json()
    except ValueError:
        detail = {}
    message = str(detail.get("message", "")).lower() if isinstance(detail, dict) else ""
    if any(term in message for term in ("ip address", "unrecognised ip", "unrecognized ip", "whitelist")):
        reason = "ip_blocked"
        action = "Authorize the deployment's outgoing IP in Brevo."
    elif response.status_code == 401:
        reason = "invalid_api_key"
        action = "Set BREVO_API_KEY to a valid full Brevo API key in the hosting environment, then redeploy."
    elif "sender" in message:
        reason = "sender_rejected"
        action = "Set BREVO_FROM_EMAIL to an active verified sender and check its domain authentication in Brevo."
    elif any(term in message for term in ("quota", "credit", "daily limit")):
        reason = "quota_exceeded"
        action = "Check the Brevo account's available email credits and sending limits."
    elif response.status_code == 429:
        reason = "rate_limited"
        action = "Brevo is throttling requests. Wait before trying again."
    elif response.status_code == 403:
        reason = "sending_not_authorized"
        action = "Check API key permissions and transactional sending activation in Brevo."
    else:
        reason = "provider_error"
        action = "Check Brevo service status and transactional email settings."
    logger.error("Account email failed [brevo:%s, HTTP %s]. %s", reason, response.status_code, action)


def send_account_link_email(recipient: str, link: str, purpose: str, name: str = "") -> bool:
    api_key, sender = owner_email_settings()
    if not api_key or not sender:
        missing = ", ".join(setting for setting, value in (("BREVO_API_KEY", api_key), ("BREVO_FROM_EMAIL", sender)) if not value)
        logger.error("Account email not configured. Set %s in the hosting environment, then redeploy.", missing)
        return False
    title = {"reset": "Reset your Connectra password", "email": "Confirm your new Connectra email", "verify": "Welcome to Connectra — verify your email", "vehicle_invite": "You’re invited to share vehicle alerts on Connectra"}[purpose]
    html = templates.get_template("emails/account_link.html").render(link=link, purpose=purpose, name=name, title=title)
    if purpose == "vehicle_invite":
        instructions = (f"{name} invited you to receive and respond to vehicle alerts. Open the link to sign up with your invited email and enter your mobile number. "
                        "After verifying your email, choose View invitation and then Accept invitation. The link expires in 7 days.")
    else:
        instructions = "This link expires in 30 minutes and can only be used once. If you did not request this, ignore this email."
    try:
        response = httpx.post(
            "https://api.brevo.com/v3/smtp/email",
            headers={"api-key": api_key},
            json={
                "sender": {"name": "Connectra", "email": sender},
                "to": [{"email": recipient}],
                "subject": title,
                "htmlContent": html,
                "textContent": f"{title}\n\nOpen this link to continue:\n{link}\n\n{instructions}",
            },
            timeout=10,
        )
    except httpx.HTTPError as error:
        logger.error("Account email could not reach Brevo (%s). Check deployment network connectivity.", type(error).__name__)
        return False
    if not response.is_success:
        log_account_email_failure(response)
    return response.is_success


def owner_email_settings() -> tuple[str, str]:
    return email_setting("BREVO_API_KEY"), email_setting("BREVO_FROM_EMAIL")


def send_owner_message_email(recipient: str, plate: str, message: str, api_key: str, sender: str,
                             *, reason: str = "", sender_phone: str = "", dashboard_url: str = "", owner_name: str = "",
                             photo_data: bytes = None, photo_url: str = "") -> str:
    urgent = bool(reason)
    title = f"Connectra {'alert' if urgent else 'message'} about vehicle {plate}"
    phone_link = sender_phone if re.fullmatch(r"\+?[0-9]{10,15}", sender_phone) else ""
    html = templates.get_template("emails/vehicle_message.html").render(
        plate=plate, message=message, reason=reason, sender_phone=sender_phone,
        phone_link=phone_link, dashboard_url=dashboard_url, owner_name=owner_name,
        urgent=urgent, title=title, photo_url="cid:connectra-alert-photo.jpg" if photo_data else "",
    )
    lines = [title, f"Vehicle: {plate}"]
    if reason:
        lines.append(f"Reported issue: {reason}")
    if message:
        lines.append(message)
    if sender_phone:
        lines.append(f"The sender shared this callback number: {sender_phone}")
    if dashboard_url:
        lines.append(f"Open your dashboard: {dashboard_url}")
    if photo_data:
        lines.append("The sender included a photo of the reported issue. Open your Connectra alert to view it.")
    try:
        response = httpx.post(
            "https://api.brevo.com/v3/smtp/email",
            headers={"api-key": api_key},
            json={
                "sender": {"name": "Connectra", "email": sender},
                "to": [{"email": recipient}],
                "subject": title,
                "htmlContent": html,
                "textContent": "\n\n".join(lines),
                **({"attachment": [{"name": "connectra-alert-photo.jpg", "content": base64.b64encode(photo_data).decode("ascii")}]} if photo_data else {}),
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
