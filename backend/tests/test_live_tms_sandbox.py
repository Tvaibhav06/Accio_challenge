from __future__ import annotations

import datetime as dt
import os
import uuid
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.integrations.rate_limiter import SharedPostgresRateLimiter
from app.integrations.tms_client import MalformedPincodeError, TmsClient
from app.models.tables import Brand, Shipment
from app.services.tenants import TenantService
from app.services.tms_outbox import TmsOutboxService


def _valid_reattempt_date_ist() -> str:
    today = dt.datetime.now(ZoneInfo("Asia/Kolkata")).date()
    for off in (1, 2, 3, 0):
        cand = today + dt.timedelta(days=off)
        if cand.weekday() != 6:
            return cand.isoformat()
    return today.isoformat()


@pytest.mark.skipif(
    os.environ.get("RUN_LIVE_TMS_TESTS", "1") != "1",
    reason="Live sandbox test disabled via RUN_LIVE_TMS_TESTS",
)
async def test_live_tms_sandbox_end_to_end(
    session_factory: async_sessionmaker[AsyncSession],
    test_settings: Settings,
) -> None:
    limiter = SharedPostgresRateLimiter(session_factory, rpm_ceiling=25)
    client = TmsClient(base_url=test_settings.tms_base_url, rate_limiter=limiter, timeout_seconds=12.0)
    tenant_svc = TenantService(session_factory, test_settings)
    outbox = TmsOutboxService(session_factory, client, test_settings)

    try:
        health = await client.health()
        assert health.get("ok") is True

        # 1. Provision isolated sandbox tenant & persist via TenantService
        t_resp = await client.create_sandbox_tenant(f"pytest-live-{uuid.uuid4().hex[:6]}")
        cred = await tenant_svc.create_tenant_with_key(
            name=f"live-test-{t_resp['tenant_id']}",
            api_key=t_resp["api_key"],
            is_ephemeral=True,
            ttl_hours=24,
        )

        # 2. Pagination check (2 pages of open NDRs)
        sample_ndrs = await client.iter_all_open_ndrs(
            tenant_id=cred.tenant_id,
            credential_id=cred.credential_id,
            api_key=cred.api_key,
            max_pages=2,
            priority="low",
        )
        assert len(sample_ndrs) == 100

        # 3. Local malformed pincode check vs live serviceable 600020
        with pytest.raises(MalformedPincodeError):
            await client.check_pincode(
                tenant_id=cred.tenant_id,
                credential_id=cred.credential_id,
                api_key=cred.api_key,
                pincode="41102",
            )
        pin_ok = await client.check_pincode(
            tenant_id=cred.tenant_id,
            credential_id=cred.credential_id,
            api_key=cred.api_key,
            pincode="600020",
        )
        assert pin_ok["valid"] is True and pin_ok["serviceable"] is True

        # 4. Create fresh sandbox NDR & execute idempotent reattempt through outbox + verify via GET
        fresh = await client.create_sandbox_ndr(
            tenant_id=cred.tenant_id,
            credential_id=cred.credential_id,
            api_key=cred.api_key,
            reason_code="FUTURE_DELIVERY_REQUESTED",
            language="en",
            customer_name="Pytest Live",
        )
        awb = fresh["awb"]

        async with session_factory() as session:
            async with session.begin():
                brand = Brand(tenant_id=cred.tenant_id, name=fresh.get("brand", "Wakefit"))
                session.add(brand)
                await session.flush()
                sh = Shipment(tenant_id=cred.tenant_id, brand_id=brand.id, awb=awb)
                session.add(sh)
                await session.flush()
                shipment_id = sh.id

        claim = await outbox.acquire_claim(
            tenant_id=cred.tenant_id,
            shipment_id=shipment_id,
            conversation_id=None,
            action_type="reattempt",
            payload={"date": _valid_reattempt_date_ist(), "slot": "evening", "note": "Live pytest verification"},
            claim_owner="live-pytest",
        )
        outcome = await outbox.execute_claimed_write(
            attempt_id=claim.id,
            credential_id=cred.credential_id,
            api_key=cred.api_key,
            awb=awb,
            sync_budget_seconds=25.0,
        )
        assert outcome.status == "confirmed"

        sh_remote = await client.get_shipment(
            tenant_id=cred.tenant_id,
            credential_id=cred.credential_id,
            api_key=cred.api_key,
            awb=awb,
        )
        assert sh_remote["status"] == "REATTEMPT_SCHEDULED"
    finally:
        await client.aclose()
