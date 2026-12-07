"""
Screen vision inspection, real countdown timers, and Google Calendar scheduling/checking for VoicePilot.
"""
import base64
import datetime
import io
import json
import os
import threading
import time
from typing import Any, Dict, List, Optional

from agent.tools.base import tool_response

TIMERS_FILE = ".active_timers.json"
_RUNNING_TIMER_THREADS: List[threading.Timer] = []


def _resolve_groq_api_key() -> str:
    """Finds GROQ_API_KEY from environment, .env, or VoicePilot config."""
    key = os.getenv("GROQ_API_KEY", "").strip()
    if key:
        return key
    try:
        from dotenv import load_dotenv
        load_dotenv()
        key = os.getenv("GROQ_API_KEY", "").strip()
        if key:
            return key
    except Exception:
        pass
    try:
        from agent.core.config import get_config
        cfg = get_config()
        for attr in ("llm", "brain", "groq"):
            sub = getattr(cfg, attr, None)
            if sub and getattr(sub, "api_key", None):
                return str(sub.api_key).strip()
    except Exception:
        pass
    return ""


def _announce_timer_done(minutes: int, label: str, tts: Optional[Any] = None) -> None:
    msg = f"Time is up! Your {minutes}-minute {label} has finished."
    print(f"\n[TIMER ALERT]: {msg}")
    try:
        import winsound
        for _ in range(3):
            winsound.Beep(880, 300)
            time.sleep(0.1)
    except Exception:
        pass
    if tts is not None:
        try:
            tts.speak(msg)
        except Exception:
            pass


def register_timer(minutes: int, label: str = "Timer", tts: Optional[Any] = None) -> None:
    """Records a newly set timer and starts an active background countdown alert."""
    mins = max(1, int(minutes))
    clean_label = (label or "Timer").strip()
    now = datetime.datetime.now()
    end_dt = now + datetime.timedelta(minutes=mins)

    entries: List[Dict[str, Any]] = []
    if os.path.exists(TIMERS_FILE):
        try:
            with open(TIMERS_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, list):
                    entries = data
        except Exception:
            entries = []

    entries.append({
        "label": clean_label,
        "minutes": mins,
        "created_at": now.isoformat(timespec="seconds"),
        "ends_at": end_dt.isoformat(timespec="seconds"),
    })
    with open(TIMERS_FILE, "w", encoding="utf-8") as f:
        json.dump(entries[-20:], f, indent=2)

    t = threading.Timer(mins * 60.0, _announce_timer_done, args=(mins, clean_label, tts))
    t.daemon = True
    t.start()
    _RUNNING_TIMER_THREADS.append(t)


def create_calendar_event(
    title: str,
    date: str = "",
    start_time: str = "10:00",
    duration_minutes: int = 60,
    description: str = "",
) -> Dict[str, Any]:
    """
    Creates an actual event on the user's primary Google Calendar.
    date: 'YYYY-MM-DD' (defaults to today if empty)
    start_time: 'HH:MM' in 24-hour local time (defaults to '10:00')
    """
    clean_title = (title or "Scheduled Meeting").strip()
    local_tz = datetime.datetime.now().astimezone().tzinfo

    try:
        if date and date.strip():
            target_date = datetime.date.fromisoformat(date.strip())
        else:
            target_date = datetime.date.today()

        hour, minute = 10, 0
        if start_time and ":" in start_time:
            parts = start_time.strip().split(":")
            hour = max(0, min(23, int(parts[0])))
            minute = max(0, min(59, int(parts[1][:2])))

        start_dt = datetime.datetime(
            target_date.year, target_date.month, target_date.day, hour, minute, tzinfo=local_tz
        )
        end_dt = start_dt + datetime.timedelta(minutes=max(15, int(duration_minutes or 60)))

        from googleapiclient.discovery import build
        from agent.tools.workspace_tools import authenticate_google

        creds = authenticate_google()
        service = build("calendar", "v3", credentials=creds)

        event_body = {
            "summary": clean_title,
            "description": description.strip(),
            "start": {"dateTime": start_dt.isoformat()},
            "end": {"dateTime": end_dt.isoformat()},
        }
        created = service.events().insert(calendarId="primary", body=event_body).execute()
        when_label = start_dt.strftime("%A, %b %d at %I:%M %p")
        link = created.get("htmlLink", "")
        return tool_response(
            True,
            f"Scheduled '{clean_title}' on your Google Calendar for {when_label}.",
            data={"link": link},
        )
    except Exception as e:
        return tool_response(False, f"Failed to schedule Google Calendar event: {str(e)}")


def _fetch_google_calendar_meetings(max_events: int = 5) -> List[str]:
    """Fetches upcoming events from the user's primary Google Calendar."""
    from googleapiclient.discovery import build
    from agent.tools.workspace_tools import authenticate_google

    creds = authenticate_google()
    service = build("calendar", "v3", credentials=creds)

    now_utc = datetime.datetime.now(datetime.timezone.utc).isoformat()
    events_result = (
        service.events()
        .list(
            calendarId="primary",
            timeMin=now_utc,
            maxResults=max_events,
            singleEvents=True,
            orderBy="startTime",
        )
        .execute()
    )
    events = events_result.get("items", [])
    formatted: List[str] = []

    for ev in events:
        summary = ev.get("summary", "Untitled event")
        start_raw = ev.get("start", {}).get("dateTime") or ev.get("start", {}).get("date", "")
        when_str = start_raw
        try:
            if "T" in start_raw:
                dt = datetime.datetime.fromisoformat(start_raw.replace("Z", "+00:00")).astimezone()
                when_str = dt.strftime("%A at %I:%M %p")
            elif start_raw:
                dt = datetime.date.fromisoformat(start_raw)
                when_str = dt.strftime("%A, %b %d")
        except Exception:
            pass
        formatted.append(f"{summary} on {when_str}")

    return formatted


def check_timers_and_meetings(category: str = "all") -> Dict[str, Any]:
    """
    Checks active countdown timers and syncs with Google Calendar for upcoming meetings.
    category: 'timers' | 'meetings' | 'all'
    """
    kind = (category or "all").strip().lower()
    now = datetime.datetime.now()
    parts: List[str] = []

    if kind in ("all", "timers", "timer", "alarm", "alarms"):
        active_msgs: List[str] = []
        if os.path.exists(TIMERS_FILE):
            try:
                with open(TIMERS_FILE, "r", encoding="utf-8") as f:
                    entries = json.load(f)
                if isinstance(entries, list):
                    for item in entries:
                        try:
                            ends_at = datetime.datetime.fromisoformat(item["ends_at"])
                            rem_sec = int((ends_at - now).total_seconds())
                            if rem_sec > 0:
                                mins, secs = divmod(rem_sec, 60)
                                if mins > 0:
                                    active_msgs.append(f"{item.get('label', 'Timer')} with {mins} minute(s) and {secs} seconds left")
                                else:
                                    active_msgs.append(f"{item.get('label', 'Timer')} with {secs} seconds left")
                        except Exception:
                            continue
            except Exception:
                pass

        if active_msgs:
            parts.append("Active timers: " + "; ".join(active_msgs) + ".")
        else:
            parts.append("You have no active timers running right now.")

    if kind in ("all", "meetings", "meeting", "schedule", "calendar"):
        try:
            meetings = _fetch_google_calendar_meetings(max_events=5)
            if meetings:
                parts.append("Upcoming Google Calendar meetings: " + "; ".join(meetings) + ".")
            else:
                parts.append("You have no upcoming meetings on your Google Calendar.")
        except Exception as e:
            err = str(e)
            if "insufficient" in err.lower() or "scope" in err.lower() or "403" in err:
                parts.append(
                    "Google Calendar permission is not granted yet. Delete token.json and restart VoicePilot once to authorize Calendar access."
                )
            else:
                parts.append(f"Could not sync Google Calendar right now: {err}")

    return tool_response(True, " ".join(parts).strip())


def _capture_screen_jpeg_base64() -> str:
    try:
        import mss
        from PIL import Image

        with mss.mss() as sct:
            mon = sct.monitors[1] if len(sct.monitors) > 1 else sct.monitors[0]
            raw = sct.grab(mon)
            img = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
    except Exception:
        from PIL import ImageGrab
        img = ImageGrab.grab()

    max_w = 1024
    if img.width > max_w:
        new_h = max(1, int(img.height * (max_w / img.width)))
        img = img.resize((max_w, new_h))

    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=70)
    return base64.b64encode(buf.getvalue()).decode("utf-8")


def describe_screen(question: str = "") -> Dict[str, Any]:
    """Captures the current screen and asks Groq vision models to describe what is visible."""
    api_key = _resolve_groq_api_key()
    if not api_key:
        return tool_response(False, "Cannot inspect screen: GROQ_API_KEY is not configured.")

    try:
        b64_img = _capture_screen_jpeg_base64()
        from groq import Groq

        client = Groq(api_key=api_key)
        prompt_text = (
            question.strip()
            if question and question.strip()
            else (
                "Describe what is currently on this computer screen concisely in 2 to 3 natural sentences "
                "suitable for text-to-speech. Mention the active window, visible text or documents, and key elements."
            )
        )

        vision_models = [
            "meta-llama/llama-4-scout-17b-16e-instruct",
            "meta-llama/llama-4-maverick-17b-128e-instruct",
            "qwen/qwen3.8-27b",
        ]

        last_err = ""
        for model_name in vision_models:
            try:
                completion = client.chat.completions.create(
                    model=model_name,
                    messages=[
                        {
                            "role": "user",
                            "content": [
                                {"type": "text", "text": prompt_text},
                                {
                                    "type": "image_url",
                                    "image_url": {"url": f"data:image/jpeg;base64,{b64_img}"},
                                },
                            ],
                        }
                    ],
                    temperature=0.2,
                    max_tokens=220,
                )
                description = (completion.choices[0].message.content or "").strip()
                if description:
                    return tool_response(True, description)
            except Exception as model_err:
                last_err = str(model_err)
                continue

        from agent.tools.workspace_tools import _get_foreground_window_title
        fg_title = _get_foreground_window_title()
        if fg_title:
            return tool_response(
                True,
                f"Your active window is '{fg_title}', though Groq vision returned: {last_err}",
            )
        return tool_response(False, f"Screen vision failed across available models: {last_err}")
    except Exception as e:
        return tool_response(False, f"Failed to inspect screen: {str(e)}")