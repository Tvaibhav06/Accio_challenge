#!/usr/bin/env python3
"""
Safe development & pilot demo seeder.

1. Provisions (or reuses) a sandbox tenant via TMS POST /v1/sandbox/tenants (if no active non-ephemeral tenant exists).
2. Seeds the 3 documented RBAC users (`ops_head`, `ndr_agent`, `admin`).
3. Fetches initial live NDR page (up to `--poll-pages` pages) from the real TMS sandbox
   and initiates real conversations through `IngestionService` + `ConversationOrchestrator`
   so the Ops Console & Simulator operate against real live sandbox AWBs.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import secrets
import sys
from pathlib import Path

from sqlalchemy import select

REPO_ROOT = Path(__file__).resolve().parent.parent
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.agents.llm_adapter import LLMAdapter  # noqa: E402
from app.agents.orchestrator import ConversationOrchestrator  # noqa: E402
from app.core.auth import hash_password  # noqa: E402
from app.core.config import get_settings  # noqa: E402
from app.core.db import get_engine, get_session_factory  # noqa: E402
from app.integrations.rate_limiter import SharedPostgresRateLimiter  # noqa: E402
from app.integrations.tms_client import TmsClient  # noqa: E402
from app.models.tables import Tenant, User  # noqa: E402
from app.services.events import TenantEventBus  # noqa: E402
from app.services.ingestion import IngestionService  # noqa: E402
from app.services.tenants import TenantService  # noqa: E402
from app.services.tms_outbox import TmsOutboxService  # noqa: E402
from app.workers.job_queue import JobQueueService  # noqa: E402


async def seed_demo(*, poll_pages: int = 1, max_ndrs: int = 50) -> None:
    settings = get_settings()
    factory = get_session_factory()
    tenant_svc = TenantService(factory, settings)
    limiter = SharedPostgresRateLimiter(
        factory,
        rpm_ceiling=settings.tms_rpm_ceiling,
        high_priority_reserve=settings.high_priority_reserve_rpm,
        low_priority_max=settings.low_priority_max_rpm,
    )
    tms = TmsClient(base_url=settings.tms_base_url, rate_limiter=limiter)
    outbox = TmsOutboxService(factory, tms, settings)
    llm = LLMAdapter(settings)
    jq = JobQueueService(factory)
    bus = TenantEventBus()
    orch = ConversationOrchestrator(
        session_factory=factory,
        tms_client=tms,
        outbox=outbox,
        llm_adapter=llm,
        job_queue=jq,
        settings=settings,
        event_bus=bus,
    )
    ingestion = IngestionService(
        session_factory=factory,
        tms_client=tms,
        orchestrator=orch,
        settings=settings,
        event_bus=bus,
    )

    try:
        # Find or create primary non-ephemeral pilot tenant
        async with factory() as session:
            existing_tenant = (
                await session.execute(
                    select(Tenant).where(Tenant.name == "dellivery-pilot").order_by(Tenant.created_at.asc())
                )
            ).scalars().first()

        if existing_tenant is not None:
            cred = await tenant_svc.get_active_credential_for_tenant(existing_tenant.id)
        else:
            cred = None

        if cred is None:
            if settings.tms_api_key:
                cred = await tenant_svc.create_tenant_with_key(
                    name="dellivery-pilot", api_key=settings.tms_api_key, is_ephemeral=False
                )
            else:
                t_resp = await tms.create_sandbox_tenant("dellivery-pilot")
                cred = await tenant_svc.create_tenant_with_key(
                    name="dellivery-pilot", api_key=t_resp["api_key"], is_ephemeral=False
                )

        # Seed 3 RBAC accounts using env-supplied credentials (fallback defaults ONLY when DEMO_AUTH_ENABLED=true)
        def _resolve_pwd(env_key: str, demo_default: str) -> str:
            val = os.environ.get(env_key, "").strip()
            if val:
                return val
            if settings.demo_auth_enabled:
                return demo_default
            raise RuntimeError(
                f"{env_key} must be set explicitly when DEMO_AUTH_ENABLED=false."
            )

        demo_users = [
            ("ritu.opshead@dellivery.example", "Ritu Malhotra", "ops_head", _resolve_pwd("SEED_OPS_HEAD_PASSWORD", "DemoOpsHead#2026")),
            ("fatima.agent@dellivery.example", "Fatima Khan", "ndr_agent", _resolve_pwd("SEED_AGENT_PASSWORD", "DemoAgent#2026")),
            ("karan.admin@dellivery.example", "Karan Patel", "admin", _resolve_pwd("SEED_ADMIN_PASSWORD", "DemoAdmin#2026")),
        ]
        async with factory() as session:
            async with session.begin():
                for email, name, role, pwd in demo_users:
                    ex_u = (await session.execute(select(User).where(User.email == email))).scalar_one_or_none()
                    if ex_u is None:
                        session.add(
                            User(
                                tenant_id=cred.tenant_id,
                                email=email,
                                name=name,
                                role=role,
                                password_hash=hash_password(pwd),
                                is_active=True,
                            )
                        )

        started_count = 0
        if poll_pages > 0 and max_ndrs > 0:
            # Pull initial NDRs from live TMS sandbox safely within rate limits
            items = await tms.iter_all_open_ndrs(
                tenant_id=cred.tenant_id,
                credential_id=cred.credential_id,
                api_key=cred.api_key,
                per_page=50,
                max_pages=poll_pages,
                priority="low",
            )
            for item in items[:max_ndrs]:
                res = await ingestion.upsert_ndr_record(tenant_id=cred.tenant_id, ndr_item=item)
                if res.is_new_ndr:
                    await orch.start_conversation_for_ndr(
                        tenant_id=cred.tenant_id,
                        shipment_id=res.shipment_id,
                        ndr_event_id=res.ndr_event_id,
                        brand_name=res.brand_name,
                        item_summary=res.item_summary,
                        channel_source="simulator",
                        delivery_telemetry_source="simulated",
                    )
                    started_count += 1

        print(
            f"Seeded pilot tenant_id={cred.tenant_id}, users=3 (ops_head/ndr_agent/admin), "
            f"new_ndrs_ingested={started_count}"
        )
    finally:
        await llm.aclose()
        await tms.aclose()
        await get_engine().dispose()


def main() -> None:
    parser = argparse.ArgumentParser(description="Seed local demo users and real sandbox NDRs.")
    parser.add_argument("--poll-pages", type=int, default=1)
    parser.add_argument("--max-ndrs", type=int, default=20)
    args = parser.parse_args()
    asyncio.run(seed_demo(poll_pages=args.poll_pages, max_ndrs=args.max_ndrs))


if __name__ == "__main__":
    main()
