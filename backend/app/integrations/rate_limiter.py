from __future__ import annotations

import asyncio
import datetime as dt
import random
import time
import uuid
from dataclasses import dataclass
from typing import Literal

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.logging import get_logger
from app.models.tables import TenantCredential

PriorityLane = Literal["high", "low"]

logger = get_logger("rate_limiter")


class RateLimitBudgetExceededError(Exception):
    """Raised when waiting for a rate-limit slot or Retry-After exceeds sync budget."""


@dataclass(frozen=True)
class RateLimitSnapshot:
    window_started_at: dt.datetime | None
    high_used: int
    low_used: int
    ceiling: int
    high_reserve: int
    low_max: int
    retry_after_until: dt.datetime | None


class SharedPostgresRateLimiter:
    """
    PostgreSQL-backed cross-process per-credential rate limiter.

    Web (FastAPI) and Worker processes coordinate every TMS HTTP call atomically via
    short `SELECT ... FOR UPDATE` transactions on `tenant_credentials` using PostgreSQL's
    `clock_timestamp()`. Database transactions are NEVER held open across network calls.
    """

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        rpm_ceiling: int = 25,
        high_priority_reserve: int = 10,
        low_priority_max: int = 15,
        window_seconds: float = 60.0,
    ) -> None:
        if rpm_ceiling > 30:
            raise ValueError("TMS hard limit is 30 RPM; operating ceiling cannot exceed 30.")
        self._session_factory = session_factory
        self.rpm_ceiling = rpm_ceiling
        self.high_priority_reserve = min(high_priority_reserve, rpm_ceiling)
        self.low_priority_max = min(low_priority_max, max(0, rpm_ceiling - self.high_priority_reserve))
        self.window_seconds = window_seconds

    async def acquire(
        self,
        credential_id: uuid.UUID,
        *,
        priority: PriorityLane = "high",
        max_wait_seconds: float = 20.0,
    ) -> RateLimitSnapshot:
        """
        Acquire 1 request slot for `credential_id` under `high` or `low` priority.
        Raises `RateLimitBudgetExceededError` if `max_wait_seconds` would be exceeded.
        """
        deadline = time.monotonic() + max_wait_seconds

        while True:
            wait_seconds: float = 0.0
            snapshot: RateLimitSnapshot | None = None

            async with self._session_factory() as session:
                async with session.begin():
                    db_now_res = await session.execute(text("SELECT clock_timestamp()"))
                    db_now: dt.datetime = db_now_res.scalar_one()

                    cred_res = await session.execute(
                        select(TenantCredential)
                        .where(TenantCredential.id == credential_id)
                        .with_for_update()
                    )
                    cred = cred_res.scalar_one_or_none()
                    if cred is None:
                        raise ValueError(f"Unknown tenant credential id={credential_id}")

                    # 1. Honor shared cross-process Retry-After cooldown
                    if cred.retry_after_until is not None and db_now < cred.retry_after_until:
                        wait_seconds = (cred.retry_after_until - db_now).total_seconds() + random.uniform(0.05, 0.2)
                    else:
                        if cred.retry_after_until is not None and db_now >= cred.retry_after_until:
                            cred.retry_after_until = None

                        # 2. Roll over 60s window atomically if expired
                        if (
                            cred.rpm_window_started_at is None
                            or (db_now - cred.rpm_window_started_at).total_seconds() >= self.window_seconds
                        ):
                            cred.rpm_window_started_at = db_now
                            cred.rpm_high_used = 0
                            cred.rpm_low_used = 0

                        total_used = cred.rpm_high_used + cred.rpm_low_used
                        allowed = False
                        if priority == "high":
                            allowed = total_used < self.rpm_ceiling
                            if allowed:
                                cred.rpm_high_used += 1
                        else:
                            low_budget_cap = min(
                                self.low_priority_max,
                                self.rpm_ceiling - self.high_priority_reserve,
                            )
                            allowed = cred.rpm_low_used < low_budget_cap and (total_used + 1) <= low_budget_cap
                            if allowed:
                                cred.rpm_low_used += 1

                        if allowed:
                            snapshot = RateLimitSnapshot(
                                window_started_at=cred.rpm_window_started_at,
                                high_used=cred.rpm_high_used,
                                low_used=cred.rpm_low_used,
                                ceiling=self.rpm_ceiling,
                                high_reserve=self.high_priority_reserve,
                                low_max=self.low_priority_max,
                                retry_after_until=cred.retry_after_until,
                            )
                        else:
                            elapsed = (db_now - cred.rpm_window_started_at).total_seconds()
                            wait_seconds = max(0.05, self.window_seconds - elapsed) + random.uniform(0.05, 0.25)

            if snapshot is not None:
                return snapshot

            remaining = deadline - time.monotonic()
            if remaining <= 0 or wait_seconds > remaining:
                logger.warning(
                    "tms_rate_limit_budget_exhausted",
                    credential_id=str(credential_id),
                    priority=priority,
                    needed_wait_s=round(wait_seconds, 2),
                    remaining_budget_s=round(max(0.0, remaining), 2),
                )
                raise RateLimitBudgetExceededError(
                    f"Rate-limit cooldown/window wait ({wait_seconds:.2f}s) exceeds remaining budget ({max(0.0, remaining):.2f}s)."
                )
            await asyncio.sleep(wait_seconds)

    async def record_retry_after(
        self,
        credential_id: uuid.UUID,
        retry_after_seconds: float,
    ) -> dt.datetime:
        """Persist HTTP 429 Retry-After cooldown across all processes sharing this credential."""
        clamped = max(0.5, min(float(retry_after_seconds), 120.0)) + random.uniform(0.1, 0.4)
        async with self._session_factory() as session:
            async with session.begin():
                db_now = (await session.execute(text("SELECT clock_timestamp()"))).scalar_one()
                target = db_now + dt.timedelta(seconds=clamped)
                cred = (
                    await session.execute(
                        select(TenantCredential)
                        .where(TenantCredential.id == credential_id)
                        .with_for_update()
                    )
                ).scalar_one_or_none()
                if cred is not None:
                    if cred.retry_after_until is None or target > cred.retry_after_until:
                        cred.retry_after_until = target
                    return cred.retry_after_until
                return target

    async def inspect(self, credential_id: uuid.UUID) -> RateLimitSnapshot | None:
        async with self._session_factory() as session:
            cred = (
                await session.execute(
                    select(TenantCredential).where(TenantCredential.id == credential_id)
                )
            ).scalar_one_or_none()
            if cred is None:
                return None
            return RateLimitSnapshot(
                window_started_at=cred.rpm_window_started_at,
                high_used=cred.rpm_high_used,
                low_used=cred.rpm_low_used,
                ceiling=self.rpm_ceiling,
                high_reserve=self.high_priority_reserve,
                low_max=self.low_priority_max,
                retry_after_until=cred.retry_after_until,
            )
