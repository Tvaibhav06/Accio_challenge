from __future__ import annotations

import asyncio
import datetime as dt
import json
import uuid
from collections import deque
from dataclasses import dataclass
from typing import Any

import asyncpg
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker


@dataclass(frozen=True)
class SseEvent:
    id: int
    event: str
    tenant_id: uuid.UUID
    data: dict[str, Any]


class TenantEventBus:
    """
    Per-tenant async SSE event bus with bounded history for Last-Event-ID replay
    and optional PostgreSQL LISTEN/NOTIFY cross-process replication (`ops_events` channel).
    """

    def __init__(
        self,
        *,
        max_history_per_tenant: int = 200,
        session_factory: async_sessionmaker[AsyncSession] | None = None,
    ) -> None:
        self._seq = 0
        self._max_history = max_history_per_tenant
        self._session_factory = session_factory
        self._instance_id = uuid.uuid4().hex[:12]
        self._subscribers: dict[uuid.UUID, set[asyncio.Queue[SseEvent]]] = {}
        self._history: dict[uuid.UUID, deque[SseEvent]] = {}
        self._bg_tasks: set[asyncio.Task[Any]] = set()
        self._listener_task: asyncio.Task[Any] | None = None
        self._listener_stop: asyncio.Event | None = None

    def set_session_factory(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    def _publish_local(
        self, tenant_id: uuid.UUID, event_type: str, data: dict[str, Any]
    ) -> SseEvent:
        self._seq += 1
        ev = SseEvent(
            id=self._seq,
            event=event_type,
            tenant_id=tenant_id,
            data=data,
        )
        hist = self._history.setdefault(tenant_id, deque(maxlen=self._max_history))
        hist.append(ev)
        for q in list(self._subscribers.get(tenant_id, ())):
            try:
                q.put_nowait(ev)
            except asyncio.QueueFull:
                pass
        return ev

    async def _pg_notify(self, envelope: dict[str, Any]) -> None:
        if self._session_factory is None:
            return
        try:
            raw = json.dumps(envelope, default=str)
            async with self._session_factory() as session:
                await session.execute(
                    text("SELECT pg_notify('ops_events', :payload)"),
                    {"payload": raw},
                )
                await session.commit()
        except Exception:
            pass

    def publish(self, tenant_id: uuid.UUID, event_type: str, payload: dict[str, Any]) -> SseEvent:
        data = {
            "event": event_type,
            "timestamp": dt.datetime.now(dt.timezone.utc).isoformat(),
            **payload,
        }
        ev = self._publish_local(tenant_id, event_type, data)
        if self._session_factory is not None:
            try:
                loop = asyncio.get_running_loop()
                envelope = {
                    "origin": self._instance_id,
                    "tenant_id": str(tenant_id),
                    "event": event_type,
                    "data": data,
                }
                t = loop.create_task(self._pg_notify(envelope))
                self._bg_tasks.add(t)
                t.add_done_callback(self._bg_tasks.discard)
            except RuntimeError:
                pass
        return ev

    async def apublish(
        self, tenant_id: uuid.UUID, event_type: str, payload: dict[str, Any]
    ) -> SseEvent:
        data = {
            "event": event_type,
            "timestamp": dt.datetime.now(dt.timezone.utc).isoformat(),
            **payload,
        }
        ev = self._publish_local(tenant_id, event_type, data)
        await self._pg_notify(
            {
                "origin": self._instance_id,
                "tenant_id": str(tenant_id),
                "event": event_type,
                "data": data,
            }
        )
        return ev

    async def start_pg_listener(self, database_url: str) -> None:
        if self._listener_task is not None and not self._listener_task.done():
            return
        self._listener_stop = asyncio.Event()
        dsn = database_url.strip()
        if dsn.startswith("postgresql+asyncpg://"):
            dsn = "postgresql://" + dsn[len("postgresql+asyncpg://") :]
        elif dsn.startswith("postgres://"):
            dsn = "postgresql://" + dsn[len("postgres://") :]

        async def _listen_loop() -> None:
            assert self._listener_stop is not None
            while not self._listener_stop.is_set():
                conn: asyncpg.Connection | None = None
                try:
                    conn = await asyncpg.connect(dsn, timeout=5.0)

                    def _cb(_conn: Any, _pid: int, _channel: str, payload_str: str) -> None:
                        try:
                            msg = json.loads(payload_str)
                            if msg.get("origin") == self._instance_id:
                                return
                            t_id = uuid.UUID(str(msg["tenant_id"]))
                            ev_type = str(msg["event"])
                            data = dict(msg.get("data") or {})
                            self._publish_local(t_id, ev_type, data)
                        except Exception:
                            pass

                    await conn.add_listener("ops_events", _cb)
                    while not self._listener_stop.is_set():
                        await asyncio.sleep(0.5)
                except asyncio.CancelledError:
                    break
                except Exception:
                    await asyncio.sleep(1.0)
                finally:
                    if conn is not None:
                        try:
                            await conn.close()
                        except Exception:
                            pass

        self._listener_task = asyncio.create_task(_listen_loop())

    async def stop_pg_listener(self) -> None:
        if self._listener_stop is not None:
            self._listener_stop.set()
        if self._listener_task is not None:
            self._listener_task.cancel()
            try:
                await self._listener_task
            except (asyncio.CancelledError, Exception):
                pass
            self._listener_task = None
        for t in list(self._bg_tasks):
            t.cancel()
        self._bg_tasks.clear()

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
