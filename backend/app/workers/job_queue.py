from __future__ import annotations

import datetime as dt
import uuid
from typing import Sequence

from sqlalchemy import and_, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models.tables import ScheduledJob


class JobQueueService:
    """
    PostgreSQL-backed persistent job queue with `FOR UPDATE SKIP LOCKED` leasing.
    Survives process restarts and allows atomic cancellation upon human takeover or STOP.
    """

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    async def enqueue(
        self,
        *,
        tenant_id: uuid.UUID,
        job_type: str,
        run_at: dt.datetime | None = None,
        conversation_id: uuid.UUID | None = None,
        target_ref: uuid.UUID | None = None,
    ) -> ScheduledJob:
        due = run_at or dt.datetime.now(dt.timezone.utc)
        async with self._session_factory() as session:
            async with session.begin():
                job = ScheduledJob(
                    tenant_id=tenant_id,
                    job_type=job_type,
                    conversation_id=conversation_id,
                    target_ref=target_ref,
                    run_at=due,
                    status="pending",
                )
                session.add(job)
                await session.flush()
                return job

    async def lease_due_jobs(
        self,
        *,
        worker_id: str,
        limit: int = 10,
        lease_seconds: int = 60,
        job_types: Sequence[str] | None = None,
    ) -> list[ScheduledJob]:
        now = dt.datetime.now(dt.timezone.utc)
        lease_until = now + dt.timedelta(seconds=lease_seconds)

        async with self._session_factory() as session:
            async with session.begin():
                stmt = (
                    select(ScheduledJob)
                    .where(
                        or_(
                            and_(ScheduledJob.status == "pending", ScheduledJob.run_at <= now),
                            and_(
                                ScheduledJob.status == "leased",
                                ScheduledJob.locked_until.is_not(None),
                                ScheduledJob.locked_until <= now,
                            ),
                        )
                    )
                    .order_by(ScheduledJob.run_at.asc())
                    .with_for_update(skip_locked=True)
                    .limit(limit)
                )
                if job_types:
                    stmt = stmt.where(ScheduledJob.job_type.in_(list(job_types)))

                jobs = list((await session.execute(stmt)).scalars().all())
                for job in jobs:
                    job.status = "leased"
                    job.worker_id = worker_id
                    job.locked_until = lease_until
                    job.attempts += 1
                await session.flush()
                return jobs

    async def mark_completed(self, job_id: uuid.UUID) -> None:
        async with self._session_factory() as session:
            async with session.begin():
                await session.execute(
                    update(ScheduledJob)
                    .where(ScheduledJob.id == job_id)
                    .values(status="completed", locked_until=None)
                )

    async def mark_retry_or_failed(
        self,
        job_id: uuid.UUID,
        *,
        retry_delay_seconds: float | None = None,
        max_attempts: int = 5,
    ) -> str:
        now = dt.datetime.now(dt.timezone.utc)
        async with self._session_factory() as session:
            async with session.begin():
                job = (
                    await session.execute(
                        select(ScheduledJob).where(ScheduledJob.id == job_id).with_for_update()
                    )
                ).scalar_one_or_none()
                if job is None:
                    return "missing"
                if retry_delay_seconds is not None and job.attempts < max_attempts:
                    job.status = "pending"
                    job.run_at = now + dt.timedelta(seconds=retry_delay_seconds)
                    job.locked_until = None
                    job.worker_id = None
                    return "pending"
                job.status = "failed"
                job.locked_until = None
                return "failed"

    async def cancel_for_conversation(self, conversation_id: uuid.UUID) -> int:
        async with self._session_factory() as session:
            async with session.begin():
                res = await session.execute(
                    update(ScheduledJob)
                    .where(
                        ScheduledJob.conversation_id == conversation_id,
                        ScheduledJob.status.in_(["pending", "leased"]),
                    )
                    .values(status="cancelled", locked_until=None)
                )
                return int(res.rowcount or 0)
