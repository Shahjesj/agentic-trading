"""Message bus + agent base classes.

This is what makes the system multi-agent rather than a set of functions:
agents never call each other directly. They publish events to the bus and
subscribe to the event types they care about. Every event is timestamped and
kept in the activity log, so the whole decision chain is visible:

    news event -> analyst signal -> risk verdict -> trader execution
"""
from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone


@dataclass
class Event:
    type: str
    sender: str
    payload: dict = field(default_factory=dict)
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:8])
    timestamp: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    epoch: float = field(default_factory=time.time)


class MessageBus:
    def __init__(self):
        self._subscribers: dict[str, list] = {}
        self.log: list[Event] = []
        self._all_handlers: list = []

    def subscribe(self, event_type: str, handler) -> None:
        self._subscribers.setdefault(event_type, []).append(handler)

    def subscribe_all(self, handler) -> None:
        self._all_handlers.append(handler)

    def publish(self, event: Event) -> Event:
        self.log.append(event)
        for handler in self._subscribers.get(event.type, []):
            handler(event)
        for handler in self._all_handlers:
            handler(event)
        return event

    def recent(self, n: int = 100) -> list[Event]:
        return self.log[-n:]

    def by_type(self, event_type: str) -> list[Event]:
        return [e for e in self.log if e.type == event_type]

    def clear(self) -> None:
        self.log.clear()


class Agent:
    """Base class for every agent in the system."""

    name = "agent"

    def __init__(self, bus: MessageBus):
        self.bus = bus
        self.inbox: list[Event] = []
        bus.subscribe_all(self._receive)

    def _receive(self, event: Event) -> None:
        if event.sender != self.name:
            self.inbox.append(event)

    def send(self, event_type: str, payload: dict | None = None) -> Event:
        return self.bus.publish(Event(type=event_type, sender=self.name, payload=payload or {}))

    def say(self, message: str, event_type: str = "agent_message", **extra) -> Event:
        """Log a human-readable line to the activity feed."""
        return self.send(event_type, {"message": message, **extra})
