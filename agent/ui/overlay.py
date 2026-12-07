"""
Always-on-top floating HUD overlay for VoicePilot.
- Starts RED in standby: "Say 'Hey VoicePilot' to activate"
- Turns GREEN when 'Hey VoicePilot' is fetched and stays active in continuous conversation until 'go to sleep'
- Includes a clickable 'Stop Listening' button and live transcript / action / response lines
"""
import queue
import threading
import tkinter as tk
from typing import Any, Dict, Optional

from agent.core.events import (
    EVENT_ERROR,
    EVENT_PLAN,
    EVENT_STATE_CHANGED,
    EVENT_TOOL_RESULT,
    EVENT_TRANSCRIPT,
    event_bus,
)
from agent.speech.stt import trigger_stop_listening

SLEEP_COMMANDS = {"go to sleep", "stop listening", "sleep voicepilot", "standby"}


class VoicePilotOverlay:
    """Thread-safe Tkinter floating HUD window driven by event_bus updates."""

    def __init__(self, shutdown_event: Optional[threading.Event] = None):
        self.shutdown_event = shutdown_event
        self._ui_queue: "queue.Queue[Dict[str, Any]]" = queue.Queue()
        self._thread: Optional[threading.Thread] = None
        self._root: Optional[tk.Tk] = None
        self._conversation_active = False
        self._drag_x = 0
        self._drag_y = 0

    def start(self) -> None:
        self._subscribe_events()
        self._thread = threading.Thread(target=self._run_tk_loop, name="VoicePilotHUD", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._ui_queue.put({"type": "QUIT"})

    def _subscribe_events(self) -> None:
        event_bus.subscribe("WAKE_ACTIVATED", self._on_wake_activated)
        event_bus.subscribe(EVENT_STATE_CHANGED, self._on_state_changed)
        event_bus.subscribe(EVENT_TRANSCRIPT, self._on_transcript)
        event_bus.subscribe(EVENT_PLAN, self._on_plan)
        event_bus.subscribe(EVENT_TOOL_RESULT, self._on_tool_result)
        event_bus.subscribe(EVENT_ERROR, self._on_error)

    def _on_wake_activated(self, event_type: str, data: Any) -> None:
        self._conversation_active = True
        msg = str((data or {}).get("message", "Activated! Conversation active.")).strip()
        self._ui_queue.put({"type": "WAKE_ACTIVATED", "text": msg})

    def _on_state_changed(self, event_type: str, data: Any) -> None:
        new_state = str((data or {}).get("new_state", "IDLE")).upper()
        reason = str((data or {}).get("reason", "")).lower()
        if "standby" in reason or "sleep" in reason:
            self._conversation_active = False
        self._ui_queue.put({"type": "STATE", "state": new_state, "active": self._conversation_active})

    def _on_transcript(self, event_type: str, data: Any) -> None:
        cmd = str((data or {}).get("command", "")).strip()
        if cmd:
            if cmd.lower().rstrip(".!?").strip() in SLEEP_COMMANDS:
                self._conversation_active = False
            self._ui_queue.put({"type": "TRANSCRIPT", "text": cmd, "active": self._conversation_active})

    def _on_plan(self, event_type: str, data: Any) -> None:
        plan = (data or {}).get("plan") or {}
        steps = plan.get("steps") or []
        spoken = str(plan.get("spoken_response", "")).strip()
        action_names = ", ".join(s.get("action", "") for s in steps if s.get("action"))
        self._ui_queue.put({"type": "PLAN", "actions": action_names, "spoken": spoken})

    def _on_tool_result(self, event_type: str, data: Any) -> None:
        results = (data or {}).get("results") or []
        if not results:
            return
        last = results[-1].get("result") or {}
        msg = str(last.get("message", "")).strip()
        ok = bool(last.get("success", False))
        if msg:
            self._ui_queue.put({"type": "RESULT", "ok": ok, "text": msg})

    def _on_error(self, event_type: str, data: Any) -> None:
        self._ui_queue.put({"type": "ERROR", "text": str(data)})

    def _start_drag(self, event: tk.Event) -> None:
        self._drag_x = event.x
        self._drag_y = event.y

    def _do_drag(self, event: tk.Event) -> None:
        if self._root is None:
            return
        x = self._root.winfo_x() + (event.x - self._drag_x)
        y = self._root.winfo_y() + (event.y - self._drag_y)
        self._root.geometry(f"+{x}+{y}")

    def _run_tk_loop(self) -> None:
        root = tk.Tk()
        self._root = root
        root.title("VoicePilot HUD")
        root.overrideredirect(True)
        root.attributes("-topmost", True)
        try:
            root.attributes("-alpha", 0.96)
        except Exception:
            pass

        width, height = 395, 182
        screen_w = root.winfo_screenwidth()
        screen_h = root.winfo_screenheight()
        pos_x = max(20, screen_w - width - 24)
        pos_y = max(20, screen_h - height - 64)
        root.geometry(f"{width}x{height}+{pos_x}+{pos_y}")
        root.configure(bg="#0F172A")

        card = tk.Frame(
            root,
            bg="#0F172A",
            highlightbackground="#EF4444",
            highlightthickness=2,
            padx=12,
            pady=10,
        )
        card.pack(fill="both", expand=True)

        header = tk.Frame(card, bg="#0F172A")
        header.pack(fill="x")

        dot_canvas = tk.Canvas(header, width=14, height=14, bg="#0F172A", highlightthickness=0)
        dot_id = dot_canvas.create_oval(2, 2, 12, 12, fill="#EF4444", outline="")
        dot_canvas.pack(side="left", pady=2)

        title_lbl = tk.Label(
            header,
            text="VOICEPILOT",
            fg="#F8FAFC",
            bg="#0F172A",
            font=("Segoe UI", 9, "bold"),
        )
        title_lbl.pack(side="left", padx=(6, 0))

        badge_lbl = tk.Label(
            header,
            text="STANDBY",
            fg="#FEE2E2",
            bg="#991B1B",
            font=("Segoe UI", 8, "bold"),
            padx=8,
            pady=2,
        )
        badge_lbl.pack(side="right")

        you_lbl = tk.Label(
            card,
            text="Say 'Hey VoicePilot' to activate",
            fg="#FCA5A5",
            bg="#0F172A",
            font=("Segoe UI", 10, "bold"),
            anchor="w",
            justify="left",
            wraplength=365,
        )
        you_lbl.pack(fill="x", pady=(8, 4))

        bot_lbl = tk.Label(
            card,
            text="Waiting for wake word...",
            fg="#CBD5E1",
            bg="#0F172A",
            font=("Segoe UI", 9),
            anchor="w",
            justify="left",
            wraplength=365,
        )
        bot_lbl.pack(fill="x", pady=(0, 8))

        def set_red_standby(prompt_msg: str = "Say 'Hey VoicePilot' to activate") -> None:
            dot_canvas.itemconfig(dot_id, fill="#EF4444")
            badge_lbl.config(text="STANDBY", bg="#991B1B", fg="#FEE2E2")
            card.config(highlightbackground="#EF4444")
            you_lbl.config(text=prompt_msg, fg="#FCA5A5", font=("Segoe UI", 10, "bold"))
            bot_lbl.config(text="Waiting for wake word...", fg="#CBD5E1")
            stop_btn.config(text="Stop Listening", bg="#334155", state="disabled")

        def set_green_active(status_msg: str = "Activated! Conversation active — click Stop Listening when done.") -> None:
            dot_canvas.itemconfig(dot_id, fill="#22C55E")
            badge_lbl.config(text="ACTIVE & LISTENING", bg="#15803D", fg="#DCFCE7")
            card.config(highlightbackground="#22C55E")
            bot_lbl.config(text=status_msg, fg="#4ADE80")
            stop_btn.config(text="Stop Listening", bg="#DC2626", state="normal")

        def on_stop_click() -> None:
            trigger_stop_listening()
            stop_btn.config(text="Stopping...", bg="#475569", state="disabled")

        stop_btn = tk.Button(
            card,
            text="Stop Listening",
            command=on_stop_click,
            fg="#F8FAFC",
            bg="#334155",
            activebackground="#B91C1C",
            activeforeground="#FFFFFF",
            disabledforeground="#94A3B8",
            font=("Segoe UI", 9, "bold"),
            relief="flat",
            bd=0,
            padx=12,
            pady=4,
            cursor="hand2",
            state="disabled",
        )
        stop_btn.pack(fill="x")

        for widget in (card, header, title_lbl, badge_lbl):
            widget.bind("<Button-1>", self._start_drag)
            widget.bind("<B1-Motion>", self._do_drag)

        def poll_queue() -> None:
            if self.shutdown_event is not None and self.shutdown_event.is_set():
                root.destroy()
                return

            try:
                while True:
                    msg = self._ui_queue.get_nowait()
                    mtype = msg.get("type")

                    if mtype == "QUIT":
                        root.destroy()
                        return

                    elif mtype == "WAKE_ACTIVATED":
                        set_green_active(msg.get("text", "Activated! Conversation active."))
                        you_lbl.config(
                            text="Hey VoicePilot detected — ready to listen!",
                            fg="#86EFAC",
                            font=("Segoe UI", 10, "bold"),
                        )

                    elif mtype == "STATE":
                        st = msg.get("state", "IDLE")
                        is_conv = bool(msg.get("active", False))
                        if st == "IDLE" and not is_conv:
                            set_red_standby("Say 'Hey VoicePilot' to activate")
                        elif st == "LISTENING":
                            if is_conv:
                                set_green_active("Listening... click Stop Listening (or press ENTER) when done.")
                            else:
                                set_red_standby("Say 'Hey VoicePilot' to activate")
                        elif st == "TRANSCRIBING":
                            badge_lbl.config(text="HEARING...", bg="#0C4A6E", fg="#E0F2FE")
                            bot_lbl.config(text="Transcribing your speech...", fg="#38BDF8")
                            stop_btn.config(state="disabled", bg="#334155")
                        elif st == "PLANNING":
                            badge_lbl.config(text="THINKING", bg="#3B0764", fg="#F3E8FF")
                            bot_lbl.config(text="Planning action...", fg="#C084FC")
                        elif st == "EXECUTING":
                            badge_lbl.config(text="RUNNING", bg="#78350F", fg="#FEF3C7")
                            bot_lbl.config(text="Executing tool...", fg="#FBBF24")
                        elif st == "SPEAKING":
                            badge_lbl.config(text="SPEAKING", bg="#1E3A8A", fg="#DBEAFE")
                            bot_lbl.config(text="Speaking response...", fg="#60A5FA")

                    elif mtype == "TRANSCRIPT":
                        txt = msg.get("text", "")
                        if len(txt) > 95:
                            txt = txt[:92] + "..."
                        you_lbl.config(text=f"You: \"{txt}\"", fg="#F8FAFC", font=("Segoe UI", 9, "bold"))
                        if not msg.get("active", True):
                            set_red_standby("Sleeping — say 'Hey VoicePilot' to activate")

                    elif mtype == "PLAN":
                        actions = msg.get("actions", "")
                        spoken = msg.get("spoken", "")
                        if actions:
                            bot_lbl.config(text=f"Running: {actions}", fg="#FBBF24")
                        elif spoken:
                            short = spoken if len(spoken) <= 105 else spoken[:102] + "..."
                            bot_lbl.config(text=short, fg="#4ADE80")

                    elif mtype == "RESULT":
                        txt = msg.get("text", "")
                        ok = msg.get("ok", True)
                        short = txt if len(txt) <= 105 else txt[:102] + "..."
                        bot_lbl.config(text=short, fg="#4ADE80" if ok else "#F87171")

                    elif mtype == "ERROR":
                        err = msg.get("text", "System error")
                        short = err if len(err) <= 105 else err[:102] + "..."
                        bot_lbl.config(text=short, fg="#F87171")
            except queue.Empty:
                pass

            root.after(80, poll_queue)

        root.after(80, poll_queue)
        root.mainloop()