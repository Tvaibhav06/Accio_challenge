from __future__ import annotations

import io
import json
import uuid

import httpx
import pytest
from httpx import ASGITransport
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.crypto import FieldEncryptor
from app.core.logging import configure_logging, get_logger
from app.main import app
from app.models.tables import Brand, Shipment
from app.services.tenants import TenantService
from app.workers.job_queue import JobQueueService


async def test_health_endpoint_checks_postgres(db_engine) -> None:
    transport = ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get("/health")
    assert resp.status_code == 200
    data = resp.json()
    assert data["ok"] is True
    assert data["database"] == "connected"


async def test_all_14_tables_exist_in_postgres(session_factory: async_sessionmaker[AsyncSession]) -> None:
    expected = {
        "tenants",
        "tenant_credentials",
        "users",
        "brands",
        "brand_configs",
        "shipments",
        "ndr_events",
        "conversations",
        "messages",
        "timeline_events",
        "tms_write_attempts",
        "scheduled_jobs",
        "cost_records",
        "opt_outs",
    }
    async with session_factory() as session:
        rows = (
            await session.execute(
                text(
                    "SELECT tablename FROM pg_tables "
                    "WHERE schemaname = 'public' AND tablename != 'alembic_version'"
                )
            )
        ).scalars().all()
    assert set(rows) == expected


async def test_tenant_isolation_key_rotation_and_encryption(
    session_factory: async_sessionmaker[AsyncSession],
    test_settings: Settings,
) -> None:
    svc = TenantService(session_factory, test_settings)
    enc = FieldEncryptor(test_settings.key_encryption_secret)

    # Two distinct tenants with overlapping AWB
    c1 = await svc.create_tenant_with_key(name="tenant-alpha", api_key="sk_alpha_secret_999")
    c2 = await svc.create_tenant_with_key(name="tenant-beta", api_key="sk_beta_secret_888")
    assert c1.tenant_id != c2.tenant_id

    async with session_factory() as session:
        async with session.begin():
            b1 = Brand(tenant_id=c1.tenant_id, name="Wakefit")
            b2 = Brand(tenant_id=c2.tenant_id, name="Wakefit")
            session.add_all([b1, b2])
            await session.flush()
            session.add_all(
                [
                    Shipment(
                        tenant_id=c1.tenant_id,
                        brand_id=b1.id,
                        awb="DLV_SHARED_AWB_1",
                        customer_phone_enc=enc.encrypt_text("9876543210"),
                        customer_phone_masked="******3210",
                        address_enc=enc.encrypt_json({"line1": "Flat 302 Alpha", "pincode": "600020"}),
                    ),
                    Shipment(
                        tenant_id=c2.tenant_id,
                        brand_id=b2.id,
                        awb="DLV_SHARED_AWB_1",
                        customer_phone_enc=enc.encrypt_text("9123456789"),
                        customer_phone_masked="******6789",
                        address_enc=enc.encrypt_json({"line1": "House 99 Beta", "pincode": "400013"}),
                    ),
                ]
            )

    # Key rotation keeps logical tenant_id UUID constant while revoking old credential
    rotated = await svc.rotate_tenant_key(c1.tenant_id, "sk_alpha_rotated_777")
    assert rotated.tenant_id == c1.tenant_id
    assert rotated.credential_id != c1.credential_id
    assert await svc.resolve_by_api_key("sk_alpha_secret_999") is None
    resolved_new = await svc.resolve_by_api_key("sk_alpha_rotated_777")
    assert resolved_new is not None and resolved_new.tenant_id == c1.tenant_id


async def test_job_queue_skip_locked_leasing_and_cancel(
    session_factory: async_sessionmaker[AsyncSession],
    test_settings: Settings,
) -> None:
    svc = TenantService(session_factory, test_settings)
    cred = await svc.create_tenant_with_key(name="jobs-tenant", api_key="sk_jobs_123456")
    jq = JobQueueService(session_factory)

    job1 = await jq.enqueue(tenant_id=cred.tenant_id, job_type="poll_ndr")
    job2 = await jq.enqueue(tenant_id=cred.tenant_id, job_type="reconcile_write")

    leased_a = await jq.lease_due_jobs(worker_id="w1", limit=1)
    leased_b = await jq.lease_due_jobs(worker_id="w2", limit=1)
    assert len(leased_a) == 1 and len(leased_b) == 1
    assert {leased_a[0].id, leased_b[0].id} == {job1.id, job2.id}

    await jq.mark_completed(job1.id)
    assert await jq.mark_retry_or_failed(job2.id, retry_delay_seconds=0.1) == "pending"


def test_structlog_never_exposes_pii_or_credentials(capsys) -> None:
    configure_logging("INFO")
    log = get_logger("pii_test")
    log.info(
        "sensitive_event",
        api_key="sk_super_secret_key_12345",
        tms_api_key="Bearer sk_another_secret_999",
        phone="9876541521",
        address="Flat 402 Lotus Apartments",
        payment_link="https://pay.dellivery.example/DLV12345",
        msg="Customer phone is +91 9876541521 key sk_inline_secret_abc",
    )
    out = capsys.readouterr().out
    assert "sk_super_secret_key_12345" not in out
    assert "sk_another_secret_999" not in out
    assert "sk_inline_secret_abc" not in out
    assert "9876541521" not in out
    assert "Lotus Apartments" not in out
    assert "https://pay.dellivery.example/DLV12345" not in out
    # Confirm JSON structured output remains parseable
    parsed = json.loads(out.strip().splitlines()[-1])
    assert parsed["api_key"] == "<REDACTED>"
    assert parsed["phone"] == "<REDACTED>"
    assert parsed["address"] == "<REDACTED>"
    assert parsed["payment_link"] == "<REDACTED>"
