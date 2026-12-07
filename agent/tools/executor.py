"""
Central Tool Executor for VoicePilot.
Validates safety, supports fast hands-free oral yes/no confirmation and interactive WhatsApp contact creation,
closes browser tabs cleanly, runs real background countdown timers, and dispatches Workspace tools.
"""
import re
from typing import Any, Callable, Dict, List, Optional
import numpy as np

from agent.brain.schemas import ActionStep, Plan
from agent.safety.validator import SafetyValidator
from agent.safety.policies import SafetyLevel
from agent.tools.app_control import launch_app, terminate_app
from agent.tools.browser import (
    open_url,
    search_web,
    compose_email,
    send_whatsapp_message,
    resolve_contact,
    add_whatsapp_contact,
)
from agent.tools.system import (
    capture_screen,
    type_text,
    press_key,
    calculate,
    open_calendar,
    open_settings_panel,
    control_media_or_spotify,
    set_screen_brightness,
    join_google_meet,
    adjust_volume,
)
from agent.tools.vision_and_schedule import (
    register_timer,
    create_calendar_event,
    check_timers_and_meetings,
    describe_screen,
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

YES_WORDS = {"yes", "yeah", "yep", "yup", "sure", "okay", "ok", "confirm", "send", "go", "ahead"}
NO_WORDS = {"no", "nope", "nah", "cancel", "stop", "don't", "abort"}


class ToolExecutor:
    def __init__(
        self,
        tts: Optional[Any] = None,
        stt: Optional[Any] = None,
        listen_fn: Optional[Callable[[], str]] = None,
    ):
        self.safety = SafetyValidator()
        self.tts = tts
        self.stt = stt
        self.listen_fn = listen_fn
        self._registry = {
            "launch_app": self._exec_launch_app,
            "terminate_app": self._exec_terminate_app,
            "close_tab": self._exec_close_tab,
            "open_url": self._exec_open_url,
            "search_web": self._exec_search_web,
            "capture_screen": self._exec_capture_screen,
            "describe_screen": self._exec_describe_screen,
            "check_timers_and_meetings": self._exec_check_timers_and_meetings,
            "add_whatsapp_contact": self._exec_add_whatsapp_contact,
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

    def _speak_prompt(self, text: str) -> None:
        print(f"\n[CONFIRM]: {text}")
        if self.tts is not None:
            try:
                self.tts.speak(text)
            except Exception:
                pass
        if self.stt is not None and hasattr(self.stt, "set_cooldown"):
            self.stt.set_cooldown(0.25)

    def _record_handsfree_short_reply(self, max_seconds: float = 4.0, silence_stop_sec: float = 0.65) -> Optional[np.ndarray]:
        """Fast short-reply capture: stops 0.65s after you say 'yes' or 'no'."""
        try:
            import sounddevice as sd
        except ImportError:
            return None

        sample_rate = 16000
        block_dur = 0.08
        block_samples = int(sample_rate * block_dur)
        device_idx = getattr(self.stt, "device_index", None)

        pre_roll: List[np.ndarray] = []
        chunks: List[np.ndarray] = []
        speech_started = False
        silence_elapsed = 0.0
        total_elapsed = 0.0
        rms_threshold = 0.008

        print("[LISTENING HANDS-FREE]: Say yes or no...")
        try:
            with sd.InputStream(
                samplerate=sample_rate,
                channels=1,
                dtype="float32",
                blocksize=block_samples,
                device=device_idx,
            ) as stream:
                while total_elapsed < max_seconds:
                    data, _ = stream.read(block_samples)
                    mono = data[:, 0].copy()
                    rms = float(np.sqrt(np.mean(np.square(mono)))) if mono.size else 0.0

                    if not speech_started:
                        pre_roll.append(mono)
                        if len(pre_roll) > 4:
                            pre_roll.pop(0)
                        if rms >= rms_threshold:
                            speech_started = True
                            chunks.extend(pre_roll)
                            silence_elapsed = 0.0
                    else:
                        chunks.append(mono)
                        if rms >= rms_threshold:
                            silence_elapsed = 0.0
                        else:
                            silence_elapsed += block_dur
                            if silence_elapsed >= silence_stop_sec:
                                break

                    total_elapsed += block_dur
        except Exception:
            return None

        if not chunks or not speech_started:
            return None
        return np.concatenate(chunks, axis=0)

    def _listen_for_reply(self, prompt_hint: str = "Yes or no", max_seconds: float = 4.0) -> str:
        silence_sec = 0.65 if "yes" in prompt_hint.lower() else 1.1
        audio = self._record_handsfree_short_reply(max_seconds=max_seconds, silence_stop_sec=silence_sec)
        if audio is not None and audio.size > 0 and self.stt is not None:
            try:
                if hasattr(self.stt, "_transcribe_array"):
                    text = (
                        self.stt._transcribe_array(
                            audio,
                            prompt_hint=prompt_hint,
                            format_text=False,
                            beam_size=1,
                        )
                        or ""
                    ).strip()
                    if text:
                        return text
                if hasattr(self.stt, "model"):
                    segments, _ = self.stt.model.transcribe(audio, language="en", beam_size=1, initial_prompt=prompt_hint)
                    text = " ".join(s.text.strip() for s in segments).strip()
                    if text:
                        return text
            except Exception:
                pass

        if callable(self.listen_fn):
            try:
                spoken = (self.listen_fn() or "").strip()
                if spoken:
                    return spoken
            except Exception:
                pass

        try:
            return input(f"[{prompt_hint}]: ").strip()
        except Exception:
            return ""

    def _ask_oral_confirmation(self, question: str) -> bool:
        """Speaks a yes/no question and listens hands-free with fast turnaround."""
        self._speak_prompt(f"{question} Say yes or no.")
        reply = self._listen_for_reply("Yes, no, send it, cancel", max_seconds=4.0).lower()
        clean_tokens = set(re.findall(r"[a-z']+", reply))
        print(f"[CONFIRM REPLY]: \"{reply}\"")

        if clean_tokens & NO_WORDS:
            return False
        if clean_tokens & YES_WORDS:
            return True

        self._speak_prompt("Please say yes or no.")
        reply2 = self._listen_for_reply("Yes, no", max_seconds=3.5).lower()
        clean_tokens2 = set(re.findall(r"[a-z']+", reply2))
        print(f"[CONFIRM RETRY]: \"{reply2}\"")
        if clean_tokens2 & NO_WORDS:
            return False
        if clean_tokens2 & YES_WORDS:
            return True

        return False

    def execute_plan(self, plan: Plan) -> List[Dict[str, Any]]:
        results = []
        for step in plan.steps:
            res = self.execute_step(step)
            results.append({"action": step.action, "result": res})
            if (
                step.action in (
                    "read_gmail_api",
                    "read_google_doc",
                    "describe_screen",
                    "check_timers_and_meetings",
                    "add_whatsapp_contact",
                    "open_calendar",
                )
                and res.get("success")
                and res.get("message")
            ):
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

        if level == SafetyLevel.CONFIRM_REQUIRED and step.action not in ("send_whatsapp", "send_gmail_api"):
            confirmed = self._ask_oral_confirmation(reason)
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

    def _exec_close_tab(self, step: ActionStep) -> Dict[str, Any]:
        """Closes the active browser tab using Ctrl+W."""
        try:
            import pyautogui
            pyautogui.hotkey("ctrl", "w")
            return tool_response(True, "Closed the active browser tab.")
        except Exception:
            return press_key("ctrl+w")

    def _exec_terminate_app(self, step: ActionStep) -> Dict[str, Any]:
        target_lower = (step.target or "").strip().lower()
        if "tab" in target_lower:
            return self._exec_close_tab(step)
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

    def _exec_describe_screen(self, step: ActionStep) -> Dict[str, Any]:
        p = step.params or {}
        question = p.get("question") or step.target or ""
        return describe_screen(question=question)

    def _exec_check_timers_and_meetings(self, step: ActionStep) -> Dict[str, Any]:
        p = step.params or {}
        category = p.get("category") or step.target or "all"
        return check_timers_and_meetings(category=category)

    def _exec_add_whatsapp_contact(self, step: ActionStep) -> Dict[str, Any]:
        p = step.params or {}
        name = (p.get("name") or step.target or "").strip()
        phone = (p.get("phone") or p.get("number") or "").strip()

        if not name:
            self._speak_prompt("What is the contact's name?")
            name = self._listen_for_reply("Contact name", max_seconds=5.0)
        if not name:
            return tool_response(False, "Cancelled adding contact: no name given.")

        if not phone:
            self._speak_prompt(f"Tell me {name}'s 10 digit phone number.")
            phone = self._listen_for_reply("9 8 7 6 5 4 3 2 1 0", max_seconds=8.0)
        if not phone:
            return tool_response(False, f"Cancelled adding contact '{name}': no phone number given.")

        return add_whatsapp_contact(name=name, phone=phone)

    def _exec_type_text(self, step: ActionStep) -> Dict[str, Any]:
        text = step.params.get("text", "")
        return type_text(text)

    def _exec_press_key(self, step: ActionStep) -> Dict[str, Any]:
        key = step.target or step.params.get("key", "")
        if "tab" in key.lower():
            return self._exec_close_tab(step)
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
            confirmed = self._ask_oral_confirmation(
                f"Should I send the email to {to_addr} with subject {p.get('subject', 'VoicePilot message')}?"
            )
            if not confirmed:
                return {"success": False, "status": "CONFIRMATION_REJECTED", "message": "Email cancelled.", "data": None}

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
        recipient = (p.get("recipient") or p.get("to") or "").strip()
        phone = (p.get("phone") or "").strip()

        if recipient and not phone and not re.fullmatch(r"[+\d\s-]{7,}", recipient):
            contact = resolve_contact(recipient)
            if not contact or not contact.get("phone"):
                self._speak_prompt(f"I don't have {recipient}'s WhatsApp number yet. Tell me their phone number.")
                spoken_phone = self._listen_for_reply("9 8 7 6 5 4 3 2 1 0", max_seconds=8.0)
                digits = "".join(filter(str.isdigit, spoken_phone or ""))
                if len(digits) < 10:
                    return tool_response(False, f"Could not save {recipient}: valid phone number was not provided.")
                add_whatsapp_contact(recipient, digits)
                phone = digits

        target_display = recipient or phone or "WhatsApp"
        confirmed = self._ask_oral_confirmation(
            f"Should I send this WhatsApp message to {target_display}: {text}?"
        )
        if not confirmed:
            return {
                "success": False,
                "status": "CONFIRMATION_REJECTED",
                "message": "WhatsApp message cancelled.",
                "data": None,
            }

        return send_whatsapp_message(text=text, recipient=recipient, phone=phone)

    def _exec_calculate(self, step: ActionStep) -> Dict[str, Any]:
        expr = step.params.get("expression") or step.target or ""
        return calculate(expr)

    def _exec_alarm_timer(self, step: ActionStep) -> Dict[str, Any]:
        """Starts an active background countdown timer with spoken completion alarm."""
        p = step.params or {}
        minutes = max(1, int(p.get("minutes", 1)))
        label = (p.get("label") or step.target or "Timer").strip()
        register_timer(minutes=minutes, label=label, tts=self.tts)
        return tool_response(
            True,
            f"Countdown timer set and running for {minutes} minute{'s' if minutes != 1 else ''} ({label}). I will speak an alert when time is up.",
        )

    def _exec_calendar(self, step: ActionStep) -> Dict[str, Any]:
        p = step.params or {}
        title = (p.get("title") or step.target or "").strip()
        if not title or title.lower() in {"calendar", "google calendar", "meetings", "schedule", "check"}:
            return check_timers_and_meetings(category="meetings")
        return create_calendar_event(
            title=title,
            date=p.get("date", ""),
            start_time=p.get("start_time", "10:00"),
            duration_minutes=int(p.get("duration_minutes", 60)),
            description=p.get("description", ""),
        )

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
        color = p.get("color") or p.get("font_color")
        raw_target = (p.get("target_text") or "").strip()
        if not raw_target and step.target:
            cand = str(step.target).strip()
            if cand.lower() not in {"active_doc", "google_doc", "document", "selected_text", "selection", "text"}:
                raw_target = cand

        scope = p.get("scope") or ("target" if raw_target else "selection")
        result_message = style_google_doc_text(
            font_family=p.get("font_family"),
            font_size=p.get("font_size"),
            bold=p.get("bold"),
            italic=p.get("italic"),
            underline=p.get("underline"),
            color=color,
            scope=scope,
            target_text=raw_target or None,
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