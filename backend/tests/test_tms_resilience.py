from __future__ import annotations

import asyncio
import json
import uuid
from typing import Any

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.crypto import FieldEncryptor
from app.integrations.rate_limiter import SharedPostgresRateLimiter
from app.integrations.tms_client import MalformedPincodeError, TmsClient
from app.models.tables import Brand, Conversation, NdrEvent, Shipment, TimelineEvent, TmsWriteAttempt
from app.services.tenants import TenantService
from app.services.tms_outbox import TmsOutboxService, WriteClaimConflictError


class FakeTmsServer:
    """In-memory mock TMS implementing Day 1 verified sandbox behavior + fault injection."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.ndrs: dict[int, list[dict[str, Any]]] = {}
        self.shipments: dict[str, dict[str, Any]] = {}
        self.pincodes: dict[str, dict[str, Any]] = {
            "600020": {"pincode": "600020", "valid": True, "serviceable": True},
            "110001": {"pincode": "110001", "valid": True, "serviceable": False},
        }
        self.fail_500_remaining = 0
        self.fail_429_remaining = 0
        self.drop_after_commit_remaining = 0
        self.idem_cache: dict[tuple[str, str], dict[str, Any]] = {}
        self.post_reattempt_count = 0
        self.post_payment_count = 0

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        query = dict(request.url.params)
        body = json.loads(request.content.decode("utf-8")) if request.content else {}
        idem = request.headers.get("Idempotency-Key")
        self.calls.append({"method": request.method, "path": path, "query": query, "idem": idem})

        if path == "/v1/ndr":
            page = int(query.get("page", "1"))
            data = self.ndrs.get(page, [])
            next_page = page + 1 if (page + 1) in self.ndrs else None
            return httpx.Response(200, json={"data": data, "page": page, "per_page": 50, "total": 120, "next_page": next_page})

        if path.startswith("/v1/pincodes/"):
            pin = path.split("/")[-1]
            info = self.pincodes.get(pin, {"pincode": pin, "valid": len(pin) == 6 and pin.isdigit(), "serviceable": False})
            return httpx.Response(200, json=info)

        if path.startswith("/v1/shipments/") and request.method == "GET":
            awb = path.split("/")[-1]
            return httpx.Response(200, json=self.shipments[awb])

        if path.startswith("/v1/shipments/") and request.method == "POST":
            parts = path.strip("/").split("/")
            awb, action = parts[2], parts[3]

            if self.fail_429_remaining > 0:
                self.fail_429_remaining -= 1
                return httpx.Response(429, headers={"Retry-After": "1"}, json={"error": {"code": "RATE_LIMITED"}})

            if self.fail_500_remaining > 0:
                self.fail_500_remaining -= 1
                return httpx.Response(500, json={"error": {"code": "INTERNAL_ERROR"}})

            if idem and (path, idem) in self.idem_cache:
                return httpx.Response(200, json=self.idem_cache[(path, idem)])

            sh = self.shipments[awb]
            if action == "reattempt":
                self.post_reattempt_count += 1
                sh["status"] = "REATTEMPT_SCHEDULED"
                sh["next_attempt"] = {"date": body["date"], "slot": body["slot"]}
                sh["timeline"].append({"at": "2026-12-22T12:00:00Z", "event": "REATTEMPT_SCHEDULED", "detail": f"{body['date']} {body['slot']}: {body.get('note', '')}"})
            elif action == "address":
                sh["address"] = dict(body)
                sh["timeline"].append({"at": "2026-12-22T12:00:00Z", "event": "ADDRESS_UPDATED", "detail": f"{body['line1']}, {body['pincode']}"})
            elif action == "payment-mode":
                self.post_payment_count += 1
                sh["payment_mode"] = "PREPAID_PENDING"
                sh["payment_link"] = f"https://pay.dellivery.example/{awb}"
                sh["timeline"].append({"at": "2026-12-22T12:00:00Z", "event": "PAYMENT_LINK_SENT", "detail": sh["payment_link"]})
            elif action == "rto":
                sh["status"] = "RTO_CONFIRMED"
                sh["timeline"].append({"at": "2026-12-22T12:00:00Z", "event": "RTO_CONFIRMED", "detail": body["reason"]})
            elif action == "opt-out":
                sh["opted_out"] = True
                sh["timeline"].append({"at": "2026-12-22T12:00:00Z", "event": "CUSTOMER_OPTED_OUT", "detail": ""})

            resp_payload = {
                "awb": awb,
                "status": sh["status"],
                "next_attempt": sh.get("next_attempt"),
                "address": sh["address"],
                "payment_mode": sh["payment_mode"],
                "payment_link": sh.get("payment_link"),
                "opted_out": sh["opted_out"],
            }
            if idem:
                self.idem_cache[(path, idem)] = resp_payload

            if self.drop_after_commit_remaining > 0:
                self.drop_after_commit_remaining -= 1
                raise httpx.ReadTimeout("Simulated socket drop after TMS commit", request=request)

            return httpx.Response(200, json=resp_payload)

        return httpx.Response(404, json={"error": {"code": "NOT_FOUND"}})


async def _seed_shipment(
    session_factory: async_sessionmaker[AsyncSession],
    test_settings: Settings,
    awb: str = "DLV_TEST_001",
    api_key: str = "sk_resilience_test_1",
):
    tenant_svc = TenantService(session_factory, test_settings)
    cred = await tenant_svc.create_tenant_with_key(name=f"tenant-{awb}", api_key=api_key)
    async with session_factory() as session:
        async with session.begin():
            brand = Brand(tenant_id=cred.tenant_id, name="Wakefit")
            session.add(brand)
            await session.flush()
            sh = Shipment(tenant_id=cred.tenant_id, brand_id=brand.id, awb=awb)
            session.add(sh)
            await session.flush()
            return cred, sh


async def test_pagination_ignores_unsorted_timestamps_and_local_pincode_reject(
    session_factory: async_sessionmaker[AsyncSession],
    test_settings: Settings,
) -> None:
    cred, _ = await _seed_shipment(session_factory, test_settings, awb="DLV_PAGE_1")
    fake = FakeTmsServer()
    # Out-of-order attempted_at across page 1 and page 2 (like verified live sandbox)
    fake.ndrs = {
        1: [{"ndr_id": "N1", "attempted_at": "2026-12-19T10:00:00Z"}, {"ndr_id": "N2", "attempted_at": "2026-12-18T05:00:00Z"}],
        2: [{"ndr_id": "N3", "attempted_at": "2026-12-21T09:00:00Z"}],
    }
    limiter = SharedPostgresRateLimiter(session_factory, rpm_ceiling=25)
    client = TmsClient(
        base_url="https://mock.tms",
        rate_limiter=limiter,
        transport=httpx.MockTransport(fake.handler),
    )
    try:
        all_items = await client.iter_all_open_ndrs(
            tenant_id=cred.tenant_id, credential_id=cred.credential_id, api_key=cred.api_key
        )
        assert [i["ndr_id"] for i in all_items] == ["N1", "N2", "N3"]

        # Malformed 5-digit pincode MUST be rejected locally without hitting TMS
        calls_before = len(fake.calls)
        with pytest.raises(MalformedPincodeError):
            await client.check_pincode(
                tenant_id=cred.tenant_id, credential_id=cred.credential_id, api_key=cred.api_key, pincode="41102"
            )
        assert len(fake.calls) == calls_before

        # Valid 6-digit serviceable pincode checks TMS
        pin_res = await client.check_pincode(
            tenant_id=cred.tenant_id, credential_id=cred.credential_id, api_key=cred.api_key, pincode="600020"
        )
        assert pin_res["serviceable"] is True
    finally:
        await client.aclose()


async def test_http_500_recovery_reuses_identical_idempotency_key(
    session_factory: async_sessionmaker[AsyncSession],
    test_settings: Settings,
) -> None:
    cred, sh = await _seed_shipment(session_factory, test_settings, awb="DLV_500_001")
    fake = FakeTmsServer()
    fake.shipments[sh.awb] = {
        "awb": sh.awb,
        "status": "NDR",
        "payment_mode": "COD",
        "next_attempt": None,
        "address": {"line1": "Old", "city": "Mumbai", "pincode": "400013"},
        "opted_out": False,
        "timeline": [],
    }
    fake.fail_500_remaining = 2

    limiter = SharedPostgresRateLimiter(session_factory, rpm_ceiling=25)
    client = TmsClient(base_url="https://mock.tms", rate_limiter=limiter, transport=httpx.MockTransport(fake.handler))
    outbox = TmsOutboxService(session_factory, client, test_settings)
    try:
        claim = await outbox.acquire_claim(
            tenant_id=cred.tenant_id,
            shipment_id=sh.id,
            conversation_id=None,
            action_type="reattempt",
            payload={"date": "2026-12-23", "slot": "evening", "note": "retry test"},
            claim_owner="test-worker",
        )
        outcome = await outbox.execute_claimed_write(
            attempt_id=claim.id,
            credential_id=cred.credential_id,
            api_key=cred.api_key,
            awb=sh.awb,
            sync_budget_seconds=10.0,
        )
        assert outcome.status == "confirmed"
        post_calls = [c for c in fake.calls if c["method"] == "POST"]
        assert len(post_calls) == 3
        assert len({c["idem"] for c in post_calls}) == 1
        assert fake.post_reattempt_count == 1
    finally:
        await client.aclose()


async def test_http_429_retry_after_recovery(
    session_factory: async_sessionmaker[AsyncSession],
    test_settings: Settings,
) -> None:
    cred, sh = await _seed_shipment(session_factory, test_settings, awb="DLV_429_001")
    fake = FakeTmsServer()
    fake.shipments[sh.awb] = {
        "awb": sh.awb,
        "status": "NDR",
        "payment_mode": "COD",
        "next_attempt": None,
        "address": {"line1": "Old", "city": "Mumbai", "pincode": "400013"},
        "opted_out": False,
        "timeline": [],
    }
    fake.fail_429_remaining = 1

    limiter = SharedPostgresRateLimiter(session_factory, rpm_ceiling=25)
    client = TmsClient(base_url="https://mock.tms", rate_limiter=limiter, transport=httpx.MockTransport(fake.handler))
    outbox = TmsOutboxService(session_factory, client, test_settings)
    try:
        claim = await outbox.acquire_claim(
            tenant_id=cred.tenant_id,
            shipment_id=sh.id,
            conversation_id=None,
            action_type="reattempt",
            payload={"date": "2026-12-23", "slot": "morning", "note": "429 test"},
            claim_owner="test-worker",
        )
        outcome = await outbox.execute_claimed_write(
            attempt_id=claim.id,
            credential_id=cred.credential_id,
            api_key=cred.api_key,
            awb=sh.awb,
            sync_budget_seconds=10.0,
        )
        assert outcome.status == "confirmed"
        post_calls = [c for c in fake.calls if c["method"] == "POST"]
        assert len(post_calls) == 2
        assert len({c["idem"] for c in post_calls}) == 1
    finally:
        await client.aclose()


async def test_lost_response_reconciliation_no_duplicate_reschedule_and_prepaid_link(
    session_factory: async_sessionmaker[AsyncSession],
    test_settings: Settings,
) -> None:
    cred, sh = await _seed_shipment(session_factory, test_settings, awb="DLV_LOST_001")
    fake = FakeTmsServer()
    fake.shipments[sh.awb] = {
        "awb": sh.awb,
        "status": "NDR",
        "payment_mode": "COD",
        "next_attempt": None,
        "address": {"line1": "Old", "city": "Mumbai", "pincode": "400013"},
        "opted_out": False,
        "timeline": [],
    }
    fake.drop_after_commit_remaining = 1  # POST commits then socket drops!

    limiter = SharedPostgresRateLimiter(session_factory, rpm_ceiling=25)
    client = TmsClient(base_url="https://mock.tms", rate_limiter=limiter, transport=httpx.MockTransport(fake.handler))
    outbox = TmsOutboxService(session_factory, client, test_settings)
    enc = FieldEncryptor(test_settings.key_encryption_secret)
    try:
        claim = await outbox.acquire_claim(
            tenant_id=cred.tenant_id,
            shipment_id=sh.id,
            conversation_id=None,
            action_type="payment_mode",
            payload={"mode": "prepaid"},
            claim_owner="ai-orchestrator",
        )
        outcome = await outbox.execute_claimed_write(
            attempt_id=claim.id,
            credential_id=cred.credential_id,
            api_key=cred.api_key,
            awb=sh.awb,
            sync_budget_seconds=10.0,
        )
        assert outcome.status == "reconciled_confirmed"
        assert outcome.payment_link == "https://pay.dellivery.example/DLV_LOST_001"
        assert fake.post_payment_count == 1  # ZERO duplicate POSTs!

        async with session_factory() as session:
            row = (await session.execute(select(TmsWriteAttempt).where(TmsWriteAttempt.id == claim.id))).scalar_one()
            assert row.status == "reconciled_confirmed"
            decrypted_summary = enc.decrypt_json(row.response_summary_enc)
            assert decrypted_summary["payment_link"] == "https://pay.dellivery.example/DLV_LOST_001"
            events = (
                await session.execute(
                    select(TimelineEvent.event_type).where(TimelineEvent.shipment_id == sh.id)
                )
            ).scalars().all()
            assert "tms_write_reconciled" in events
    finally:
        await client.aclose()


async def test_atomic_write_claim_prevents_concurrent_double_booking(
    session_factory: async_sessionmaker[AsyncSession],
    test_settings: Settings,
) -> None:
    cred, sh = await _seed_shipment(session_factory, test_settings, awb="DLV_CLAIM_001")
    fake = FakeTmsServer()
    limiter = SharedPostgresRateLimiter(session_factory, rpm_ceiling=25)
    client = TmsClient(base_url="https://mock.tms", rate_limiter=limiter, transport=httpx.MockTransport(fake.handler))
    outbox = TmsOutboxService(session_factory, client, test_settings)
    try:
        claim1 = await outbox.acquire_claim(
            tenant_id=cred.tenant_id,
            shipment_id=sh.id,
            conversation_id=None,
            action_type="reattempt",
            payload={"date": "2026-12-23", "slot": "evening", "note": "first"},
            claim_owner="ai",
        )
        # Second concurrent non-opt-out claim MUST fail atomically (409 guard)
        with pytest.raises(WriteClaimConflictError):
            await outbox.acquire_claim(
                tenant_id=cred.tenant_id,
                shipment_id=sh.id,
                conversation_id=None,
                action_type="rto",
                payload={"reason": "manual override"},
                claim_owner="operator:fatima",
            )

        # Opt-out (`STOP`) is fail-closed and ALWAYS permitted even while another write claim exists
        stop_claim = await outbox.acquire_claim(
            tenant_id=cred.tenant_id,
            shipment_id=sh.id,
            conversation_id=None,
            action_type="opt_out",
            payload={},
            claim_owner="stop_guard",
        )
        assert stop_claim.id != claim1.id

        # Takeover cancels un-dispatched pending AI claim
        cancelled = await outbox.cancel_pending_ai_claims(sh.id)
        assert cancelled == 1
        res = await outbox.execute_claimed_write(
            attempt_id=claim1.id,
            credential_id=cred.credential_id,
            api_key=cred.api_key,
            awb=sh.awb,
        )
        assert res.status == "cancelled"
        assert fake.calls == []
    finally:
        await client.aclose()
