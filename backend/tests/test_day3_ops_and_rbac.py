from __future__ import annotations

import datetime as dt
import json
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
from app.main import create_app  # noqa: E402
from app.models.tables import Conversation, ScheduledJob, Shipment, TimelineEvent, User  # noqa: E402
from eval.mocks.mock_tms import MockEvalTms  # noqa: E402


def _valid_ist_date_and_sunday() -> tuple[str, str]:
    ist = ZoneInfo("Asia/Kolkata")
    today = dt.datetime.now(ist).date()
    valid = next(
        (today + dt.timedelta(days=off)).isoformat()
        for off in (1, 2, 3, 0)
        if (today + dt.timedelta(days=off)).weekday() != 6
    )
    # Next Sunday (weekday == 6)
    days_to_sun = (6 - today.weekday()) % 7
    if days_to_sun == 0:
        days_to_sun = 7
    sunday = (today + dt.timedelta(days=days_to_sun)).isoformat()
    return valid, sunday


async def _seed_rbac_world(app, mock_tms: MockEvalTms) -> dict[str, object]:
    cred_a = await app.state.tenant_svc.create_tenant_with_key(
        name="pilot-alpha", api_key=mock_tms.api_key
    )
    cred_b = await app.state.tenant_svc.create_tenant_with_key(
        name="pilot-beta", api_key="sk_tenant_b_isolated_key_999"
    )
    async with app.state.session_factory() as session:
        async with session.begin():
            u_ops = User(
                tenant_id=cred_a.tenant_id,
                email="ops@alpha.test",
                name="Ritu Head",
                role="ops_head",
                password_hash=hash_password("Pass123!"),
            )
            u_agent = User(
                tenant_id=cred_a.tenant_id,
                email="agent@alpha.test",
                name="Fatima Agent",
                role="ndr_agent",
                password_hash=hash_password("Pass123!"),
            )
            u_admin = User(
                tenant_id=cred_a.tenant_id,
                email="admin@alpha.test",
                name="Karan Admin",
                role="admin",
                password_hash=hash_password("Pass123!"),
            )
            u_beta = User(
                tenant_id=cred_b.tenant_id,
                email="agent@beta.test",
                name="Beta Agent",
                role="ndr_agent",
                password_hash=hash_password("Pass123!"),
            )
            session.add_all([u_ops, u_agent, u_admin, u_beta])

    mock_tms.seed_case(
        awb="AWB_DAY3_1",
        ndr_id="NDR_D3_1",
        reason_code="CUSTOMER_NOT_REACHABLE",
        language="hinglish",
        city="Mumbai",
        brand="Wakefit",
        phone="9876541521",
        line1="Flat 101 Lotus Apt",
    )
    mock_tms.seed_case(
        awb="AWB_DAY3_2",
        ndr_id="NDR_D3_2",
        reason_code="ADDRESS_ISSUE",
        language="en",
        city="Chennai",
        brand="Boat",
        phone="9123456780",
        line1="Old Road 44",
    )

    ing1 = await app.state.ingestion.upsert_ndr_record(
        tenant_id=cred_a.tenant_id, ndr_item=mock_tms.ndrs["AWB_DAY3_1"]
    )
    conv1 = await app.state.orchestrator.start_conversation_for_ndr(
        tenant_id=cred_a.tenant_id,
        shipment_id=ing1.shipment_id,
        ndr_event_id=ing1.ndr_event_id,
        brand_name=ing1.brand_name,
        item_summary=ing1.item_summary,
        channel_source="simulator",
        delivery_telemetry_source="simulated",
    )
    ing2 = await app.state.ingestion.upsert_ndr_record(
        tenant_id=cred_a.tenant_id, ndr_item=mock_tms.ndrs["AWB_DAY3_2"]
    )
    conv2 = await app.state.orchestrator.start_conversation_for_ndr(
        tenant_id=cred_a.tenant_id,
        shipment_id=ing2.shipment_id,
        ndr_event_id=ing2.ndr_event_id,
        brand_name=ing2.brand_name,
        item_summary=ing2.item_summary,
        channel_source="simulator",
        delivery_telemetry_source="simulated",
    )
    return {
        "tenant_a": cred_a.tenant_id,
        "tenant_b": cred_b.tenant_id,
        "awb1": "AWB_DAY3_1",
        "conv1": str(conv1.conversation_id),
        "awb2": "AWB_DAY3_2",
        "conv2": str(conv2.conversation_id),
        "sh1_id": ing1.shipment_id,
        "sh2_id": ing2.shipment_id,
    }


async def _login_client(client: httpx.AsyncClient, email: str, password: str = "Pass123!") -> dict[str, str]:
    r = await client.post("/api/auth/login", json={"email": email, "password": password})
    assert r.status_code == 200, r.text
    csrf = client.cookies.get(CSRF_COOKIE_NAME, "")
    assert csrf
    return {CSRF_HEADER_NAME: csrf}


async def test_auth_rbac_csrf_and_tenant_isolation(db_engine, test_settings: Settings) -> None:
    mock_tms = MockEvalTms()
    app = create_app(settings=test_settings, tms_transport=httpx.MockTransport(mock_tms.handler))
    async with app.router.lifespan_context(app):
        world = await _seed_rbac_world(app, mock_tms)

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            # Unauthenticated -> 401
            assert (await client.get("/api/ops/shipments")).status_code == 401
            assert (await client.get("/api/sse/ops?once=true")).status_code == 401

            # Login as admin -> allowed admin routes, blocked from reveal-phone & takeover
            csrf_admin = await _login_client(client, "admin@alpha.test")
            me = await client.get("/api/auth/me")
            assert me.status_code == 200 and me.json()["role"] == "admin"

            # CSRF enforcement on cookie-auth POST without X-CSRF-Token header
            assert (await client.post("/api/admin/poll-now")).status_code == 403
            assert (await client.post("/api/admin/poll-now", headers=csrf_admin)).status_code == 200

            assert (await client.post(f"/api/ops/shipments/{world['awb1']}/reveal-phone", headers=csrf_admin)).status_code == 403
            assert (await client.post(f"/api/ops/conversations/{world['conv1']}/takeover", headers=csrf_admin)).status_code == 403
            assert (await client.get("/api/admin/health")).status_code == 200

            # Login as ndr_agent -> allowed ops & simulator, blocked from admin endpoints
            csrf_agent = await _login_client(client, "agent@alpha.test")
            assert (await client.post("/api/admin/poll-now", headers=csrf_agent)).status_code == 403
            assert (await client.post("/api/admin/tenants", json={"name": "x"}, headers=csrf_agent)).status_code == 403

            # Verify phones masked in list & revealed ONLY via audited endpoint
            q_resp = await client.get("/api/ops/shipments?awb=AWB_DAY3_1")
            assert q_resp.status_code == 200
            items = q_resp.json()["items"]
            assert len(items) == 1
            assert items[0]["phone_masked"] == "******1521"
            assert "9876541521" not in q_resp.text

            rev = await client.post(f"/api/ops/shipments/{world['awb1']}/reveal-phone", headers=csrf_agent)
            assert rev.status_code == 200 and rev.json()["phone"] == "9876541521"

            det = await client.get(f"/api/ops/shipments/{world['awb1']}")
            assert det.status_code == 200
            assert any(ev["event_type"] == "pii_revealed" for ev in det.json()["timeline"])

        # Separate client logged in as Tenant B agent -> ZERO Tenant A visibility!
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as beta_client:
            csrf_beta = await _login_client(beta_client, "agent@beta.test")
            assert (await beta_client.get("/api/ops/shipments")).json()["total"] == 0
            assert (await beta_client.get(f"/api/ops/shipments/{world['awb1']}")).status_code == 404
            assert (await beta_client.post(f"/api/ops/conversations/{world['conv1']}/takeover", headers=csrf_beta)).status_code == 404
            assert (await beta_client.post(f"/api/simulator/conversations/{world['conv1']}/messages", json={"text": "hi"}, headers=csrf_beta)).status_code == 404

    # Disabled demo auth must reject demo_role login with 403
    cfg_no_demo = test_settings.model_copy(update={"demo_auth_enabled": False})
    app_no_demo = create_app(settings=cfg_no_demo, tms_transport=httpx.MockTransport(mock_tms.handler))
    async with app_no_demo.router.lifespan_context(app_no_demo):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app_no_demo), base_url="http://test") as c2:
            assert (await c2.post("/api/auth/login", json={"demo_role": "ndr_agent"})).status_code == 403


async def test_simulator_takeover_resume_stop_and_manual_actions(db_engine, test_settings: Settings) -> None:
    mock_tms = MockEvalTms()
    cfg = test_settings.model_copy(update={"tms_rpm_ceiling": 30})
    app = create_app(settings=cfg, tms_transport=httpx.MockTransport(mock_tms.handler))
    async with app.router.lifespan_context(app):
        world = await _seed_rbac_world(app, mock_tms)
        valid_date, next_sunday = _valid_ist_date_and_sunday()

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            csrf = await _login_client(client, "agent@alpha.test")

            # E2E Test 2: Send Hinglish message through simulator -> uses real AI conversation engine
            sim_open = await client.post("/api/simulator/conversations", json={"awb": world["awb1"]}, headers=csrf)
            assert sim_open.status_code == 200
            sim_data = sim_open.json()
            assert sim_data["delivery_telemetry_source"] == "simulated"
            # Pick "Kal" on Friday so +2d ("Parso") doesn't land on Sunday
            hinglish_day = "Kal" if (dt.datetime.now(ZoneInfo("Asia/Kolkata")).date() + dt.timedelta(days=2)).weekday() == 6 else "Parso"
            sim_msg = await client.post(
                f"/api/simulator/conversations/{world['conv1']}/messages",
                json={"text": f"{hinglish_day} shaam bhej do bhaiya"},
                headers=csrf,
            )
            assert sim_msg.status_code == 200
            assert sim_msg.json()["status"] == "awaiting_confirmation"
            assert sim_msg.json()["delivery_telemetry_source"] == "simulated"

            # E2E Test 3 & 4: Takeover -> cancels pending jobs & pauses AI; customer reply gets 0 AI replies!
            to_resp = await client.post(f"/api/ops/conversations/{world['conv1']}/takeover", headers=csrf)
            assert to_resp.status_code == 200
            assert to_resp.json()["control_mode"] == "human_active"

            # Verify queued jobs were cancelled in PostgreSQL
            async with app.state.session_factory() as session:
                jobs = (
                    await session.execute(
                        select(ScheduledJob).where(ScheduledJob.conversation_id == uuid.UUID(str(world["conv1"])))
                    )
                ).scalars().all()
                assert all(j.status == "cancelled" for j in jobs)

            blocked_ai = await client.post(
                f"/api/simulator/conversations/{world['conv1']}/messages",
                json={"text": "Haan sahi hai"},
                headers=csrf,
            )
            assert blocked_ai.status_code == 200
            assert blocked_ai.json()["messages"] == []  # AI is paused!

            # Operator sends manual message cleanly
            op_msg = await client.post(
                f"/api/ops/conversations/{world['conv1']}/messages",
                json={"text": "Namaste! Main Fatima hoon, aapka slot confirm kar rahi hoon."},
                headers=csrf,
            )
            assert op_msg.status_code == 200

            # Safe resume works when non-terminal & non-opted-out
            res_ok = await client.post(
                f"/api/ops/conversations/{world['conv1']}/resume",
                json={"confirm": True, "context_summary": "Customer clarified evening slot; resuming AI"},
                headers=csrf,
            )
            assert res_ok.status_code == 200 and res_ok.json()["control_mode"] == "ai_active"

            # Take over again before manual action test
            await client.post(f"/api/ops/conversations/{world['conv1']}/takeover", headers=csrf)

            # Policy validation on manual reattempt (Sunday rejected, unconfirmed rejected)
            assert (
                await client.post(
                    f"/api/ops/shipments/{world['awb1']}/actions/reattempt",
                    json={"confirm": False, "date": valid_date, "slot": "evening"},
                    headers=csrf,
                )
            ).status_code == 400
            assert (
                await client.post(
                    f"/api/ops/shipments/{world['awb1']}/actions/reattempt",
                    json={"confirm": True, "date": next_sunday, "slot": "evening"},
                    headers=csrf,
                )
            ).status_code == 400

            # E2E Test 6: Valid manual reattempt -> commits to TMS & prevents duplicate manual action!
            man_ok = await client.post(
                f"/api/ops/shipments/{world['awb1']}/actions/reattempt",
                json={"confirm": True, "date": valid_date, "slot": "evening", "note": "Verified on call"},
                headers=csrf,
            )
            assert man_ok.status_code == 200
            assert mock_tms.shipments["AWB_DAY3_1"]["status"] == "REATTEMPT_SCHEDULED"

            # Duplicate action & resume after confirmed terminal write both return 409!
            assert (
                await client.post(
                    f"/api/ops/shipments/{world['awb1']}/actions/rto",
                    json={"confirm": True, "reason": "Duplicate check"},
                    headers=csrf,
                )
            ).status_code == 409
            assert (
                await client.post(
                    f"/api/ops/conversations/{world['conv1']}/resume",
                    json={"confirm": True, "context_summary": "Should fail after terminal write"},
                    headers=csrf,
                )
            ).status_code == 409

            # E2E Test 7: Simulate in-flight TMS write -> conflicting manual action returns HTTP 409!
            claim = await app.state.outbox.acquire_claim(
                tenant_id=world["tenant_a"],
                shipment_id=world["sh2_id"],
                conversation_id=uuid.UUID(str(world["conv2"])),
                action_type="address",
                payload={"line1": "Inflight", "landmark": "L", "city": "Chennai", "pincode": "600020"},
                claim_owner="ai_inflight",
            )
            conflict = await client.post(
                f"/api/ops/shipments/{world['awb2']}/actions/rto",
                json={"confirm": True, "reason": "Customer refused"},
                headers=csrf,
            )
            assert conflict.status_code == 409

            # Clean up in-flight claim, trigger STOP on conv2 -> resume rejected (409) & manual message blocked (403)
            await app.state.outbox.cancel_pending_ai_claims(world["sh2_id"])
            stop_msg = await client.post(
                f"/api/simulator/conversations/{world['conv2']}/messages",
                json={"text": "STOP"},
                headers=csrf,
            )
            assert stop_msg.json()["opted_out"] is True
            assert (
                await client.post(
                    f"/api/ops/conversations/{world['conv2']}/resume",
                    json={"confirm": True, "context_summary": "Try reverse stop"},
                    headers=csrf,
                )
            ).status_code == 409
            assert (
                await client.post(
                    f"/api/ops/conversations/{world['conv2']}/messages",
                    json={"text": "Manual after stop"},
                    headers=csrf,
                )
            ).status_code == 403


async def test_sse_stream_filters_queue_buckets_admin_and_metrics(db_engine, test_settings: Settings) -> None:
    mock_tms = MockEvalTms()
    app = create_app(settings=test_settings, tms_transport=httpx.MockTransport(mock_tms.handler))
    async with app.router.lifespan_context(app):
        world = await _seed_rbac_world(app, mock_tms)

        # Publish events for Tenant A AND Tenant B -> Tenant A SSE must ONLY see Tenant A events!
        app.state.event_bus.publish(world["tenant_a"], "ndr.ingested", {"awb": "AWB_TENANT_A"})
        app.state.event_bus.publish(world["tenant_b"], "ndr.ingested", {"awb": "AWB_TENANT_B"})

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            csrf_ops = await _login_client(client, "ops@alpha.test")
            sse_resp = await client.get("/api/sse/ops?once=true", headers={"Last-Event-ID": "0"})
            assert sse_resp.status_code == 200
            assert "AWB_TENANT_A" in sse_resp.text
            assert "AWB_TENANT_B" not in sse_resp.text

            # Queue filters & metrics
            all_q = await client.get("/api/ops/shipments?queue_bucket=ai_active&brand=Wakefit&reason_code=CUSTOMER_NOT_REACHABLE")
            assert all_q.status_code == 200
            assert all_q.json()["total"] == 1
            assert all_q.json()["items"][0]["awb"] == "AWB_DAY3_1"

            metrics = await client.get("/api/ops/metrics")
            assert metrics.status_code == 200
            mdata = metrics.json()
            assert mdata["total_ndrs"] == 2
            assert mdata["rescued_shipments"] == 0

            # Admin webhook registration & webhook wake-up & audit export
            csrf_adm = await _login_client(client, "admin@alpha.test")
            wh_reg = await client.post(
                "/api/admin/register-webhook",
                json={"url": "https://demo.accio.test/api/webhooks/tms"},
                headers=csrf_adm,
            )
            assert wh_reg.status_code == 200 and wh_reg.json()["registered"] is True
            exp = await client.get("/api/admin/audit-export?format=json")
            assert exp.status_code == 200 and exp.json()["count"] >= 2
