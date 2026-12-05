import os
import re
import urllib.parse
from pathlib import Path
from dotenv import load_dotenv
import httpx

# Load .env
load_dotenv(Path(__file__).resolve().parent.parent / ".env")

def clean_phone_for_sms(phone: str) -> str:
    """Strips all non-digit characters and returns 10 digit number."""
    digits = re.sub(r"\D", "", phone or "")
    if len(digits) > 10 and digits.startswith("91"):
        return digits[2:]
    return digits

def send_vehicle_alert_whatsapp(
    phone: str,
    vehicle_number: str,
    reason: str,
    custom_message: str = "",
    sender_phone: str = ""
) -> dict:
    """
    Sends an urgent WhatsApp alert to the vehicle owner via CallMeBot (100% Free).
    """
    clean_phone = clean_phone_for_sms(phone)
    full_intl_phone = "+91" + clean_phone if len(clean_phone) == 10 else ("+" + clean_phone if not clean_phone.startswith("+") else clean_phone)

    msg_lines = [
        f"🚨 *URGENT CONNECTRA ALERT*",
        f"Vehicle: *{vehicle_number}*",
        f"Issue: *{reason}*"
    ]
    if custom_message:
        msg_lines.append(f"Note: \"{custom_message}\"")
    if sender_phone:
        msg_lines.append(f"Contact back: {sender_phone}")
    msg_lines.append("Please attend to your vehicle as soon as possible.")

    full_text = "\n".join(msg_lines)

    callmebot_key = os.getenv("CALLMEBOT_API_KEY", "").strip()
    if callmebot_key:
        try:
            encoded_text = urllib.parse.quote(full_text)
            url = f"https://api.callmebot.com/whatsapp.php?phone={full_intl_phone}&text={encoded_text}&apikey={callmebot_key}"
            with httpx.Client(timeout=12) as client:
                resp = client.get(url)
                if resp.status_code == 200:
                    return {"success": True, "provider": "CallMeBot", "details": resp.text}
        except httpx.HTTPError:
            return {"success": False, "provider": "CallMeBot"}

    return {"success": False, "provider": "Console", "simulated": True}
