"""
Thread-safe Publish/Subscribe Event Bus for VoicePilot.
Enables decoupled communication across audio, LLM, safety, tools, UI, and storage.
"""
import logging
import threading
from typing import Any, Callable, Dict, List, Optional, Set

logger = logging.getLogger(__name__)

# Standard Event Types
EVENT_STATE_CHANGED = "state_changed"
EVENT_TRANSCRIPT = "transcript"
EVENT_PLAN = "plan"
EVENT_SAFETY_DECISION = "safety_decision"
EVENT_TOOL_RESULT = "tool_result"
EVENT_LATENCY = "latency"
EVENT_ERROR = "error"

KNOWN_EVENTS: Set[str] = {
    EVENT_STATE_CHANGED,
    EVENT_TRANSCRIPT,
    EVENT_PLAN,
    EVENT_SAFETY_DECISION,
    EVENT_TOOL_RESULT,
    EVENT_LATENCY,
    EVENT_ERROR,
}


class EventBus:
    """Thread-safe publish/subscribe event dispatcher."""

    def __init__(self):
        self._subscribers: Dict[str, List[Callable[[str, Any], None]]] = {}
        self._lock = threading.RLock()

    def subscribe(self, event_type: str, callback: Callable[[str, Any], None]) -> Callable[[], None]:
        """
        Subscribe a callback to an event type (or '*' for all events).
        Returns an unsubscribe callable for convenient cleanup.
        """
        with self._lock:
            if event_type not in self._subscribers:
                self._subscribers[event_type] = []
            if callback not in self._subscribers[event_type]:
                self._subscribers[event_type].append(callback)

        def unsubscribe():
            self.unsubscribe(event_type, callback)

        return unsubscribe

    def unsubscribe(self, event_type: str, callback: Callable[[str, Any], None]) -> None:
        """Unsubscribe a callback from an event type."""
        with self._lock:
            if event_type in self._subscribers and callback in self._subscribers[event_type]:
                self._subscribers[event_type].remove(callback)

    def publish(self, event_type: str, data: Any = None) -> None:
        """
        Publish an event to all registered subscribers.
        Subscriber exceptions are caught and logged so publisher execution is uninterrupted.
        """
        with self._lock:
            listeners = list(self._subscribers.get(event_type, []))
            all_listeners = list(self._subscribers.get("*", []))

        # Call specific subscribers
        for callback in listeners:
            try:
                callback(event_type, data)
            except Exception as e:
                logger.error(f"[EventBus] Error in subscriber {callback} for event '{event_type}': {e}", exc_info=True)

        # Call wildcard subscribers
        for callback in all_listeners:
            try:
                callback(event_type, data)
            except Exception as e:
                logger.error(f"[EventBus] Error in wildcard subscriber {callback} for event '{event_type}': {e}", exc_info=True)

    def clear(self) -> None:
        """Clear all subscribers."""
        with self._lock:
            self._subscribers.clear()


# Default global instance
event_bus = EventBus()
