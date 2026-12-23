from __future__ import annotations

import asyncio
import datetime as dt
import json
import uuid
from collections import deque
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class SseEvent:
    id: int
    event: str
    tenant_id: uuid.UUID
    data: dict[str, Any]


class TenantEventBus:
    """
    Lightweight per-tenant async SSE event bus with bounded history for Last-Event-ID replay.
    """

    def __init__(self, max_history_per_tenant: int = 200) -> None:
        self._seq = 0
        self._max_history = max_history_per_tenant
        self._subscribers: dict[uuid.UUID, set[asyncio.Queue[SseEvent]]] = {}
        self._history: dict[uuid.UUID, deque[SseEvent]] = {}

    def publish(self, tenant_id: uuid.UUID, event_type: str, payload: dict[str, Any]) -> SseEvent:
        self._seq += 1
        ev = SseEvent(
            id=self._seq,
            event=event_type,
            tenant_id=tenant_id,
            data={
                "event": event_type,
                "timestamp": dt.datetime.now(dt.timezone.utc).isoformat(),
                **payload,
            },
        )
        hist = self._history.setdefault(tenant_id, deque(maxlen=self._max_history))
        hist.append(ev)
        for q in list(self._subscribers.get(tenant_id, ())):
            try:
                q.put_nowait(ev)
            except asyncio.QueueFull:
                pass
        return ev

    def subscribe(self, tenant_id: uuid.UUID, *, last_event_id: int | None = None) -> asyncio.Queue[SseEvent]:
        q: asyncio.Queue[SseEvent] = asyncio.Queue(maxsize=100)
        self._subscribers.setdefault(tenant_id, set()).add(q)
        if last_event_id is not None:
            for ev in self._history.get(tenant_id, ()):
                if ev.id > last_event_id:
                    try:
                        q.put_nowait(ev)
                    except asyncio.QueueFull:
                        break
        return q

    def unsubscribe(self, tenant_id: uuid.UUID, q: asyncio.Queue[SseEvent]) -> None:
        subs = self._subscribers.get(tenant_id)
        if subs:
            subs.discard(q)
            if not subs:
                self._subscribers.pop(tenant_id, None)

    @staticmethod
    def format_sse(ev: SseEvent) -> str:
        return f"id: {ev.id}\nevent: {ev.event}\ndata: {json.dumps(ev.data, default=str)}\n\n"
