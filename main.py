"""
VoicePilot Main Runtime Orchestrator (Direct Terminal Engine)
Bridges STT -> Brain/LLM -> Memory -> Safety -> Tool Execution -> TTS.
Supports continuous multi-turn conversation after a single 'Hey VoicePilot' wake trigger,
oral confirmation/contact enrollment inside tool execution, floating HUD overlay, and safe shutdown.
"""
import argparse
import logging
import signal
import sys
import threading
import time
import uuid
from typing import Any, Dict, List, Optional

from agent.brain.llm import LLMBrain
from agent.brain.schemas import Plan
from agent.core.audio_stream import AudioStreamManager
from agent.core.config import get_config
from agent.core.events import (
    EVENT_ERROR,
    EVENT_LATENCY,
    EVENT_PLAN,
    EVENT_STATE_CHANGED,
    EVENT_TOOL_RESULT,
    EVENT_TRANSCRIPT,
    event_bus,
)
from agent.core.state import AgentState, StateMachine
from agent.memory.context import ShortTermMemory
from agent.speech.stt import SpeechToText
from agent.speech.tts import TextToSpeech
from agent.storage.audit_db import audit_db
from agent.tools.executor import ToolExecutor
from agent.ui.overlay import VoicePilotOverlay

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
logger = logging.getLogger("VoicePilot")

EXIT_PHRASES = {"exit voicepilot", "quit voicepilot", "shut down voicepilot"}
SLEEP_PHRASES = {"go to sleep", "stop listening", "sleep voicepilot", "standby", "sleep mode"}


def print_banner(mode: str):
    if mode == "wake":
        instructions = """ [1] Say 'Hey VoicePilot' ONCE to start a continuous conversation.
 [2] Speak each command and click 'Stop Listening' on HUD (or press ENTER) when done.
 [3] Say 'go to sleep' to pause listening, or 'exit voicepilot' to quit."""
    else:
        instructions = """ [1] Speak your command clearly at your own pace.
 [2] Click 'Stop Listening' on HUD (or press ENTER) to stop recording and execute."""

    banner = f"""
============================================================
             VOICEPILOT: AUTONOMOUS DESKTOP AGENT            
============================================================
{instructions}
============================================================
"""
    print(banner)


def setup_event_logging():
    """Bridges internal events to stdout for terminal visibility."""
    def on_state_changed(event_type: str, data: Any):
        logger.info(f"[STATE] -> {data.get('new_state')}")

    def on_error(event_type: str, data: Any):
        logger.error(f"[SYSTEM ERROR] {data}")

    event_bus.subscribe(EVENT_STATE_CHANGED, on_state_changed)
    event_bus.subscribe(EVENT_ERROR, on_error)


def main():
    parser = argparse.ArgumentParser(description="VoicePilot Desktop Voice Assistant")
    parser.add_argument("--mode", choices=["ptt", "wake"], default="wake", help="Execution mode (default: wake)")
    parser.add_argument("--dashboard", action="store_true", help="Launch background web dashboard")
    parser.add_argument("--dry-run", action="store_true", help="Simulate execution without modifying OS")
    args = parser.parse_args()

    config = get_config()
    if args.dry_run:
        config.system.dry_run = True

    setup_event_logging()
    shutdown_event = threading.Event()
    hud = VoicePilotOverlay(shutdown_event=shutdown_event)
    hud.start()

    def handle_sigint(sig, frame):
        logger.info("\n[SYSTEM] Shutdown signal received. Exiting safely...")
        shutdown_event.set()

    signal.signal(signal.SIGINT, handle_sigint)

    print("[INIT] Initializing VoicePilot Subsystems...")
    tts = TextToSpeech()
    state_machine = StateMachine()

    # Non-fatal brain initialization
    try:
        brain = LLMBrain()
    except Exception as e:
        logger.warning(f"[INIT] Brain initialization warning: {e}. Defaulting to OFFLINE mode.")
        brain = LLMBrain()
        brain.mode = "offline"

    try:
        stt = SpeechToText(model_size=config.speech.stt_model_size)
        executor = ToolExecutor(
            tts=tts,
            stt=stt,
            listen_fn=lambda: stt.listen_and_transcribe(
                use_wake_word=False,
                require_wake=False,
                stop_event=shutdown_event,
            ),
        )
        memory = ShortTermMemory(max_turns=5)
    except Exception as e:
        print(f"\n[FATAL] Subsystem initialization failed: {e}")
        hud.stop()
        if hasattr(tts, "shutdown"):
            tts.shutdown()
        sys.exit(1)

    use_wake_word = args.mode == "wake"
    is_awake = False
    print_banner(args.mode)

    while not shutdown_event.is_set():
        turn_id = str(uuid.uuid4())[:8]
        user_command = ""
        plan: Optional[Plan] = None
        results: List[Dict[str, Any]] = []
        spoken_message = ""
        verdict = "SAFE"
        turn_status = "SUCCESS"
        latencies: Dict[str, float] = {}

        try:
            state_machine.transition_to(AgentState.LISTENING, reason="Awaiting user speech")
            t_listen_start = time.time()

            try:
                raw_command = stt.listen_and_transcribe(
                    use_wake_word=use_wake_word,
                    require_wake=(use_wake_word and not is_awake),
                    stop_event=shutdown_event,
                )
            except Exception as e:
                logger.error(f"[STT Error] {e}")
                state_machine.reset_to_idle(reason="STT exception")
                continue

            if shutdown_event.is_set():
                break

            if use_wake_word and not is_awake:
                is_awake = True

            state_machine.transition_to(AgentState.TRANSCRIBING, reason="Transcribing audio")
            latencies["stt_ms"] = round((time.time() - t_listen_start) * 1000, 1)

            user_command = raw_command.strip() if raw_command else ""
            if not user_command:
                print("[VoicePilot] No clear speech detected. Still listening...")
                state_machine.reset_to_idle(reason="Empty audio transcript")
                continue

            print(f"\n[USER COMMAND]: \"{user_command}\"")
            event_bus.publish(EVENT_TRANSCRIPT, {"turn_id": turn_id, "command": user_command})

            clean_cmd = user_command.lower().rstrip(".!?").strip()

            if use_wake_word and any(phrase in clean_cmd for phrase in SLEEP_PHRASES):
                is_awake = False
                state_machine.transition_to(AgentState.SPEAKING, reason="Entering wake-word standby")
                tts.speak("Going to sleep. Say Hey VoicePilot whenever you need me.")
                if hasattr(stt, "set_cooldown"):
                    stt.set_cooldown(1.2)
                state_machine.reset_to_idle(reason="Standby mode")
                continue

            if any(phrase in clean_cmd for phrase in EXIT_PHRASES):
                state_machine.transition_to(AgentState.SPEAKING, reason="User requested shutdown")
                tts.speak("Shutting down VoicePilot. Goodbye.")
                if hasattr(stt, "set_cooldown"):
                    stt.set_cooldown(1.2)
                state_machine.transition_to(AgentState.IDLE, reason="Shutdown confirmed")
                print("[SYSTEM] Session terminated by user.")
                break

            state_machine.transition_to(AgentState.PLANNING, reason="Formulating action plan")
            t_plan_start = time.time()
            context_summary = memory.get_context_summary()

            try:
                plan = brain.plan(user_command, context=context_summary)
            except Exception as e:
                logger.error(f"[Brain Error] Planning failure: {e}")
                plan = Plan(
                    thought=f"Planning error: {e}",
                    steps=[],
                    spoken_response="I encountered an issue processing that instruction."
                )
                turn_status = "FAILED"

            latencies["plan_ms"] = round((time.time() - t_plan_start) * 1000, 1)
            event_bus.publish(EVENT_PLAN, {"turn_id": turn_id, "plan": plan.model_dump()})
            print(f"[REASONING]: {plan.thought}")

            if plan.steps:
                state_machine.transition_to(AgentState.EXECUTING, reason="Executing plan steps")
                t_exec_start = time.time()
                print(f"[EXECUTOR] Executing {len(plan.steps)} planned step(s)...")

                results = executor.execute_plan(plan)
                latencies["exec_ms"] = round((time.time() - t_exec_start) * 1000, 1)
                event_bus.publish(EVENT_TOOL_RESULT, {"turn_id": turn_id, "results": results})

                for idx, item in enumerate(results, start=1):
                    ok = item["result"].get("success", False)
                    status_text = "OK" if ok else "FAILED"
                    print(f"  Step {idx} [{item['action']}]: {status_text} - {item['result'].get('message', '')}")
                    if not ok:
                        turn_status = "FAILED"
                        if "BLOCKED" in str(item["result"].get("status", "")) or "[SAFETY BLOCKED]" in str(item["result"].get("message", "")):
                            verdict = "BLOCKED"

            failed_items = [r for r in results if not r["result"].get("success", False)]
            if failed_items:
                first_failure = failed_items[0]["result"].get("message", "A planned step failed.")
                spoken_message = f"Notice: {first_failure}"
            elif plan.spoken_response:
                spoken_message = plan.spoken_response

            if spoken_message:
                state_machine.transition_to(AgentState.SPEAKING, reason="Speaking turn feedback")
                t_tts_start = time.time()
                print(f"[VOICEPILOT]: \"{spoken_message}\"")
                tts.speak(spoken_message)
                latencies["tts_ms"] = round((time.time() - t_tts_start) * 1000, 1)
                if hasattr(stt, "set_cooldown"):
                    stt.set_cooldown(1.2)

            latencies["total_ms"] = round(sum(latencies.values()), 1)
            event_bus.publish(EVENT_LATENCY, {"turn_id": turn_id, "latencies": latencies})

        except KeyboardInterrupt:
            print("\n[SYSTEM] Manual interrupt caught. Exiting safely.")
            state_machine.reset_to_idle(reason="KeyboardInterrupt")
            tts.speak("Session interrupted. Exiting.")
            break
        except Exception as e:
            logger.error(f"[ERROR] Runtime anomaly: {e}", exc_info=True)
            turn_status = "FAILED"
            spoken_message = "An error occurred while processing that request."
            try:
                state_machine.reset_to_idle(reason="Runtime anomaly")
                tts.speak(spoken_message)
                if hasattr(stt, "set_cooldown"):
                    stt.set_cooldown(1.2)
            except Exception:
                pass
        finally:
            state_machine.reset_to_idle(reason="Turn completed")

            if user_command:
                try:
                    memory.record_turn(
                        user_command=user_command,
                        thought=plan.thought if plan else "Turn terminated.",
                        steps=[s.model_dump() for s in plan.steps] if plan else [],
                        spoken=spoken_message
                    )
                except Exception as e:
                    logger.warning(f"[Memory] Failed to record turn: {e}")

                try:
                    audit_db.log_turn(
                        turn_id=turn_id,
                        user_command=user_command,
                        thought=plan.thought if plan else "",
                        spoken_response=spoken_message,
                        plan_json=plan.model_dump() if plan else {},
                        safety_verdict=verdict,
                        execution_results=results,
                        stage_latencies=latencies,
                        online_mode=(getattr(brain, "mode", "online") == "online"),
                        status=turn_status
                    )
                except Exception as e:
                    logger.warning(f"[AuditDB] Failed to persist audit log: {e}")

    # Clean shutdown
    hud.stop()
    if hasattr(tts, "shutdown"):
        tts.shutdown()
    try:
        AudioStreamManager.get_instance().stop()
    except Exception:
        pass
    logger.info("[SYSTEM] Clean shutdown completed.")


if __name__ == "__main__":
    main()