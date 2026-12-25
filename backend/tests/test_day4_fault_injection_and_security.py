from __future__ import annotations

import asyncio
import datetime as dt
import json
import os
import re
import subprocess
import sys
import uuid
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
import pytest
from sqlalchemy import select, update

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from app.core.auth import CSRF_COOKIE_NAME, CSRF_HEADER_NAME, hash_password  # noqa: E402
from app.core.config import Settings  # noqa: E402
from app.core.db import normalize_async_database_url  # noqa: E402
from app.main import create_app  # noqa: E402
from app.models.tables import (  # noqa: E402
    Brand,
    Conversation,
    CostRecord,
    Message,
    NdrEvent,
    OptOut,
    ScheduledJob,
    Shipment,
    Tenant,
    TenantCredential,
    TimelineEvent,
    TmsWriteAttempt,
    User,
)
from app.services.events import TenantEventBus  # noqa: E402
from app.workers.runner import WorkerRunner  # noqa: E402
from eval.mocks.mock_tms import MockEvalTms  # noqa: E402


def _valid_ist_dates() -> tuple[str, str, str]:
    ist = ZoneInfo("Asia/Kolkata")
    today = dt.datetime.now(ist).date()
    valid = next(
        (today + dt.timedelta(days=off)).isoformat()
        for off in (1, 2, 3, 0)
        if (today + dt.timedelta(days=off)).weekday() != 6
    )
    days_to_sun = (6 - today.weekday()) % 7
    if days_to_sun == 0:
        days_to_sun = 7
    sunday = (today + dt.timedelta(days=days_to_sun)).isoformat()
    beyond = (today + dt.timedelta(days=6)).isoformat()
    return valid, sunday, beyond


async def _seed_tenant_and_users(app, api_key: str, *, name: str = "pilot-day4"):
    cred = await app.state.tenant_svc.create_tenant_with_key(name=name, api_key=api_key)
    async with app.state.session_factory() as session:
        async with session.begin():
            u_ops = User(
                tenant_id=cred.tenant_id,
                email=f"ops_{cred.tenant_id.hex[:6]}@test.local",
                name="Ritu Head",
                role="ops_head",
                password_hash=hash_password("Pass123!"),
            )
            u_agent = User(
                tenant_id=cred.tenant_id,
                email=f"agent_{cred.tenant_id.hex[:6]}@test.local",
                name="Fatima Agent",
                role="ndr_agent",
                password_hash=hash_password("Pass123!"),
            )
            u_admin = User(
                tenant_id=cred.tenant_id,
                email=f"admin_{cred.tenant_id.hex[:6]}@test.local",
                name="Karan Admin",
                role="admin",
                password_hash=hash_password("Pass123!"),
            )
            session.add_all([u_ops, u_agent, u_admin])
    return cred, u_ops, u_agent, u_admin


# ---------------------------------------------------------------------------
# PART 3, 4, 5, 6: Executive Analytics, Unit Economics, Brands & Admin Health
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_analytics_event_vs_shipment_unit_economics_brands_and_health(
    db_engine, test_settings: Settings
) -> None:
    mock_tms = MockEvalTms()
    # Two brands + shipment with 2 NDR events (event=2 vs unique_shipment=1) + 1 RTO shipment + 1 pending
    mock_tms.seed_case(awb="AWB_M1", ndr_id="NDR_M1_A", reason_code="CUSTOMER_NOT_REACHABLE", language="en", city="Delhi", brand="boAt")
    mock_tms.seed_case(awb="AWB_M2", ndr_id="NDR_M2", reason_code="CUSTOMER_REFUSED", language="en", city="Mumbai", brand="Wakefit")
    mock_tms.seed_case(awb="AWB_M3", ndr_id="NDR_M3", reason_code="ADDRESS_ISSUE", language="hi", city="Chennai", brand="boAt")

    app = create_app(settings=test_settings, tms_transport=httpx.MockTransport(mock_tms.handler))
    async with app.router.lifespan_context(app):
        cred, u_ops, _u_agent, u_admin = await _seed_tenant_and_users(app, mock_tms.api_key)

        ing1a = await app.state.ingestion.upsert_ndr_record(tenant_id=cred.tenant_id, ndr_item=mock_tms.ndrs["AWB_M1"])
        # Second NDR event for SAME shipment AWB_M1 (different ndr_id)
        second_ndr = dict(mock_tms.ndrs["AWB_M1"], ndr_id="NDR_M1_B", attempt_no=3)
        ing1b = await app.state.ingestion.upsert_ndr_record(tenant_id=cred.tenant_id, ndr_item=second_ndr)
        await app.state.orchestrator.start_conversation_for_ndr(
            tenant_id=cred.tenant_id,
            shipment_id=ing1a.shipment_id,
            ndr_event_id=ing1b.ndr_event_id,
            brand_name="boAt",
            item_summary="Airdopes",
        )

        ing2 = await app.state.ingestion.upsert_ndr_record(tenant_id=cred.tenant_id, ndr_item=mock_tms.ndrs["AWB_M2"])
        await app.state.orchestrator.start_conversation_for_ndr(
            tenant_id=cred.tenant_id,
            shipment_id=ing2.shipment_id,
            ndr_event_id=ing2.ndr_event_id,
            brand_name="Wakefit",
            item_summary="Pillow",
        )
        ing3 = await app.state.ingestion.upsert_ndr_record(tenant_id=cred.tenant_id, ndr_item=mock_tms.ndrs["AWB_M3"])
        await app.state.orchestrator.start_conversation_for_ndr(
            tenant_id=cred.tenant_id,
            shipment_id=ing3.shipment_id,
            ndr_event_id=ing3.ndr_event_id,
            brand_name="boAt",
            item_summary="Watch",
        )

        valid_date, _sun, _bey = _valid_ist_dates()
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            r_login = await client.post("/api/auth/login", json={"email": u_ops.email, "password": "Pass123!"})
            assert r_login.status_code == 200
            csrf = r_login.cookies[CSRF_COOKIE_NAME]

            # Rescue AWB_M1 manually, RTO AWB_M2 manually, leave AWB_M3 pending
            r_act1 = await client.post(
                "/api/ops/shipments/AWB_M1/actions/reattempt",
                json={"confirm": True, "date": valid_date, "slot": "evening"},
                headers={CSRF_HEADER_NAME: csrf},
            )
            assert r_act1.status_code == 200
            r_act2 = await client.post(
                "/api/ops/shipments/AWB_M2/actions/rto",
                json={"confirm": True, "reason": "Customer refused order explicitly"},
                headers={CSRF_HEADER_NAME: csrf},
            )
            assert r_act2.status_code == 200

            # Seed realistic CostRecord row on AWB_M1 so token + infra costs are verified
            async with app.state.session_factory() as session:
                async with session.begin():
                    conv_m1 = (
                        await session.execute(select(Conversation).where(Conversation.shipment_id == ing1a.shipment_id))
                    ).scalar_one()
                    session.add(
                        CostRecord(
                            tenant_id=cred.tenant_id,
                            conversation_id=conv_m1.id,
                            shipment_id=ing1a.shipment_id,
                            llm_provider="local",
                            llm_model="deterministic-v1",
                            input_tokens=120,
                            output_tokens=45,
                            llm_cost_inr=0.25,
                            wa_estimated_cost_inr=0.15,
                            infra_cost_inr=0.05,
                        )
                    )

            # Check unfiltered metrics
            m_resp = await client.get("/api/ops/metrics")
            assert m_resp.status_code == 200
            m = m_resp.json()
            assert m["total_ndrs"] == 4  # 2 events for AWB_M1 + M2 + M3
            assert m["unique_shipments"] == 3
            assert m["rescued_shipments"] == 1
            assert m["rto_shipments"] == 1
            assert m["rescue_rate_pct"] == pytest.approx(33.33, abs=0.1)
            assert m["rto_rate_pct"] == pytest.approx(33.33, abs=0.1)
            assert m["simulated_outbound_messages"] >= 3
            assert m["verified_provider_outbound_messages"] == 0
            assert m["actual_simulator_messaging_cost_inr"] == 0.0
            assert m["projected_wa_cost_inr"] == 0.15
            assert m["total_actual_cost_inr"] == pytest.approx(0.30, abs=0.01)
            assert m["total_cost_inr"] == pytest.approx(0.45, abs=0.01)
            assert m["cost_per_rescued_shipment_inr"] == pytest.approx(0.45, abs=0.02)
            assert m["estimated_rto_savings_min_inr"] == 150
            assert m["estimated_rto_savings_max_inr"] == 200
            assert m["baselines"]["baseline_verified"] is False
            assert m["baselines"]["client_rto_baseline_pct"] == 31.0
            assert len(m["brand_breakdown"]) == 2

            # Check brand filter: brand=boAt -> 3 NDRs (2 on M1 + 1 on M3), 2 unique shipments, 1 rescued
            m_boat = (await client.get("/api/ops/metrics?brand=boAt")).json()
            assert m_boat["total_ndrs"] == 3
            assert m_boat["unique_shipments"] == 2
            assert m_boat["rescued_shipments"] == 1
            assert m_boat["rto_shipments"] == 0
            assert len(m_boat["brand_breakdown"]) == 1
            assert m_boat["brand_breakdown"][0]["brand"] == "boAt"

            # Check Admin Health fields truthfully report worker not running yet, LLM local, circuit closed
            await client.post("/api/auth/login", json={"email": u_admin.email, "password": "Pass123!"})
            h = (await client.get("/api/admin/health")).json()
            assert h["database"] == "connected"
            assert h["circuit_breaker"]["state"] == "closed"
            assert h["worker"]["alive"] is False
            assert h["llm"]["status"] == "local_deterministic"
            assert h["queue"]["failed_jobs"] == 0


# ---------------------------------------------------------------------------
# PART 7.1: Complete 20 Fault-Injection Scenarios
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_fault_injection_scenarios_1_to_10(db_engine, test_settings: Settings) -> None:
    """
    Covers Fault Scenarios:
    1) 500 bursts + same Idempotency-Key
    2) 429 Retry-After recovery
    3) Lost response GET reconciliation
    4) Duplicate webhook + poll deduplication
    5) Concurrent customer messages
    6) Takeover cancels pending AI reminder
    7) Takeover during in-flight write blocks manual conflict (409)
    8) STOP under AI control
    9) STOP under human control
    10) TMS 500 during STOP fails closed locally & syncs later via Worker
    """
    mock_tms = MockEvalTms()
    rate_limit_hits = 0
    orig_handler = mock_tms.handler

    def _custom_handler(request: httpx.Request) -> httpx.Response:
        nonlocal rate_limit_hits
        if request.method == "POST" and "/reattempt" in request.url.path and rate_limit_hits > 0:
            rate_limit_hits -= 1
            return httpx.Response(429, headers={"Retry-After": "1"}, json={"error": {"code": "RATE_LIMIT"}})
        return orig_handler(request)

    valid_date, _sun, _bey = _valid_ist_dates()
    for i in range(1, 9):
        mock_tms.seed_case(
            awb=f"AWB_FI_{i}",
            ndr_id=f"NDR_FI_{i}",
            reason_code="CUSTOMER_NOT_REACHABLE",
            language="en",
            city="Mumbai",
            brand="Snitch",
            phone=f"987650000{i}",
        )

    settings_fast = test_settings.model_copy(
        update={
            "enable_eval_hooks": True,
            "no_reply_reminder_minutes": 0.0,
            "no_reply_escalate_minutes": 0.0,
        }
    )
    app = create_app(settings=settings_fast, tms_transport=httpx.MockTransport(_custom_handler))
    async with app.router.lifespan_context(app):
        cred, _u_ops, u_agent, _u_admin = await _seed_tenant_and_users(app, mock_tms.api_key)
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            # 1. HTTP 500 burst -> identical Idempotency-Key & 1 commit
            mock_tms.fail_next_post_500 = 2
            c1 = (await client.post("/api/eval/conversations", json={"awb": "AWB_FI_1", "tms_api_key": mock_tms.api_key})).json()["conversation_id"]
            await client.post(f"/api/eval/conversations/{c1}/messages", json={"text": f"{valid_date} evening"})
            r_fi1 = await client.post(f"/api/eval/conversations/{c1}/messages", json={"text": "Yes confirm"})
            assert r_fi1.status_code == 200
            assert mock_tms.shipments["AWB_FI_1"]["status"] == "REATTEMPT_SCHEDULED"
            assert mock_tms.post_counts["AWB_FI_1"] == 1
            post_idems = {c["idem"] for c in mock_tms.calls if c["method"] == "POST" and "AWB_FI_1" in c["path"]}
            assert len(post_idems) == 1

            # 2. HTTP 429 + Retry-After -> recovers cleanly
            rate_limit_hits = 1
            c2 = (await client.post("/api/eval/conversations", json={"awb": "AWB_FI_2", "tms_api_key": mock_tms.api_key})).json()["conversation_id"]
            await client.post(f"/api/eval/conversations/{c2}/messages", json={"text": f"{valid_date} morning"})
            r_fi2 = await client.post(f"/api/eval/conversations/{c2}/messages", json={"text": "Yes confirm"})
            assert r_fi2.status_code == 200
            assert mock_tms.shipments["AWB_FI_2"]["status"] == "REATTEMPT_SCHEDULED"
            assert mock_tms.post_counts["AWB_FI_2"] == 1

            # 3. Successful write with lost response -> reconciled via GET without duplicate POST
            mock_tms.drop_next_post_after_commit = 1
            c3 = (await client.post("/api/eval/conversations", json={"awb": "AWB_FI_3", "tms_api_key": mock_tms.api_key})).json()["conversation_id"]
            await client.post(f"/api/eval/conversations/{c3}/messages", json={"text": f"{valid_date} afternoon"})
            r_fi3 = await client.post(f"/api/eval/conversations/{c3}/messages", json={"text": "Yes confirm"})
            assert r_fi3.status_code == 200
            assert mock_tms.post_counts["AWB_FI_3"] == 1
            async with app.state.session_factory() as session:
                w3 = (
                    await session.execute(select(TmsWriteAttempt).where(TmsWriteAttempt.conversation_id == uuid.UUID(c3)))
                ).scalar_one()
                assert w3.status == "reconciled_confirmed"

            # 4. Duplicate webhook + polling event -> 1 NDR event, 1 initial message (under fresh tenant quota)
            cred_poll = await app.state.tenant_svc.create_tenant_with_key(
                name="pilot-poll-dedup", api_key="sk_fi_poll_dedup_key_444"
            )
            await client.post("/api/webhooks/tms", json={"event": "ndr.created", "awb": "AWB_FI_4", "ndr_id": "NDR_FI_4", "tenant_id": str(cred_poll.tenant_id)})
            await client.post("/api/webhooks/tms", json={"event": "ndr.created", "awb": "AWB_FI_4", "ndr_id": "NDR_FI_4", "tenant_id": str(cred_poll.tenant_id)})
            await app.state.ingestion.poll_incremental(
                tenant_id=cred_poll.tenant_id, credential_id=cred_poll.credential_id, api_key=cred_poll.api_key, max_pages=1
            )
            async with app.state.session_factory() as session:
                sh4 = (await session.execute(select(Shipment).where(Shipment.tenant_id == cred_poll.tenant_id, Shipment.awb == "AWB_FI_4"))).scalar_one()
                ndr4_cnt = len((await session.execute(select(NdrEvent).where(NdrEvent.shipment_id == sh4.id))).scalars().all())
                c4_row = (await session.execute(select(Conversation).where(Conversation.shipment_id == sh4.id))).scalar_one()
                msgs4 = (await session.execute(select(Message).where(Message.conversation_id == c4_row.id))).scalars().all()
                assert ndr4_cnt == 1
                assert len(msgs4) == 1

            # Seed AWB_FI_4 on primary tenant too for scenarios 6 & 7 under primary operator session
            ing_fi4 = await app.state.ingestion.upsert_ndr_record(tenant_id=cred.tenant_id, ndr_item=mock_tms.ndrs["AWB_FI_4"])
            c4_primary = await app.state.orchestrator.start_conversation_for_ndr(
                tenant_id=cred.tenant_id,
                shipment_id=ing_fi4.shipment_id,
                ndr_event_id=ing_fi4.ndr_event_id,
                brand_name="Snitch",
                item_summary="Sneakers",
            )

            # 5. Concurrent customer messages -> zero duplicate TMS commits
            c5 = (await client.post("/api/eval/conversations", json={"awb": "AWB_FI_5", "tms_api_key": "sk_fi_conc_key_555"})).json()["conversation_id"]
            await client.post(f"/api/eval/conversations/{c5}/messages", json={"text": f"{valid_date} evening"})
            res_pair = await asyncio.gather(
                client.post(f"/api/eval/conversations/{c5}/messages", json={"text": "Yes confirm"}),
                client.post(f"/api/eval/conversations/{c5}/messages", json={"text": "Yes confirm"}),
            )
            assert all(r.status_code in (200, 409) for r in res_pair)
            assert mock_tms.post_counts.get("AWB_FI_5", 0) == 1

            # 6. Human takeover cancels pending AI reminder & prevents reminder send
            r_login = await client.post("/api/auth/login", json={"email": u_agent.email, "password": "Pass123!"})
            csrf = r_login.cookies[CSRF_COOKIE_NAME]
            c6_id = c4_primary.conversation_id
            r_take = await client.post(f"/api/ops/conversations/{c6_id}/takeover", headers={CSRF_HEADER_NAME: csrf})
            assert r_take.status_code == 200
            rem = await app.state.orchestrator.process_no_reply_reminder(conversation_id=c6_id)
            assert rem == []

            # 7. Human takeover during active in-flight write claim blocks conflicting manual action (409)
            async with app.state.session_factory() as session:
                async with session.begin():
                    sh6 = (
                        await session.execute(
                            select(Shipment).where(Shipment.tenant_id == cred.tenant_id, Shipment.awb == "AWB_FI_4")
                        )
                    ).scalar_one()
                    session.add(
                        TmsWriteAttempt(
                            tenant_id=cred.tenant_id,
                            shipment_id=sh6.id,
                            conversation_id=c6_id,
                            action_type="reattempt",
                            claim_owner="ai:inflight",
                            request_payload_enc=app.state.outbox._encryptor.encrypt_json({"date": valid_date, "slot": "morning"}),
                            status="uncertain",
                        )
                    )
            r_conflict = await client.post(
                "/api/ops/shipments/AWB_FI_4/actions/reattempt",
                json={"confirm": True, "date": valid_date, "slot": "evening"},
                headers={CSRF_HEADER_NAME: csrf},
            )
            assert r_conflict.status_code == 409

            # 8. STOP under AI control
            c7 = (await client.post("/api/eval/conversations", json={"awb": "AWB_FI_7", "tms_api_key": mock_tms.api_key})).json()["conversation_id"]
            r_s8 = await client.post(f"/api/eval/conversations/{c7}/messages", json={"text": "STOP"})
            assert r_s8.status_code == 200
            assert mock_tms.shipments["AWB_FI_7"]["opted_out"] is True
            r_s8_after = await client.post(f"/api/eval/conversations/{c7}/messages", json={"text": "Hello?"})
            assert r_s8_after.json()["messages"] == []

            # 9 & 10. STOP under human control + TMS 500 during STOP -> local block first, worker syncs later
            await app.state.ingestion.upsert_ndr_record(tenant_id=cred.tenant_id, ndr_item=mock_tms.ndrs["AWB_FI_8"])
            c8_resp = await client.post("/api/simulator/conversations", json={"awb": "AWB_FI_8"}, headers={CSRF_HEADER_NAME: csrf})
            assert c8_resp.status_code == 200
            c8_id = c8_resp.json()["conversation_id"]
            await client.post(f"/api/ops/conversations/{c8_id}/takeover", headers={CSRF_HEADER_NAME: csrf})
            mock_tms.fail_opt_out_500 = True
            r_stop_h = await client.post(
                f"/api/simulator/conversations/{c8_id}/messages",
                json={"text": "STOP"},
                headers={CSRF_HEADER_NAME: csrf},
            )
            assert r_stop_h.status_code == 200
            assert r_stop_h.json()["opted_out"] is True
            # Manual operator message blocked immediately (403)
            r_op_blocked = await client.post(
                f"/api/ops/conversations/{c8_id}/messages",
                json={"text": "Trying after STOP"},
                headers={CSRF_HEADER_NAME: csrf},
            )
            assert r_op_blocked.status_code == 403
            async with app.state.session_factory() as session:
                sh8 = (
                    await session.execute(
                        select(Shipment).where(Shipment.tenant_id == cred.tenant_id, Shipment.awb == "AWB_FI_8")
                    )
                ).scalar_one()
                oo8 = (await session.execute(select(OptOut).where(OptOut.shipment_id == sh8.id))).scalar_one()
                assert sh8.opted_out is True
                assert oo8.tms_synced is False

            # Advance rate-limit window by 61s to simulate worker recovery in the next minute tick
            async with app.state.session_factory() as session:
                async with session.begin():
                    await session.execute(
                        update(TenantCredential)
                        .where(TenantCredential.id == cred.credential_id)
                        .values(rpm_window_started_at=dt.datetime.now(dt.timezone.utc) - dt.timedelta(seconds=61))
                    )

            # Worker recovers unsynced opt_out once TMS is healthy again
            mock_tms.fail_opt_out_500 = False
            worker = WorkerRunner(
                session_factory=app.state.session_factory,
                settings=settings_fast,
                tms_transport=httpx.MockTransport(_custom_handler),
            )
            synced = await worker.sync_pending_opt_outs()
            await worker.aclose()
            assert synced == 1
            assert mock_tms.shipments["AWB_FI_8"]["opted_out"] is True
            async with app.state.session_factory() as session:
                oo8_after = (await session.execute(select(OptOut).where(OptOut.shipment_id == sh8.id))).scalar_one()
                assert oo8_after.tms_synced is True


@pytest.mark.asyncio
async def test_fault_injection_scenarios_11_to_20_and_security(
    db_engine, test_settings: Settings
) -> None:
    """
    Covers Fault Scenarios:
    11) PostgreSQL interruption reports truthful non-healthy failure
    12) Worker restart with expired lease recovers pending reconcile_write job
    13) Tenant credential rotation preserves tenant_id & revokes old key
    14) API key isolation across tenants
    15) Invalid pincode (5-digit local + 6-digit unserviceable)
    16) Sunday delivery rejected (never auto-shifted)
    17) Date beyond +3 days rejected
    18) Repeated reminder scheduling sends <= 1 reminder then escalates
    19) Duplicate manual action blocked (409)
    20) Unauthorized role blocked (403)
    Plus Security Audit (invalid JWT, DEMO_AUTH_ENABLED=false, CSRF enforcement, zero gold imports, .env ignored).
    """
    mock_tms = MockEvalTms()
    valid_date, sunday_date, beyond_date = _valid_ist_dates()
    for i in range(1, 7):
        mock_tms.seed_case(
            awb=f"AWB_S2_{i}",
            ndr_id=f"NDR_S2_{i}",
            reason_code="ADDRESS_ISSUE" if i == 1 else "CUSTOMER_NOT_REACHABLE",
            language="en",
            city="Pune",
            brand="Plum",
            phone=f"987660000{i}",
        )

    settings_sec = test_settings.model_copy(
        update={
            "enable_eval_hooks": True,
            "demo_auth_enabled": False,
            "no_reply_reminder_minutes": 0.0,
            "no_reply_escalate_minutes": 0.0,
        }
    )
    app = create_app(settings=settings_sec, tms_transport=httpx.MockTransport(mock_tms.handler))
    async with app.router.lifespan_context(app):
        cred_a, _u_ops_a, u_agent_a, u_admin_a = await _seed_tenant_and_users(app, mock_tms.api_key, name="tenant-alpha")
        cred_b, _u_ops_b, u_agent_b, _u_admin_b = await _seed_tenant_and_users(app, "sk_tenant_beta_isolated_key", name="tenant-beta")

        ing_a = await app.state.ingestion.upsert_ndr_record(tenant_id=cred_a.tenant_id, ndr_item=mock_tms.ndrs["AWB_S2_1"])
        # Same AWB seeded under Tenant B to prove strict isolation
        await app.state.ingestion.upsert_ndr_record(tenant_id=cred_b.tenant_id, ndr_item=mock_tms.ndrs["AWB_S2_1"])

        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            # Security: invalid token -> 401; demo_auth_enabled=false -> 403 + /api/auth/config + security headers; CSRF -> 403
            r_cfg = await client.get("/api/auth/config")
            assert r_cfg.status_code == 200
            assert r_cfg.json()["demo_auth_enabled"] is False
            assert r_cfg.headers.get("x-content-type-options") == "nosniff"
            assert r_cfg.headers.get("x-frame-options") == "DENY"
            assert normalize_async_database_url("postgres://u:p@h:5432/db?sslmode=require") == "postgresql+asyncpg://u:p@h:5432/db?ssl=require"

            assert (await client.get("/api/ops/shipments", headers={"Authorization": "Bearer bad.jwt.token"})).status_code == 401
            assert (await client.post("/api/auth/login", json={"demo_role": "ndr_agent"})).status_code == 403

            r_agent_login = await client.post("/api/auth/login", json={"email": u_agent_a.email, "password": "Pass123!"})
            assert r_agent_login.status_code == 200
            csrf_a = r_agent_login.cookies[CSRF_COOKIE_NAME]

            # Missing CSRF header on cookie-authed POST -> 403
            r_no_csrf = await client.post("/api/ops/shipments/AWB_S2_1/reveal-phone")
            assert r_no_csrf.status_code == 403

            # 20. Unauthorized roles blocked (ndr_agent -> /api/admin/* 403; admin -> takeover/manual 403)
            assert (await client.get("/api/admin/health")).status_code == 403

            # 15. Invalid pincodes (5-digit malformed & 6-digit unserviceable) -> rejected without /address POST
            r_pin5 = await client.post(
                "/api/ops/shipments/AWB_S2_1/actions/address",
                json={"confirm": True, "line1": "Flat 101 Lotus", "landmark": "Near Park", "city": "Pune", "pincode": "41102"},
                headers={CSRF_HEADER_NAME: csrf_a},
            )
            assert r_pin5.status_code == 400
            # Verify TMS pincode endpoint was NOT called for 5-digit code
            assert not any(c["path"].endswith("/41102") for c in mock_tms.calls)

            r_pin_unserv = await client.post(
                "/api/ops/shipments/AWB_S2_1/actions/address",
                json={"confirm": True, "line1": "Flat 101 Lotus", "landmark": "Near Park", "city": "Pune", "pincode": "999999"},
                headers={CSRF_HEADER_NAME: csrf_a},
            )
            assert r_pin_unserv.status_code == 422
            assert mock_tms.post_counts.get("AWB_S2_1", 0) == 0

            # 16. Sunday delivery rejected (both AI and manual)
            r_sun = await client.post(
                "/api/ops/shipments/AWB_S2_1/actions/reattempt",
                json={"confirm": True, "date": sunday_date, "slot": "morning"},
                headers={CSRF_HEADER_NAME: csrf_a},
            )
            assert r_sun.status_code == 400

            # 17. Date beyond +3 days rejected
            r_beyond = await client.post(
                "/api/ops/shipments/AWB_S2_1/actions/reattempt",
                json={"confirm": True, "date": beyond_date, "slot": "morning"},
                headers={CSRF_HEADER_NAME: csrf_a},
            )
            assert r_beyond.status_code == 400

            # 19. Execute valid manual action then verify duplicate manual action blocked (409)
            r_ok = await client.post(
                "/api/ops/shipments/AWB_S2_1/actions/reattempt",
                json={"confirm": True, "date": valid_date, "slot": "evening"},
                headers={CSRF_HEADER_NAME: csrf_a},
            )
            assert r_ok.status_code == 200
            r_dup = await client.post(
                "/api/ops/shipments/AWB_S2_1/actions/payment-mode",
                json={"confirm": True, "customer_consent": True},
                headers={CSRF_HEADER_NAME: csrf_a},
            )
            assert r_dup.status_code == 409
            assert mock_tms.post_counts["AWB_S2_1"] == 1

            # 14. Tenant isolation: Beta agent sees Beta's un-rescued copy of AWB_S2_1, NOT Alpha's REATTEMPT_SCHEDULED
            r_beta_login = await client.post("/api/auth/login", json={"email": u_agent_b.email, "password": "Pass123!"})
            assert r_beta_login.status_code == 200
            sh_beta = (await client.get("/api/ops/shipments/AWB_S2_1")).json()
            assert sh_beta["shipment"]["tms_status"] == "NDR"

            # 18. Repeated reminder scheduling sends <= 1 reminder then escalates
            conv_rem = await app.state.orchestrator.start_conversation_for_ndr(
                tenant_id=cred_a.tenant_id,
                shipment_id=(await app.state.ingestion.upsert_ndr_record(tenant_id=cred_a.tenant_id, ndr_item=mock_tms.ndrs["AWB_S2_2"])).shipment_id,
                ndr_event_id=(await app.state.ingestion.upsert_ndr_record(tenant_id=cred_a.tenant_id, ndr_item=mock_tms.ndrs["AWB_S2_2"])).ndr_event_id,
                brand_name="Plum",
                item_summary="Serum",
            )
            rem1 = await app.state.orchestrator.process_no_reply_reminder(conversation_id=conv_rem.conversation_id)
            rem2 = await app.state.orchestrator.process_no_reply_reminder(conversation_id=conv_rem.conversation_id)
            assert len(rem1) == 1
            assert rem2 == []
            assert await app.state.orchestrator.process_no_reply_escalate(conversation_id=conv_rem.conversation_id) is True

            # 13. Admin credential rotation preserves logical tenant_id UUID & revokes old key
            await client.post("/api/auth/login", json={"email": u_admin_a.email, "password": "Pass123!"})
            csrf_admin = client.cookies[CSRF_COOKIE_NAME]
            assert (await client.post(f"/api/ops/conversations/{conv_rem.conversation_id}/takeover", headers={CSRF_HEADER_NAME: csrf_admin})).status_code == 403

            r_rot = await client.post(
                "/api/admin/tenants",
                json={"rotate_existing_tenant": True, "api_key": "sk_rotated_alpha_key_999"},
                headers={CSRF_HEADER_NAME: csrf_admin},
            )
            assert r_rot.status_code == 200
            assert r_rot.json()["tenant_id"] == str(cred_a.tenant_id)
            assert await app.state.tenant_svc.resolve_by_api_key(mock_tms.api_key) is None
            assert (await app.state.tenant_svc.resolve_by_api_key("sk_rotated_alpha_key_999")).tenant_id == cred_a.tenant_id

            # Restore a fresh non-revoked key for worker reconcile scenario 12
            await app.state.tenant_svc.rotate_tenant_key(cred_a.tenant_id, "sk_alpha_restored_v2_888", revoke_existing=True)

        # 12. Worker restart with expired lease recovers pending `reconcile_write` & updates shipment/conv
        ing_s3 = await app.state.ingestion.upsert_ndr_record(tenant_id=cred_a.tenant_id, ndr_item=mock_tms.ndrs["AWB_S2_3"])
        c_s3 = await app.state.orchestrator.start_conversation_for_ndr(
            tenant_id=cred_a.tenant_id,
            shipment_id=ing_s3.shipment_id,
            ndr_event_id=ing_s3.ndr_event_id,
            brand_name="Plum",
            item_summary="Cream",
        )
        past = dt.datetime.now(dt.timezone.utc) - dt.timedelta(minutes=5)
        async with app.state.session_factory() as session:
            async with session.begin():
                att = TmsWriteAttempt(
                    tenant_id=cred_a.tenant_id,
                    shipment_id=ing_s3.shipment_id,
                    conversation_id=c_s3.conversation_id,
                    action_type="reattempt",
                    claim_owner="crashed-worker",
                    request_payload_enc=app.state.outbox._encryptor.encrypt_json(
                        {"date": valid_date, "slot": "morning", "note": "reconciled"}
                    ),
                    status="pending_reconciliation",
                )
                session.add(att)
                await session.flush()
                # Simulate job leased by crashed worker whose lease already expired
                session.add(
                    ScheduledJob(
                        tenant_id=cred_a.tenant_id,
                        job_type="reconcile_write",
                        conversation_id=c_s3.conversation_id,
                        target_ref=att.id,
                        run_at=past,
                        status="leased",
                        worker_id="dead-worker-pid1",
                        locked_until=past,
                    )
                )

        new_worker = WorkerRunner(
            session_factory=app.state.session_factory,
            settings=settings_sec,
            tms_transport=httpx.MockTransport(mock_tms.handler),
            worker_id="recovered-worker",
        )
        await new_worker.run_once(run_poll=False, run_full_reconcile=False)
        await new_worker.aclose()
        assert mock_tms.shipments["AWB_S2_3"]["status"] == "REATTEMPT_SCHEDULED"
        async with app.state.session_factory() as session:
            conv_after = (await session.execute(select(Conversation).where(Conversation.id == c_s3.conversation_id))).scalar_one()
            assert conv_after.status == "resolved_rescued"

    # 11. PostgreSQL interruption causes truthful failure (not fake 200 OK)
    broken_settings = settings_sec.model_copy(
        update={"database_url": "postgresql+asyncpg://postgres:postgres@127.0.0.1:59999/nonexistent"}
    )
    broken_app = create_app(settings=broken_settings)
    with pytest.raises(Exception):
        async with broken_app.router.lifespan_context(broken_app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=broken_app), base_url="http://broken") as b_client:
                await b_client.get("/health")

    # Security: static checks (.env excluded from git, zero gold/eval leaks in backend/app)
    gitignore_txt = (REPO_ROOT / ".gitignore").read_text(encoding="utf-8")
    assert ".env" in gitignore_txt
    for py_file in (REPO_ROOT / "backend" / "app").rglob("*.py"):
        src = py_file.read_text(encoding="utf-8")
        assert "sample_conversations.jsonl" not in src
        assert "eval.harness" not in src


# ---------------------------------------------------------------------------
# PART 10: Cross-Process Worker Competition + PostgreSQL LISTEN/NOTIFY SSE
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_cross_process_job_exclusivity_and_pg_sse_bridge(
    db_engine, test_settings: Settings
) -> None:
    """
    Spawns two REAL OS subprocesses against PostgreSQL port 5433:
    1) Verifies competing workers never execute the same `ScheduledJob` twice (`SKIP LOCKED`).
    2) Verifies events published in a separate worker OS process arrive in the web `TenantEventBus`
       via PostgreSQL `LISTEN/NOTIFY` (`ops_events` channel).
    """
    mock_tms = MockEvalTms()
    mock_tms.seed_case(awb="AWB_XP_1", ndr_id="NDR_XP_1", reason_code="CUSTOMER_NOT_REACHABLE", language="en", city="Delhi", brand="boAt")
    mock_tms.seed_case(awb="AWB_XP_2", ndr_id="NDR_XP_2", reason_code="CUSTOMER_NOT_REACHABLE", language="en", city="Delhi", brand="boAt")

    app = create_app(settings=test_settings, tms_transport=httpx.MockTransport(mock_tms.handler))
    async with app.router.lifespan_context(app):
        cred, *_ = await _seed_tenant_and_users(app, mock_tms.api_key, name="xp-tenant")
        ing1 = await app.state.ingestion.upsert_ndr_record(tenant_id=cred.tenant_id, ndr_item=mock_tms.ndrs["AWB_XP_1"])
        c1 = await app.state.orchestrator.start_conversation_for_ndr(
            tenant_id=cred.tenant_id,
            shipment_id=ing1.shipment_id,
            ndr_event_id=ing1.ndr_event_id,
            brand_name="boAt",
            item_summary="Buds",
        )
        ing2 = await app.state.ingestion.upsert_ndr_record(tenant_id=cred.tenant_id, ndr_item=mock_tms.ndrs["AWB_XP_2"])
        c2 = await app.state.orchestrator.start_conversation_for_ndr(
            tenant_id=cred.tenant_id,
            shipment_id=ing2.shipment_id,
            ndr_event_id=ing2.ndr_event_id,
            brand_name="boAt",
            item_summary="Speaker",
        )

        # Make both reminder jobs due immediately
        past = dt.datetime.now(dt.timezone.utc) - dt.timedelta(seconds=5)
        async with app.state.session_factory() as session:
            async with session.begin():
                await session.execute(
                    update(ScheduledJob)
                    .where(ScheduledJob.job_type == "no_reply_reminder")
                    .values(run_at=past)
                )

        # Subscribe to Web process TenantEventBus BEFORE spawning separate worker subprocesses
        sse_queue = app.state.event_bus.subscribe(cred.tenant_id)
        await asyncio.sleep(0.3)

        worker_script = (
            "import asyncio, os, sys\n"
            f"sys.path.insert(0, {repr(str(REPO_ROOT / 'backend'))})\n"
            "from app.core.config import Settings\n"
            "from app.core.db import build_engine\n"
            "from sqlalchemy.ext.asyncio import async_sessionmaker, AsyncSession\n"
            "from app.workers.runner import WorkerRunner\n"
            "async def go():\n"
            "  cfg = Settings(database_url=os.environ['DATABASE_URL'],\n"
            "    tenant_hmac_secret='test-hmac-secret-32-bytes-minimum-1234',\n"
            "    key_encryption_secret='test-enc-secret-32-bytes-minimum-12345',\n"
            "    jwt_secret='test-jwt-secret-32-bytes-minimum-12345')\n"
            "  eng = build_engine(cfg.database_url)\n"
            "  sf = async_sessionmaker(bind=eng, class_=AsyncSession, expire_on_commit=False, autoflush=False)\n"
            "  w = WorkerRunner(session_factory=sf, settings=cfg, worker_id=sys.argv[1])\n"
            "  n = await w.process_due_jobs(limit=5)\n"
            "  await w.aclose(); await eng.dispose()\n"
            "  print('PROCESSED=' + str(n))\n"
            "asyncio.run(go())\n"
        )
        env = dict(os.environ)
        env["DATABASE_URL"] = test_settings.database_url
        p1 = subprocess.Popen([sys.executable, "-c", worker_script, "subproc-w1"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)
        p2 = subprocess.Popen([sys.executable, "-c", worker_script, "subproc-w2"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)
        out1, err1 = await asyncio.to_thread(p1.communicate, timeout=20)
        out2, err2 = await asyncio.to_thread(p2.communicate, timeout=20)
        assert p1.returncode == 0, err1
        assert p2.returncode == 0, err2

        m1 = int(re.search(r"PROCESSED=(\d+)", out1).group(1))
        m2 = int(re.search(r"PROCESSED=(\d+)", out2).group(1))
        # Exactly 2 total reminder jobs processed across the two competing OS processes (zero duplicates!)
        assert m1 + m2 == 2

        # Verify each conversation received AT MOST ONE reminder message
        async with app.state.session_factory() as session:
            rem_events = (
                await session.execute(
                    select(TimelineEvent).where(TimelineEvent.event_type == "reminder_sent")
                )
            ).scalars().all()
            assert len(rem_events) == 2

        # Verify PostgreSQL LISTEN/NOTIFY delivered worker-generated events to Web SSE queue!
        received_events = []
        deadline = asyncio.get_running_loop().time() + 4.0
        while len(received_events) < 2 and asyncio.get_running_loop().time() < deadline:
            try:
                ev = await asyncio.wait_for(sse_queue.get(), timeout=0.5)
                received_events.append(ev)
            except asyncio.TimeoutError:
                break
        assert len(received_events) >= 2
        assert all(ev.event == "message.created" for ev in received_events[:2])
        first_id = received_events[0].id

        # Verify Last-Event-ID replay on reconnect works cleanly
        replay_q = app.state.event_bus.subscribe(cred.tenant_id, last_event_id=first_id)
        replayed = []
        while not replay_q.empty():
            replayed.append(replay_q.get_nowait())
        assert len(replayed) >= 1
        assert replayed[0].id > first_id
        app.state.event_bus.unsubscribe(cred.tenant_id, sse_queue)
        app.state.event_bus.unsubscribe(cred.tenant_id, replay_q)


# ---------------------------------------------------------------------------
# PART 11: Embedded Worker in FastAPI Lifespan (Render Free Single-Container)
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_embedded_worker_in_web_lifespan_render_free(
    db_engine, test_settings: Settings
) -> None:
    """
    Verifies single-container Render Free deployment (`ENABLE_EMBEDDED_WORKER=true`):
    - Embedded worker runs NDR polling, due reminder jobs, write reconciliation,
      opt-out retries, and ephemeral credential TTL cleanup inside FastAPI lifespan.
    - Admin health reports `worker_alive=True`.
    - Duplicate polling/job execution does not occur when another worker ticks concurrently.
    - `/api/eval/*`, RBAC, STOP, idempotency, and rate limits remain intact.
    - `render.yaml` has zero paid `starter` workers.
    """
    render_cfg = (REPO_ROOT / "render.yaml").read_text(encoding="utf-8")
    assert "plan: free" in render_cfg
    assert "plan: starter" not in render_cfg
    assert "dockerCommand:" not in render_cfg
    assert "ENABLE_EMBEDDED_WORKER" in render_cfg

    start_script_bytes = (REPO_ROOT / "backend" / "start-web.sh").read_bytes()
    assert b"\r" not in start_script_bytes
    start_script = start_script_bytes.decode("utf-8")
    assert start_script.startswith("#!/bin/sh\n")
    assert "cd /app/backend" in start_script
    assert "alembic upgrade head" in start_script
    assert 'exec uvicorn app.main:app --host 0.0.0.0 --port "${PORT:-10000}"' in start_script

    dockerfile_txt = (REPO_ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert 'CMD ["/app/backend/start-web.sh"]' in dockerfile_txt
    assert "chmod 0755 /app/backend/start-web.sh" in dockerfile_txt

    mock_tms = MockEvalTms()
    mock_tms.seed_case(
        awb="AWB_EMB_POLL",
        ndr_id="NDR_EMB_POLL",
        reason_code="CUSTOMER_NOT_REACHABLE",
        language="en",
        city="Delhi",
        brand="boAt",
    )
    mock_tms.seed_case(
        awb="AWB_EMB_REC",
        ndr_id="NDR_EMB_REC",
        reason_code="FUTURE_DELIVERY_REQUESTED",
        language="en",
        city="Mumbai",
        brand="Plum",
    )

    cfg_emb = test_settings.model_copy(
        update={
            "enable_embedded_worker": True,
            "enable_eval_hooks": True,
            "demo_auth_enabled": False,
            "poll_interval_seconds": 60,
        }
    )
    app = create_app(settings=cfg_emb, tms_transport=httpx.MockTransport(mock_tms.handler))
    async with app.router.lifespan_context(app):
        assert hasattr(app.state, "worker_runner")
        cred, _, _, u_admin = await _seed_tenant_and_users(app, mock_tms.api_key, name="emb-tenant")

        # Seed an expired ephemeral evaluation credential to verify cleanup
        async with app.state.session_factory() as session:
            async with session.begin():
                eph_t = Tenant(name="eph-expired", status="active")
                session.add(eph_t)
                await session.flush()
                session.add(
                    TenantCredential(
                        tenant_id=eph_t.id,
                        api_key_hmac="expired_hmac_embedded_test_0001",
                        encrypted_api_key=app.state.tenant_svc._encryptor.encrypt_text("sk_expired_eph"),
                        is_ephemeral=True,
                        expires_at=dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=1),
                    )
                )

        # Seed a pending `reconcile_write` job + a due `no_reply_reminder` job
        valid_date, _, _ = _valid_ist_dates()
        ing_rec = await app.state.ingestion.upsert_ndr_record(
            tenant_id=cred.tenant_id, ndr_item=mock_tms.ndrs["AWB_EMB_REC"]
        )
        c_rec = await app.state.orchestrator.start_conversation_for_ndr(
            tenant_id=cred.tenant_id,
            shipment_id=ing_rec.shipment_id,
            ndr_event_id=ing_rec.ndr_event_id,
            brand_name="Plum",
            item_summary="Serum",
        )
        past = dt.datetime.now(dt.timezone.utc) - dt.timedelta(seconds=30)
        async with app.state.session_factory() as session:
            async with session.begin():
                att = TmsWriteAttempt(
                    tenant_id=cred.tenant_id,
                    shipment_id=ing_rec.shipment_id,
                    conversation_id=c_rec.conversation_id,
                    action_type="reattempt",
                    claim_owner="emb-pre-restart",
                    request_payload_enc=app.state.outbox._encryptor.encrypt_json(
                        {"date": valid_date, "slot": "morning", "note": "embedded reconcile"}
                    ),
                    status="pending_reconciliation",
                )
                session.add(att)
                await session.flush()
                session.add(
                    ScheduledJob(
                        tenant_id=cred.tenant_id,
                        job_type="reconcile_write",
                        conversation_id=c_rec.conversation_id,
                        target_ref=att.id,
                        run_at=past,
                        status="pending",
                    )
                )
                await session.execute(
                    update(ScheduledJob)
                    .where(
                        ScheduledJob.conversation_id == c_rec.conversation_id,
                        ScheduledJob.job_type == "no_reply_reminder",
                    )
                    .values(run_at=past)
                )

        # Wait for the embedded worker loop (initial_delay=1.0s) to execute a full tick
        deadline = asyncio.get_running_loop().time() + 8.0
        ready = False
        while asyncio.get_running_loop().time() < deadline:
            async with app.state.session_factory() as session:
                polled_sh = (
                    await session.execute(
                        select(Shipment).where(
                            Shipment.tenant_id == cred.tenant_id,
                            Shipment.awb == "AWB_EMB_POLL",
                        )
                    )
                ).scalar_one_or_none()
                conv_rec = (
                    await session.execute(select(Conversation).where(Conversation.id == c_rec.conversation_id))
                ).scalar_one()
                hb = (
                    await session.execute(
                        select(ScheduledJob).where(
                            ScheduledJob.tenant_id == cred.tenant_id,
                            ScheduledJob.job_type == "worker_heartbeat",
                            ScheduledJob.status == "worker_state",
                        )
                    )
                ).scalar_one_or_none()
            if polled_sh is not None and conv_rec.status == "resolved_rescued" and hb is not None:
                ready = True
                break
            await asyncio.sleep(0.25)

        assert ready, "Embedded worker did not complete poll + reconcile + heartbeat in time"
        assert mock_tms.shipments["AWB_EMB_REC"]["status"] == "REATTEMPT_SCHEDULED"
        assert mock_tms.post_counts.get("AWB_EMB_REC", 0) == 1

        async with app.state.session_factory() as session:
            eph_cred = (
                await session.execute(
                    select(TenantCredential).where(TenantCredential.api_key_hmac == "expired_hmac_embedded_test_0001")
                )
            ).scalar_one_or_none()
            assert eph_cred is None

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://emb") as client:
            # 1) Admin health confirms embedded worker is alive & DEMO_AUTH_ENABLED=false
            await client.post("/api/auth/login", json={"email": u_admin.email, "password": "Pass123!"})
            h_adm = await client.get("/api/admin/health")
            assert h_adm.status_code == 200
            assert h_adm.json()["worker"]["alive"] is True
            assert "-embedded-" in (h_adm.json()["worker"]["worker_id"] or "")
            assert h_adm.json()["poller"]["poll_lag_seconds"] is not None

            cfg_resp = await client.get("/api/auth/config")
            assert cfg_resp.json()["demo_auth_enabled"] is False
            assert (await client.post("/api/auth/login", json={"demo_role": "ndr_agent"})).status_code == 403

            # 2) Calling a second worker tick concurrently must NOT double-poll or double-reconcile
            peer = WorkerRunner(
                session_factory=app.state.session_factory,
                settings=cfg_emb,
                tms_transport=httpx.MockTransport(mock_tms.handler),
                worker_id="peer-check",
            )
            peer_stats = await peer.run_once(run_poll=True, run_full_reconcile=False)
            await peer.aclose()
            assert peer_stats["polled_new_ndrs"] == 0
            assert mock_tms.post_counts.get("AWB_EMB_REC", 0) == 1

            # 3) Public evaluation hooks & STOP still work while embedded worker is running
            ev = await client.post(
                "/api/eval/conversations",
                json={"awb": "AWB_EMB_POLL", "tms_api_key": mock_tms.api_key},
            )
            assert ev.status_code == 200
            ev_cid = ev.json()["conversation_id"]
            ev_stop = await client.post(f"/api/eval/conversations/{ev_cid}/messages", json={"text": "STOP"})
            assert ev_stop.status_code == 200
            assert mock_tms.shipments["AWB_EMB_POLL"]["opted_out"] is True


# ---------------------------------------------------------------------------
# PART 12: Idempotent Concurrent Brand/Shipment/NDR Ingestion & Seed Rerun
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_idempotent_concurrent_brand_shipment_ndr_and_seed_rerun(
    db_engine, test_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """
    Reproduces and verifies fixes for Render seeding/ingestion failures:
    - Existing Brand ('Wakefit') + concurrent ingestion of same brand/AWB/NDR never raises
      UniqueViolationError on uq_brands_tenant_name, uq_shipments_tenant_awb, or uq_ndr_events_tenant_ndr_id.
    - Rerunning seed_demo after partial failure preserves existing tenant, encrypted TMS key,
      existing users/passwords, and existing conversations without creating duplicates.
    """
    from scripts.seed_demo import seed_demo  # noqa: E402

    mock_tms = MockEvalTms()
    mock_tms.seed_case(
        awb="AWB_WAKE_1",
        ndr_id="NDR_WAKE_1",
        reason_code="CUSTOMER_NOT_REACHABLE",
        language="en",
        city="Delhi",
        brand="Wakefit",
    )
    mock_tms.seed_case(
        awb="AWB_WAKE_2",
        ndr_id="NDR_WAKE_2",
        reason_code="ADDRESS_ISSUE",
        language="hinglish",
        city="Mumbai",
        brand="Wakefit",
    )
    mock_tms.seed_case(
        awb="AWB_BOAT_1",
        ndr_id="NDR_BOAT_1",
        reason_code="COD_NOT_READY",
        language="hi",
        city="Pune",
        brand="boAt",
    )
    mock_tms.seed_case(
        awb="AWB_PLUM_1",
        ndr_id="NDR_PLUM_1",
        reason_code="FUTURE_DELIVERY_REQUESTED",
        language="en",
        city="Chennai",
        brand="Plum",
    )

    cfg = test_settings.model_copy(
        update={
            "tms_api_key": mock_tms.api_key,
            "demo_auth_enabled": False,
            "tms_rpm_ceiling": 30,
        }
    )
    app = create_app(settings=cfg, tms_transport=httpx.MockTransport(mock_tms.handler))
    async with app.router.lifespan_context(app):
        # 1) Create pilot tenant + pre-existing Brand 'Wakefit' + 1 pre-existing user (simulating partial run)
        cred = await app.state.tenant_svc.create_tenant_with_key(
            name="dellivery-pilot", api_key=mock_tms.api_key, is_ephemeral=False
        )
        orig_pwd_hash = hash_password("ExistingOpsPwd#999")
        async with app.state.session_factory() as session:
            async with session.begin():
                pre_wakefit = Brand(tenant_id=cred.tenant_id, name="Wakefit")
                session.add(pre_wakefit)
                await session.flush()
                wakefit_id = pre_wakefit.id
                session.add(
                    User(
                        tenant_id=cred.tenant_id,
                        email="ritu.opshead@dellivery.example",
                        name="Ritu Malhotra",
                        role="ops_head",
                        password_hash=orig_pwd_hash,
                        is_active=True,
                    )
                )

        # 2) Concurrent ingestion of identical + different shipments under existing brand 'Wakefit'
        concurrent_tasks = [
            app.state.ingestion.upsert_ndr_record(
                tenant_id=cred.tenant_id,
                ndr_item=mock_tms.ndrs["AWB_WAKE_1"],
                shipment_json=mock_tms.shipments["AWB_WAKE_1"],
            )
            for _ in range(4)
        ] + [
            app.state.ingestion.upsert_ndr_record(
                tenant_id=cred.tenant_id,
                ndr_item=mock_tms.ndrs["AWB_WAKE_2"],
                shipment_json=mock_tms.shipments["AWB_WAKE_2"],
            )
            for _ in range(4)
        ]
        results = await asyncio.gather(*concurrent_tasks)
        # Exactly one upsert per NDR gets is_new_ndr=True; existing Wakefit brand ID is reused
        wake1_new = [r for r in results if r.ndr_id == "NDR_WAKE_1" and r.is_new_ndr]
        wake2_new = [r for r in results if r.ndr_id == "NDR_WAKE_2" and r.is_new_ndr]
        assert len(wake1_new) == 1
        assert len(wake2_new) == 1
        assert len({r.shipment_id for r in results if r.awb == "AWB_WAKE_1"}) == 1

        # 3) Concurrent /api/eval/conversations against existing 'Wakefit' also succeeds cleanly
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://idem") as client:
            ev1, ev2 = await asyncio.gather(
                client.post("/api/eval/conversations", json={"awb": "AWB_WAKE_1", "tms_api_key": mock_tms.api_key}),
                client.post("/api/eval/conversations", json={"awb": "AWB_WAKE_1", "tms_api_key": mock_tms.api_key}),
            )
            assert ev1.status_code == 200 and ev2.status_code == 200
            assert ev1.json()["conversation_id"] == ev2.json()["conversation_id"]

        # Note: AWB_WAKE_2 now has an NdrEvent WITHOUT a conversation (simulating interrupted partial seed!)
        # 4) Run seed_demo twice after partial failure with SEED_* env vars
        monkeypatch.setenv("SEED_OPS_HEAD_PASSWORD", "NewAttemptIgnored#123")
        monkeypatch.setenv("SEED_AGENT_PASSWORD", "AgentPwd#123")
        monkeypatch.setenv("SEED_ADMIN_PASSWORD", "AdminPwd#123")

        seed_run1 = await seed_demo(
            poll_pages=1,
            max_ndrs=50,
            tms_transport=httpx.MockTransport(mock_tms.handler),
            settings_override=cfg,
            session_factory_override=app.state.session_factory,
        )
        assert seed_run1["tenant_id"] == str(cred.tenant_id)
        assert seed_run1["credential_id"] == str(cred.credential_id)
        assert seed_run1["users_created"] == 2  # agent + admin created; existing ops_head untouched
        # Recovered orphaned AWB_WAKE_2 + started new AWB_BOAT_1 & AWB_PLUM_1 (AWB_WAKE_1 already had conv)
        assert seed_run1["conversations_started"] == 3

        # Run seed_demo a second time completely cleanly -> zero duplicates, zero changes
        seed_run2 = await seed_demo(
            poll_pages=1,
            max_ndrs=50,
            tms_transport=httpx.MockTransport(mock_tms.handler),
            settings_override=cfg,
            session_factory_override=app.state.session_factory,
        )
        assert seed_run2["tenant_id"] == str(cred.tenant_id)
        assert seed_run2["credential_id"] == str(cred.credential_id)
        assert seed_run2["users_created"] == 0
        assert seed_run2["conversations_started"] == 0

        # Verify DB invariants preserved
        async with app.state.session_factory() as session:
            tenants_cnt = (await session.execute(select(Tenant))).scalars().all()
            wake_brands = (
                await session.execute(
                    select(Brand).where(Brand.tenant_id == cred.tenant_id, Brand.name == "Wakefit")
                )
            ).scalars().all()
            ops_user = (
                await session.execute(
                    select(User).where(User.email == "ritu.opshead@dellivery.example")
                )
            ).scalar_one()
            all_users = (await session.execute(select(User).where(User.tenant_id == cred.tenant_id))).scalars().all()
            all_convs = (
                await session.execute(select(Conversation).where(Conversation.tenant_id == cred.tenant_id))
            ).scalars().all()
            assert len(tenants_cnt) == 1
            assert len(wake_brands) == 1
            assert wake_brands[0].id == wakefit_id
            assert ops_user.password_hash == orig_pwd_hash  # existing user credentials preserved
            assert len(all_users) == 3
            assert len(all_convs) == 4  # 1 conversation per unique NDR event
