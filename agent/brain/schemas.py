"""
Pydantic Schemas for deterministic LLM output validation.
"""
from typing import List, Optional, Dict, Any, Literal
from pydantic import BaseModel, Field

ActionType = Literal[
    "launch_app",
    "terminate_app",
    "close_tab",
    "open_url",
    "search_web",
    "capture_screen",
    "describe_screen",
    "check_timers_and_meetings",
    "add_whatsapp_contact",
    "type_text",
    "press_key",
    "general_response",
    "compose_email",
    "send_gmail_api",
    "read_gmail_api",
    "send_whatsapp",
    "calculate",
    "set_alarm_timer",
    "open_calendar",
    "open_settings_panel",
    "play_spotify",
    "set_brightness",
    "join_meet",
    "adjust_volume",
    "create_google_doc",
    "read_google_doc",
    "apply_doc_template",
    "rewrite_google_doc",
    "write_google_doc",
    "style_google_doc_text",
    "format_google_doc_paragraph",
    "format_google_doc_list",
    "edit_google_doc_content",
    "insert_google_doc_table"
]


class ActionStep(BaseModel):
    action: ActionType = Field(..., description="The low-level tool action to execute.")
    target: Optional[str] = Field(default=None, description="The primary entity target.")
    params: Dict[str, Any] = Field(default_factory=dict, description="Arbitrary parameters.")


class Plan(BaseModel):
    thought: str = Field(..., description="Concise rationale explaining steps.")
    steps: List[ActionStep] = Field(..., description="Ordered action steps.")
    spoken_response: str = Field(..., description="Natural language feedback to speak aloud.")