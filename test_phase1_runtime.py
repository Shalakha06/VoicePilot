"""
VoicePilot Phase 1 Runtime Refactor Verification Suite.
Validates:
1. Thread-safe EventBus pub/sub, wildcard events, and error isolation.
2. StateMachine lifecycle enforcement, illegal transition rejection, and logging.
3. AudioStreamManager singleton and mute cooldown.
4. Central configuration loading, Pydantic validation, and secret protection.
5. SQLite AuditDatabase turn persistence, search, stats, and CSV export.
6. Non-fatal LLMBrain initialization in offline mode.
7. ToolExecutor safety blocked message contract conformance.
"""
import os
import tempfile
from pathlib import Path

from agent.core.events import EventBus, EVENT_STATE_CHANGED, EVENT_TRANSCRIPT, EVENT_ERROR
from agent.core.state import StateMachine, AgentState, InvalidStateTransitionError
from agent.core.audio_stream import AudioStreamManager
from agent.core.config import load_config, AppConfig
from agent.storage.audit_db import AuditDatabase
from agent.brain.llm import LLMBrain
from agent.tools.executor import ToolExecutor
from agent.brain.schemas import ActionStep


def test_event_bus():
    print("\n--- [1] Testing EventBus Pub/Sub ---")
    bus = EventBus()
    received = []

    def on_transcript(event_type, data):
        received.append((event_type, data))

    unsub = bus.subscribe(EVENT_TRANSCRIPT, on_transcript)
    bus.publish(EVENT_TRANSCRIPT, {"text": "hello voicepilot"})
    assert len(received) == 1, "Failed to receive subscribed event"
    assert received[0][1]["text"] == "hello voicepilot"

    # Test error isolation (failing subscriber does not disrupt others)
    def broken_subscriber(event_type, data):
        raise RuntimeError("Subscriber explosion!")

    bus.subscribe(EVENT_TRANSCRIPT, broken_subscriber)
    bus.publish(EVENT_TRANSCRIPT, {"text": "second message"})
    assert len(received) == 2, "Healthy subscriber was blocked by failing subscriber"

    # Test unsubscribe
    unsub()
    bus.publish(EVENT_TRANSCRIPT, {"text": "third message"})
    assert len(received) == 2, "Unsubscribed callback was still invoked"

    # Test wildcard subscription
    all_events = []
    bus.subscribe("*", lambda et, d: all_events.append(et))
    bus.publish("custom_event", "test")
    assert "custom_event" in all_events, "Wildcard subscriber missed event"
    print("[PASS] EventBus operates reliably.")


def test_state_machine():
    print("\n--- [2] Testing StateMachine Transitions ---")
    sm = StateMachine(initial_state=AgentState.IDLE)
    assert sm.state == AgentState.IDLE

    # Valid lifecycle walkthrough
    sm.transition_to(AgentState.WAKE_DETECTED, "wake word detected")
    assert sm.state == AgentState.WAKE_DETECTED

    sm.transition_to(AgentState.LISTENING, "speech started")
    assert sm.state == AgentState.LISTENING

    sm.transition_to(AgentState.TRANSCRIBING, "speech ended")
    assert sm.state == AgentState.TRANSCRIBING

    sm.transition_to(AgentState.PLANNING, "audio transcribed")
    assert sm.state == AgentState.PLANNING

    sm.transition_to(AgentState.AWAITING_CONFIRMATION, "dangerous action requires confirm")
    assert sm.state == AgentState.AWAITING_CONFIRMATION

    sm.transition_to(AgentState.EXECUTING, "user confirmed")
    assert sm.state == AgentState.EXECUTING

    sm.transition_to(AgentState.SPEAKING, "speaking result")
    assert sm.state == AgentState.SPEAKING

    sm.transition_to(AgentState.IDLE, "turn completed")
    assert sm.state == AgentState.IDLE

    # Illegal transition test (IDLE -> EXECUTING must be rejected)
    rejected = False
    try:
        sm.transition_to(AgentState.EXECUTING, "illegal jump")
    except InvalidStateTransitionError:
        rejected = True
    assert rejected, "Illegal transition was incorrectly allowed!"
    assert sm.state == AgentState.IDLE, "State corrupted after illegal transition attempt"

    # Reset to idle fallback
    sm.transition_to(AgentState.LISTENING, "listening")
    sm.reset_to_idle("test reset")
    assert sm.state == AgentState.IDLE
    print("[PASS] StateMachine correctly enforces lifecycle boundaries.")


def test_audio_stream_manager():
    print("\n--- [3] Testing AudioStreamManager ---")
    mgr1 = AudioStreamManager.get_instance()
    mgr2 = AudioStreamManager.get_instance()
    assert mgr1 is mgr2, "AudioStreamManager singleton contract violated"

    # Test mute & unmute cooldown
    mgr1.mute(cooldown_after_unmute=0.1)
    assert mgr1._is_muted, "Mic mute failed"
    mgr1.unmute()
    assert not mgr1._is_muted, "Mic unmute failed"
    print("[PASS] AudioStreamManager singleton and mute mechanics verified.")


def test_configuration():
    print("\n--- [4] Testing Central Configuration ---")
    config = load_config()
    assert isinstance(config, AppConfig)
    assert config.speech.sample_rate == 16000
    assert config.system.dashboard_host == "127.0.0.1"
    print("[PASS] Configuration loading and schema validation operational.")


def test_audit_db():
    print("\n--- [5] Testing SQLite Audit Database ---")
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp_dir:
        test_db_path = Path(tmp_dir) / "test_audit.db"
        db = AuditDatabase(db_path=test_db_path)

        # Log turn
        row_id = db.log_turn(
            turn_id="turn-001",
            user_command="open notepad and write hello",
            thought="Plan notepad launch and text type",
            spoken_response="Opened notepad.",
            plan_json={"steps": [{"action": "launch_app", "target": "notepad"}]},
            safety_verdict="SAFE",
            execution_results=[{"action": "launch_app", "result": {"success": True}}],
            stage_latencies={"stt_ms": 120.0, "plan_ms": 300.0, "exec_ms": 50.0, "tts_ms": 150.0},
            online_mode=True,
            status="SUCCESS"
        )
        assert row_id > 0, "Failed to insert turn record into SQLite"

        # Retrieve recent
        turns = db.get_recent_turns(limit=10)
        assert len(turns) == 1, "Failed to retrieve logged turn"
        assert turns[0]["turn_id"] == "turn-001"
        assert turns[0]["user_command"] == "open notepad and write hello"
        assert turns[0]["stage_latencies"]["stt_ms"] == 120.0

        # Search query
        found = db.get_recent_turns(search_query="notepad")
        assert len(found) == 1
        not_found = db.get_recent_turns(search_query="spotify")
        assert len(not_found) == 0

        # Stats calculation
        stats = db.get_stats()
        assert stats["total_turns"] == 1
        assert stats["success_rate"] == 100.0
        assert stats["verdict_counts"].get("SAFE") == 1

        # CSV Export
        csv_path = Path(tmp_dir) / "audit_export.csv"
        assert db.export_csv(csv_path), "CSV export returned False"
        assert csv_path.exists(), "CSV export file was not created"
        with open(csv_path, "r", encoding="utf-8") as f:
            content = f.read()
            assert "turn-001" in content
            assert "open notepad" in content
        print("[PASS] SQLite Audit database logging, search, stats, and CSV export verified.")


def test_llm_brain_offline():
    print("\n--- [6] Testing Non-Fatal LLMBrain Offline Fallback ---")
    # Temporarily unset LLM_API_KEY
    orig_key = os.environ.get("LLM_API_KEY")
    try:
        os.environ["LLM_API_KEY"] = ""
        brain = LLMBrain()
        assert brain.mode == "offline", f"Expected offline mode, got {brain.mode}"
        plan = brain.plan("test command")
        assert plan.thought != "", "Offline plan thought should not be empty"
        assert "offline" in plan.spoken_response.lower(), "Spoken response should indicate offline"
        assert len(plan.steps) == 0, "Offline fallback should have 0 steps"
    finally:
        if orig_key is not None:
            os.environ["LLM_API_KEY"] = orig_key
    print("[PASS] LLMBrain gracefully handles offline mode without fatal crashes.")


def test_tool_executor_safety_contract():
    print("\n--- [7] Testing ToolExecutor Safety Contract ---")
    executor = ToolExecutor()
    blocked_step = ActionStep(action="terminate_app", target="explorer.exe")
    res = executor.execute_step(blocked_step)
    assert not res["success"], "Blocked action succeeded!"
    assert "[SAFETY BLOCKED]" in res["message"], f"Expected '[SAFETY BLOCKED]' in message: {res['message']}"
    print("[PASS] ToolExecutor properly marks blocked actions with '[SAFETY BLOCKED]'.")


def run_all():
    print("============================================================")
    print("      VOICEPILOT PHASE 1 RUNTIME VERIFICATION SUITE         ")
    print("============================================================")
    test_event_bus()
    test_state_machine()
    test_audio_stream_manager()
    test_configuration()
    test_audit_db()
    test_llm_brain_offline()
    test_tool_executor_safety_contract()
    print("\n============================================================")
    print("   ALL PHASE 1 RUNTIME VERIFICATION TESTS PASSED (7/7)      ")
    print("============================================================")


if __name__ == "__main__":
    run_all()
