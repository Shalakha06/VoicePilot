"""
State Machine for VoicePilot.
Enforces deterministic lifecycle transitions:
IDLE -> WAKE_DETECTED -> LISTENING -> TRANSCRIBING -> PLANNING ->
AWAITING_CONFIRMATION -> EXECUTING -> SPEAKING -> IDLE.
Rejects illegal transitions and logs every change to the EventBus.
"""
import logging
import threading
from enum import Enum
from typing import Dict, Optional, Set
from agent.core.events import event_bus, EVENT_STATE_CHANGED

logger = logging.getLogger(__name__)


class AgentState(str, Enum):
    IDLE = "IDLE"
    WAKE_DETECTED = "WAKE_DETECTED"
    LISTENING = "LISTENING"
    TRANSCRIBING = "TRANSCRIBING"
    PLANNING = "PLANNING"
    AWAITING_CONFIRMATION = "AWAITING_CONFIRMATION"
    EXECUTING = "EXECUTING"
    SPEAKING = "SPEAKING"


class InvalidStateTransitionError(Exception):
    """Raised when an illegal state transition is attempted."""
    pass


# Map each state to its permissible target states
LEGAL_TRANSITIONS: Dict[AgentState, Set[AgentState]] = {
    AgentState.IDLE: {
        AgentState.WAKE_DETECTED,
        AgentState.LISTENING,
        AgentState.PLANNING,   # direct text / dry-run injection
        AgentState.IDLE,
    },
    AgentState.WAKE_DETECTED: {
        AgentState.LISTENING,
        AgentState.SPEAKING,   # audio chime / earcon notice
        AgentState.IDLE,       # false positive / timeout
    },
    AgentState.LISTENING: {
        AgentState.TRANSCRIBING,
        AgentState.IDLE,       # timeout / silence / aborted
    },
    AgentState.TRANSCRIBING: {
        AgentState.PLANNING,
        AgentState.EXECUTING,  # dictation bypass mode
        AgentState.SPEAKING,   # transcription error announcement
        AgentState.IDLE,       # empty transcript
    },
    AgentState.PLANNING: {
        AgentState.AWAITING_CONFIRMATION,
        AgentState.EXECUTING,
        AgentState.SPEAKING,   # general response / clarification / error
        AgentState.IDLE,
    },
    AgentState.AWAITING_CONFIRMATION: {
        AgentState.EXECUTING,  # user confirmed
        AgentState.SPEAKING,   # user denied or timed out
        AgentState.IDLE,
    },
    AgentState.EXECUTING: {
        AgentState.SPEAKING,   # spoken result / status
        AgentState.IDLE,       # complete without spoken response
    },
    AgentState.SPEAKING: {
        AgentState.IDLE,
        AgentState.LISTENING,  # interactive follow-up / confirmation
    },
}


class StateMachine:
    """Thread-safe lifecycle state machine for the desktop agent."""

    def __init__(self, initial_state: AgentState = AgentState.IDLE):
        self._current_state = initial_state
        self._lock = threading.RLock()

    @property
    def state(self) -> AgentState:
        """Returns the current state."""
        with self._lock:
            return self._current_state

    def transition_to(self, new_state: AgentState, reason: str = "") -> AgentState:
        """
        Attempts a transition to new_state.
        Raises InvalidStateTransitionError if illegal.
        Logs and emits an EVENT_STATE_CHANGED event on success.
        """
        with self._lock:
            old_state = self._current_state
            if new_state == old_state:
                return old_state

            allowed = LEGAL_TRANSITIONS.get(old_state, {AgentState.IDLE})
            if new_state not in allowed:
                err_msg = (
                    f"[StateMachine] Illegal transition: {old_state.value} -> {new_state.value} "
                    f"(reason: '{reason}'). Allowed targets: {[s.value for s in allowed]}"
                )
                logger.error(err_msg)
                raise InvalidStateTransitionError(err_msg)

            self._current_state = new_state
            logger.info(f"[StateMachine] {old_state.value} -> {new_state.value} ({reason})")

        # Emit outside lock
        event_bus.publish(EVENT_STATE_CHANGED, {
            "old_state": old_state.value,
            "new_state": new_state.value,
            "reason": reason
        })
        return new_state

    def reset_to_idle(self, reason: str = "forced reset") -> AgentState:
        """Always safe fallback: returns state machine cleanly to IDLE."""
        with self._lock:
            old_state = self._current_state
            self._current_state = AgentState.IDLE
            logger.info(f"[StateMachine] Reset {old_state.value} -> IDLE ({reason})")

        event_bus.publish(EVENT_STATE_CHANGED, {
            "old_state": old_state.value,
            "new_state": AgentState.IDLE.value,
            "reason": reason
        })
        return AgentState.IDLE
