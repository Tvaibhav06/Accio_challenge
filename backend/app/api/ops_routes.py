from __future__ import annotations

import asyncio
import datetime as dt
import re
import statistics
import uuid
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import desc, select, update

from app.agents.extractors import (
    extract_address_fields,
    extract_ist_date_and_slot,
)
from app.core.auth import AuthenticatedUser, require_roles
from app.core.config import Settings
from app.core.crypto import FieldEncryptor
from app.integrations.rate_limiter import RateLimitBudgetExceededError, SharedPostgresRateLimiter
from app.integrations.tms_client import MalformedPincodeError, TmsClient, TmsError, TmsRateLimitError
from app.models.tables import (
    Brand,
    Conversation,
    CostRecord,
    Message,
    NdrEvent,
    OptOut,
    ScheduledJob,
    Shipment,
    TimelineEvent,
    TmsWriteAttempt,
    User,
)
from app.services.events import TenantEventBus
from app.services.tenants import TenantService
from app.services.tms_outbox import TmsOutboxService, WriteClaimConflictError
from app.workers.job_queue import JobQueueService

router = APIRouter(tags=["operations"])

_TERMINAL_WRITE_ACTIONS = ("reattempt", "address", "payment_mode", "rto", "opt_out")
_CONFIRMED_STATUSES = ("confirmed", "reconciled_confirmed")


class TakeoverResponse(BaseModel):
    conversation_id: str
    control_mode: str
    assigned_user_id: str
    cancelled_jobs: int
    cancelled_pending_writes: int
    active_write_in_progress: bool


class ResumeRequest(BaseModel):
    confirm: bool = False
    context_summary: str = Field(min_length=3, max_length=1000)


class OperatorMessageRequest(BaseModel):
    text: str = Field(min_length=1, max_length=4000)


class EscalateRequest(BaseModel):
    reason: str = Field(min_length=3, max_length=500)


class ManualActionRequest(BaseModel):
    confirm: bool = False
    date: str | None = None
    slot: str | None = None
    note: str | None = None
    line1: str | None = None
    landmark: str | None = None
    city: str | None = None
    pincode: str | None = None
    customer_consent: bool = False
    reason: str | None = None


def _parse_iso_date(value: str | None, end_of_day: bool = False) -> dt.datetime | None:
    if not value:
        return None
    d = dt.date.fromisoformat(value.strip())
    t = dt.time(23, 59, 59) if end_of_day else dt.time(0, 0, 0)
    return dt.datetime.combine(d, t, tzinfo=dt.timezone.utc)


def _match_queue_bucket(
    bucket: str,
    *,
    sh: Shipment,
    conv: Conversation | None,
    has_pending_reconcile: bool,
) -> bool:
    status_val = conv.status if conv else "awaiting_reply"
    control_val = conv.control_mode if conv else "ai_active"
    if bucket == "all":
        return True
    if bucket == "escalated":
        return status_val == "escalated"
    if bucket == "pending_reconciliation":
        return status_val == "pending_reconciliation" or has_pending_reconcile
    if bucket == "rescued":
        return status_val == "resolved_rescued"
    if bucket == "rto_opted_out":
        return status_val in ("resolved_rto", "opted_out") or sh.opted_out
    if bucket == "human_active":
        return control_val == "human_active" and status_val not in (
            "resolved_rescued",
            "resolved_rto",
            "opted_out",
            "closed",
        )
    if bucket == "ai_active":
        return control_val == "ai_active" and status_val in (
            "awaiting_reply",
            "reminder_sent",
            "awaiting_confirmation",
            "executing_write",
        )
    return True


@router.get("/api/ops/shipments")
async def list_ops_shipments(
    request: Request,
    queue_bucket: str = "all",
    awb: str = "",
    status_filter: str | None = Query(default=None, alias="status"),
    brand: str | None = None,
    reason_code: str | None = None,
    language: str | None = None,
    control_mode: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    pending_reconcile: bool | None = None,
    escalated_only: bool | None = None,
    page: int = 1,
    per_page: int = 25,
    user: AuthenticatedUser = Depends(require_roles("ndr_agent", "ops_head", "admin")),
) -> dict[str, Any]:
    session_factory = request.app.state.session_factory
    dt_from = _parse_iso_date(date_from, end_of_day=False) if date_from else None
    dt_to = _parse_iso_date(date_to, end_of_day=True) if date_to else None

    async with session_factory() as session:
        # Fetch shipments + latest NDR + latest conversation for this tenant
        sh_rows = (
            await session.execute(
                select(Shipment, Brand)
                .outerjoin(Brand, Brand.id == Shipment.brand_id)
                .where(Shipment.tenant_id == user.tenant_id)
            )
        ).all()
        users_map = {
            u.id: u.name
            for u in (
                await session.execute(select(User).where(User.tenant_id == user.tenant_id))
            ).scalars().all()
        }

        ndr_rows = (
            await session.execute(
                select(NdrEvent)
                .where(NdrEvent.tenant_id == user.tenant_id)
                .order_by(desc(NdrEvent.attempted_at))
            )
        ).scalars().all()
        latest_ndr_by_sh: dict[uuid.UUID, NdrEvent] = {}
        for n in ndr_rows:
            latest_ndr_by_sh.setdefault(n.shipment_id, n)

        conv_rows = (
            await session.execute(
                select(Conversation)
                .where(Conversation.tenant_id == user.tenant_id)
                .order_by(desc(Conversation.updated_at))
            )
        ).scalars().all()
        latest_conv_by_sh: dict[uuid.UUID, Conversation] = {}
        for c in conv_rows:
            latest_conv_by_sh.setdefault(c.shipment_id, c)

        write_rows = (
            await session.execute(
                select(TmsWriteAttempt)
                .where(TmsWriteAttempt.tenant_id == user.tenant_id)
                .order_by(desc(TmsWriteAttempt.updated_at))
            )
        ).scalars().all()
        inflight_sh_ids: set[uuid.UUID] = set()
        pending_rec_sh_ids: set[uuid.UUID] = set()
        latest_write_by_sh: dict[uuid.UUID, TmsWriteAttempt] = {}
        for w in write_rows:
            latest_write_by_sh.setdefault(w.shipment_id, w)
            if w.status in ("attempted", "uncertain", "pending_reconciliation") and w.action_type != "opt_out":
                inflight_sh_ids.add(w.shipment_id)
            if w.status in ("uncertain", "pending_reconciliation"):
                pending_rec_sh_ids.add(w.shipment_id)

        bucket_counts = {
            "escalated": 0,
            "ai_active": 0,
            "human_active": 0,
            "pending_reconciliation": 0,
            "rescued": 0,
            "rto_opted_out": 0,
            "all": 0,
        }

        filtered: list[dict[str, Any]] = []
        awb_q = awb.strip().lower()
        brand_q = brand.strip().lower() if brand else None

        for sh, br in sh_rows:
            ndr = latest_ndr_by_sh.get(sh.id)
            if ndr is None:
                continue
            conv = latest_conv_by_sh.get(sh.id)
            has_pending_rec = sh.id in pending_rec_sh_ids
            has_inflight = sh.id in inflight_sh_ids
            latest_w = latest_write_by_sh.get(sh.id)
            b_name = br.name if br else "Dellivery"
            first_name = (sh.customer_name or "Customer").strip().split()[0]
            lang_val = conv.active_language if conv else (sh.preferred_language or "en")
            status_val = conv.status if conv else "awaiting_reply"
            control_val = conv.control_mode if conv else "ai_active"

            # Apply shared filters first (excluding queue_bucket so bucket counts stay useful)
            if awb_q and awb_q not in sh.awb.lower():
                continue
            if brand_q and brand_q != b_name.lower():
                continue
            if reason_code and ndr.reason_code != reason_code:
                continue
            if language and lang_val != language:
                continue
            if status_filter and status_val != status_filter:
                continue
            if control_mode and control_val != control_mode:
                continue
            if dt_from and ndr.attempted_at < dt_from:
                continue
            if dt_to and ndr.attempted_at > dt_to:
                continue
            if pending_reconcile is True and not has_pending_rec:
                continue
            if escalated_only is True and status_val != "escalated":
                continue

            for bk in bucket_counts:
                if _match_queue_bucket(bk, sh=sh, conv=conv, has_pending_reconcile=has_pending_rec):
                    bucket_counts[bk] += 1

            if not _match_queue_bucket(queue_bucket, sh=sh, conv=conv, has_pending_reconcile=has_pending_rec):
                continue

            last_activity = (conv.updated_at if conv else ndr.attempted_at)
            filtered.append(
                {
                    "awb": sh.awb,
                    "brand": b_name,
                    "customer_first_name": first_name,
                    "phone_masked": sh.customer_phone_masked,
                    "reason_code": ndr.reason_code,
                    "language": lang_val,
                    "conversation_id": str(conv.id) if conv else None,
                    "conversation_status": status_val,
                    "control_mode": control_val,
                    "assigned_operator": users_map.get(conv.assigned_user_id) if conv and conv.assigned_user_id else None,
                    "outcome_action": conv.outcome_action if conv else None,
                    "escalation_reason": conv.escalation_reason if conv else None,
                    "has_inflight_write": has_inflight,
                    "pending_action_status": latest_w.status if latest_w else None,
                    "opted_out": sh.opted_out or status_val == "opted_out",
                    "cod_amount": float(sh.cod_amount),
                    "payment_mode": sh.payment_mode,
                    "attempted_at": ndr.attempted_at.isoformat(),
                    "sla_deadline_at": ndr.sla_deadline_at.isoformat(),
                    "last_activity_at": last_activity.isoformat(),
                }
            )

        # Priority triage ordering: escalated / pending_reconcile / human_active / newest
        def _sort_key(item: dict[str, Any]) -> tuple[int, str]:
            prio = 3
            if item["conversation_status"] == "escalated":
                prio = 0
            elif item["has_inflight_write"]:
                prio = 1
            elif item["control_mode"] == "human_active":
                prio = 2
            return (prio, item["last_activity_at"])

        filtered.sort(key=lambda x: (_sort_key(x)[0], -dt.datetime.fromisoformat(x["last_activity_at"]).timestamp()))

        capped_per = max(1, min(per_page, 100))
        safe_page = max(1, page)
        total = len(filtered)
        start = (safe_page - 1) * capped_per
        paged = filtered[start : start + capped_per]

    return {
        "items": paged,
        "page": safe_page,
        "per_page": capped_per,
        "total": total,
        "bucket_counts": bucket_counts,
    }


@router.get("/api/ops/shipments/{awb}")
async def get_ops_shipment_detail(
    awb: str,
    request: Request,
    user: AuthenticatedUser = Depends(require_roles("ndr_agent", "ops_head", "admin")),
) -> dict[str, Any]:
    settings: Settings = request.app.state.settings
    session_factory = request.app.state.session_factory
    encryptor = FieldEncryptor(settings.key_encryption_secret)

    async with session_factory() as session:
        sh = (
            await session.execute(
                select(Shipment).where(Shipment.tenant_id == user.tenant_id, Shipment.awb == awb)
            )
        ).scalar_one_or_none()
        if sh is None:
            raise HTTPException(status_code=404, detail="Shipment not found")

        br = (await session.execute(select(Brand).where(Brand.id == sh.brand_id))).scalar_one_or_none()
        ndr = (
            await session.execute(
                select(NdrEvent)
                .where(NdrEvent.tenant_id == user.tenant_id, NdrEvent.shipment_id == sh.id)
                .order_by(desc(NdrEvent.attempted_at))
            )
        ).scalars().first()
        convs = (
            await session.execute(
                select(Conversation)
                .where(Conversation.tenant_id == user.tenant_id, Conversation.shipment_id == sh.id)
                .order_by(desc(Conversation.created_at))
            )
        ).scalars().all()
        active_conv = convs[0] if convs else None

        msgs_out = []
        if active_conv is not None:
            msgs = (
                await session.execute(
                    select(Message)
                    .where(Message.conversation_id == active_conv.id)
                    .order_by(Message.created_at.asc())
                )
            ).scalars().all()
            for m in msgs:
                msgs_out.append(
                    {
                        "id": str(m.id),
                        "direction": m.direction,
                        "sender_type": m.sender_type,
                        "operator_id": str(m.operator_id) if m.operator_id else None,
                        "text": encryptor.decrypt_text(m.body_display_enc),
                        "language": m.language,
                        "channel_source": m.channel_source,
                        "delivery_telemetry_source": m.delivery_telemetry_source,
                        "delivery_status": m.delivery_status,
                        "created_at": m.created_at.isoformat(),
                    }
                )

        writes = (
            await session.execute(
                select(TmsWriteAttempt)
                .where(TmsWriteAttempt.tenant_id == user.tenant_id, TmsWriteAttempt.shipment_id == sh.id)
                .order_by(desc(TmsWriteAttempt.created_at))
            )
        ).scalars().all()

        timeline = (
            await session.execute(
                select(TimelineEvent)
                .where(TimelineEvent.tenant_id == user.tenant_id, TimelineEvent.shipment_id == sh.id)
                .order_by(TimelineEvent.created_at.asc())
            )
        ).scalars().all()

        assigned_name = None
        if active_conv and active_conv.assigned_user_id:
            assigned_user = (
                await session.execute(select(User).where(User.id == active_conv.assigned_user_id))
            ).scalar_one_or_none()
            assigned_name = assigned_user.name if assigned_user else None

    address_obj = encryptor.decrypt_json(sh.address_enc) if sh.address_enc else None
    structured_outcome = (
        encryptor.decrypt_json(active_conv.structured_outcome_enc)
        if active_conv and active_conv.structured_outcome_enc
        else None
    )

    write_items = []
    next_attempt = None
    payment_link = None
    has_inflight = False
    has_terminal_confirmed = False
    for w in writes:
        resp_summary = encryptor.decrypt_json(w.response_summary_enc) if w.response_summary_enc else {}
        if w.status in ("attempted", "uncertain", "pending_reconciliation") and w.action_type != "opt_out":
            has_inflight = True
        if w.status in _CONFIRMED_STATUSES and w.action_type in _TERMINAL_WRITE_ACTIONS:
            has_terminal_confirmed = True
        if not next_attempt and resp_summary.get("next_attempt"):
            next_attempt = resp_summary["next_attempt"]
        if not payment_link and resp_summary.get("payment_link"):
            payment_link = resp_summary["payment_link"]
        write_items.append(
            {
                "id": str(w.id),
                "action_type": w.action_type,
                "status": w.status,
                "http_status": w.http_status,
                "retry_count": w.retry_count,
                "claim_owner": w.claim_owner,
                "last_error": w.last_error,
                "created_at": w.created_at.isoformat(),
                "updated_at": w.updated_at.isoformat(),
            }
        )

    return {
        "shipment": {
            "id": str(sh.id),
            "awb": sh.awb,
            "brand": br.name if br else "Dellivery",
            "customer_first_name": (sh.customer_name or "Customer").strip().split()[0],
            "phone_masked": sh.customer_phone_masked,
            "preferred_language": sh.preferred_language,
            "payment_mode": sh.payment_mode,
            "cod_amount": float(sh.cod_amount),
            "tms_status": sh.tms_status,
            "final_delivery_status": sh.final_delivery_status,
            "opted_out": sh.opted_out,
            "city": sh.city,
            "pincode": sh.pincode,
            "address": address_obj,
            "next_attempt": next_attempt,
            "payment_link": payment_link,
        },
        "ndr": {
            "ndr_id": ndr.ndr_id,
            "reason_code": ndr.reason_code,
            "courier_remark": ndr.courier_remark,
            "attempt_no": ndr.attempt_no,
            "attempted_at": ndr.attempted_at.isoformat(),
            "tms_status": ndr.tms_status,
            "sla_deadline_at": ndr.sla_deadline_at.isoformat(),
            "first_contacted_at": ndr.first_contacted_at.isoformat() if ndr.first_contacted_at else None,
            "resolved_at": ndr.resolved_at.isoformat() if ndr.resolved_at else None,
        }
        if ndr
        else None,
        "conversation": {
            "id": str(active_conv.id),
            "status": active_conv.status,
            "control_mode": active_conv.control_mode,
            "assigned_user_id": str(active_conv.assigned_user_id) if active_conv.assigned_user_id else None,
            "assigned_operator": assigned_name,
            "active_language": active_conv.active_language,
            "current_intent": active_conv.current_intent,
            "outcome_action": active_conv.outcome_action,
            "structured_outcome": structured_outcome,
            "escalation_reason": active_conv.escalation_reason,
            "opt_out_ack_sent": active_conv.opt_out_ack_sent,
            "has_inflight_write": has_inflight,
            "has_terminal_confirmed_write": has_terminal_confirmed,
        }
        if active_conv
        else None,
        "messages": msgs_out,
        "tms_write_attempts": write_items,
        "timeline": [
            {
                "id": str(ev.id),
                "event_type": ev.event_type,
                "actor_type": ev.actor_type,
                "actor_id": ev.actor_id,
                "actor_role": ev.actor_role,
                "metadata": ev.metadata_json,
                "created_at": ev.created_at.isoformat(),
            }
            for ev in timeline
        ],
    }


@router.post("/api/ops/shipments/{awb}/reveal-phone")
async def reveal_phone(
    awb: str,
    request: Request,
    user: AuthenticatedUser = Depends(require_roles("ndr_agent", "ops_head")),
) -> dict[str, str]:
    settings: Settings = request.app.state.settings
    session_factory = request.app.state.session_factory
    events: TenantEventBus = request.app.state.event_bus
    encryptor = FieldEncryptor(settings.key_encryption_secret)

    async with session_factory() as session:
        async with session.begin():
            sh = (
                await session.execute(
                    select(Shipment).where(Shipment.tenant_id == user.tenant_id, Shipment.awb == awb)
                )
            ).scalar_one_or_none()
            if sh is None:
                raise HTTPException(status_code=404, detail="Shipment not found")
            if not sh.customer_phone_enc:
                raise HTTPException(status_code=404, detail="No encrypted phone stored")
            raw_phone = encryptor.decrypt_text(sh.customer_phone_enc)
            conv = (
                await session.execute(
                    select(Conversation)
                    .where(Conversation.tenant_id == user.tenant_id, Conversation.shipment_id == sh.id)
                    .order_by(desc(Conversation.created_at))
                )
            ).scalars().first()
            session.add(
                TimelineEvent(
                    tenant_id=user.tenant_id,
                    shipment_id=sh.id,
                    conversation_id=conv.id if conv else None,
                    event_type="pii_revealed",
                    actor_type="operator",
                    actor_id=str(user.id),
                    actor_role=user.role,
                    metadata_json={"field": "phone"},
                )
            )
    events.publish(user.tenant_id, "conversation.updated", {"awb": awb, "event": "pii_revealed"})
    return {"awb": awb, "phone": raw_phone}


@router.post("/api/ops/conversations/{conversation_id}/takeover", response_model=TakeoverResponse)
async def takeover_conversation(
    conversation_id: str,
    request: Request,
    user: AuthenticatedUser = Depends(require_roles("ndr_agent", "ops_head")),
) -> TakeoverResponse:
    try:
        conv_uuid = uuid.UUID(conversation_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail="Conversation not found") from exc

    session_factory = request.app.state.session_factory
    outbox: TmsOutboxService = request.app.state.outbox
    events: TenantEventBus = request.app.state.event_bus

    async with session_factory() as session:
        async with session.begin():
            conv = (
                await session.execute(
                    select(Conversation)
                    .where(Conversation.id == conv_uuid, Conversation.tenant_id == user.tenant_id)
                    .with_for_update()
                )
            ).scalar_one_or_none()
            if conv is None:
                raise HTTPException(status_code=404, detail="Conversation not found")
            sh = (await session.execute(select(Shipment).where(Shipment.id == conv.shipment_id))).scalar_one()

            if sh.opted_out or conv.status == "opted_out":
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Cannot take over an opted-out conversation",
                )

            conv.control_mode = "human_active"
            conv.assigned_user_id = user.id

            job_res = await session.execute(
                update(ScheduledJob)
                .where(
                    ScheduledJob.conversation_id == conv.id,
                    ScheduledJob.status.in_(["pending", "leased"]),
                )
                .values(status="cancelled", locked_until=None)
            )
            cancelled_jobs = int(job_res.rowcount or 0)

            claim_res = await session.execute(
                update(TmsWriteAttempt)
                .where(
                    TmsWriteAttempt.shipment_id == conv.shipment_id,
                    TmsWriteAttempt.status == "pending",
                    TmsWriteAttempt.action_type != "opt_out",
                )
                .values(status="cancelled")
            )
            cancelled_writes = int(claim_res.rowcount or 0)

            session.add(
                TimelineEvent(
                    tenant_id=user.tenant_id,
                    shipment_id=conv.shipment_id,
                    conversation_id=conv.id,
                    event_type="human_takeover",
                    actor_type="operator",
                    actor_id=str(user.id),
                    actor_role=user.role,
                    metadata_json={
                        "cancelled_jobs": cancelled_jobs,
                        "cancelled_pending_writes": cancelled_writes,
                    },
                )
            )
            awb = sh.awb
            shipment_id = conv.shipment_id

    active_inflight = await outbox.has_inflight_write(shipment_id)
    events.publish(
        user.tenant_id,
        "conversation.updated",
        {
            "conversation_id": str(conv_uuid),
            "awb": awb,
            "control_mode": "human_active",
            "assigned_operator": user.name,
            "active_write_in_progress": active_inflight,
        },
    )
    return TakeoverResponse(
        conversation_id=str(conv_uuid),
        control_mode="human_active",
        assigned_user_id=str(user.id),
        cancelled_jobs=cancelled_jobs,
        cancelled_pending_writes=cancelled_writes,
        active_write_in_progress=active_inflight,
    )


@router.post("/api/ops/conversations/{conversation_id}/resume")
async def resume_ai_automation(
    conversation_id: str,
    body: ResumeRequest,
    request: Request,
    user: AuthenticatedUser = Depends(require_roles("ndr_agent", "ops_head")),
) -> dict[str, Any]:
    if not body.confirm:
        raise HTTPException(status_code=400, detail="Explicit confirmation (confirm=true) is required to resume AI")

    try:
        conv_uuid = uuid.UUID(conversation_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail="Conversation not found") from exc

    session_factory = request.app.state.session_factory
    outbox: TmsOutboxService = request.app.state.outbox
    events: TenantEventBus = request.app.state.event_bus

    async with session_factory() as session:
        async with session.begin():
            conv = (
                await session.execute(
                    select(Conversation)
                    .where(Conversation.id == conv_uuid, Conversation.tenant_id == user.tenant_id)
                    .with_for_update()
                )
            ).scalar_one_or_none()
            if conv is None:
                raise HTTPException(status_code=404, detail="Conversation not found")
            sh = (
                await session.execute(select(Shipment).where(Shipment.id == conv.shipment_id).with_for_update())
            ).scalar_one()

            if sh.opted_out or conv.status == "opted_out":
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Shipment is opted out (STOP cannot be reversed).",
                )
            if conv.status in ("closed", "resolved_rescued", "resolved_rto"):
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=f"Cannot resume AI on terminal conversation status '{conv.status}'.",
                )

            terminal_write = (
                await session.execute(
                    select(TmsWriteAttempt.id).where(
                        TmsWriteAttempt.shipment_id == sh.id,
                        TmsWriteAttempt.status.in_(_CONFIRMED_STATUSES),
                        TmsWriteAttempt.action_type.in_(_TERMINAL_WRITE_ACTIONS),
                    )
                )
            ).first()
            if terminal_write is not None:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="A terminal TMS write has already been confirmed for this shipment.",
                )

            inflight = (
                await session.execute(
                    select(TmsWriteAttempt.id).where(
                        TmsWriteAttempt.shipment_id == sh.id,
                        TmsWriteAttempt.status.in_(("pending", "attempted", "uncertain", "pending_reconciliation")),
                    )
                )
            ).first()
            if inflight is not None or conv.status in ("executing_write", "pending_reconciliation"):
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="An active TMS write operation is in flight; await reconciliation before resuming.",
                )

            conv.control_mode = "ai_active"
            if conv.status == "escalated":
                conv.status = "awaiting_reply"
                conv.escalation_reason = None
            conv.off_topic_streak = 0
            conv.discount_streak = 0

            session.add(
                TimelineEvent(
                    tenant_id=user.tenant_id,
                    shipment_id=sh.id,
                    conversation_id=conv.id,
                    event_type="manual_action",
                    actor_type="operator",
                    actor_id=str(user.id),
                    actor_role=user.role,
                    metadata_json={
                        "action": "resume_ai",
                        "context_summary": body.context_summary.strip()[:300],
                    },
                )
            )
            awb = sh.awb

    events.publish(
        user.tenant_id,
        "conversation.updated",
        {"conversation_id": str(conv_uuid), "awb": awb, "control_mode": "ai_active"},
    )
    return {"conversation_id": str(conv_uuid), "control_mode": "ai_active", "status": "awaiting_reply"}


@router.post("/api/ops/conversations/{conversation_id}/messages")
async def send_operator_message(
    conversation_id: str,
    body: OperatorMessageRequest,
    request: Request,
    user: AuthenticatedUser = Depends(require_roles("ndr_agent", "ops_head")),
) -> dict[str, Any]:
    try:
        conv_uuid = uuid.UUID(conversation_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail="Conversation not found") from exc

    settings: Settings = request.app.state.settings
    session_factory = request.app.state.session_factory
    events: TenantEventBus = request.app.state.event_bus
    encryptor = FieldEncryptor(settings.key_encryption_secret)

    async with session_factory() as session:
        async with session.begin():
            conv = (
                await session.execute(
                    select(Conversation)
                    .where(Conversation.id == conv_uuid, Conversation.tenant_id == user.tenant_id)
                    .with_for_update()
                )
            ).scalar_one_or_none()
            if conv is None:
                raise HTTPException(status_code=404, detail="Conversation not found")
            sh = (await session.execute(select(Shipment).where(Shipment.id == conv.shipment_id))).scalar_one()

            if sh.opted_out or conv.status == "opted_out":
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Customer has opted out (STOP); outbound messaging is permanently blocked.",
                )
            if conv.control_mode != "human_active":
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Take over the conversation before sending manual replies.",
                )

            msg_text = body.text.strip()
            msg = Message(
                tenant_id=user.tenant_id,
                conversation_id=conv.id,
                direction="outbound",
                sender_type="operator",
                operator_id=user.id,
                channel_source="ops_console",
                delivery_telemetry_source="simulated",
                body_redacted_for_ai=msg_text,
                body_display_enc=encryptor.encrypt_text(msg_text),
                language=conv.active_language,
                delivery_status="sent",
            )
            session.add(msg)
            await session.flush()
            session.add(
                TimelineEvent(
                    tenant_id=user.tenant_id,
                    shipment_id=sh.id,
                    conversation_id=conv.id,
                    event_type="message_sent",
                    actor_type="operator",
                    actor_id=str(user.id),
                    actor_role=user.role,
                    metadata_json={"channel_source": "ops_console"},
                )
            )
            awb = sh.awb
            msg_id = str(msg.id)
            created_at = msg.created_at.isoformat()

    events.publish(
        user.tenant_id,
        "message.created",
        {"conversation_id": str(conv_uuid), "awb": awb, "sender_type": "operator", "message_id": msg_id},
    )
    return {
        "id": msg_id,
        "text": body.text.strip(),
        "sender_type": "operator",
        "channel_source": "ops_console",
        "delivery_telemetry_source": "simulated",
        "created_at": created_at,
    }


@router.post("/api/ops/conversations/{conversation_id}/escalate")
async def escalate_conversation(
    conversation_id: str,
    body: EscalateRequest,
    request: Request,
    user: AuthenticatedUser = Depends(require_roles("ndr_agent", "ops_head")),
) -> dict[str, Any]:
    try:
        conv_uuid = uuid.UUID(conversation_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail="Conversation not found") from exc

    session_factory = request.app.state.session_factory
    events: TenantEventBus = request.app.state.event_bus

    async with session_factory() as session:
        async with session.begin():
            conv = (
                await session.execute(
                    select(Conversation)
                    .where(Conversation.id == conv_uuid, Conversation.tenant_id == user.tenant_id)
                    .with_for_update()
                )
            ).scalar_one_or_none()
            if conv is None:
                raise HTTPException(status_code=404, detail="Conversation not found")
            if conv.status == "opted_out":
                raise HTTPException(status_code=409, detail="Cannot escalate an opted-out conversation")
            conv.status = "escalated"
            conv.control_mode = "human_active"
            conv.assigned_user_id = user.id
            conv.escalation_reason = body.reason.strip()
            sh = (await session.execute(select(Shipment).where(Shipment.id == conv.shipment_id))).scalar_one()
            session.add(
                TimelineEvent(
                    tenant_id=user.tenant_id,
                    shipment_id=conv.shipment_id,
                    conversation_id=conv.id,
                    event_type="manual_action",
                    actor_type="operator",
                    actor_id=str(user.id),
                    actor_role=user.role,
                    metadata_json={"action": "escalate", "reason": conv.escalation_reason},
                )
            )
            awb = sh.awb

    events.publish(
        user.tenant_id,
        "escalation.created",
        {"conversation_id": str(conv_uuid), "awb": awb, "reason": body.reason.strip()},
    )
    return {"conversation_id": str(conv_uuid), "status": "escalated", "escalation_reason": body.reason.strip()}


@router.post("/api/ops/shipments/{awb}/actions/{action}")
async def execute_manual_tms_action(
    awb: str,
    action: str,
    body: ManualActionRequest,
    request: Request,
    user: AuthenticatedUser = Depends(require_roles("ndr_agent", "ops_head")),
) -> dict[str, Any]:
    normalized_action = action.strip().lower()
    action_map = {
        "reattempt": "reattempt",
        "address": "address",
        "payment-mode": "payment_mode",
        "rto": "rto",
        "opt-out": "opt_out",
    }
    action_type = action_map.get(normalized_action)
    if action_type is None:
        raise HTTPException(status_code=404, detail=f"Unsupported action '{action}'")

    if not body.confirm:
        raise HTTPException(status_code=400, detail="Explicit confirmation (confirm=true) is required")

    settings: Settings = request.app.state.settings
    session_factory = request.app.state.session_factory
    tenant_svc: TenantService = request.app.state.tenant_svc
    tms_client: TmsClient = request.app.state.tms_client
    outbox: TmsOutboxService = request.app.state.outbox
    events: TenantEventBus = request.app.state.event_bus
    encryptor = FieldEncryptor(settings.key_encryption_secret)

    cred = await tenant_svc.get_active_credential_for_tenant(user.tenant_id)
    if cred is None and action_type != "opt_out":
        raise HTTPException(status_code=400, detail="No active TMS credential configured for tenant")

    # Load shipment & latest conversation/NDR
    async with session_factory() as session:
        sh = (
            await session.execute(
                select(Shipment).where(Shipment.tenant_id == user.tenant_id, Shipment.awb == awb)
            )
        ).scalar_one_or_none()
        if sh is None:
            raise HTTPException(status_code=404, detail="Shipment not found")
        ndr = (
            await session.execute(
                select(NdrEvent).where(NdrEvent.shipment_id == sh.id).order_by(desc(NdrEvent.attempted_at))
            )
        ).scalars().first()
        conv = (
            await session.execute(
                select(Conversation).where(Conversation.shipment_id == sh.id).order_by(desc(Conversation.updated_at))
            )
        ).scalars().first()

        if sh.opted_out and action_type != "opt_out":
            raise HTTPException(status_code=409, detail="Shipment is opted out (STOP); TMS actions blocked.")

        if action_type != "opt_out":
            confirmed_existing = (
                await session.execute(
                    select(TmsWriteAttempt.id).where(
                        TmsWriteAttempt.shipment_id == sh.id,
                        TmsWriteAttempt.status.in_(_CONFIRMED_STATUSES),
                        TmsWriteAttempt.action_type.in_(("reattempt", "address", "payment_mode", "rto")),
                    )
                )
            ).first()
            if confirmed_existing is not None:
                raise HTTPException(
                    status_code=409,
                    detail="A terminal TMS action has already been confirmed for this shipment.",
                )

    # Validate payload strictly via shared policy rules (outside DB TX!)
    payload: dict[str, Any]
    if action_type == "reattempt":
        if not body.date or not body.slot:
            raise HTTPException(status_code=400, detail="Both date (YYYY-MM-DD) and slot are required")
        dt_check = extract_ist_date_and_slot(f"{body.date} {body.slot}")
        if dt_check.sunday_rejected:
            raise HTTPException(status_code=400, detail="Sundays are excluded from reattempt scheduling")
        if dt_check.out_of_window or not dt_check.date_iso:
            raise HTTPException(status_code=400, detail="Reattempt date must be today through +3 days in IST")
        if dt_check.slot not in ("morning", "afternoon", "evening"):
            raise HTTPException(status_code=400, detail="Slot must be morning, afternoon, or evening")
        payload = {
            "date": dt_check.date_iso,
            "slot": dt_check.slot,
            "note": (body.note or f"Manual operator reattempt by {user.name}").strip()[:200],
        }
    elif action_type == "address":
        if not body.line1 or not body.landmark or not body.city or not body.pincode:
            raise HTTPException(status_code=400, detail="line1, landmark, city, and 6-digit pincode are required")
        pin = body.pincode.strip()
        if not re.fullmatch(r"\d{6}", pin):
            raise HTTPException(status_code=400, detail="Pincode must be a valid 6-digit number")
        addr_check = extract_address_fields(f"{body.line1}, landmark {body.landmark}, pincode {pin}")
        if not addr_check.house_number_present:
            raise HTTPException(status_code=400, detail="Address line1 must include a house/flat/plot number")
        assert cred is not None
        try:
            pin_res = await tms_client.check_pincode(
                tenant_id=user.tenant_id,
                credential_id=cred.credential_id,
                api_key=cred.api_key,
                pincode=pin,
                priority="high",
            )
        except MalformedPincodeError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except (TmsRateLimitError, RateLimitBudgetExceededError, TmsError) as exc:
            raise HTTPException(status_code=503, detail=f"TMS pincode check unavailable: {type(exc).__name__}") from exc
        if not (pin_res.get("valid") and pin_res.get("serviceable")):
            raise HTTPException(status_code=422, detail="Pincode is not serviceable by Dellivery")
        payload = {
            "line1": body.line1.strip(),
            "landmark": body.landmark.strip(),
            "city": body.city.strip(),
            "pincode": pin,
        }
    elif action_type == "payment_mode":
        if not body.customer_consent:
            raise HTTPException(status_code=400, detail="Explicit customer_consent=true is required for prepaid switch")
        payload = {"mode": "prepaid"}
    elif action_type == "rto":
        reason_str = (body.reason or "").strip()
        if len(reason_str) < 5 or "no_reply" in reason_str.lower():
            raise HTTPException(status_code=400, detail="Explicit customer refusal/operational reason is required (never no_reply)")
        payload = {"reason": reason_str}
    else:  # opt_out (fail-closed local block FIRST before TMS attempt)
        payload = {}
        async with session_factory() as session:
            async with session.begin():
                sh_locked = (await session.execute(select(Shipment).where(Shipment.id == sh.id).with_for_update())).scalar_one()
                sh_locked.opted_out = True
                if sh_locked.customer_phone_hash:
                    existing_oo = (
                        await session.execute(
                            select(OptOut).where(
                                OptOut.tenant_id == user.tenant_id,
                                OptOut.phone_hash == sh_locked.customer_phone_hash,
                            )
                        )
                    ).scalar_one_or_none()
                    if existing_oo is None:
                        session.add(
                            OptOut(
                                tenant_id=user.tenant_id,
                                phone_hash=sh_locked.customer_phone_hash,
                                shipment_id=sh.id,
                                source="operator_manual",
                                tms_synced=False,
                            )
                        )
                if conv is not None:
                    await session.execute(
                        update(Conversation)
                        .where(Conversation.id == conv.id)
                        .values(
                            status="opted_out",
                            control_mode="locked",
                            outcome_action="opt_out",
                            structured_outcome_enc=encryptor.encrypt_json({"action": "opt_out"}),
                        )
                    )
                    await session.execute(
                        update(ScheduledJob)
                        .where(
                            ScheduledJob.conversation_id == conv.id,
                            ScheduledJob.status.in_(["pending", "leased"]),
                        )
                        .values(status="cancelled", locked_until=None)
                    )

    # Acquire atomic write claim -> raises 409 Conflict if AI or another operator write is in flight!
    try:
        claim = await outbox.acquire_claim(
            tenant_id=user.tenant_id,
            shipment_id=sh.id,
            conversation_id=conv.id if conv else None,
            action_type=action_type,
            payload=payload,
            claim_owner=f"operator:{user.id}",
            require_ai_control=False,
        )
    except WriteClaimConflictError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An active TMS write operation is already in flight for this shipment.",
        ) from exc

    if cred is None:
        return {"awb": awb, "action": action_type, "status": "opted_out_local_only"}

    outcome = await outbox.execute_claimed_write(
        attempt_id=claim.id,
        credential_id=cred.credential_id,
        api_key=cred.api_key,
        awb=awb,
        actor_type="operator",
        actor_id=str(user.id),
        actor_role=user.role,
        sync_budget_seconds=settings.sync_eval_timeout_seconds,
    )

    events.publish(
        user.tenant_id,
        "tms_write.updated",
        {"awb": awb, "action_type": action_type, "status": outcome.status},
    )

    if outcome.status == "pending_reconciliation":
        if conv:
            async with session_factory() as session:
                async with session.begin():
                    await session.execute(
                        update(Conversation).where(Conversation.id == conv.id).values(status="pending_reconciliation")
                    )
        raise HTTPException(
            status_code=503,
            detail="TMS write state uncertain; queued in pending_reconciliation worker.",
        )

    if outcome.status == "failed":
        raise HTTPException(
            status_code=outcome.http_status or 422,
            detail=outcome.error_message or "TMS rejected manual operation",
        )

    # Confirmed / reconciled_confirmed -> finalize shipment, conversation & timeline
    now = dt.datetime.now(dt.timezone.utc)
    if action_type == "reattempt":
        final_status = "resolved_rescued"
        canonical_action = "reattempt"
        sh_updates: dict[str, Any] = {"tms_status": "REATTEMPT_SCHEDULED"}
    elif action_type == "address":
        final_status = "resolved_rescued"
        canonical_action = "address_update"
        sh_updates = {"address_enc": encryptor.encrypt_json(payload), "city": payload["city"], "pincode": payload["pincode"]}
    elif action_type == "payment_mode":
        final_status = "resolved_rescued"
        canonical_action = "prepaid"
        sh_updates = {"payment_mode": "PREPAID_PENDING"}
    elif action_type == "rto":
        final_status = "resolved_rto"
        canonical_action = "rto"
        sh_updates = {"tms_status": "RTO_CONFIRMED", "final_delivery_status": "rto"}
    else:
        final_status = "opted_out"
        canonical_action = "opt_out"
        sh_updates = {"opted_out": True}

    async with session_factory() as session:
        async with session.begin():
            await session.execute(update(Shipment).where(Shipment.id == sh.id).values(**sh_updates))
            if action_type == "opt_out":
                await session.execute(update(OptOut).where(OptOut.shipment_id == sh.id).values(tms_synced=True))
            if ndr is not None:
                await session.execute(update(NdrEvent).where(NdrEvent.id == ndr.id).values(resolved_at=now, tms_status="closed"))
            if conv is not None:
                await session.execute(
                    update(Conversation)
                    .where(Conversation.id == conv.id)
                    .values(
                        status=final_status,
                        control_mode="locked",
                        outcome_action=canonical_action,
                        structured_outcome_enc=encryptor.encrypt_json(
                            {"action": canonical_action, **payload, "payment_link": outcome.payment_link}
                        ),
                    )
                )
                await session.execute(
                    update(ScheduledJob)
                    .where(ScheduledJob.conversation_id == conv.id, ScheduledJob.status.in_(["pending", "leased"]))
                    .values(status="cancelled", locked_until=None)
                )
            session.add(
                TimelineEvent(
                    tenant_id=user.tenant_id,
                    shipment_id=sh.id,
                    conversation_id=conv.id if conv else None,
                    event_type="manual_action",
                    actor_type="operator",
                    actor_id=str(user.id),
                    actor_role=user.role,
                    metadata_json={"action": canonical_action, "write_status": outcome.status},
                )
            )

    events.publish(user.tenant_id, "conversation.updated", {"awb": awb, "status": final_status})
    events.publish(user.tenant_id, "metrics.updated", {"awb": awb})
    return {
        "awb": awb,
        "action": canonical_action,
        "write_status": outcome.status,
        "payment_link": outcome.payment_link,
        "final_status": final_status,
    }


@router.get("/api/ops/metrics")
async def get_ops_metrics(
    request: Request,
    brand: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    user: AuthenticatedUser = Depends(require_roles("ops_head", "admin", "ndr_agent")),
) -> dict[str, Any]:
    settings: Settings = request.app.state.settings
    session_factory = request.app.state.session_factory
    dt_from = _parse_iso_date(date_from, end_of_day=False) if date_from else None
    dt_to = _parse_iso_date(date_to, end_of_day=True) if date_to else None
    brand_filter = brand.strip().lower() if brand and brand.strip() else None

    async with session_factory() as session:
        shipments = (await session.execute(select(Shipment).where(Shipment.tenant_id == user.tenant_id))).scalars().all()
        brands_map = {b.id: b.name for b in (await session.execute(select(Brand).where(Brand.tenant_id == user.tenant_id))).scalars().all()}
        all_ndrs = (await session.execute(select(NdrEvent).where(NdrEvent.tenant_id == user.tenant_id))).scalars().all()
        convs = (await session.execute(select(Conversation).where(Conversation.tenant_id == user.tenant_id))).scalars().all()
        writes = (await session.execute(select(TmsWriteAttempt).where(TmsWriteAttempt.tenant_id == user.tenant_id))).scalars().all()
        takeovers = (
            await session.execute(
                select(TimelineEvent.conversation_id).where(
                    TimelineEvent.tenant_id == user.tenant_id,
                    TimelineEvent.event_type == "human_takeover",
                )
            )
        ).scalars().all()
        costs = (await session.execute(select(CostRecord).where(CostRecord.tenant_id == user.tenant_id))).scalars().all()
        outbound_msgs = (
            await session.execute(
                select(Message.conversation_id, Message.delivery_telemetry_source).where(
                    Message.tenant_id == user.tenant_id,
                    Message.direction == "outbound",
                )
            )
        ).all()

    sh_by_id = {s.id: s for s in shipments}
    available_brands = sorted({brands_map.get(s.brand_id, "Dellivery") if s.brand_id else "Dellivery" for s in shipments})

    # Apply brand & date range filters consistently at NDR-event level first, then derive shipment cohort
    ndrs: list[NdrEvent] = []
    for n in all_ndrs:
        sh = sh_by_id.get(n.shipment_id)
        bname = brands_map.get(sh.brand_id, "Dellivery") if sh and sh.brand_id else "Dellivery"
        if brand_filter and bname.lower() != brand_filter:
            continue
        if dt_from and n.attempted_at < dt_from:
            continue
        if dt_to and n.attempted_at > dt_to:
            continue
        ndrs.append(n)

    total_ndrs = len(ndrs)
    scoped_shipment_ids = {n.shipment_id for n in ndrs}
    scoped_ndr_ids = {n.id for n in ndrs}
    unique_shipments = len(scoped_shipment_ids)

    scoped_convs = [c for c in convs if c.shipment_id in scoped_shipment_ids and c.ndr_event_id in scoped_ndr_ids]
    scoped_conv_ids = {c.id for c in scoped_convs}
    conv_by_id = {c.id: c for c in scoped_convs}

    contacted_ndrs = sum(1 for n in ndrs if n.first_contacted_at is not None)
    contacted_shipment_ids = {n.shipment_id for n in ndrs if n.first_contacted_at is not None}
    for conv_id_val, _tel_src in outbound_msgs:
        if conv_id_val in conv_by_id:
            contacted_shipment_ids.add(conv_by_id[conv_id_val].shipment_id)
    contacted_shipments = len(contacted_shipment_ids)
    contacted_shipments_pct = round((contacted_shipments / unique_shipments) * 100.0, 2) if unique_shipments else 0.0

    simulated_outbound = sum(1 for cid, src in outbound_msgs if cid in scoped_conv_ids and src == "simulated")
    verified_provider_outbound = sum(1 for cid, src in outbound_msgs if cid in scoped_conv_ids and src == "provider_webhook")

    within_30m = sum(
        1
        for n in ndrs
        if n.first_contacted_at is not None and n.first_contacted_at <= n.sla_deadline_at
    )
    sla_30m_pct = round((within_30m / total_ndrs) * 100.0, 2) if total_ndrs else 0.0

    scoped_writes = [w for w in writes if w.shipment_id in scoped_shipment_ids]
    confirmed_rescued_sh = {
        w.shipment_id
        for w in scoped_writes
        if w.status in _CONFIRMED_STATUSES and w.action_type in ("reattempt", "address", "payment_mode")
    }
    confirmed_rto_sh = {
        w.shipment_id for w in scoped_writes if w.status in _CONFIRMED_STATUSES and w.action_type == "rto"
    }
    opted_out_sh = {
        sid
        for sid in scoped_shipment_ids
        if (sh_by_id.get(sid) and sh_by_id[sid].opted_out)
        or any(w.shipment_id == sid and w.action_type == "opt_out" and w.status in _CONFIRMED_STATUSES for w in scoped_writes)
    }

    rescued_count = len(confirmed_rescued_sh)
    rto_count = len(confirmed_rto_sh)
    rescue_rate = round((rescued_count / unique_shipments) * 100.0, 2) if unique_shipments else 0.0
    rto_rate = round((rto_count / unique_shipments) * 100.0, 2) if unique_shipments else 0.0

    reattempt_sh_ids = {
        w.shipment_id
        for w in scoped_writes
        if w.status in _CONFIRMED_STATUSES and w.action_type == "reattempt"
    }
    reattempts_delivered = sum(1 for sid in reattempt_sh_ids if sh_by_id.get(sid) and sh_by_id[sid].final_delivery_status == "delivered")
    reattempts_failed = sum(1 for sid in reattempt_sh_ids if sh_by_id.get(sid) and sh_by_id[sid].final_delivery_status in ("failed", "rto"))
    reattempts_awaiting = max(0, len(reattempt_sh_ids) - reattempts_delivered - reattempts_failed)
    known_outcomes = reattempts_delivered + reattempts_failed
    reattempt_success_pct = round((reattempts_delivered / known_outcomes) * 100.0, 2) if known_outcomes else None

    resolved_convs = [c for c in scoped_convs if c.status in ("resolved_rescued", "resolved_rto", "opted_out", "closed")]
    resolved_shipments = len({c.shipment_id for c in resolved_convs})
    pending_cases = sum(
        1
        for c in scoped_convs
        if c.status in ("awaiting_reply", "reminder_sent", "awaiting_confirmation", "executing_write", "pending_reconciliation", "escalated")
    )
    res_durations = [
        max(0.0, (n.resolved_at - n.attempted_at).total_seconds() / 60.0)
        for n in ndrs
        if n.resolved_at is not None
    ]
    handling_durations = [
        max(0.0, (n.resolved_at - n.first_contacted_at).total_seconds() / 60.0)
        for n in ndrs
        if n.resolved_at is not None and n.first_contacted_at is not None
    ]
    median_res_min = round(statistics.median(res_durations), 2) if res_durations else None
    median_handling_min = round(statistics.median(handling_durations), 2) if handling_durations else None

    scoped_costs = [c for c in costs if c.shipment_id in scoped_shipment_ids]
    llm_input_tokens = sum(c.input_tokens for c in scoped_costs)
    llm_output_tokens = sum(c.output_tokens for c in scoped_costs)
    actual_llm_cost = round(float(sum(c.llm_cost_inr for c in scoped_costs)), 4)
    projected_wa_cost = round(rescued_count * settings.wa_session_cost_inr, 2)
    infra_cost = round(float(sum(c.infra_cost_inr for c in scoped_costs)), 4)
    other_ops_cost = round(rescued_count * settings.other_ops_cost_per_rescue_inr, 4)
    total_actual_cost = round(actual_llm_cost + infra_cost + other_ops_cost, 4)
    total_cost = round(total_actual_cost + projected_wa_cost, 4)
    cost_per_rescue = round(total_cost / rescued_count, 2) if rescued_count else None
    rto_savings_min = rescued_count * 150
    rto_savings_max = rescued_count * 200
    roi_min_pct = round(((rto_savings_min - total_cost) / total_cost) * 100.0, 1) if total_cost > 0 and rescued_count > 0 else None
    roi_max_pct = round(((rto_savings_max - total_cost) / total_cost) * 100.0, 1) if total_cost > 0 and rescued_count > 0 else None
    external_llm_benchmarked = bool(settings.llm_provider != "local" and settings.llm_api_key)

    # Brand breakdown with consistent shipment-level denominators and per-brand cost & resolution time
    brand_stats: dict[str, dict[str, Any]] = {}
    for n in ndrs:
        sh = sh_by_id.get(n.shipment_id)
        bname = brands_map.get(sh.brand_id, "Dellivery") if sh and sh.brand_id else "Dellivery"
        entry = brand_stats.setdefault(
            bname,
            {
                "brand": bname,
                "total_ndrs": 0,
                "shipments": set(),
                "contacted_shipments": set(),
                "rescued": set(),
                "rto": set(),
                "sla_ok": 0,
                "res_durations": [],
            },
        )
        entry["total_ndrs"] += 1
        entry["shipments"].add(n.shipment_id)
        if n.shipment_id in contacted_shipment_ids:
            entry["contacted_shipments"].add(n.shipment_id)
        if n.first_contacted_at is not None and n.first_contacted_at <= n.sla_deadline_at:
            entry["sla_ok"] += 1
        if n.shipment_id in confirmed_rescued_sh:
            entry["rescued"].add(n.shipment_id)
        if n.shipment_id in confirmed_rto_sh:
            entry["rto"].add(n.shipment_id)
        if n.resolved_at is not None:
            entry["res_durations"].append(max(0.0, (n.resolved_at - n.attempted_at).total_seconds() / 60.0))

    cost_by_shipment: dict[uuid.UUID, float] = {}
    for c in scoped_costs:
        cost_by_shipment[c.shipment_id] = cost_by_shipment.get(c.shipment_id, 0.0) + float(c.llm_cost_inr) + float(c.infra_cost_inr)

    brand_breakdown = []
    for v in sorted(brand_stats.values(), key=lambda x: -x["total_ndrs"]):
        u_sh = len(v["shipments"])
        resc_cnt = len(v["rescued"])
        rto_cnt = len(v["rto"])
        b_actual = sum(cost_by_shipment.get(sid, 0.0) for sid in v["shipments"])
        b_total_cost = b_actual + resc_cnt * (settings.wa_session_cost_inr + settings.other_ops_cost_per_rescue_inr)
        brand_breakdown.append(
            {
                "brand": v["brand"],
                "total_ndrs": v["total_ndrs"],
                "unique_shipments": u_sh,
                "contacted_shipments": len(v["contacted_shipments"]),
                "rescued_shipments": resc_cnt,
                "rto_shipments": rto_cnt,
                "rescue_rate_pct": round(resc_cnt / u_sh * 100.0, 2) if u_sh else 0.0,
                "rto_rate_pct": round(rto_cnt / u_sh * 100.0, 2) if u_sh else 0.0,
                "sla_30m_pct": round(v["sla_ok"] / v["total_ndrs"] * 100.0, 2) if v["total_ndrs"] else 0.0,
                "cost_per_rescued_shipment_inr": round(b_total_cost / resc_cnt, 2) if resc_cnt else None,
                "median_resolution_minutes": round(statistics.median(v["res_durations"]), 2) if v["res_durations"] else None,
            }
        )

    return {
        "total_ndrs": total_ndrs,
        "unique_shipments": unique_shipments,
        "contacted": contacted_ndrs,
        "contacted_ndrs": contacted_ndrs,
        "contacted_shipments": contacted_shipments,
        "contacted_shipments_pct": contacted_shipments_pct,
        "simulated_outbound_messages": simulated_outbound,
        "verified_provider_outbound_messages": verified_provider_outbound,
        "sla_30m_count": within_30m,
        "sla_30m_pct": sla_30m_pct,
        "resolved": len(resolved_convs),
        "resolved_shipments": resolved_shipments,
        "rescued_shipments": rescued_count,
        "rescue_rate_pct": rescue_rate,
        "rto_shipments": rto_count,
        "rto_rate_pct": rto_rate,
        "opted_out_shipments": len(opted_out_sh),
        "reattempts_scheduled": len(reattempt_sh_ids),
        "reattempts_awaiting_outcome": reattempts_awaiting,
        "reattempts_delivered": reattempts_delivered,
        "reattempts_failed": reattempts_failed,
        "reattempt_success_pct": reattempt_success_pct,
        "median_resolution_minutes": median_res_min,
        "median_handling_minutes": median_handling_min,
        "human_takeover_count": len({cid for cid in takeovers if cid in scoped_conv_ids}),
        "pending_cases": pending_cases,
        "llm_input_tokens": llm_input_tokens,
        "llm_output_tokens": llm_output_tokens,
        "actual_llm_cost_inr": actual_llm_cost,
        "actual_simulator_messaging_cost_inr": 0.0,
        "projected_wa_cost_inr": projected_wa_cost,
        "infra_cost_inr": infra_cost,
        "other_ops_cost_inr": other_ops_cost,
        "total_actual_cost_inr": total_actual_cost,
        "total_cost_inr": total_cost,
        "cost_per_rescued_shipment_inr": cost_per_rescue,
        "cost_threshold_inr": settings.cost_threshold_inr,
        "estimated_rto_savings_min_inr": rto_savings_min,
        "estimated_rto_savings_max_inr": rto_savings_max,
        "estimated_roi_min_pct": roi_min_pct,
        "estimated_roi_max_pct": roi_max_pct,
        "counterfactual_assumption": "Estimated ₹150–₹200 two-way RTO freight avoided per TMS-confirmed rescued shipment (counterfactual; excludes unverified pending reattempts).",
        "external_llm_benchmarked": external_llm_benchmarked,
        "active_llm_provider": settings.llm_provider,
        "active_llm_model": settings.llm_model,
        "baselines": {
            "client_rto_baseline_pct": 31.0,
            "baseline_verified": False,
            "baseline_note": "Provisional reference — client 31% RTO cohort/denominator not verified against sandbox dataset; 4-week business targets cannot be claimed from sandbox tests.",
            "target_rto_pct": 24.0,
            "target_reattempt_success_pct": 70.0,
            "target_median_resolution_minutes": 120.0,
            "target_cost_per_rescue_inr": settings.cost_threshold_inr,
        },
        "available_brands": available_brands,
        "brand_breakdown": brand_breakdown,
    }


@router.get("/api/sse/ops")
async def sse_ops_stream(
    request: Request,
    once: bool = False,
    user: AuthenticatedUser = Depends(require_roles("ndr_agent", "ops_head", "admin")),
) -> StreamingResponse:
    events: TenantEventBus = request.app.state.event_bus
    last_id_hdr = request.headers.get("Last-Event-ID")
    last_id = int(last_id_hdr) if last_id_hdr and last_id_hdr.isdigit() else None
    queue = events.subscribe(user.tenant_id, last_event_id=last_id)

    async def _gen():
        try:
            yield f"event: connected\ndata: {{\"tenant_id\": \"{user.tenant_id}\"}}\n\n"
            if once:
                while not queue.empty():
                    yield events.format_sse(queue.get_nowait())
                return
            while True:
                if await request.is_disconnected():
                    break
                try:
                    ev = await asyncio.wait_for(queue.get(), timeout=15.0)
                    yield events.format_sse(ev)
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
        finally:
            events.unsubscribe(user.tenant_id, queue)

    return StreamingResponse(
        _gen(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
