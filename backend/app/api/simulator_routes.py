from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import desc, select

from app.agents.orchestrator import ConversationOrchestrator, SyncWritePendingError
from app.core.auth import AuthenticatedUser, require_roles
from app.core.config import Settings
from app.core.crypto import FieldEncryptor
from app.integrations.rate_limiter import RateLimitBudgetExceededError
from app.integrations.tms_client import TmsClient, TmsError, TmsRateLimitError, TmsValidationError
from app.models.tables import Brand, Conversation, Message, NdrEvent, Shipment
from app.services.events import TenantEventBus
from app.services.ingestion import IngestionService
from app.services.tenants import TenantService

router = APIRouter(prefix="/api/simulator", tags=["simulator"])


class StartSimulatorConversationRequest(BaseModel):
    awb: str = Field(min_length=1, max_length=128)


class SendSimulatorMessageRequest(BaseModel):
    text: str = Field(min_length=1, max_length=4000)


class CreateSandboxNdrRequest(BaseModel):
    reason_code: str = Field(default="CUSTOMER_NOT_REACHABLE")
    language: str = Field(default="en")
    customer_name: str = Field(default="Demo Customer", min_length=1, max_length=120)
    auto_start: bool = Field(default=True)


def _quick_replies_for(reason_code: str, status_val: str) -> list[str]:
    if status_val == "awaiting_confirmation":
        return ["Yes, correct", "Haan sahi hai", "No, change this"]
    if reason_code == "ADDRESS_ISSUE":
        return [
            "Flat 302, Shanti Apartments, near SBI ATM, pincode 600020",
            "I want to pay online",
            "STOP",
        ]
    if reason_code == "COD_NOT_READY":
        return ["I want to pay online", "Tomorrow evening works", "Cancel it"]
    if reason_code == "CUSTOMER_REFUSED":
        return ["Deliver tomorrow evening", "I don't want it anymore, return it"]
    return [
        "Tomorrow morning",
        "Tomorrow evening",
        "Parso dopahar bhej do",
        "I want to update my address",
        "I want to pay online",
    ]


@router.get("/shipments")
async def search_simulator_shipments(
    request: Request,
    q: str = "",
    limit: int = 25,
    user: AuthenticatedUser = Depends(require_roles("ndr_agent", "ops_head", "admin")),
) -> dict[str, Any]:
    session_factory = request.app.state.session_factory
    capped = max(1, min(limit, 50))
    async with session_factory() as session:
        stmt = (
            select(Shipment, Brand, NdrEvent)
            .outerjoin(Brand, Brand.id == Shipment.brand_id)
            .outerjoin(NdrEvent, NdrEvent.shipment_id == Shipment.id)
            .where(Shipment.tenant_id == user.tenant_id)
            .order_by(desc(NdrEvent.attempted_at))
            .limit(capped)
        )
        if q.strip():
            stmt = stmt.where(Shipment.awb.ilike(f"%{q.strip()}%"))
        rows = (await session.execute(stmt)).all()

        items = []
        seen_awb: set[str] = set()
        for sh, br, ndr in rows:
            if sh.awb in seen_awb:
                continue
            seen_awb.add(sh.awb)
            conv = (
                await session.execute(
                    select(Conversation)
                    .where(Conversation.tenant_id == user.tenant_id, Conversation.shipment_id == sh.id)
                    .order_by(desc(Conversation.updated_at))
                )
            ).scalars().first()
            first_name = (sh.customer_name or "Customer").strip().split()[0]
            items.append(
                {
                    "awb": sh.awb,
                    "brand": br.name if br else "Dellivery",
                    "customer_first_name": first_name,
                    "phone_masked": sh.customer_phone_masked,
                    "preferred_language": sh.preferred_language,
                    "cod_amount": float(sh.cod_amount),
                    "payment_mode": sh.payment_mode,
                    "tms_status": sh.tms_status,
                    "opted_out": sh.opted_out,
                    "reason_code": ndr.reason_code if ndr else None,
                    "conversation_id": str(conv.id) if conv else None,
                    "conversation_status": conv.status if conv else None,
                    "control_mode": conv.control_mode if conv else None,
                }
            )
    return {"items": items}


@router.post("/conversations")
async def start_or_open_simulator_conversation(
    body: StartSimulatorConversationRequest,
    request: Request,
    user: AuthenticatedUser = Depends(require_roles("ndr_agent", "ops_head", "admin")),
) -> dict[str, Any]:
    settings: Settings = request.app.state.settings
    session_factory = request.app.state.session_factory
    orchestrator: ConversationOrchestrator = request.app.state.orchestrator
    events: TenantEventBus = request.app.state.event_bus
    encryptor = FieldEncryptor(settings.key_encryption_secret)

    async with session_factory() as session:
        sh = (
            await session.execute(
                select(Shipment).where(
                    Shipment.tenant_id == user.tenant_id,
                    Shipment.awb == body.awb.strip(),
                )
            )
        ).scalar_one_or_none()
        if sh is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Shipment not found")

        br = (await session.execute(select(Brand).where(Brand.id == sh.brand_id))).scalar_one_or_none()
        ndr = (
            await session.execute(
                select(NdrEvent)
                .where(NdrEvent.tenant_id == user.tenant_id, NdrEvent.shipment_id == sh.id)
                .order_by(desc(NdrEvent.attempted_at))
            )
        ).scalars().first()
        if ndr is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No NDR event found for shipment")

        # Return latest conversation if any active exists, otherwise create/open via shared engine
        existing_conv = (
            await session.execute(
                select(Conversation)
                .where(Conversation.tenant_id == user.tenant_id, Conversation.shipment_id == sh.id)
                .order_by(desc(Conversation.updated_at))
            )
        ).scalars().first()

    brand_name = br.name if br else "Dellivery"
    if existing_conv is None:
        turn = await orchestrator.start_conversation_for_ndr(
            tenant_id=user.tenant_id,
            shipment_id=sh.id,
            ndr_event_id=ndr.id,
            brand_name=brand_name,
            item_summary="Order Item",
            channel_source="simulator",
            delivery_telemetry_source="simulated",
        )
        conv_id = turn.conversation_id
        events.publish(user.tenant_id, "conversation.updated", {"conversation_id": str(conv_id), "awb": sh.awb})
    else:
        conv_id = existing_conv.id

    async with session_factory() as session:
        conv = (await session.execute(select(Conversation).where(Conversation.id == conv_id))).scalar_one()
        msgs = (
            await session.execute(
                select(Message)
                .where(Message.conversation_id == conv.id)
                .order_by(Message.created_at.asc())
            )
        ).scalars().all()
        formatted_msgs = [
            {
                "id": str(m.id),
                "direction": m.direction,
                "sender_type": m.sender_type,
                "text": encryptor.decrypt_text(m.body_display_enc),
                "language": m.language,
                "channel_source": m.channel_source,
                "delivery_telemetry_source": m.delivery_telemetry_source,
                "delivery_status": m.delivery_status,
                "created_at": m.created_at.isoformat(),
            }
            for m in msgs
        ]

    first_name = (sh.customer_name or "Customer").strip().split()[0]
    return {
        "conversation_id": str(conv.id),
        "awb": sh.awb,
        "brand": brand_name,
        "customer_first_name": first_name,
        "phone_masked": sh.customer_phone_masked,
        "reason_code": ndr.reason_code,
        "cod_amount": float(sh.cod_amount),
        "payment_mode": sh.payment_mode,
        "status": conv.status,
        "control_mode": conv.control_mode,
        "active_language": conv.active_language,
        "opted_out": sh.opted_out or conv.status == "opted_out",
        "channel_source": "simulator",
        "delivery_telemetry_source": "simulated",
        "messages": formatted_msgs,
        "quick_replies": _quick_replies_for(ndr.reason_code, conv.status),
    }


@router.post("/conversations/{conversation_id}/messages")
async def send_simulator_message(
    conversation_id: str,
    body: SendSimulatorMessageRequest,
    request: Request,
    user: AuthenticatedUser = Depends(require_roles("ndr_agent", "ops_head", "admin")),
) -> dict[str, Any]:
    try:
        conv_uuid = uuid.UUID(conversation_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail="Conversation not found") from exc

    settings: Settings = request.app.state.settings
    session_factory = request.app.state.session_factory
    tenant_svc: TenantService = request.app.state.tenant_svc
    orchestrator: ConversationOrchestrator = request.app.state.orchestrator
    events: TenantEventBus = request.app.state.event_bus
    encryptor = FieldEncryptor(settings.key_encryption_secret)

    async with session_factory() as session:
        conv = (
            await session.execute(
                select(Conversation).where(
                    Conversation.id == conv_uuid,
                    Conversation.tenant_id == user.tenant_id,
                )
            )
        ).scalar_one_or_none()
        if conv is None:
            raise HTTPException(status_code=404, detail="Conversation not found")
        ndr = (await session.execute(select(NdrEvent).where(NdrEvent.id == conv.ndr_event_id))).scalar_one()
        sh = (await session.execute(select(Shipment).where(Shipment.id == conv.shipment_id))).scalar_one()

    cred = await tenant_svc.get_active_credential_for_tenant(user.tenant_id)
    if cred is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No active TMS credential configured for this tenant",
        )

    try:
        turn = await orchestrator.handle_customer_message(
            conversation_id=conv_uuid,
            text=body.text,
            credential_id=cred.credential_id,
            api_key=cred.api_key,
            channel_source="simulator",
            delivery_telemetry_source="simulated",
            sync_budget_seconds=settings.sync_eval_timeout_seconds,
        )
    except (SyncWritePendingError, TmsRateLimitError, RateLimitBudgetExceededError, TmsError) as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"TMS operation incomplete: {type(exc).__name__}",
        ) from exc

    events.publish(
        user.tenant_id,
        "message.created",
        {"conversation_id": str(conv_uuid), "awb": sh.awb, "sender_type": "customer"},
    )
    events.publish(
        user.tenant_id,
        "conversation.updated",
        {"conversation_id": str(conv_uuid), "awb": sh.awb, "status": turn.status},
    )
    if turn.escalated:
        events.publish(
            user.tenant_id,
            "escalation.created",
            {"conversation_id": str(conv_uuid), "awb": sh.awb},
        )
    if turn.tms_write_status:
        events.publish(
            user.tenant_id,
            "tms_write.updated",
            {"awb": sh.awb, "status": turn.tms_write_status},
        )
        events.publish(user.tenant_id, "metrics.updated", {"awb": sh.awb})

    async with session_factory() as session:
        conv_latest = (await session.execute(select(Conversation).where(Conversation.id == conv_uuid))).scalar_one()
        all_msgs = (
            await session.execute(
                select(Message).where(Message.conversation_id == conv_uuid).order_by(Message.created_at.asc())
            )
        ).scalars().all()
        formatted_msgs = [
            {
                "id": str(m.id),
                "direction": m.direction,
                "sender_type": m.sender_type,
                "text": encryptor.decrypt_text(m.body_display_enc),
                "language": m.language,
                "channel_source": m.channel_source,
                "delivery_telemetry_source": m.delivery_telemetry_source,
                "delivery_status": m.delivery_status,
                "created_at": m.created_at.isoformat(),
            }
            for m in all_msgs
        ]

    return {
        "conversation_id": str(conv_uuid),
        "status": conv_latest.status,
        "control_mode": conv_latest.control_mode,
        "active_language": conv_latest.active_language,
        "outcome_action": conv_latest.outcome_action,
        "opted_out": conv_latest.status == "opted_out",
        "channel_source": "simulator",
        "delivery_telemetry_source": "simulated",
        "messages": [{"text": t} for t in turn.messages],
        "transcript": formatted_msgs,
        "quick_replies": _quick_replies_for(ndr.reason_code, conv_latest.status),
    }


@router.post("/ndr")
async def create_simulator_sandbox_ndr(
    body: CreateSandboxNdrRequest,
    request: Request,
    user: AuthenticatedUser = Depends(require_roles("ndr_agent", "ops_head", "admin")),
) -> dict[str, Any]:
    settings: Settings = request.app.state.settings
    if user.role == "ndr_agent" and not settings.enable_simulator_ndr_create:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Sandbox NDR creation disabled for agents")

    tenant_svc: TenantService = request.app.state.tenant_svc
    tms_client: TmsClient = request.app.state.tms_client
    ingestion: IngestionService = request.app.state.ingestion
    orchestrator: ConversationOrchestrator = request.app.state.orchestrator
    events: TenantEventBus = request.app.state.event_bus

    cred = await tenant_svc.get_active_credential_for_tenant(user.tenant_id)
    if cred is None:
        raise HTTPException(status_code=400, detail="No active TMS credential for tenant")

    try:
        created = await tms_client.create_sandbox_ndr(
            tenant_id=user.tenant_id,
            credential_id=cred.credential_id,
            api_key=cred.api_key,
            reason_code=body.reason_code,
            language=body.language,
            customer_name=body.customer_name,
        )
    except TmsValidationError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.code) from exc
    except (TmsRateLimitError, RateLimitBudgetExceededError, TmsError) as exc:
        raise HTTPException(status_code=503, detail=f"TMS unavailable: {type(exc).__name__}") from exc

    ingested = await ingestion.upsert_ndr_record(tenant_id=user.tenant_id, ndr_item=created)
    conv_id: str | None = None
    if body.auto_start:
        turn = await orchestrator.start_conversation_for_ndr(
            tenant_id=user.tenant_id,
            shipment_id=ingested.shipment_id,
            ndr_event_id=ingested.ndr_event_id,
            brand_name=ingested.brand_name,
            item_summary=ingested.item_summary,
            channel_source="simulator",
            delivery_telemetry_source="simulated",
        )
        conv_id = str(turn.conversation_id)
    events.publish(user.tenant_id, "metrics.updated", {"awb": ingested.awb})
    return {
        "awb": ingested.awb,
        "ndr_id": ingested.ndr_id,
        "reason_code": created.get("reason_code"),
        "conversation_id": conv_id,
    }
