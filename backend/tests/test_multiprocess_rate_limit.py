"""Helper + pytest validating shared PG rate limiting across TWO distinct OS processes."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import uuid

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import Settings
from app.integrations.rate_limiter import RateLimitBudgetExceededError, SharedPostgresRateLimiter
from app.services.tenants import TenantService


async def _worker_burst(
    database_url: str,
    credential_id: str,
    priority: str,
    attempts: int,
    ceiling: int,
    reserve: int,
    low_max: int,
) -> dict[str, int]:
    engine = create_async_engine(database_url, pool_pre_ping=True)
    factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    limiter = SharedPostgresRateLimiter(
        factory,
        rpm_ceiling=ceiling,
        high_priority_reserve=reserve,
        low_priority_max=low_max,
        window_seconds=60.0,
    )
    acquired = 0
    blocked = 0
    cred_uuid = uuid.UUID(credential_id)
    try:
        for _ in range(attempts):
            try:
                await limiter.acquire(cred_uuid, priority=priority, max_wait_seconds=0.1)  # type: ignore[arg-type]
                acquired += 1
            except RateLimitBudgetExceededError:
                blocked += 1
    finally:
        await engine.dispose()
    return {"acquired": acquired, "blocked": blocked}


async def test_shared_rate_limiter_across_two_os_processes(
    session_factory: async_sessionmaker[AsyncSession],
    test_settings: Settings,
) -> None:
    svc = TenantService(session_factory, test_settings)
    cred = await svc.create_tenant_with_key(name="multiproc-rl", api_key="sk_multiproc_test_1")

    script_code = (
        "import asyncio, json, sys; "
        "from tests.test_multiprocess_rate_limit import _worker_burst; "
        "res = asyncio.run(_worker_burst(sys.argv[1], sys.argv[2], sys.argv[3], int(sys.argv[4]), 25, 10, 15)); "
        "print(json.dumps(res))"
    )
    env = dict(os.environ)
    env["DATABASE_URL"] = test_settings.database_url

    # Spawn two real subprocesses hammering the same tenant credential:
    # Process 1 tries 20 LOW-priority requests (must cap at 15, leaving 10 reserved!).
    # Process 2 simultaneously tries 20 HIGH-priority requests (combined total MUST <= 25!).
    p_low = subprocess.Popen(
        [sys.executable, "-c", script_code, test_settings.database_url, str(cred.credential_id), "low", "20"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    )
    p_high = subprocess.Popen(
        [sys.executable, "-c", script_code, test_settings.database_url, str(cred.credential_id), "high", "20"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    )

    out_low, err_low = p_low.communicate(timeout=20)
    out_high, err_high = p_high.communicate(timeout=20)
    assert p_low.returncode == 0, err_low
    assert p_high.returncode == 0, err_high

    res_low = json.loads(out_low.strip().splitlines()[-1])
    res_high = json.loads(out_high.strip().splitlines()[-1])

    limiter = SharedPostgresRateLimiter(session_factory, rpm_ceiling=25, high_priority_reserve=10, low_priority_max=15)
    snap = await limiter.inspect(cred.credential_id)
    assert snap is not None
    assert snap.low_used <= 15
    assert (snap.high_used + snap.low_used) == 25
    assert res_low["acquired"] == snap.low_used
    assert res_high["acquired"] == snap.high_used
    assert (res_low["acquired"] + res_high["acquired"]) == 25
