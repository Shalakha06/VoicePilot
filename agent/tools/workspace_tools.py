"""
Google Workspace API Integration for VoicePilot.
Handles OAuth authentication, Google Docs creation, text insertion, text styling,
paragraph formatting, bullet/numbered lists, find-replace / undo last line, and tables.
"""
import json
import os
import os.path
from typing import Optional, List
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build

SCOPES = [
    'https://www.googleapis.com/auth/documents',
    'https://www.googleapis.com/auth/gmail.modify'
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


def authenticate_google():
    """Shows basic usage of the Docs API and authenticates the user."""
    creds = None
    if os.path.exists('token.json'):
        creds = Credentials.from_authorized_user_file('token.json', SCOPES)

    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            flow = InstalledAppFlow.from_client_secrets_file(
                'credentials.json', SCOPES)
            creds = flow.run_local_server(port=0)
        with open('token.json', 'w') as token:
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
) -> str:
    """Applies font family, size, bold/italic/underline, and text color to the active Google Doc."""
    doc_id = _ensure_active_doc_id()
    if not doc_id:
        return "Failed to style text: No active Google Doc found. Please create a document first."

    try:
        creds = authenticate_google()
        service = build('docs', 'v1', credentials=creds)

        _, start_idx, end_idx = _get_doc_body_range(service, doc_id)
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
        return f"Successfully updated text styling ({applied}) in the Google Doc."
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

        if scope == "all":
            _, start_idx, end_idx = _get_doc_body_range(service, doc_id)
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

        # Build combined grid if headers or data were provided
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

        # Step 1: Insert empty table structure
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

        # Step 2: Populate cells in reverse index order so earlier indices don't shift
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

                # Sort descending by startIndex so insertions never invalidate other cell offsets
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