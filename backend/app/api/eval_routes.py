from __future__ import annotations

import datetime as dt
import uuid
from typing import Any

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agents.orchestrator import ConversationOrchestrator, SyncWritePendingError
from app.core.config import Settings
from app.integrations.rate_limiter import RateLimitBudgetExceededError
from app.integrations.tms_client import (
    TmsClient,
    TmsError,
    TmsRateLimitError,
    TmsValidationError,
)
from app.models.tables import Conversation
from app.services.ingestion import IngestionService
from app.services.tenants import TenantService

router = APIRouter(prefix="/api/eval", tags=["evaluation"])


class StartEvalConversationRequest(BaseModel):
    awb: str = Field(min_length=1, max_length=128)
    tms_api_key: str = Field(min_length=4, max_length=512)


class EvalMessageItem(BaseModel):
    text: str


class StartEvalConversationResponse(BaseModel):
    conversation_id: str
    messages: list[EvalMessageItem]


class SendEvalMessageRequest(BaseModel):
    text: str = Field(max_length=4000)


class SendEvalMessageResponse(BaseModel):
    messages: list[EvalMessageItem]


def _require_eval_enabled(settings: Settings) -> None:
    if not settings.enable_eval_hooks:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")


@router.post("/conversations", response_model=StartEvalConversationResponse)
async def start_eval_conversation(
    body: StartEvalConversationRequest,
    request: Request,
) -> StartEvalConversationResponse:
    settings: Settings = request.app.state.settings
    _require_eval_enabled(settings)

    tms_client: TmsClient = request.app.state.tms_client
    tenant_svc: TenantService = request.app.state.tenant_svc
    ingestion: IngestionService = request.app.state.ingestion
    orchestrator: ConversationOrchestrator = request.app.state.orchestrator

    # Bind or create isolated ephemeral tenant without logging tms_api_key
    cred = await tenant_svc.resolve_by_api_key(body.tms_api_key)
    if cred is None:
        cred = await tenant_svc.create_tenant_with_key(
            name=f"eval-{uuid.uuid4().hex[:8]}",
            api_key=body.tms_api_key,
            is_ephemeral=True,
            ttl_hours=settings.eval_credential_ttl_hours,
        )

    # Look up authoritative NDR and Shipment via TMS using the supplied API key
    try:
        ndr_env = await tms_client.list_ndrs(
            tenant_id=cred.tenant_id,
            credential_id=cred.credential_id,
            api_key=cred.api_key,
            awb=body.awb,
            priority="high",
        )
        sh_json = await tms_client.get_shipment(
            tenant_id=cred.tenant_id,
            credential_id=cred.credential_id,
            api_key=cred.api_key,
            awb=body.awb,
            priority="high",
        )
    except TmsValidationError as exc:
        if exc.status_code in (401, 403):
            raise HTTPException(status_code=exc.status_code, detail="Invalid TMS credentials") from exc
        if exc.status_code == 404:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="AWB not found in TMS") from exc
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=exc.code) from exc
    except (TmsRateLimitError, RateLimitBudgetExceededError, TmsError) as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"TMS temporarily unavailable: {type(exc).__name__}",
        ) from exc

    ndr_items = ndr_env.get("data") or []
    if not ndr_items:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No NDR found for AWB")
    ndr_item = ndr_items[0]

    ing = await ingestion.upsert_ndr_record(
        tenant_id=cred.tenant_id,
        ndr_item=ndr_item,
        shipment_json=sh_json,
        publish_events=False,
    )

    turn = await orchestrator.start_conversation_for_ndr(
        tenant_id=cred.tenant_id,
        shipment_id=ing.shipment_id,
        ndr_event_id=ing.ndr_event_id,
        brand_name=ing.brand_name,
        item_summary=ing.item_summary,
        channel_source="eval",
        delivery_telemetry_source="simulated",
    )
    return StartEvalConversationResponse(
        conversation_id=str(turn.conversation_id),
        messages=[EvalMessageItem(text=t) for t in turn.messages],
    )


@router.post("/conversations/{conversation_id}/messages", response_model=SendEvalMessageResponse)
async def send_eval_message(
    conversation_id: str,
    body: SendEvalMessageRequest,
    request: Request,
) -> SendEvalMessageResponse:
    settings: Settings = request.app.state.settings
    _require_eval_enabled(settings)

    try:
        conv_uuid = uuid.UUID(conversation_id)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Conversation not found") from exc

    session_factory: async_sessionmaker[AsyncSession] = request.app.state.session_factory
    tenant_svc: TenantService = request.app.state.tenant_svc
    orchestrator: ConversationOrchestrator = request.app.state.orchestrator

    async with session_factory() as session:
        conv = (
            await session.execute(select(Conversation).where(Conversation.id == conv_uuid))
        ).scalar_one_or_none()
        if conv is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Conversation not found")
        tenant_id = conv.tenant_id

    cred = await tenant_svc.get_active_credential_for_tenant(tenant_id)
    if cred is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Tenant credential expired or missing")

    try:
        turn = await orchestrator.handle_customer_message(
            conversation_id=conv_uuid,
            text=body.text,
            credential_id=cred.credential_id,
            api_key=cred.api_key,
            channel_source="eval",
            delivery_telemetry_source="simulated",
            sync_budget_seconds=settings.sync_eval_timeout_seconds,
        )
    except (SyncWritePendingError, TmsRateLimitError, RateLimitBudgetExceededError, TmsError) as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"TMS operation incomplete within sync budget: {type(exc).__name__}",
        ) from exc

    return SendEvalMessageResponse(messages=[EvalMessageItem(text=t) for t in turn.messages])
