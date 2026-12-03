"""
Central Tool Executor for VoicePilot.
Validates safety before dispatching to system tools.
"""
from typing import Dict, Any, List
from agent.brain.schemas import ActionStep, Plan
from agent.safety.validator import SafetyValidator
from agent.safety.policies import SafetyLevel
from agent.tools.app_control import launch_app, terminate_app
from agent.tools.browser import open_url, search_web, compose_email, send_whatsapp_message
from agent.tools.system import (
    capture_screen, type_text, press_key,
    calculate, set_alarm_or_timer, open_calendar,
    open_settings_panel, control_media_or_spotify,
    set_screen_brightness, join_google_meet,
    adjust_volume
)
from agent.tools.base import tool_response
from agent.tools.workspace_tools import (
    create_google_doc,
    read_google_doc,
    apply_doc_template,
    rewrite_google_doc,
    write_to_google_doc,
    style_google_doc_text,
    format_google_doc_paragraph,
    format_google_doc_list,
    edit_google_doc_content,
    insert_google_doc_table,
    send_gmail_message,
    read_gmail_messages,
)


class ToolExecutor:
    def __init__(self):
        self.safety = SafetyValidator()
        self._registry = {
            "launch_app": self._exec_launch_app,
            "terminate_app": self._exec_terminate_app,
            "open_url": self._exec_open_url,
            "search_web": self._exec_search_web,
            "capture_screen": self._exec_capture_screen,
            "type_text": self._exec_type_text,
            "press_key": self._exec_press_key,
            "general_response": self._exec_general_response,
            "compose_email": self._exec_compose_email,
            "send_gmail_api": self._exec_send_gmail_api,
            "read_gmail_api": self._exec_read_gmail_api,
            "send_whatsapp": self._exec_send_whatsapp,
            "calculate": self._exec_calculate,
            "set_alarm_timer": self._exec_alarm_timer,
            "open_calendar": self._exec_calendar,
            "open_settings_panel": self._exec_settings_panel,
            "play_spotify": self._exec_spotify,
            "set_brightness": self._exec_brightness,
            "join_meet": self._exec_join_meet,
            "adjust_volume": self._exec_adjust_volume,
            "create_google_doc": self._exec_create_google_doc,
            "read_google_doc": self._exec_read_google_doc,
            "apply_doc_template": self._exec_apply_doc_template,
            "rewrite_google_doc": self._exec_rewrite_google_doc,
            "write_google_doc": self._exec_write_google_doc,
            "style_google_doc_text": self._exec_style_google_doc_text,
            "format_google_doc_paragraph": self._exec_format_google_doc_paragraph,
            "format_google_doc_list": self._exec_format_google_doc_list,
            "edit_google_doc_content": self._exec_edit_google_doc_content,
            "insert_google_doc_table": self._exec_insert_google_doc_table,
        }

    def execute_plan(self, plan: Plan) -> List[Dict[str, Any]]:
        results = []
        for step in plan.steps:
            res = self.execute_step(step)
            results.append({"action": step.action, "result": res})
            if step.action in ("read_gmail_api", "read_google_doc") and res.get("success") and res.get("message"):
                plan.spoken_response = res["message"]
            if not res.get("success", False) and res.get("status") in ["BLOCKED", "CONFIRMATION_REJECTED"]:
                print(f"[Executor] Halting remaining steps: {res.get('message')}")
                break
        return results

    def execute_step(self, step: ActionStep) -> Dict[str, Any]:
        level, reason = self.safety.evaluate(step)

        if level == SafetyLevel.BLOCKED:
            print(f"\n[SAFETY BLOCKED]: {reason}")
            return {"success": False, "status": "BLOCKED", "message": f"[SAFETY BLOCKED] {reason}", "data": None}

        if level == SafetyLevel.CONFIRM_REQUIRED:
            confirmed = self.safety.request_confirmation(reason)
            if not confirmed:
                print("[SAFETY] Action rejected by user.")
                return {"success": False, "status": "CONFIRMATION_REJECTED", "message": "Cancelled by user.", "data": None}

        handler = self._registry.get(step.action)
        if not handler:
            return tool_response(False, f"Unrecognized action: '{step.action}'")

        try:
            return handler(step)
        except Exception as e:
            return tool_response(False, f"Execution failed on '{step.action}': {str(e)}")

    def _exec_launch_app(self, step: ActionStep) -> Dict[str, Any]:
        return launch_app(step.target)

    def _exec_terminate_app(self, step: ActionStep) -> Dict[str, Any]:
        force = step.params.get("force", False)
        return terminate_app(step.target, force=force)

    def _exec_open_url(self, step: ActionStep) -> Dict[str, Any]:
        url = step.params.get("url") or step.target
        return open_url(url)

    def _exec_search_web(self, step: ActionStep) -> Dict[str, Any]:
        query = step.params.get("query") or step.target
        engine = step.params.get("engine", "google")
        return search_web(query, engine=engine)

    def _exec_capture_screen(self, step: ActionStep) -> Dict[str, Any]:
        prefix = step.params.get("filename_prefix", "screenshot")
        return capture_screen(filename_prefix=prefix)

    def _exec_type_text(self, step: ActionStep) -> Dict[str, Any]:
        text = step.params.get("text", "")
        return type_text(text)

    def _exec_press_key(self, step: ActionStep) -> Dict[str, Any]:
        key = step.target or step.params.get("key", "")
        return press_key(key)

    def _exec_general_response(self, step: ActionStep) -> Dict[str, Any]:
        return tool_response(True, "General response processed.")

    def _exec_compose_email(self, step: ActionStep) -> Dict[str, Any]:
        return compose_email(
            recipient=step.params.get("recipient", ""),
            subject=step.params.get("subject", ""),
            body=step.params.get("body", "")
        )

    def _exec_send_gmail_api(self, step: ActionStep) -> Dict[str, Any]:
        p = step.params or {}
        to_addr = p.get("to") or p.get("recipient") or step.target or ""
        draft_only = bool(p.get("draft_only", False))

        if not draft_only:
            confirmed = self.safety.request_confirmation(
                f"Send email via Gmail API to '{to_addr}' with subject '{p.get('subject', '')}'?"
            )
            if not confirmed:
                return {"success": False, "status": "CONFIRMATION_REJECTED", "message": "Email sending cancelled by user.", "data": None}

        result_message = send_gmail_message(
            to=to_addr,
            subject=p.get("subject", ""),
            body=p.get("body", ""),
            draft_only=draft_only,
            include_active_doc=bool(p.get("include_active_doc", False)),
        )
        if "Failed" in result_message:
            return tool_response(False, result_message)
        return tool_response(True, result_message)

    def _exec_read_gmail_api(self, step: ActionStep) -> Dict[str, Any]:
        p = step.params or {}
        result_message = read_gmail_messages(
            query=p.get("query") or step.target or "in:inbox",
            max_results=int(p.get("max_results", 3)),
            unread_only=bool(p.get("unread_only", False)),
        )
        if "Failed" in result_message:
            return tool_response(False, result_message)
        return tool_response(True, result_message)

    def _exec_send_whatsapp(self, step: ActionStep) -> Dict[str, Any]:
        p = step.params or {}
        text = p.get("text") or p.get("message") or step.target or ""
        recipient = p.get("recipient") or p.get("to") or ""
        phone = p.get("phone") or ""
        target_display = recipient or phone or "unknown"

        confirmed = self.safety.request_confirmation(
            f"Send WhatsApp message to '{target_display}': \"{text}\"?"
        )
        if not confirmed:
            return {
                "success": False,
                "status": "CONFIRMATION_REJECTED",
                "message": "WhatsApp message cancelled by user.",
                "data": None,
            }

        return send_whatsapp_message(text=text, recipient=recipient, phone=phone)

    def _exec_calculate(self, step: ActionStep) -> Dict[str, Any]:
        expr = step.params.get("expression") or step.target or ""
        return calculate(expr)

    def _exec_alarm_timer(self, step: ActionStep) -> Dict[str, Any]:
        minutes = int(step.params.get("minutes", 0))
        label = step.params.get("label", "Timer")
        return set_alarm_or_timer(minutes=minutes, label=label)

    def _exec_calendar(self, step: ActionStep) -> Dict[str, Any]:
        title = step.params.get("title") or step.target or ""
        return open_calendar(title=title)

    def _exec_settings_panel(self, step: ActionStep) -> Dict[str, Any]:
        panel = step.target or step.params.get("panel", "wifi")
        return open_settings_panel(panel)

    def _exec_spotify(self, step: ActionStep) -> Dict[str, Any]:
        query = step.params.get("query") or step.target or ""
        return control_media_or_spotify(query=query)

    def _exec_brightness(self, step: ActionStep) -> Dict[str, Any]:
        level = step.params.get("level", 50)
        return set_screen_brightness(level=level)

    def _exec_join_meet(self, step: ActionStep) -> Dict[str, Any]:
        code = step.params.get("code") or step.target or ""
        return join_google_meet(code)

    def _exec_adjust_volume(self, step: ActionStep) -> Dict[str, Any]:
        action = step.params.get("action") or step.target or "up"
        level = step.params.get("level")
        return adjust_volume(action=action, level=level)

    def _exec_create_google_doc(self, step: ActionStep) -> Dict[str, Any]:
        title = step.params.get("title") or step.target or "Untitled Document"
        result_message = create_google_doc(title)
        if "Failed" in result_message:
            return tool_response(False, result_message)
        url_start = result_message.find("https://")
        if url_start != -1:
            doc_url = result_message[url_start:]
            open_url(doc_url)
        return tool_response(True, result_message)

    def _exec_read_google_doc(self, step: ActionStep) -> Dict[str, Any]:
        p = step.params or {}
        result_message = read_google_doc(summarize=bool(p.get("summarize", False)))
        if "Failed" in result_message:
            return tool_response(False, result_message)
        return tool_response(True, result_message)

    def _exec_apply_doc_template(self, step: ActionStep) -> Dict[str, Any]:
        p = step.params or {}
        result_message = apply_doc_template(
            template_name=p.get("template_name") or step.target or "report",
            title=p.get("title"),
            topic=p.get("topic"),
            days=int(p.get("days", 2)),
        )
        if "Failed" in result_message:
            return tool_response(False, result_message)
        url_start = result_message.find("https://")
        if url_start != -1:
            doc_url = result_message[url_start:]
            open_url(doc_url)
        return tool_response(True, result_message)

    def _exec_rewrite_google_doc(self, step: ActionStep) -> Dict[str, Any]:
        p = step.params or {}
        result_message = rewrite_google_doc(
            mode=p.get("mode") or step.target or "formal",
            target_text=p.get("target_text"),
        )
        if "Failed" in result_message:
            return tool_response(False, result_message)
        return tool_response(True, result_message)

    def _exec_write_google_doc(self, step: ActionStep) -> Dict[str, Any]:
        text = step.params.get("text") or step.target or ""
        result_message = write_to_google_doc(text)
        if "Failed" in result_message or "No active" in result_message:
            return tool_response(False, result_message)
        return tool_response(True, result_message)

    def _exec_style_google_doc_text(self, step: ActionStep) -> Dict[str, Any]:
        p = step.params or {}
        result_message = style_google_doc_text(
            font_family=p.get("font_family"),
            font_size=p.get("font_size"),
            bold=p.get("bold"),
            italic=p.get("italic"),
            underline=p.get("underline"),
            color=p.get("color"),
            scope=p.get("scope", "selection"),
            target_text=p.get("target_text"),
        )
        if "Failed" in result_message:
            return tool_response(False, result_message)
        return tool_response(True, result_message)

    def _exec_format_google_doc_paragraph(self, step: ActionStep) -> Dict[str, Any]:
        p = step.params or {}
        result_message = format_google_doc_paragraph(
            heading=p.get("heading"),
            alignment=p.get("alignment"),
            border_style=p.get("border_style"),
            border_color=p.get("border_color"),
            scope=p.get("scope", "last"),
        )
        if "Failed" in result_message:
            return tool_response(False, result_message)
        return tool_response(True, result_message)

    def _exec_format_google_doc_list(self, step: ActionStep) -> Dict[str, Any]:
        p = step.params or {}
        result_message = format_google_doc_list(
            list_type=p.get("list_type", "bullet"),
            items=p.get("items"),
            scope=p.get("scope", "last"),
        )
        if "Failed" in result_message:
            return tool_response(False, result_message)
        return tool_response(True, result_message)

    def _exec_edit_google_doc_content(self, step: ActionStep) -> Dict[str, Any]:
        p = step.params or {}
        result_message = edit_google_doc_content(
            operation=p.get("operation", "replace"),
            find_text=p.get("find_text"),
            replace_text=p.get("replace_text"),
            match_case=p.get("match_case", False),
        )
        if "Failed" in result_message:
            return tool_response(False, result_message)
        return tool_response(True, result_message)

    def _exec_insert_google_doc_table(self, step: ActionStep) -> Dict[str, Any]:
        p = step.params or {}
        result_message = insert_google_doc_table(
            rows=p.get("rows", 2),
            columns=p.get("columns", 2),
            headers=p.get("headers"),
            data=p.get("data"),
        )
        if "Failed" in result_message:
            return tool_response(False, result_message)
        return tool_response(True, result_message)