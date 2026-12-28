"""Minimal event system for decoupling components."""

import logging


class EventSystem:
    """Minimal event dispatcher to decouple components from socketio/flash.

    Handlers are called synchronously. One that fails is logged and the rest are
    still called: an error in keeping score, say, must not stop the next song.
    """

    def __init__(self):
        self._handlers: dict[str, list] = {}

    def on(self, event_name: str, handler) -> None:
        """Register a handler for an event."""
        if event_name not in self._handlers:
            self._handlers[event_name] = []
        self._handlers[event_name].append(handler)

    def emit(self, event_name: str, *args, **kwargs) -> None:
        """Call all handlers registered for this event."""
        for handler in self._handlers.get(event_name, []):
            try:
                handler(*args, **kwargs)
            except Exception:
                logging.exception(f"Error handling {event_name}")
