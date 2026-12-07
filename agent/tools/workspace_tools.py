"""
Google Workspace API Integration for VoicePilot.
Handles OAuth authentication (Docs, Gmail, and Calendar), Google Docs creation,
text insertion, text styling (including browser-selected text without ever sending
Ctrl+C to the terminal), paragraph formatting, bullet/numbered lists,
find-replace / undo last line, tables, reading/summarizing active docs,
templates & LLM rewrites, and Gmail sending, drafting, reading, and searching.
"""
import base64
import ctypes
from email.mime.text import MIMEText
import json
import os
import os.path
import time
from typing import Optional, List, Tuple
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build

try:
    import pyautogui
except ImportError:  # pragma: no cover
    pyautogui = None

try:
    import pyperclip
except ImportError:  # pragma: no cover
    pyperclip = None

SCOPES = [
    'https://www.googleapis.com/auth/documents',
    'https://www.googleapis.com/auth/gmail.modify',
    'https://www.googleapis.com/auth/calendar.events',
]

DOC_STATE_FILE = ".last_doc.json"

COLOR_MAP = {
    "red": {"red": 0.8, "green": 0.1, "blue": 0.1},
    "blue": {"red": 0.1, "green": 0.3, "blue": 0.85},
    "green": {"red": 0.1, "green": 0.6, "blue": 0.2},
    "black": {"red": 0.0, "green": 0.0, "blue": 0.0},
    "purple": {"red": 0.5, "green": 0.15, "blue": 0.75},
    "orange": {"red": 0.9, "green": 0.45, "blue": 0.05},
    "grey": {"red": 0.4, "green": 0.4, "blue": 0.4},
    "gray": {"red": 0.4, "green": 0.4, "blue": 0.4},
}


def _load_last_doc_id() -> Optional[str]:
    if os.path.exists(DOC_STATE_FILE):
        try:
            with open(DOC_STATE_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                doc_id = data.get("doc_id")
                if isinstance(doc_id, str) and doc_id.strip():
                    return doc_id.strip()
        except Exception:
            pass
    return None


def _save_last_doc_id(doc_id: str) -> None:
    try:
        with open(DOC_STATE_FILE, "w", encoding="utf-8") as f:
            json.dump({"doc_id": doc_id}, f)
    except Exception:
        pass


_LAST_DOC_ID: Optional[str] = _load_last_doc_id()


def _ensure_active_doc_id() -> Optional[str]:
    global _LAST_DOC_ID
    if not _LAST_DOC_ID:
        _LAST_DOC_ID = _load_last_doc_id()
    return _LAST_DOC_ID


def _read_clipboard() -> str:
    if pyperclip is not None:
        try:
            return pyperclip.paste() or ""
        except Exception:
            pass
    try:
        import tkinter as tk
        root = tk.Tk()
        root.withdraw()
        text = root.clipboard_get()
        root.destroy()
        return text or ""
    except Exception:
        return ""


def _write_clipboard(text: str) -> None:
    if pyperclip is not None:
        try:
            pyperclip.copy(text)
            return
        except Exception:
            pass
    try:
        import tkinter as tk
        root = tk.Tk()
        root.withdraw()
        root.clipboard_clear()
        root.clipboard_append(text)
        root.update()
        root.destroy()
    except Exception:
        pass


def _get_foreground_window_title() -> str:
    """Returns the title of the currently focused Windows window."""
    try:
        user32 = ctypes.windll.user32
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return ""
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return ""
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        return buf.value or ""
    except Exception:
        return ""


def _is_browser_foreground() -> bool:
    """Checks that a browser/Google Docs window is focused so Ctrl+C never hits a terminal."""
    title = _get_foreground_window_title().lower()
    if not title:
        return False
    terminal_markers = ("command prompt", "cmd.exe", "powershell", "windows terminal", "visual studio code", "voicepilot")
    if any(m in title for m in terminal_markers) and "google docs" not in title:
        return False
    browser_markers = ("google docs", "chrome", "edge", "firefox", "brave", "opera")
    return any(b in title for b in browser_markers)


def _capture_browser_selection() -> str:
    """
    Copies currently highlighted text ONLY when a browser/Google Docs window is in focus,
    avoiding accidental Ctrl+C SIGINT in the terminal, and restores previous clipboard.
    """
    if pyautogui is None or not _is_browser_foreground():
        return ""

    sentinel = "__VOICEPILOT_EMPTY_SELECTION__"
    previous_clip = _read_clipboard()
    try:
        _write_clipboard(sentinel)
        time.sleep(0.08)
        pyautogui.hotkey("ctrl", "c")
        time.sleep(0.18)
        copied = _read_clipboard()
        if copied and copied != sentinel:
            return copied.strip()
        return ""
    except Exception:
        return ""
    finally:
        _write_clipboard(previous_clip)


def _find_substring_range(service, doc_id: str, snippet: str) -> Optional[Tuple[int, int]]:
    """Finds the exact Google Docs API (startIndex, endIndex) for a given text snippet."""
    target = (snippet or "").strip()
    if not target:
        return None

    doc = service.documents().get(documentId=doc_id).execute()
    content = doc.get("body", {}).get("content", [])

    indexed_chars: List[Tuple[int, str]] = []
    for elem in content:
        paragraph = elem.get("paragraph")
        if not paragraph:
            continue
        for p_elem in paragraph.get("elements", []):
            text_run = p_elem.get("textRun")
            s_idx = p_elem.get("startIndex")
            if text_run and s_idx is not None:
                run_text = text_run.get("content", "")
                for offset, ch in enumerate(run_text):
                    indexed_chars.append((s_idx + offset, ch))

    if not indexed_chars:
        return None

    full_stream = "".join(ch for _, ch in indexed_chars)
    pos = full_stream.find(target)
    if pos == -1:
        pos = full_stream.lower().find(target.lower())
    if pos == -1:
        normalized_target = target.replace("\r\n", "\n")
        pos = full_stream.find(normalized_target)
        if pos != -1:
            target = normalized_target

    if pos == -1 or pos + len(target) > len(indexed_chars):
        return None

    start_index = indexed_chars[pos][0]
    end_index = indexed_chars[pos + len(target) - 1][0] + 1
    return (start_index, end_index)


def authenticate_google():
    """Authenticates and caches OAuth credentials for Google Docs, Gmail, and Calendar."""
    creds = None
    if os.path.exists('token.json'):
        try:
            creds = Credentials.from_authorized_user_file('token.json', SCOPES)
        except Exception:
            creds = None

    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            try:
                creds.refresh(Request())
            except Exception:
                creds = None

        if not creds:
            flow = InstalledAppFlow.from_client_secrets_file(
                'credentials.json', SCOPES)
            creds = flow.run_local_server(port=0)

        with open('token.json', 'w', encoding='utf-8') as token:
            token.write(creds.to_json())

    return creds


def create_google_doc(title: str) -> str:
    """Creates a new Google Doc, saves its ID for future runs, and returns the link."""
    global _LAST_DOC_ID
    try:
        creds = authenticate_google()
        service = build('docs', 'v1', credentials=creds)

        document = {'title': title}
        doc = service.documents().create(body=document).execute()

        doc_id = doc.get('documentId')
        _LAST_DOC_ID = doc_id
        if doc_id:
            _save_last_doc_id(doc_id)

        doc_link = f"https://docs.google.com/document/d/{doc_id}/edit"

        return f"Successfully created document '{title}'. Link: {doc_link}"
    except Exception as e:
        return f"Failed to create Google Doc: {str(e)}"


def _get_doc_body_range(service, doc_id: str):
    """Fetches document content and returns (full_text, start_index, end_index)."""
    doc = service.documents().get(documentId=doc_id).execute()
    content = doc.get("body", {}).get("content", [])
    chars = []
    max_end = 1

    for elem in content:
        if "endIndex" in elem:
            max_end = max(max_end, elem["endIndex"])
        paragraph = elem.get("paragraph")
        if not paragraph:
            continue
        for p_elem in paragraph.get("elements", []):
            text_run = p_elem.get("textRun")
            if text_run:
                chars.append(text_run.get("content", ""))

    end_idx = max(2, max_end - 1)
    return "".join(chars), 1, end_idx


def _get_last_paragraph_range(service, doc_id: str):
    """Returns (startIndex, endIndex) of the last non-empty paragraph in the document."""
    doc = service.documents().get(documentId=doc_id).execute()
    content = doc.get("body", {}).get("content", [])
    last_range = None

    for elem in content:
        paragraph = elem.get("paragraph")
        if not paragraph:
            continue
        p_text = "".join(
            p_elem.get("textRun", {}).get("content", "")
            for p_elem in paragraph.get("elements", [])
        ).strip()
        if p_text and "startIndex" in elem and "endIndex" in elem:
            last_range = (elem["startIndex"], elem["endIndex"])

    return last_range


def read_google_doc(summarize: bool = False) -> str:
    """
    Reads the active Google Doc title and text content (including table text),
    returning either the spoken content or a concise summary with word count.
    """
    doc_id = _ensure_active_doc_id()
    if not doc_id:
        return "Failed to read document: No active Google Doc found. Please create a document first."

    try:
        creds = authenticate_google()
        service = build('docs', 'v1', credentials=creds)

        doc = service.documents().get(documentId=doc_id).execute()
        title = doc.get("title", "Untitled Document")
        content = doc.get("body", {}).get("content", [])

        lines: List[str] = []
        for elem in content:
            paragraph = elem.get("paragraph")
            if paragraph:
                p_text = "".join(
                    p_elem.get("textRun", {}).get("content", "")
                    for p_elem in paragraph.get("elements", [])
                ).strip()
                if p_text:
                    lines.append(p_text)

            table = elem.get("table")
            if table:
                for row in table.get("tableRows", []):
                    row_vals = []
                    for cell in row.get("tableCells", []):
                        cell_parts = []
                        for c_elem in cell.get("content", []):
                            c_para = c_elem.get("paragraph")
                            if c_para:
                                c_text = "".join(
                                    pe.get("textRun", {}).get("content", "")
                                    for pe in c_para.get("elements", [])
                                ).strip()
                                if c_text:
                                    cell_parts.append(c_text)
                        if cell_parts:
                            row_vals.append(" ".join(cell_parts))
                    if row_vals:
                        lines.append(" | ".join(row_vals))

        full_text = "\n".join(lines).strip()
        if not full_text:
            return f"The Google Doc '{title}' is currently empty."

        words = full_text.split()
        word_count = len(words)

        if summarize:
            preview_lines = lines[:4]
            summary_body = " ".join(preview_lines)
            if len(summary_body) > 320:
                summary_body = summary_body[:317] + "..."
            return (
                f"Summary of '{title}' ({word_count} words, {len(lines)} lines): "
                f"{summary_body}"
            )

        spoken_body = " ".join(lines)
        if len(spoken_body) > 600:
            spoken_body = spoken_body[:597] + "..."
        return f"Reading '{title}': {spoken_body}"
    except Exception as e:
        return f"Failed to read Google Doc: {str(e)}"


def apply_doc_template(
    template_name: str = "report",
    title: Optional[str] = None,
    topic: Optional[str] = None,
    days: int = 2,
) -> str:
    """
    Creates a new Google Doc populated with a structured template
    ('report', 'leave', or 'meeting_notes').
    """
    global _LAST_DOC_ID
    tpl = (template_name or "report").strip().lower().replace("-", "_").replace(" ", "_")
    clean_topic = (topic or "Project Update").strip()

    if tpl in ("leave", "leave_application", "absence"):
        doc_title = (title or f"Leave Application - {clean_topic}").strip()
        body_text = (
            f"Subject: Request for {days}-Day Leave\n\n"
            f"Respected Sir/Madam,\n\n"
            f"I am writing to request {days} days of leave due to {clean_topic}. "
            f"I will ensure all pending tasks and coursework are managed prior to my absence.\n\n"
            f"Thank you for your consideration.\n\n"
            f"Sincerely,\nStudent"
        )
    elif tpl in ("meeting", "meeting_notes", "minutes", "mom"):
        doc_title = (title or f"Meeting Notes - {clean_topic}").strip()
        body_text = (
            f"{doc_title}\n\n"
            f"Agenda\n"
            f"- {clean_topic}\n\n"
            f"Key Discussion Points\n"
            f"- Current progress and blockers\n\n"
            f"Action Items\n"
            f"- Assign owners and deadlines"
        )
    else:
        doc_title = (title or f"{clean_topic} Report").strip()
        body_text = (
            f"{doc_title}\n\n"
            f"1. Overview\n"
            f"Summary of {clean_topic} and objectives.\n\n"
            f"2. Architecture & Implementation\n"
            f"Key components, workflows, and design decisions.\n\n"
            f"3. Results & Next Steps\n"
            f"Verification outcomes and remaining milestones."
        )

    try:
        creds = authenticate_google()
        service = build('docs', 'v1', credentials=creds)

        doc = service.documents().create(body={'title': doc_title}).execute()
        doc_id = doc.get('documentId')
        _LAST_DOC_ID = doc_id
        if doc_id:
            _save_last_doc_id(doc_id)

        payload = body_text + "\n"
        service.documents().batchUpdate(
            documentId=doc_id,
            body={
                "requests": [
                    {
                        "insertText": {
                            "location": {"index": 1},
                            "text": payload,
                        }
                    }
                ]
            },
        ).execute()

        doc_link = f"https://docs.google.com/document/d/{doc_id}/edit"
        return f"Created template document '{doc_title}' ({tpl}). Link: {doc_link}"
    except Exception as e:
        return f"Failed to apply template: {str(e)}"


def rewrite_google_doc(
    mode: str = "formal",
    target_text: Optional[str] = None,
) -> str:
    """
    Rewrites the active Google Doc's content or a specified snippet into a
    requested style ('formal', 'casual', 'concise', or 'grammar') using Groq.
    """
    doc_id = _ensure_active_doc_id()
    if not doc_id:
        return "Failed to rewrite document: No active Google Doc found. Please create a document first."

    style_mode = (mode or "formal").strip().lower()
    mode_instructions = {
        "formal": "Rewrite in clear, formal academic/professional English.",
        "casual": "Rewrite in friendly, natural, conversational English.",
        "concise": "Rewrite to be concise and direct while keeping all key facts.",
        "grammar": "Fix grammar, spelling, and punctuation without changing the meaning.",
    }
    instruction = mode_instructions.get(style_mode, mode_instructions["formal"])

    api_key = os.getenv("GROQ_API_KEY", "").strip()
    if not api_key:
        return "Failed to rewrite document: GROQ_API_KEY is not set."

    try:
        creds = authenticate_google()
        service = build('docs', 'v1', credentials=creds)

        full_text, start_idx, end_idx = _get_doc_body_range(service, doc_id)
        source_text = (target_text or full_text).strip()
        if not source_text:
            return "Failed to rewrite document: No text found in the Google Doc."

        from groq import Groq
        client = Groq(api_key=api_key)
        completion = client.chat.completions.create(
            model="llama-3.3-70b-versatile",
            messages=[
                {
                    "role": "system",
                    "content": (
                        f"{instruction} Return ONLY the rewritten text with no extra commentary or markdown fences."
                    ),
                },
                {"role": "user", "content": source_text},
            ],
            temperature=0.3,
        )
        rewritten = (completion.choices[0].message.content or "").strip()
        if not rewritten:
            return "Failed to rewrite document: Model returned empty text."

        if target_text and target_text.strip() and target_text.strip() in full_text:
            service.documents().batchUpdate(
                documentId=doc_id,
                body={
                    "requests": [
                        {
                            "replaceAllText": {
                                "containsText": {
                                    "text": target_text.strip(),
                                    "matchCase": False,
                                },
                                "replaceText": rewritten,
                            }
                        }
                    ]
                },
            ).execute()
            return f"Rewrote matching section in '{style_mode}' style."

        requests = []
        if end_idx > start_idx:
            requests.append(
                {
                    "deleteContentRange": {
                        "range": {
                            "startIndex": start_idx,
                            "endIndex": end_idx,
                        }
                    }
                }
            )
        requests.append(
            {
                "insertText": {
                    "location": {"index": 1},
                    "text": rewritten + "\n",
                }
            }
        )
        service.documents().batchUpdate(
            documentId=doc_id, body={"requests": requests}
        ).execute()

        return f"Successfully rewrote the Google Doc in '{style_mode}' style."
    except Exception as e:
        return f"Failed to rewrite document: {str(e)}"


def write_to_google_doc(text: str) -> str:
    """Appends text after existing content in the active Google Doc and keeps new lines clean."""
    doc_id = _ensure_active_doc_id()
    if not doc_id:
        return "Failed to write text: No active Google Doc found. Please create a document first."

    clean_text = (text or "").strip()
    if not clean_text:
        return "Failed to write text: No text content provided."

    try:
        creds = authenticate_google()
        service = build('docs', 'v1', credentials=creds)

        doc = service.documents().get(documentId=doc_id).execute()
        content = doc.get("body", {}).get("content", [])
        max_end = 1
        for elem in content:
            if "endIndex" in elem:
                max_end = max(max_end, elem["endIndex"])

        insert_index = max(1, max_end - 1)
        payload_text = clean_text + "\n"

        requests = [
            {
                "insertText": {
                    "location": {"index": insert_index},
                    "text": payload_text,
                }
            }
        ]

        new_start = insert_index
        new_end = insert_index + len(payload_text)
        if insert_index > 1 and new_end > new_start:
            empty_border = {
                "color": {"color": {"rgbColor": COLOR_MAP["black"]}},
                "width": {"magnitude": 0, "unit": "PT"},
                "padding": {"magnitude": 0, "unit": "PT"},
                "dashStyle": "SOLID",
            }
            requests.append(
                {
                    "updateParagraphStyle": {
                        "range": {
                            "startIndex": new_start,
                            "endIndex": new_end,
                        },
                        "paragraphStyle": {
                            "namedStyleType": "NORMAL_TEXT",
                            "alignment": "START",
                            "borderTop": empty_border,
                            "borderBottom": empty_border,
                            "borderLeft": empty_border,
                            "borderRight": empty_border,
                        },
                        "fields": "namedStyleType,alignment,borderTop,borderBottom,borderLeft,borderRight",
                    }
                }
            )
            requests.append(
                {
                    "deleteParagraphBullets": {
                        "range": {
                            "startIndex": new_start,
                            "endIndex": new_end,
                        }
                    }
                }
            )

        service.documents().batchUpdate(
            documentId=doc_id, body={"requests": requests}
        ).execute()

        return "Successfully appended text into the Google Doc."
    except Exception as e:
        return f"Failed to write text: {str(e)}"


def style_google_doc_text(
    font_family: Optional[str] = None,
    font_size: Optional[float] = None,
    bold: Optional[bool] = None,
    italic: Optional[bool] = None,
    underline: Optional[bool] = None,
    color: Optional[str] = None,
    scope: str = "selection",
    target_text: Optional[str] = None,
) -> str:
    """
    Applies font family, size, bold/italic/underline, and text color to:
    - 'selection' (default): highlighted text in the browser window or explicit target_text,
      falling back to the last paragraph if nothing is selected
    - 'last': the last non-empty paragraph
    - 'all': the entire active Google Doc
    """
    doc_id = _ensure_active_doc_id()
    if not doc_id:
        return "Failed to style text: No active Google Doc found. Please create a document first."

    try:
        creds = authenticate_google()
        service = build('docs', 'v1', credentials=creds)

        mode = (scope or "selection").strip().lower()
        target_range: Optional[Tuple[int, int]] = None
        applied_target_label = "selected text"

        if target_text and str(target_text).strip():
            target_range = _find_substring_range(service, doc_id, str(target_text).strip())
            applied_target_label = f"'{str(target_text).strip()}'"

        if target_range is None and mode == "selection":
            selected_snippet = _capture_browser_selection()
            if selected_snippet:
                target_range = _find_substring_range(service, doc_id, selected_snippet)
                applied_target_label = "selected text"

        if target_range is None:
            if mode == "all":
                _, start_idx, end_idx = _get_doc_body_range(service, doc_id)
                target_range = (start_idx, end_idx)
                applied_target_label = "entire document"
            else:
                last_range = _get_last_paragraph_range(service, doc_id)
                if last_range:
                    target_range = last_range
                    applied_target_label = "latest paragraph"
                else:
                    _, start_idx, end_idx = _get_doc_body_range(service, doc_id)
                    target_range = (start_idx, end_idx)
                    applied_target_label = "document text"

        start_idx, end_idx = target_range
        if end_idx <= start_idx:
            return "Failed to style text: The Google Doc has no text to style yet."

        text_style = {}
        fields = []

        if font_family:
            text_style["weightedFontFamily"] = {"fontFamily": font_family.strip()}
            fields.append("weightedFontFamily")

        if font_size is not None:
            text_style["fontSize"] = {"magnitude": float(font_size), "unit": "PT"}
            fields.append("fontSize")

        if bold is not None:
            text_style["bold"] = bool(bold)
            fields.append("bold")

        if italic is not None:
            text_style["italic"] = bool(italic)
            fields.append("italic")

        if underline is not None:
            text_style["underline"] = bool(underline)
            fields.append("underline")

        if color:
            rgb = COLOR_MAP.get(color.strip().lower())
            if rgb:
                text_style["foregroundColor"] = {
                    "color": {"rgbColor": rgb}
                }
                fields.append("foregroundColor")

        if not fields:
            return "Failed to style text: No font, size, color, or style options were specified."

        requests = [
            {
                "updateTextStyle": {
                    "range": {
                        "startIndex": start_idx,
                        "endIndex": end_idx,
                    },
                    "textStyle": text_style,
                    "fields": ",".join(fields),
                }
            }
        ]

        service.documents().batchUpdate(
            documentId=doc_id, body={"requests": requests}
        ).execute()

        applied = ", ".join(fields)
        return f"Successfully updated text styling ({applied}) on {applied_target_label} in the Google Doc."
    except Exception as e:
        return f"Failed to style text: {str(e)}"


def format_google_doc_paragraph(
    heading: Optional[str] = None,
    alignment: Optional[str] = None,
    border_style: Optional[str] = None,
    border_color: Optional[str] = None,
    scope: str = "last",
) -> str:
    """Applies heading style, text alignment, and paragraph borders."""
    doc_id = _ensure_active_doc_id()
    if not doc_id:
        return "Failed to format paragraph: No active Google Doc found. Please create a document first."

    try:
        creds = authenticate_google()
        service = build('docs', 'v1', credentials=creds)

        mode = (scope or "last").strip().lower()
        if mode == "all":
            _, start_idx, end_idx = _get_doc_body_range(service, doc_id)
        elif mode == "selection":
            selected_snippet = _capture_browser_selection()
            found_range = _find_substring_range(service, doc_id, selected_snippet) if selected_snippet else None
            if found_range:
                start_idx, end_idx = found_range
            else:
                last_range = _get_last_paragraph_range(service, doc_id)
                if not last_range:
                    return "Failed to format paragraph: The Google Doc has no text yet."
                start_idx, end_idx = last_range
        else:
            last_range = _get_last_paragraph_range(service, doc_id)
            if not last_range:
                return "Failed to format paragraph: The Google Doc has no text yet."
            start_idx, end_idx = last_range

        paragraph_style = {}
        fields = []

        if heading:
            heading_map = {
                "title": "TITLE",
                "heading 1": "HEADING_1",
                "heading_1": "HEADING_1",
                "h1": "HEADING_1",
                "heading 2": "HEADING_2",
                "heading_2": "HEADING_2",
                "h2": "HEADING_2",
                "heading 3": "HEADING_3",
                "heading_3": "HEADING_3",
                "h3": "HEADING_3",
                "normal": "NORMAL_TEXT",
                "normal_text": "NORMAL_TEXT",
            }
            named_style = heading_map.get(heading.strip().lower(), heading.strip().upper())
            paragraph_style["namedStyleType"] = named_style
            fields.append("namedStyleType")

        if alignment:
            align_map = {
                "left": "START",
                "start": "START",
                "center": "CENTER",
                "centre": "CENTER",
                "right": "END",
                "end": "END",
                "justify": "JUSTIFIED",
                "justified": "JUSTIFIED",
            }
            mapped_align = align_map.get(alignment.strip().lower())
            if mapped_align:
                paragraph_style["alignment"] = mapped_align
                fields.append("alignment")

        if border_style:
            rgb = COLOR_MAP.get((border_color or "black").strip().lower(), COLOR_MAP["black"])
            b_mode = border_style.strip().lower()

            if b_mode == "none":
                empty_border = {
                    "color": {"color": {"rgbColor": rgb}},
                    "width": {"magnitude": 0, "unit": "PT"},
                    "padding": {"magnitude": 0, "unit": "PT"},
                    "dashStyle": "SOLID",
                }
                for side in ("borderTop", "borderBottom", "borderLeft", "borderRight"):
                    paragraph_style[side] = empty_border
                    fields.append(side)
            elif b_mode == "bottom":
                paragraph_style["borderBottom"] = {
                    "color": {"color": {"rgbColor": rgb}},
                    "width": {"magnitude": 1.5, "unit": "PT"},
                    "padding": {"magnitude": 4, "unit": "PT"},
                    "dashStyle": "SOLID",
                }
                fields.append("borderBottom")
            else:
                box_border = {
                    "color": {"color": {"rgbColor": rgb}},
                    "width": {"magnitude": 1.5, "unit": "PT"},
                    "padding": {"magnitude": 6, "unit": "PT"},
                    "dashStyle": "SOLID",
                }
                for side in ("borderTop", "borderBottom", "borderLeft", "borderRight"):
                    paragraph_style[side] = box_border
                    fields.append(side)

        if not fields:
            return "Failed to format paragraph: No valid heading, alignment, or border option provided."

        requests = [
            {
                "updateParagraphStyle": {
                    "range": {
                        "startIndex": start_idx,
                        "endIndex": end_idx,
                    },
                    "paragraphStyle": paragraph_style,
                    "fields": ",".join(fields),
                }
            }
        ]

        service.documents().batchUpdate(
            documentId=doc_id, body={"requests": requests}
        ).execute()

        return f"Successfully formatted paragraph ({', '.join(fields)}) in the Google Doc."
    except Exception as e:
        return f"Failed to format paragraph: {str(e)}"


def format_google_doc_list(
    list_type: str = "bullet",
    items: Optional[list] = None,
    scope: str = "last",
) -> str:
    """Creates or removes bullet/numbered lists in the active Google Doc."""
    doc_id = _ensure_active_doc_id()
    if not doc_id:
        return "Failed to format list: No active Google Doc found. Please create a document first."

    try:
        creds = authenticate_google()
        service = build('docs', 'v1', credentials=creds)

        mode = (list_type or "bullet").strip().lower()
        preset = (
            "NUMBERED_DECIMAL_ALPHA_ROMAN"
            if mode in ("numbered", "number", "ordered", "numbers")
            else "BULLET_DISC_CIRCLE_SQUARE"
        )

        if items and isinstance(items, list):
            clean_items = [str(i).strip() for i in items if str(i).strip()]
            if not clean_items:
                return "Failed to format list: No valid list items provided."

            doc = service.documents().get(documentId=doc_id).execute()
            content = doc.get("body", {}).get("content", [])
            max_end = 1
            for elem in content:
                if "endIndex" in elem:
                    max_end = max(max_end, elem["endIndex"])

            insert_index = max(1, max_end - 1)
            block_text = "\n".join(clean_items) + "\n"
            end_index = insert_index + len(block_text)

            requests = [
                {
                    "insertText": {
                        "location": {"index": insert_index},
                        "text": block_text,
                    }
                },
                {
                    "createParagraphBullets": {
                        "range": {
                            "startIndex": insert_index,
                            "endIndex": end_index,
                        },
                        "bulletPreset": preset,
                    }
                },
            ]

            service.documents().batchUpdate(
                documentId=doc_id, body={"requests": requests}
            ).execute()
            return f"Successfully inserted {len(clean_items)} {mode} list items."

        if scope == "all":
            _, start_idx, end_idx = _get_doc_body_range(service, doc_id)
        else:
            last_range = _get_last_paragraph_range(service, doc_id)
            if not last_range:
                return "Failed to format list: The Google Doc has no text yet."
            start_idx, end_idx = last_range

        if mode == "none":
            requests = [
                {
                    "deleteParagraphBullets": {
                        "range": {
                            "startIndex": start_idx,
                            "endIndex": end_idx,
                        }
                    }
                }
            ]
            msg = "Successfully removed list bullets."
        else:
            requests = [
                {
                    "createParagraphBullets": {
                        "range": {
                            "startIndex": start_idx,
                            "endIndex": end_idx,
                        },
                        "bulletPreset": preset,
                    }
                }
            ]
            msg = f"Successfully formatted text as a {mode} list."

        service.documents().batchUpdate(
            documentId=doc_id, body={"requests": requests}
        ).execute()

        return msg
    except Exception as e:
        return f"Failed to format list: {str(e)}"


def edit_google_doc_content(
    operation: str = "replace",
    find_text: Optional[str] = None,
    replace_text: Optional[str] = None,
    match_case: bool = False,
) -> str:
    """Replaces matching text across the active Google Doc or deletes the last non-empty line."""
    doc_id = _ensure_active_doc_id()
    if not doc_id:
        return "Failed to edit document: No active Google Doc found. Please create a document first."

    try:
        creds = authenticate_google()
        service = build('docs', 'v1', credentials=creds)
        op = (operation or "replace").strip().lower()

        if op in ("delete_last_line", "delete_last", "undo_last_line", "remove_last_line"):
            last_range = _get_last_paragraph_range(service, doc_id)
            if not last_range:
                return "Failed to delete last line: The Google Doc has no content to remove."

            doc = service.documents().get(documentId=doc_id).execute()
            content = doc.get("body", {}).get("content", [])
            body_end = 1
            for elem in content:
                if "endIndex" in elem:
                    body_end = max(body_end, elem["endIndex"])

            start_idx, end_idx = last_range
            safe_end = min(end_idx, max(start_idx + 1, body_end - 1))
            if safe_end <= start_idx:
                return "Failed to delete last line: Nothing removable at the end of the document."

            requests = [
                {
                    "deleteContentRange": {
                        "range": {
                            "startIndex": start_idx,
                            "endIndex": safe_end,
                        }
                    }
                }
            ]
            service.documents().batchUpdate(
                documentId=doc_id, body={"requests": requests}
            ).execute()
            return "Successfully deleted the last line in the Google Doc."

        if not find_text or not str(find_text).strip():
            return "Failed to replace text: No search text provided."

        replacement = "" if replace_text is None else str(replace_text)
        requests = [
            {
                "replaceAllText": {
                    "containsText": {
                        "text": str(find_text),
                        "matchCase": bool(match_case),
                    },
                    "replaceText": replacement,
                }
            }
        ]
        resp = service.documents().batchUpdate(
            documentId=doc_id, body={"requests": requests}
        ).execute()

        occurrences = 0
        for reply in resp.get("replies", []):
            rat = reply.get("replaceAllText", {})
            occurrences += int(rat.get("occurrencesChanged", 0))

        return f"Replaced {occurrences} occurrence(s) of '{find_text}'."
    except Exception as e:
        return f"Failed to edit document: {str(e)}"


def insert_google_doc_table(
    rows: int = 2,
    columns: int = 2,
    headers: Optional[List[str]] = None,
    data: Optional[List[List[str]]] = None,
) -> str:
    """
    Inserts a table at the end of the active Google Doc and optionally populates
    header row and body rows (bolding the header row automatically).
    """
    doc_id = _ensure_active_doc_id()
    if not doc_id:
        return "Failed to insert table: No active Google Doc found. Please create a document first."

    try:
        creds = authenticate_google()
        service = build('docs', 'v1', credentials=creds)

        grid: List[List[str]] = []
        has_header = bool(headers and isinstance(headers, list) and len(headers) > 0)
        if has_header:
            grid.append([str(h).strip() for h in headers])
        if data and isinstance(data, list):
            for r in data:
                if isinstance(r, list):
                    grid.append([str(c).strip() for c in r])

        num_rows = max(int(rows or 1), len(grid), 1)
        max_data_cols = max((len(r) for r in grid), default=0)
        num_cols = max(int(columns or 1), max_data_cols, 1)

        doc = service.documents().get(documentId=doc_id).execute()
        content = doc.get("body", {}).get("content", [])
        max_end = 1
        for elem in content:
            if "endIndex" in elem:
                max_end = max(max_end, elem["endIndex"])

        insert_index = max(1, max_end - 1)

        service.documents().batchUpdate(
            documentId=doc_id,
            body={
                "requests": [
                    {
                        "insertTable": {
                            "rows": num_rows,
                            "columns": num_cols,
                            "location": {"index": insert_index},
                        }
                    }
                ]
            },
        ).execute()

        if grid:
            updated_doc = service.documents().get(documentId=doc_id).execute()
            body_content = updated_doc.get("body", {}).get("content", [])

            target_table = None
            for elem in body_content:
                if "table" in elem and elem.get("startIndex", 0) >= insert_index:
                    target_table = elem["table"]
                    break

            if target_table:
                cell_edits = []
                table_rows = target_table.get("tableRows", [])
                for r_idx, row_cells in enumerate(grid):
                    if r_idx >= len(table_rows):
                        break
                    cells = table_rows[r_idx].get("tableCells", [])
                    for c_idx, cell_val in enumerate(row_cells):
                        if c_idx >= len(cells) or not cell_val:
                            continue
                        cell_content = cells[c_idx].get("content", [])
                        if cell_content and "startIndex" in cell_content[0]:
                            cell_start = cell_content[0]["startIndex"]
                            cell_edits.append((cell_start, cell_val, r_idx == 0 and has_header))

                cell_edits.sort(key=lambda x: x[0], reverse=True)
                populate_requests = []
                for cell_start, text_val, is_header in cell_edits:
                    populate_requests.append(
                        {
                            "insertText": {
                                "location": {"index": cell_start},
                                "text": text_val,
                            }
                        }
                    )
                    if is_header:
                        populate_requests.append(
                            {
                                "updateTextStyle": {
                                    "range": {
                                        "startIndex": cell_start,
                                        "endIndex": cell_start + len(text_val),
                                    },
                                    "textStyle": {"bold": True},
                                    "fields": "bold",
                                }
                            }
                        )

                if populate_requests:
                    service.documents().batchUpdate(
                        documentId=doc_id, body={"requests": populate_requests}
                    ).execute()

        return f"Successfully inserted a {num_rows}x{num_cols} table into the Google Doc."
    except Exception as e:
        return f"Failed to insert table: {str(e)}"


def send_gmail_message(
    to: str,
    subject: str = "",
    body: str = "",
    draft_only: bool = False,
    include_active_doc: bool = False,
) -> str:
    """
    Sends an email or creates a draft via the official Gmail API (v1).
    Optionally appends the active Google Doc link when include_active_doc=True.
    """
    recipient = (to or "").strip()
    if not recipient or "@" not in recipient:
        return "Failed to send email: Please specify a valid recipient email address."

    final_subject = (subject or "Message from VoicePilot").strip()
    final_body = (body or "").strip()

    if include_active_doc:
        doc_id = _ensure_active_doc_id()
        if not doc_id:
            return "Failed to attach active Google Doc: No active Google Doc found."
        doc_link = f"https://docs.google.com/document/d/{doc_id}/edit"
        if final_body:
            final_body = f"{final_body}\n\nGoogle Doc link: {doc_link}"
        else:
            final_body = f"Here is the Google Doc link:\n{doc_link}"

    if not final_body:
        final_body = "(Sent via VoicePilot)"

    try:
        creds = authenticate_google()
        service = build('gmail', 'v1', credentials=creds)

        mime_msg = MIMEText(final_body, "plain", "utf-8")
        mime_msg["to"] = recipient
        mime_msg["subject"] = final_subject

        raw_encoded = base64.urlsafe_b64encode(mime_msg.as_bytes()).decode("utf-8")

        if draft_only:
            draft = (
                service.users()
                .drafts()
                .create(userId="me", body={"message": {"raw": raw_encoded}})
                .execute()
            )
            return f"Successfully created Gmail draft to {recipient} (Draft ID: {draft.get('id')})."

        sent = (
            service.users()
            .messages()
            .send(userId="me", body={"raw": raw_encoded})
            .execute()
        )
        return f"Successfully sent email to {recipient} (Message ID: {sent.get('id')})."
    except Exception as e:
        return f"Failed to process Gmail message: {str(e)}"


def read_gmail_messages(
    query: str = "in:inbox",
    max_results: int = 3,
    unread_only: bool = False,
) -> str:
    """
    Lists and summarizes recent or searched Gmail messages via the Gmail API (v1).
    """
    try:
        creds = authenticate_google()
        service = build('gmail', 'v1', credentials=creds)

        search_q = (query or "").strip()
        if unread_only:
            search_q = f"is:unread {search_q}".strip() if search_q else "is:unread"
        elif not search_q:
            search_q = "in:inbox"

        limit = max(1, min(int(max_results or 3), 10))
        resp = (
            service.users()
            .messages()
            .list(userId="me", q=search_q, maxResults=limit)
            .execute()
        )
        messages = resp.get("messages", [])
        if not messages:
            return f"No emails found matching '{search_q}'."

        summaries = []
        for idx, m in enumerate(messages, start=1):
            msg = (
                service.users()
                .messages()
                .get(
                    userId="me",
                    id=m["id"],
                    format="metadata",
                    metadataHeaders=["From", "Subject"],
                )
                .execute()
            )
            headers = {
                h["name"].lower(): h["value"]
                for h in msg.get("payload", {}).get("headers", [])
            }
            sender = headers.get("from", "Unknown sender")
            if "<" in sender:
                sender = sender.split("<")[0].strip().strip('"') or sender
            subject = headers.get("subject", "(No subject)")
            snippet = (msg.get("snippet") or "").strip()
            if len(snippet) > 120:
                snippet = snippet[:117] + "..."
            summaries.append(f"Email {idx} from {sender}: {subject}. {snippet}")

        return " ".join(summaries)
    except Exception as e:
        return f"Failed to read emails: {str(e)}"