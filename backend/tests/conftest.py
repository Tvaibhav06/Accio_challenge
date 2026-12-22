from __future__ import annotations

import os
import sys
from collections.abc import AsyncIterator

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine

# Ensure dev Postgres 18 cluster is default if DATABASE_URL isn't overridden
os.environ.setdefault(
    "DATABASE_URL",
    "postgresql+asyncpg://postgres:postgres@127.0.0.1:5433/accio_ndr",
)

from app.core.config import Settings  # noqa: E402
from app.core.db import Base  # noqa: E402
import app.models  # noqa: E402, F401


@pytest.fixture
def test_settings() -> Settings:
    return Settings(
        database_url=os.environ["DATABASE_URL"],
        tms_base_url="https://d2fx6o52qv8n2b.cloudfront.net",
        tenant_hmac_secret="test-hmac-secret-32-bytes-minimum-1234",
        key_encryption_secret="test-enc-secret-32-bytes-minimum-12345",
        jwt_secret="test-jwt-secret-32-bytes-minimum-12345",
        tms_rpm_ceiling=25,
        high_priority_reserve_rpm=10,
        low_priority_max_rpm=15,
        sync_eval_timeout_seconds=10.0,
    )


@pytest.fixture
async def db_engine(test_settings: Settings) -> AsyncIterator[AsyncEngine]:
    engine = create_async_engine(test_settings.database_url, pool_pre_ping=True)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        # Clean all 14 tables between tests while preserving schema
        await conn.execute(
            text(
                "TRUNCATE TABLE opt_outs, cost_records, scheduled_jobs, tms_write_attempts, "
                "timeline_events, messages, conversations, ndr_events, shipments, "
                "brand_configs, brands, users, tenant_credentials, tenants RESTART IDENTITY CASCADE"
            )
        )
    yield engine
    await engine.dispose()


@pytest.fixture
def session_factory(db_engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(
        bind=db_engine,
        class_=AsyncSession,
        expire_on_commit=False,
        autoflush=False,
    )
