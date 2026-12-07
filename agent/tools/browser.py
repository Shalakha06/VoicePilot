"""
Browser, Web navigation, and WhatsApp Desktop tools for VoicePilot.
Normalizes all hardcoded DEFAULT_CONTACTS keys and phone numbers so saved contacts always resolve.
"""
import json
import os
import re
import time
import urllib.parse
from typing import Dict

try:
    import pyautogui
except ImportError:  # pragma: no cover
    pyautogui = None

from agent.tools.base import tool_response

CONTACTS_FILE = ".whatsapp_contacts.json"

# Put your contacts here (any capitalization or +91/spaces format is automatically normalized)
DEFAULT_CONTACTS: Dict[str, Dict[str, str]] = {
    "dhruti": {"phone": "+91 94226 22990", "email": "dhruti.mahadik242@vit.edu"},
    "mom": {"phone": "919876543211", "email": "mom@example.com"},
    "self": {"phone": "919307863249", "email": "shalakha.shinde242@vit.edu"},
    "professor": {"phone": "", "email": "prof@college.edu"},
}


def normalize_phone(raw_phone: str) -> str:
    digits = "".join(filter(str.isdigit, str(raw_phone or "")))
    if len(digits) == 10:
        return f"91{digits}"
    return digits


def _load_contacts() -> Dict[str, Dict[str, str]]:
    merged: Dict[str, Dict[str, str]] = {}
    for name, info in DEFAULT_CONTACTS.items():
        key = str(name).strip().lower()
        if not key or not isinstance(info, dict):
            continue
        merged[key] = {
            "phone": normalize_phone(info.get("phone", "")),
            "email": str(info.get("email", "")).strip(),
        }

    if os.path.exists(CONTACTS_FILE):
        try:
            with open(CONTACTS_FILE, "r", encoding="utf-8") as f:
                saved = json.load(f)
                if isinstance(saved, dict):
                    for name, info in saved.items():
                        key = str(name).strip().lower()
                        if key and isinstance(info, dict):
                            existing = merged.get(key, {"phone": "", "email": ""})
                            saved_phone = normalize_phone(info.get("phone", ""))
                            if saved_phone:
                                existing["phone"] = saved_phone
                            saved_email = str(info.get("email", "")).strip()
                            if saved_email:
                                existing["email"] = saved_email
                            merged[key] = existing
        except Exception:
            pass
    return merged


def _save_custom_contact(name: str, phone: str, email: str = "") -> None:
    custom: Dict[str, Dict[str, str]] = {}
    if os.path.exists(CONTACTS_FILE):
        try:
            with open(CONTACTS_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict):
                    custom = data
        except Exception:
            custom = {}

    key = name.strip().lower()
    existing = custom.get(key, {"phone": "", "email": ""})
    if phone:
        existing["phone"] = normalize_phone(phone)
    if email:
        existing["email"] = email.strip()
    custom[key] = existing

    with open(CONTACTS_FILE, "w", encoding="utf-8") as f:
        json.dump(custom, f, indent=2)


CONTACTS = _load_contacts()


def add_whatsapp_contact(name: str, phone: str, email: str = "") -> dict:
    clean_name = re.sub(r"[^a-zA-Z0-9 _-]", "", (name or "").strip()).strip().lower()
    clean_phone = normalize_phone(phone or "")
    clean_email = (email or "").strip()

    if not clean_name:
        return tool_response(False, "No contact name provided.")
    if len(clean_phone) < 10:
        return tool_response(False, f"Invalid phone number '{phone}' for contact '{clean_name}'.")

    _save_custom_contact(clean_name, clean_phone, clean_email)
    CONTACTS[clean_name] = {"phone": clean_phone, "email": clean_email}
    return tool_response(True, f"Saved contact '{clean_name}' with number +{clean_phone}.")


def resolve_contact(name_or_identifier: str) -> dict:
    if not name_or_identifier:
        return {}
    latest = _load_contacts()
    CONTACTS.clear()
    CONTACTS.update(latest)
    lookup = name_or_identifier.strip().lower()
    if lookup in CONTACTS:
        return CONTACTS[lookup]
    # Partial first-name match fallback (e.g. 'rohan' matches 'rohan sharma')
    for k, v in CONTACTS.items():
        if k.startswith(lookup + " ") or lookup.startswith(k + " "):
            return v
    return {}


def open_url(url: str) -> dict:
    if not url:
        return tool_response(False, "No URL provided.")
    target = url.strip()
    if not target.startswith(("http://", "https://")):
        target = f"https://{target}"
    try:
        os.system(f'start "" "{target}"')
        return tool_response(True, f"Opened URL: {target}")
    except Exception as e:
        return tool_response(False, f"Failed to open URL: {str(e)}")


def search_web(query: str, engine: str = "google") -> dict:
    if not query:
        return tool_response(False, "No search query provided.")
    encoded = urllib.parse.quote_plus(query.strip())
    url = f"https://www.google.com/search?q={encoded}"
    return open_url(url)


def compose_email(recipient: str = "", subject: str = "", body: str = "") -> dict:
    contact = resolve_contact(recipient)
    if contact and contact.get("email"):
        recipient = contact["email"]

    params = {"view": "cm", "fs": "1"}
    if recipient:
        params["to"] = recipient
    if subject:
        params["su"] = subject
    if body:
        params["body"] = body

    url = f"https://mail.google.com/mail/?{urllib.parse.urlencode(params)}"
    return open_url(url)


def send_whatsapp_message(text: str, recipient: str = "", phone: str = "") -> dict:
    msg = (text or "").strip()
    if not msg:
        return tool_response(False, "No message content provided for WhatsApp.")

    target_phone = (phone or "").strip()
    if recipient and not target_phone:
        contact = resolve_contact(recipient)
        if contact and contact.get("phone"):
            target_phone = contact["phone"]
        elif recipient.replace("+", "").replace(" ", "").replace("-", "").isdigit():
            target_phone = recipient

    clean_phone = normalize_phone(target_phone)
    encoded_text = urllib.parse.quote(msg)

    try:
        if clean_phone:
            uri = f"whatsapp://send?phone={clean_phone}&text={encoded_text}"
            os.startfile(uri)
            time.sleep(3.5)
            if pyautogui is not None:
                pyautogui.press("enter")
                return tool_response(True, f"Sent WhatsApp message to +{clean_phone} via WhatsApp Desktop.")
            return tool_response(
                True,
                f"Opened WhatsApp Desktop chat for +{clean_phone} with your message ready.",
            )

        uri = f"whatsapp://send?text={encoded_text}"
        os.startfile(uri)
        return tool_response(True, "Opened WhatsApp Desktop with pre-filled message; select a contact to send.")
    except Exception as e:
        return tool_response(False, f"Failed to launch WhatsApp Desktop: {str(e)}")