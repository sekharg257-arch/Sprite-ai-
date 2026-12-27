from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator
from typing import Any

from sprite_core.models import ActivityTag, OrbState, SpriteEvent
from sprite_core.policy import redact_mapping


class EventBus:
    """Bounded asyncio fan-out event bus pushing immutable SpriteEvent frames."""

    def __init__(self, max_queue_size: int = 128) -> None:
        self._max_queue_size = max_queue_size
        self._subscribers: set[asyncio.Queue[SpriteEvent]] = set()
        self._history: list[SpriteEvent] = []
        self._max_history = 200

    async def publish(
        self,
        event_type: str,
        orb_state: OrbState,
        payload: dict[str, Any] | None = None,
        *,
        activity: ActivityTag = ActivityTag.NONE,
    ) -> SpriteEvent:
        safe_payload = redact_mapping(dict(payload or {}))
        event = SpriteEvent(
            event_id=uuid.uuid4().hex[:12],
            event_type=event_type,
            orb_state=orb_state,
            activity=activity,
            payload=safe_payload,
        )
        self._history.append(event)
        if len(self._history) > self._max_history:
            self._history = self._history[-self._max_history :]
        for q in list(self._subscribers):
            if q.full():
                try:
                    q.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            try:
                q.put_nowait(event)
            except asyncio.QueueFull:
                continue
        return event

    def subscribe(self) -> asyncio.Queue[SpriteEvent]:
        q: asyncio.Queue[SpriteEvent] = asyncio.Queue(maxsize=self._max_queue_size)
        self._subscribers.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue[SpriteEvent]) -> None:
        self._subscribers.discard(q)

    async def stream(self) -> AsyncIterator[SpriteEvent]:
        q = self.subscribe()
        try:
            while True:
                yield await q.get()
        finally:
            self.unsubscribe(q)

    def recent(self, limit: int = 50) -> list[SpriteEvent]:
        return list(self._history[-max(1, limit) :])
