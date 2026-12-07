"""
WhatsApp Desktop Messaging Tool for VoicePilot (Windows).
Resolves contact names/numbers and sends messages via the WhatsApp Desktop app.
"""
import os
import time
import urllib.parse
from typing import Any, Dict, Optional

try:
    import pyautogui
except ImportError:  # pragma: no cover
    pyautogui = None


# Add contact aliases with 10-digit Indian numbers or full country-code digits
WHATSAPP_CONTACTS: Dict[str, str] = {
    # Example: "dhruti": "919876543210",
    "dhruti": "+91 94226 22990",
    "self": "+91 9307863249",
}


def normalize_phone(contact_or_phone: str) -> Optional[str]:
    """Returns digits-only international phone number if mapped or numeric, else None."""
    key = (contact_or_phone or "").strip().lower()
    mapped = WHATSAPP_CONTACTS.get(key, contact_or_phone or "")
    digits = "".join(ch for ch in mapped if ch.isdigit())
    if len(digits) == 10:
        return f"91{digits}"
    if len(digits) >= 11:
        return digits
    return None


def send_whatsapp_message(
    to: str,
    message: str,
    dry_run: bool = False,
) -> Dict[str, Any]:
    """
    Opens the WhatsApp Desktop chat for `to` (name or phone number) and sends `message`.
    """
    text = (message or "").strip()
    if not text:
        return {"success": False, "status": "INVALID_INPUT", "message": "WhatsApp message text is empty."}

    phone = normalize_phone(to)
    if not phone:
        return {
            "success": False,
            "status": "CONTACT_NOT_FOUND",
            "message": f"Could not find a valid phone number for '{to}'. Add it to WHATSAPP_CONTACTS or speak the number.",
        }

    if dry_run:
        return {
            "success": True,
            "status": "DRY_RUN",
            "message": f"[DRY RUN] Would send WhatsApp Desktop message to +{phone}: \"{text}\"",
        }

    if pyautogui is None:
        return {
            "success": False,
            "status": "MISSING_DEPENDENCY",
            "message": "Install pyautogui (`pip install pyautogui`) to send WhatsApp Desktop messages automatically.",
        }

    encoded_msg = urllib.parse.quote(text)
    uri = f"whatsapp://send?phone={phone}&text={encoded_msg}"
    os.startfile(uri)

    # Give WhatsApp Desktop time to focus and pre-fill the message box
    time.sleep(3.5)
    pyautogui.press("enter")

    return {
        "success": True,
        "status": "SENT",
        "message": f"Sent WhatsApp message to +{phone} via WhatsApp Desktop.",
    }