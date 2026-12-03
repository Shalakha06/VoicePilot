"""
Browser and Web navigation tools for VoicePilot.
Uses native OS start dispatch to avoid process locks.
"""
import os
import time
import urllib.parse

try:
    import pyautogui
except ImportError:  # pragma: no cover
    pyautogui = None

from agent.tools.base import tool_response

CONTACTS = {
    "dhruti": {"phone": "919422622990", "email": "dhruti.mahadik242@vit.edu"},
    "mom": {"phone": "919822843946", "email": "mom@example.com"},
    "self": {"phone": "919307863249", "email": "self@example.com"},
    "professor": {"phone": "", "email": "prof@college.edu"},
}


def resolve_contact(name_or_identifier: str) -> dict:
    if not name_or_identifier:
        return {}
    return CONTACTS.get(name_or_identifier.strip().lower(), {})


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
        elif recipient.replace("+", "").replace(" ", "").isdigit():
            target_phone = recipient

    clean_phone = "".join(filter(str.isdigit, target_phone))
    if len(clean_phone) == 10:
        clean_phone = f"91{clean_phone}"

    encoded_text = urllib.parse.quote(msg)

    try:
        if clean_phone:
            uri = f"whatsapp://send?phone={clean_phone}&text={encoded_text}"
            os.startfile(uri)
            # Wait for WhatsApp Desktop app to focus the chat and pre-fill the message box
            time.sleep(3.5)
            if pyautogui is not None:
                pyautogui.press("enter")
                return tool_response(True, f"Sent WhatsApp message to +{clean_phone} via WhatsApp Desktop.")
            return tool_response(
                True,
                f"Opened WhatsApp Desktop chat for +{clean_phone} with your message ready (install pyautogui to auto-send).",
            )

        # Fallback when no phone number was provided: opens WhatsApp Desktop contact picker with pre-filled text
        uri = f"whatsapp://send?text={encoded_text}"
        os.startfile(uri)
        return tool_response(True, "Opened WhatsApp Desktop with pre-filled message; select a contact to send.")
    except Exception as e:
        return tool_response(False, f"Failed to launch WhatsApp Desktop: {str(e)}")