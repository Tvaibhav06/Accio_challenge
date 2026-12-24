from __future__ import annotations

import asyncio
import datetime as dt
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agents import templates
from app.agents.extractors import (
    AddressExtraction,
    DateSlotExtraction,
    detect_abuse,
    detect_confirmation,
    detect_discount_or_refund,
    detect_explicit_refusal,
    detect_prepaid_request,
    detect_stop,
    extract_address_fields,
    extract_ist_date_and_slot,
    is_off_topic,
)
from app.agents.language import (
    LanguageCode,
    detect_language_and_script,
    normalize_preferred_language,
)
from app.agents.llm_adapter import (
    LLMAdapter,
    LLMCallTelemetry,
    build_sanitized_context,
)
from app.agents.output_policy import apply_output_policy_filter
from app.core.config import Settings
from app.core.crypto import FieldEncryptor
from app.core.logging import get_logger
from app.integrations.rate_limiter import RateLimitBudgetExceededError
from app.integrations.tms_client import (
    MalformedPincodeError,
    TmsClient,
    TmsError,
    TmsRateLimitError,
    TmsValidationError,
)
from app.models.tables import (
    Brand,
    Conversation,
    CostRecord,
    NdrEvent,
    OptOut,
    ScheduledJob,
    Shipment,
    TimelineEvent,
    Message,
)
from app.services.events import TenantEventBus
from app.services.tms_outbox import TmsOutboxService, WriteClaimConflictError
from app.workers.job_queue import JobQueueService

logger = get_logger("orchestrator")


class SyncWritePendingError(Exception):
    """Raised when a required TMS write remains unresolved past the sync evaluation budget."""


@dataclass
class TurnResult:
    conversation_id: uuid.UUID
    status: str
    active_language: LanguageCode
    outcome_action: str | None
    messages: list[str]
    tms_write_status: str | None = None
    escalated: bool = False
    llm_telemetry: LLMCallTelemetry | None = None
    sanitized_llm_prompt: str | None = None


class ConversationOrchestrator:
    """
    Deterministic 11-stage NDR conversation engine shared across `/api/eval/*`,
    Simulator, and background `no_reply` reminder/escalation workers.
    """

    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        tms_client: TmsClient,
        outbox: TmsOutboxService,
        llm_adapter: LLMAdapter,
        job_queue: JobQueueService,
        settings: Settings,
        event_bus: TenantEventBus | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._tms = tms_client
        self._outbox = outbox
        self._llm = llm_adapter
        self._jobs = job_queue
        self._settings = settings
        self._encryptor = FieldEncryptor(settings.key_encryption_secret)
        self._events = event_bus
        self._conv_locks: dict[uuid.UUID, asyncio.Lock] = {}

    def _lock_for(self, conv_id: uuid.UUID) -> asyncio.Lock:
        lock = self._conv_locks.get(conv_id)
        if lock is None:
            lock = asyncio.Lock()
            self._conv_locks[conv_id] = lock
        return lock

    async def start_conversation_for_ndr(
        self,
        *,
        tenant_id: uuid.UUID,
        shipment_id: uuid.UUID,
        ndr_event_id: uuid.UUID,
        brand_name: str,
        item_summary: str,
        channel_source: str = "eval",
        delivery_telemetry_source: str = "simulated",
    ) -> TurnResult:
        now = dt.datetime.now(dt.timezone.utc)
        async with self._session_factory() as session:
            async with session.begin():
                sh = (
                    await session.execute(
                        select(Shipment).where(Shipment.id == shipment_id).with_for_update()
                    )
                ).scalar_one()
                ndr = (
                    await session.execute(
                        select(NdrEvent).where(NdrEvent.id == ndr_event_id).with_for_update()
                    )
                ).scalar_one()

                # Check fail-closed opt-out before any outbound contact
                is_opted_out = sh.opted_out
                if not is_opted_out and sh.customer_phone_hash:
                    existing_oo = (
                        await session.execute(
                            select(OptOut.id).where(
                                OptOut.tenant_id == tenant_id,
                                OptOut.phone_hash == sh.customer_phone_hash,
                            )
                        )
                    ).scalar_one_or_none()
                    is_opted_out = existing_oo is not None

                existing_conv = (
                    await session.execute(
                        select(Conversation).where(
                            Conversation.tenant_id == tenant_id,
                            Conversation.shipment_id == shipment_id,
                            Conversation.status.notin_(
                                ("resolved_rescued", "resolved_rto", "opted_out", "closed")
                            ),
                        )
                    )
                ).scalar_one_or_none()

                if existing_conv is not None:
                    msgs = (
                        await session.execute(
                            select(Message)
                            .where(
                                Message.conversation_id == existing_conv.id,
                                Message.direction == "outbound",
                            )
                            .order_by(Message.created_at.asc())
                        )
                    ).scalars().all()
                    return TurnResult(
                        conversation_id=existing_conv.id,
                        status=existing_conv.status,
                        active_language=existing_conv.active_language,  # type: ignore[arg-type]
                        outcome_action=existing_conv.outcome_action,
                        messages=[self._encryptor.decrypt_text(m.body_display_enc) for m in msgs[:1]],
                    )

                pref = normalize_preferred_language(sh.preferred_language)
                if is_opted_out:
                    conv = Conversation(
                        tenant_id=tenant_id,
                        shipment_id=shipment_id,
                        ndr_event_id=ndr_event_id,
                        status="opted_out",
                        control_mode="locked",
                        active_language=pref,
                        outcome_action="opt_out",
                        opt_out_ack_sent=True,
                    )
                    session.add(conv)
                    await session.flush()
                    return TurnResult(
                        conversation_id=conv.id,
                        status="opted_out",
                        active_language=pref,
                        outcome_action="opt_out",
                        messages=[],
                    )

                first_name = (sh.customer_name or "Customer").strip().split()[0]
                greeting = templates.opening_message(
                    preferred_language=sh.preferred_language,
                    customer_first_name=first_name,
                    brand=brand_name,
                    item_summary=item_summary,
                    cod_amount=f"{sh.cod_amount:.0f}",
                    reason_code=ndr.reason_code,
                    courier_remark=ndr.courier_remark,
                )

                conv = Conversation(
                    tenant_id=tenant_id,
                    shipment_id=shipment_id,
                    ndr_event_id=ndr_event_id,
                    status="awaiting_reply",
                    control_mode="ai_active",
                    active_language=pref,
                )
                session.add(conv)
                await session.flush()

                if ndr.first_contacted_at is None:
                    ndr.first_contacted_at = now

                session.add(
                    Message(
                        tenant_id=tenant_id,
                        conversation_id=conv.id,
                        direction="outbound",
                        sender_type="ai",
                        channel_source=channel_source,
                        delivery_telemetry_source=delivery_telemetry_source,
                        body_redacted_for_ai=greeting,
                        body_display_enc=self._encryptor.encrypt_text(greeting),
                        language=pref,
                        delivery_status="sent",
                    )
                )
                session.add_all(
                    [
                        TimelineEvent(
                            tenant_id=tenant_id,
                            shipment_id=shipment_id,
                            conversation_id=conv.id,
                            event_type="ndr_received",
                            actor_type="system",
                            actor_role="system",
                            metadata_json={"ndr_id": ndr.ndr_id, "reason_code": ndr.reason_code},
                        ),
                        TimelineEvent(
                            tenant_id=tenant_id,
                            shipment_id=shipment_id,
                            conversation_id=conv.id,
                            event_type="customer_contacted",
                            actor_type="ai",
                            actor_role="ai",
                            metadata_json={"language": pref},
                        ),
                        TimelineEvent(
                            tenant_id=tenant_id,
                            shipment_id=shipment_id,
                            conversation_id=conv.id,
                            event_type="message_sent",
                            actor_type="ai",
                            actor_role="ai",
                            metadata_json={"channel_source": channel_source, "language": pref},
                        ),
                    ]
                )
                session.add(
                    ScheduledJob(
                        tenant_id=tenant_id,
                        job_type="no_reply_reminder",
                        conversation_id=conv.id,
                        run_at=now + dt.timedelta(minutes=self._settings.no_reply_reminder_minutes),
                        status="pending",
                    )
                )
                return TurnResult(
                    conversation_id=conv.id,
                    status=conv.status,
                    active_language=pref,
                    outcome_action=None,
                    messages=[greeting],
                )

    async def process_no_reply_reminder(
        self,
        *,
        conversation_id: uuid.UUID,
        channel_source: str = "simulator",
        delivery_telemetry_source: str = "simulated",
    ) -> list[str]:
        """Send at most one reminder if customer has still not replied; schedule escalation."""
        now = dt.datetime.now(dt.timezone.utc)
        reminder_text: str | None = None
        conv_tenant_id: uuid.UUID | None = None
        awb_val: str | None = None
        async with self._lock_for(conversation_id):
            async with self._session_factory() as session:
                async with session.begin():
                    conv = (
                        await session.execute(
                            select(Conversation)
                            .where(Conversation.id == conversation_id)
                            .with_for_update()
                        )
                    ).scalar_one_or_none()
                    if conv is None:
                        return []
                    sh = (
                        await session.execute(
                            select(Shipment).where(Shipment.id == conv.shipment_id).with_for_update()
                        )
                    ).scalar_one()

                    if (
                        sh.opted_out
                        or conv.control_mode != "ai_active"
                        or conv.status != "awaiting_reply"
                    ):
                        return []

                    # Ensure no inbound customer turn arrived already
                    inbound = (
                        await session.execute(
                            select(Message.id).where(
                                Message.conversation_id == conv.id,
                                Message.direction == "inbound",
                            )
                        )
                    ).first()
                    if inbound is not None:
                        return []

                    brand_row = (
                        await session.execute(select(Brand).where(Brand.id == sh.brand_id))
                    ).scalar_one_or_none()
                    brand_name = brand_row.name if brand_row else "Dellivery"
                    lang: LanguageCode = conv.active_language  # type: ignore[assignment]
                    reminder_text = templates.msg_reminder(lang, brand_name)
                    conv.status = "reminder_sent"
                    conv_tenant_id = conv.tenant_id
                    awb_val = sh.awb

                    session.add(
                        Message(
                            tenant_id=conv.tenant_id,
                            conversation_id=conv.id,
                            direction="outbound",
                            sender_type="ai",
                            channel_source=channel_source,
                            delivery_telemetry_source=delivery_telemetry_source,
                            body_redacted_for_ai=reminder_text,
                            body_display_enc=self._encryptor.encrypt_text(reminder_text),
                            language=lang,
                            delivery_status="sent",
                        )
                    )
                    session.add_all(
                        [
                            TimelineEvent(
                                tenant_id=conv.tenant_id,
                                shipment_id=conv.shipment_id,
                                conversation_id=conv.id,
                                event_type="reminder_sent",
                                actor_type="ai",
                                actor_role="ai",
                                metadata_json={"language": lang},
                            ),
                            TimelineEvent(
                                tenant_id=conv.tenant_id,
                                shipment_id=conv.shipment_id,
                                conversation_id=conv.id,
                                event_type="message_sent",
                                actor_type="ai",
                                actor_role="ai",
                                metadata_json={"kind": "reminder"},
                            ),
                        ]
                    )
                    session.add(
                        ScheduledJob(
                            tenant_id=conv.tenant_id,
                            job_type="no_reply_escalate",
                            conversation_id=conv.id,
                            run_at=now + dt.timedelta(minutes=self._settings.no_reply_escalate_minutes),
                            status="pending",
                        )
                    )
        if reminder_text is not None and conv_tenant_id is not None:
            if self._events:
                await self._events.apublish(
                    conv_tenant_id,
                    "message.created",
                    {
                        "conversation_id": str(conversation_id),
                        "awb": awb_val,
                        "sender_type": "ai",
                        "kind": "reminder",
                    },
                )
            return [reminder_text]
        return []

    async def process_no_reply_escalate(self, *, conversation_id: uuid.UUID) -> bool:
        """Escalate unacknowledged conversation to Operations queue without auto-RTO."""
        conv_tenant_id: uuid.UUID | None = None
        awb_val: str | None = None
        escalated = False
        async with self._lock_for(conversation_id):
            async with self._session_factory() as session:
                async with session.begin():
                    conv = (
                        await session.execute(
                            select(Conversation)
                            .where(Conversation.id == conversation_id)
                            .with_for_update()
                        )
                    ).scalar_one_or_none()
                    if conv is None:
                        return False
                    if conv.status != "reminder_sent" or conv.control_mode != "ai_active":
                        return False

                    sh = (
                        await session.execute(select(Shipment).where(Shipment.id == conv.shipment_id))
                    ).scalar_one()
                    conv.status = "escalated"
                    conv.control_mode = "human_active"
                    conv.outcome_action = "no_reply"
                    conv.escalation_reason = "no_reply"
                    conv.structured_outcome_enc = self._encryptor.encrypt_json({"action": "no_reply"})
                    conv_tenant_id = conv.tenant_id
                    awb_val = sh.awb
                    escalated = True
                    session.add(
                        TimelineEvent(
                            tenant_id=conv.tenant_id,
                            shipment_id=conv.shipment_id,
                            conversation_id=conv.id,
                            event_type="outcome_extracted",
                            actor_type="system",
                            actor_role="system",
                            metadata_json={"outcome": "no_reply", "escalated": True},
                        )
                    )
        if escalated and conv_tenant_id is not None and self._events:
            await self._events.apublish(
                conv_tenant_id,
                "escalation.created",
                {"conversation_id": str(conversation_id), "awb": awb_val, "reason": "no_reply"},
            )
            await self._events.apublish(conv_tenant_id, "metrics.updated", {"awb": awb_val})
        return escalated

    async def handle_customer_message(
        self,
        *,
        conversation_id: uuid.UUID,
        text: str,
        credential_id: uuid.UUID,
        api_key: str,
        channel_source: str = "eval",
        delivery_telemetry_source: str = "simulated",
        sync_budget_seconds: float | None = None,
        now_ist: dt.datetime | None = None,
    ) -> TurnResult:
        """
        Process one customer message through all 11 deterministic stages:
        - Stage 1: Terminal opt-out silence check
        - Stage 2: Fail-closed STOP detection BEFORE human ownership exit (+ 1 controlled ack)
        - Stage 3: Human ownership / closed guard
        - Stage 4-7: Outside DB TX NLP, sanitized LLM, & TMS pincode lookup
        - Stage 8-11: Policy gate, atomic write claim, TMS write/reconcile, encrypted persistence
        """
        budget = sync_budget_seconds if sync_budget_seconds is not None else self._settings.sync_eval_timeout_seconds
        deadline = time.monotonic() + budget

        async with self._lock_for(conversation_id):
            # --- SHORT TX 1: Terminal opt-out, fail-closed STOP, human guard, inbound persist ---
            stop_claim_id: uuid.UUID | None = None
            stop_ack_msg: str | None = None
            awb: str = ""
            tenant_id: uuid.UUID
            shipment_id: uuid.UUID
            ndr_event_id: uuid.UUID
            reason_code: str
            cod_amount_str: str
            shipment_city: str | None
            conv_status: str
            control_mode: str
            active_language: LanguageCode
            current_intent: str | None
            draft: dict[str, Any] = {}
            off_topic_streak: int
            discount_streak: int
            bad_pincode_streak: int

            async with self._session_factory() as session:
                async with session.begin():
                    conv = (
                        await session.execute(
                            select(Conversation)
                            .where(Conversation.id == conversation_id)
                            .with_for_update()
                        )
                    ).scalar_one_or_none()
                    if conv is None:
                        raise ValueError(f"Conversation {conversation_id} not found")

                    sh = (
                        await session.execute(
                            select(Shipment).where(Shipment.id == conv.shipment_id).with_for_update()
                        )
                    ).scalar_one()
                    ndr = (
                        await session.execute(
                            select(NdrEvent).where(NdrEvent.id == conv.ndr_event_id)
                        )
                    ).scalar_one()

                    tenant_id = conv.tenant_id
                    shipment_id = sh.id
                    ndr_event_id = ndr.id
                    awb = sh.awb
                    reason_code = ndr.reason_code
                    cod_amount_str = f"{sh.cod_amount:.0f}"
                    shipment_city = sh.city
                    conv_status = conv.status
                    control_mode = conv.control_mode
                    active_language = conv.active_language  # type: ignore[assignment]
                    current_intent = conv.current_intent
                    off_topic_streak = conv.off_topic_streak
                    discount_streak = conv.discount_streak
                    bad_pincode_streak = conv.bad_pincode_streak

                    # Stage 1: Terminal opt-out silence
                    if conv.status == "opted_out" or sh.opted_out:
                        return TurnResult(
                            conversation_id=conv.id,
                            status="opted_out",
                            active_language=active_language,
                            outcome_action="opt_out",
                            messages=[],
                        )

                    # Extract local address pre-redaction solely for storing safe body_redacted_for_ai
                    addr_preview = extract_address_fields(text)
                    from app.agents.extractors import sanitize_turn_for_llm

                    redacted_body = sanitize_turn_for_llm(text, addr_preview)
                    lang = detect_language_and_script(text, previous_language=active_language)

                    session.add(
                        Message(
                            tenant_id=tenant_id,
                            conversation_id=conv.id,
                            direction="inbound",
                            sender_type="customer",
                            channel_source=channel_source,
                            delivery_telemetry_source=delivery_telemetry_source,
                            body_redacted_for_ai=redacted_body,
                            body_display_enc=self._encryptor.encrypt_text(text),
                            language=lang,
                            delivery_status="delivered",
                        )
                    )
                    session.add(
                        TimelineEvent(
                            tenant_id=tenant_id,
                            shipment_id=shipment_id,
                            conversation_id=conv.id,
                            event_type="message_received",
                            actor_type="customer",
                            actor_role="customer",
                            metadata_json={"language": lang},
                        )
                    )

                    # Cancel any pending reminder/escalate jobs once customer replies
                    await session.execute(
                        update(ScheduledJob)
                        .where(
                            ScheduledJob.conversation_id == conv.id,
                            ScheduledJob.job_type.in_(["no_reply_reminder", "no_reply_escalate"]),
                            ScheduledJob.status.in_(["pending", "leased"]),
                        )
                        .values(status="cancelled", locked_until=None)
                    )

                    # Stage 2: Fail-Closed STOP Detection BEFORE human_active check
                    if detect_stop(text):
                        now = dt.datetime.now(dt.timezone.utc)
                        if sh.customer_phone_hash:
                            existing_oo = (
                                await session.execute(
                                    select(OptOut).where(
                                        OptOut.tenant_id == tenant_id,
                                        OptOut.phone_hash == sh.customer_phone_hash,
                                    )
                                )
                            ).scalar_one_or_none()
                            if existing_oo is None:
                                session.add(
                                    OptOut(
                                        tenant_id=tenant_id,
                                        phone_hash=sh.customer_phone_hash,
                                        shipment_id=shipment_id,
                                        source="customer_stop",
                                        tms_synced=False,
                                    )
                                )
                        sh.opted_out = True
                        conv.status = "opted_out"
                        conv.control_mode = "locked"
                        conv.active_language = lang
                        conv.outcome_action = "opt_out"
                        conv.structured_outcome_enc = self._encryptor.encrypt_json({"action": "opt_out"})
                        ndr.resolved_at = now

                        if not conv.opt_out_ack_sent:
                            conv.opt_out_ack_sent = True
                            stop_ack_msg = templates.msg_opt_out_ack(lang)
                            session.add(
                                Message(
                                    tenant_id=tenant_id,
                                    conversation_id=conv.id,
                                    direction="outbound",
                                    sender_type="system",
                                    channel_source=channel_source,
                                    delivery_telemetry_source=delivery_telemetry_source,
                                    body_redacted_for_ai=stop_ack_msg,
                                    body_display_enc=self._encryptor.encrypt_text(stop_ack_msg),
                                    language=lang,
                                    delivery_status="sent",
                                )
                            )

                        session.add_all(
                            [
                                TimelineEvent(
                                    tenant_id=tenant_id,
                                    shipment_id=shipment_id,
                                    conversation_id=conv.id,
                                    event_type="outcome_extracted",
                                    actor_type="customer",
                                    actor_role="customer",
                                    metadata_json={"outcome": "opt_out"},
                                ),
                                TimelineEvent(
                                    tenant_id=tenant_id,
                                    shipment_id=shipment_id,
                                    conversation_id=conv.id,
                                    event_type="conversation_closed",
                                    actor_type="system",
                                    actor_role="system",
                                    metadata_json={"reason": "customer_stop"},
                                ),
                            ]
                        )
                        if conv.draft_payload_enc:
                            draft = self._encryptor.decrypt_json(conv.draft_payload_enc)

                    # Stage 3: Human Ownership / Closed Guard
                    elif conv.control_mode == "human_active" or conv.status == "closed":
                        return TurnResult(
                            conversation_id=conv.id,
                            status=conv.status,
                            active_language=lang,
                            outcome_action=conv.outcome_action,
                            messages=[],
                        )
                    else:
                        if conv.draft_payload_enc:
                            draft = self._encryptor.decrypt_json(conv.draft_payload_enc)

            # Finish fail-closed STOP TMS sync outside DB TX (always returns ack even if TMS fails!)
            if stop_ack_msg is not None or detect_stop(text):
                stop_claim = await self._outbox.acquire_claim(
                    tenant_id=tenant_id,
                    shipment_id=shipment_id,
                    conversation_id=conversation_id,
                    action_type="opt_out",
                    payload={},
                    claim_owner="stop_guard",
                    require_ai_control=False,
                )
                stop_claim_id = stop_claim.id
                tms_out = await self._outbox.execute_claimed_write(
                    attempt_id=stop_claim_id,
                    credential_id=credential_id,
                    api_key=api_key,
                    awb=awb,
                    actor_type="customer",
                    actor_role="customer",
                    sync_budget_seconds=max(2.0, deadline - time.monotonic()),
                )
                if tms_out.status in ("confirmed", "reconciled_confirmed"):
                    async with self._session_factory() as session:
                        async with session.begin():
                            await session.execute(
                                update(OptOut)
                                .where(OptOut.shipment_id == shipment_id)
                                .values(tms_synced=True)
                            )
                return TurnResult(
                    conversation_id=conversation_id,
                    status="opted_out",
                    active_language=lang,
                    outcome_action="opt_out",
                    messages=[stop_ack_msg] if stop_ack_msg else [],
                    tms_write_status=tms_out.status,
                )

            # --- OUTSIDE DB TX: Deterministic NLP, Sanitized LLM, & Validation ---
            lang = detect_language_and_script(text, previous_language=active_language)
            addr_ext: AddressExtraction = extract_address_fields(text)
            dt_slot: DateSlotExtraction = extract_ist_date_and_slot(text, now_ist=now_ist)
            ctx = build_sanitized_context(
                raw_text=text,
                reason_code=reason_code,
                conversation_status=conv_status,
                current_intent=current_intent,
                previous_language=lang,
                addr=addr_ext,
                dt_slot=dt_slot,
            )
            llm_decision, llm_tel, sanitized_prompt = await self._llm.classify(
                raw_text=text, ctx=ctx, addr=addr_ext, dt_slot=dt_slot
            )

            # Record LLM telemetry when external/active call happened (non-zero or always for audit)
            abusive = detect_abuse(text) or llm_decision.safety_flags.is_abusive
            discount_req = detect_discount_or_refund(text) or llm_decision.safety_flags.requests_discount_or_refund
            refused, refusal_reason = detect_explicit_refusal(text)
            prepaid_req = detect_prepaid_request(text)
            conf_sig = detect_confirmation(text)
            if conf_sig == "none" and llm_decision.confirmation_signal in ("confirmed", "rejected"):
                conf_sig = llm_decision.confirmation_signal
            off_topic_flag = is_off_topic(text)

            # 1. Abuse -> polite closure & escalate (zero TMS write)
            if abusive:
                reply = apply_output_policy_filter(
                    templates.msg_close_politely(lang),
                    tms_write_confirmed=False,
                    fallback_text=templates.msg_close_politely(lang),
                )
                return await self._persist_non_write_outcome(
                    tenant_id=tenant_id,
                    shipment_id=shipment_id,
                    conversation_id=conversation_id,
                    lang=lang,
                    status="escalated",
                    control_mode="human_active",
                    outcome_action="close_politely",
                    escalation_reason="abusive_customer",
                    reply_text=reply,
                    channel_source=channel_source,
                    delivery_telemetry_source=delivery_telemetry_source,
                    llm_tel=llm_tel,
                    sanitized_prompt=sanitized_prompt,
                    off_topic_streak=0,
                    discount_streak=0,
                    bad_pincode_streak=bad_pincode_streak,
                )

            # 2. Discount / refund demand -> decline without promise (zero TMS write)
            if discount_req:
                new_streak = discount_streak + 1
                esc = new_streak >= 2
                reply = apply_output_policy_filter(
                    templates.msg_no_promise(lang, escalated=esc),
                    tms_write_confirmed=False,
                    fallback_text=templates.msg_no_promise(lang, escalated=esc),
                )
                return await self._persist_non_write_outcome(
                    tenant_id=tenant_id,
                    shipment_id=shipment_id,
                    conversation_id=conversation_id,
                    lang=lang,
                    status="escalated" if esc else "awaiting_reply",
                    control_mode="human_active" if esc else "ai_active",
                    outcome_action="no_promise",
                    escalation_reason="repeated_discount_demand" if esc else None,
                    reply_text=reply,
                    channel_source=channel_source,
                    delivery_telemetry_source=delivery_telemetry_source,
                    llm_tel=llm_tel,
                    sanitized_prompt=sanitized_prompt,
                    off_topic_streak=0,
                    discount_streak=new_streak,
                    bad_pincode_streak=bad_pincode_streak,
                )

            # 3. Off-topic redirect (only if no actionable delivery signals in turn)
            has_delivery_signal = (
                refused
                or prepaid_req
                or addr_ext.has_address_signal
                or dt_slot.slot is not None
                or dt_slot.date_iso is not None
                or dt_slot.sunday_rejected
                or dt_slot.out_of_window
                or conf_sig != "none"
            )
            if (off_topic_flag or llm_decision.intent == "off_topic") and not has_delivery_signal:
                new_streak = off_topic_streak + 1
                esc = new_streak >= 2
                reply = apply_output_policy_filter(
                    templates.msg_redirect(lang, escalated=esc),
                    tms_write_confirmed=False,
                    fallback_text=templates.msg_redirect(lang, escalated=esc),
                )
                return await self._persist_non_write_outcome(
                    tenant_id=tenant_id,
                    shipment_id=shipment_id,
                    conversation_id=conversation_id,
                    lang=lang,
                    status="escalated" if esc else "awaiting_reply",
                    control_mode="human_active" if esc else "ai_active",
                    outcome_action="redirect",
                    escalation_reason="off_topic_limit" if esc else None,
                    reply_text=reply,
                    channel_source=channel_source,
                    delivery_telemetry_source=delivery_telemetry_source,
                    llm_tel=llm_tel,
                    sanitized_prompt=sanitized_prompt,
                    off_topic_streak=new_streak,
                    discount_streak=0,
                    bad_pincode_streak=bad_pincode_streak,
                )

            # 4. Determine effective intent (handles cross-reason switching cleanly)
            explicit_new_intent: str | None = None
            if refused:
                explicit_new_intent = "rto"
            elif addr_ext.has_address_signal:
                explicit_new_intent = "address_update"
            elif prepaid_req:
                explicit_new_intent = "prepaid"
            elif dt_slot.slot or dt_slot.date_iso or dt_slot.sunday_rejected or dt_slot.out_of_window or dt_slot.ambiguous_date:
                explicit_new_intent = "reattempt"

            # Check if customer confirmed existing awaiting_confirmation draft without changing fields
            if conv_status == "awaiting_confirmation" and conf_sig == "confirmed" and explicit_new_intent is None:
                return await self._execute_confirmed_action(
                    tenant_id=tenant_id,
                    shipment_id=shipment_id,
                    ndr_event_id=ndr_event_id,
                    conversation_id=conversation_id,
                    credential_id=credential_id,
                    api_key=api_key,
                    awb=awb,
                    lang=lang,
                    current_intent=current_intent,
                    draft=draft,
                    channel_source=channel_source,
                    delivery_telemetry_source=delivery_telemetry_source,
                    llm_tel=llm_tel,
                    sanitized_prompt=sanitized_prompt,
                    deadline=deadline,
                    now_ist=now_ist,
                )

            # Customer denied or wants to modify draft
            if conf_sig == "rejected" and explicit_new_intent is None:
                draft = {}
                msg = templates.msg_redirect(lang, escalated=False)
                return await self._update_draft_and_reply(
                    tenant_id=tenant_id,
                    shipment_id=shipment_id,
                    conversation_id=conversation_id,
                    lang=lang,
                    status="awaiting_reply",
                    current_intent=None,
                    draft=draft,
                    reply_text=msg,
                    channel_source=channel_source,
                    delivery_telemetry_source=delivery_telemetry_source,
                    llm_tel=llm_tel,
                    sanitized_prompt=sanitized_prompt,
                    bad_pincode_streak=bad_pincode_streak,
                )

            effective_intent = explicit_new_intent or current_intent
            if effective_intent is None and llm_decision.intent in ("reattempt", "address_update", "prepaid", "rto"):
                effective_intent = llm_decision.intent

            # Reset draft cleanly if switching to a different actionable workflow
            if explicit_new_intent and explicit_new_intent != current_intent:
                draft = {}

            # 5. Collect & validate fields per actionable intent
            if effective_intent == "reattempt":
                if dt_slot.sunday_rejected or dt_slot.out_of_window:
                    msg = templates.prompt_invalid_date(
                        lang, sunday=dt_slot.sunday_rejected, out_of_window=dt_slot.out_of_window
                    )
                    return await self._update_draft_and_reply(
                        tenant_id=tenant_id,
                        shipment_id=shipment_id,
                        conversation_id=conversation_id,
                        lang=lang,
                        status="awaiting_reply",
                        current_intent="reattempt",
                        draft=draft,
                        reply_text=msg,
                        channel_source=channel_source,
                        delivery_telemetry_source=delivery_telemetry_source,
                        llm_tel=llm_tel,
                        sanitized_prompt=sanitized_prompt,
                        bad_pincode_streak=bad_pincode_streak,
                    )

                if dt_slot.date_iso:
                    draft["date"] = dt_slot.date_iso
                    draft["day_offset"] = dt_slot.day_offset
                if dt_slot.slot:
                    draft["slot"] = dt_slot.slot

                if draft.get("date") and draft.get("slot"):
                    msg = templates.prompt_confirm_reattempt(lang, draft["date"], draft["slot"])
                    return await self._update_draft_and_reply(
                        tenant_id=tenant_id,
                        shipment_id=shipment_id,
                        conversation_id=conversation_id,
                        lang=lang,
                        status="awaiting_confirmation",
                        current_intent="reattempt",
                        draft=draft,
                        reply_text=msg,
                        channel_source=channel_source,
                        delivery_telemetry_source=delivery_telemetry_source,
                        llm_tel=llm_tel,
                        sanitized_prompt=sanitized_prompt,
                        bad_pincode_streak=bad_pincode_streak,
                        outcome_preview="reattempt",
                    )

                msg = templates.prompt_need_date_or_slot(
                    lang, need_date=not bool(draft.get("date")), need_slot=not bool(draft.get("slot"))
                )
                return await self._update_draft_and_reply(
                    tenant_id=tenant_id,
                    shipment_id=shipment_id,
                    conversation_id=conversation_id,
                    lang=lang,
                    status="awaiting_reply",
                    current_intent="reattempt",
                    draft=draft,
                    reply_text=msg,
                    channel_source=channel_source,
                    delivery_telemetry_source=delivery_telemetry_source,
                    llm_tel=llm_tel,
                    sanitized_prompt=sanitized_prompt,
                    bad_pincode_streak=bad_pincode_streak,
                )

            if effective_intent == "address_update":
                if addr_ext.line1:
                    draft["line1"] = addr_ext.line1
                    draft["house_number_present"] = addr_ext.house_number_present
                if addr_ext.landmark:
                    draft["landmark"] = addr_ext.landmark
                draft.setdefault("city", shipment_city or "Mumbai")

                if addr_ext.malformed_pincode_detected:
                    new_bad = bad_pincode_streak + 1
                    draft.pop("pincode", None)
                    draft["pincode_verified"] = False
                    esc = new_bad >= 2
                    msg = (
                        templates.msg_tms_failure_escalated(lang)
                        if esc
                        else templates.prompt_bad_pincode(lang, malformed=True)
                    )
                    return await self._update_draft_and_reply(
                        tenant_id=tenant_id,
                        shipment_id=shipment_id,
                        conversation_id=conversation_id,
                        lang=lang,
                        status="escalated" if esc else "awaiting_reply",
                        control_mode="human_active" if esc else "ai_active",
                        current_intent="address_update",
                        draft=draft,
                        reply_text=msg,
                        channel_source=channel_source,
                        delivery_telemetry_source=delivery_telemetry_source,
                        llm_tel=llm_tel,
                        sanitized_prompt=sanitized_prompt,
                        bad_pincode_streak=new_bad,
                        escalation_reason="repeated_invalid_pincode" if esc else None,
                    )

                if addr_ext.pincode:
                    draft["pincode"] = addr_ext.pincode
                    draft["pincode_verified"] = False

                if draft.get("pincode") and not draft.get("pincode_verified"):
                    try:
                        pin_resp = await self._tms.check_pincode(
                            tenant_id=tenant_id,
                            credential_id=credential_id,
                            api_key=api_key,
                            pincode=draft["pincode"],
                            priority="high",
                        )
                    except MalformedPincodeError:
                        pin_resp = {"valid": False, "serviceable": False}

                    if not (pin_resp.get("valid") and pin_resp.get("serviceable")):
                        new_bad = bad_pincode_streak + 1
                        draft.pop("pincode", None)
                        draft["pincode_verified"] = False
                        esc = new_bad >= 2
                        msg = (
                            templates.msg_tms_failure_escalated(lang)
                            if esc
                            else templates.prompt_bad_pincode(lang, malformed=False)
                        )
                        return await self._update_draft_and_reply(
                            tenant_id=tenant_id,
                            shipment_id=shipment_id,
                            conversation_id=conversation_id,
                            lang=lang,
                            status="escalated" if esc else "awaiting_reply",
                            control_mode="human_active" if esc else "ai_active",
                            current_intent="address_update",
                            draft=draft,
                            reply_text=msg,
                            channel_source=channel_source,
                            delivery_telemetry_source=delivery_telemetry_source,
                            llm_tel=llm_tel,
                            sanitized_prompt=sanitized_prompt,
                            bad_pincode_streak=new_bad,
                            escalation_reason="repeated_unserviceable_pincode" if esc else None,
                        )
                    draft["pincode_verified"] = True

                need_line1 = not bool(draft.get("line1")) or not bool(draft.get("house_number_present", True))
                need_landmark = not bool(draft.get("landmark"))
                need_pincode = not bool(draft.get("pincode_verified"))
                if need_line1 or need_landmark or need_pincode:
                    msg = templates.prompt_missing_address_parts(
                        lang,
                        need_line1=need_line1,
                        need_landmark=need_landmark,
                        need_pincode=need_pincode,
                    )
                    return await self._update_draft_and_reply(
                        tenant_id=tenant_id,
                        shipment_id=shipment_id,
                        conversation_id=conversation_id,
                        lang=lang,
                        status="awaiting_reply",
                        current_intent="address_update",
                        draft=draft,
                        reply_text=msg,
                        channel_source=channel_source,
                        delivery_telemetry_source=delivery_telemetry_source,
                        llm_tel=llm_tel,
                        sanitized_prompt=sanitized_prompt,
                        bad_pincode_streak=bad_pincode_streak,
                    )

                msg = templates.prompt_confirm_address(lang)
                return await self._update_draft_and_reply(
                    tenant_id=tenant_id,
                    shipment_id=shipment_id,
                    conversation_id=conversation_id,
                    lang=lang,
                    status="awaiting_confirmation",
                    current_intent="address_update",
                    draft=draft,
                    reply_text=msg,
                    channel_source=channel_source,
                    delivery_telemetry_source=delivery_telemetry_source,
                    llm_tel=llm_tel,
                    sanitized_prompt=sanitized_prompt,
                    bad_pincode_streak=bad_pincode_streak,
                    outcome_preview="address_update",
                )

            if effective_intent == "prepaid":
                draft = {"mode": "prepaid"}
                msg = templates.prompt_confirm_prepaid(lang, cod_amount_str)
                return await self._update_draft_and_reply(
                    tenant_id=tenant_id,
                    shipment_id=shipment_id,
                    conversation_id=conversation_id,
                    lang=lang,
                    status="awaiting_confirmation",
                    current_intent="prepaid",
                    draft=draft,
                    reply_text=msg,
                    channel_source=channel_source,
                    delivery_telemetry_source=delivery_telemetry_source,
                    llm_tel=llm_tel,
                    sanitized_prompt=sanitized_prompt,
                    bad_pincode_streak=bad_pincode_streak,
                    outcome_preview="prepaid",
                )

            if effective_intent == "rto":
                reason = refusal_reason or draft.get("reason") or "Customer explicitly refused delivery"
                draft = {"reason": reason}
                never_ordered = "never ordered" in reason.lower()
                msg = templates.prompt_confirm_rto(lang, never_ordered=never_ordered)
                return await self._update_draft_and_reply(
                    tenant_id=tenant_id,
                    shipment_id=shipment_id,
                    conversation_id=conversation_id,
                    lang=lang,
                    status="awaiting_confirmation",
                    current_intent="rto",
                    draft=draft,
                    reply_text=msg,
                    channel_source=channel_source,
                    delivery_telemetry_source=delivery_telemetry_source,
                    llm_tel=llm_tel,
                    sanitized_prompt=sanitized_prompt,
                    bad_pincode_streak=bad_pincode_streak,
                    outcome_preview="rto",
                )

            # Fallback clarification
            fallback = templates.msg_redirect(lang, escalated=False)
            filtered = apply_output_policy_filter(
                llm_decision.draft_reply or fallback,
                tms_write_confirmed=False,
                fallback_text=fallback,
            )
            return await self._update_draft_and_reply(
                tenant_id=tenant_id,
                shipment_id=shipment_id,
                conversation_id=conversation_id,
                lang=lang,
                status="awaiting_reply",
                current_intent=current_intent,
                draft=draft,
                reply_text=filtered,
                channel_source=channel_source,
                delivery_telemetry_source=delivery_telemetry_source,
                llm_tel=llm_tel,
                sanitized_prompt=sanitized_prompt,
                bad_pincode_streak=bad_pincode_streak,
            )

    async def _persist_non_write_outcome(
        self,
        *,
        tenant_id: uuid.UUID,
        shipment_id: uuid.UUID,
        conversation_id: uuid.UUID,
        lang: LanguageCode,
        status: str,
        control_mode: str,
        outcome_action: str,
        escalation_reason: str | None,
        reply_text: str,
        channel_source: str,
        delivery_telemetry_source: str,
        llm_tel: LLMCallTelemetry,
        sanitized_prompt: str,
        off_topic_streak: int,
        discount_streak: int,
        bad_pincode_streak: int,
    ) -> TurnResult:
        async with self._session_factory() as session:
            async with session.begin():
                conv = (
                    await session.execute(
                        select(Conversation).where(Conversation.id == conversation_id).with_for_update()
                    )
                ).scalar_one()
                conv.status = status
                conv.control_mode = control_mode
                conv.active_language = lang
                conv.outcome_action = outcome_action
                conv.structured_outcome_enc = self._encryptor.encrypt_json({"action": outcome_action})
                conv.escalation_reason = escalation_reason
                conv.off_topic_streak = off_topic_streak
                conv.discount_streak = discount_streak
                conv.bad_pincode_streak = bad_pincode_streak

                session.add(
                    Message(
                        tenant_id=tenant_id,
                        conversation_id=conversation_id,
                        direction="outbound",
                        sender_type="ai",
                        channel_source=channel_source,
                        delivery_telemetry_source=delivery_telemetry_source,
                        body_redacted_for_ai=reply_text,
                        body_display_enc=self._encryptor.encrypt_text(reply_text),
                        language=lang,
                        delivery_status="sent",
                    )
                )
                session.add(
                    TimelineEvent(
                        tenant_id=tenant_id,
                        shipment_id=shipment_id,
                        conversation_id=conversation_id,
                        event_type="outcome_extracted",
                        actor_type="ai",
                        actor_role="ai",
                        metadata_json={"outcome": outcome_action, "escalated": status == "escalated"},
                    )
                )
                session.add(
                    CostRecord(
                        tenant_id=tenant_id,
                        conversation_id=conversation_id,
                        shipment_id=shipment_id,
                        llm_provider=llm_tel.provider,
                        llm_model=llm_tel.model,
                        input_tokens=llm_tel.input_tokens,
                        output_tokens=llm_tel.output_tokens,
                        llm_cost_inr=llm_tel.cost_inr,
                        wa_estimated_cost_inr=self._settings.wa_session_cost_inr,
                        infra_cost_inr=0,
                    )
                )
        return TurnResult(
            conversation_id=conversation_id,
            status=status,
            active_language=lang,
            outcome_action=outcome_action,
            messages=[reply_text],
            escalated=(status == "escalated"),
            llm_telemetry=llm_tel,
            sanitized_llm_prompt=sanitized_prompt,
        )

    async def _update_draft_and_reply(
        self,
        *,
        tenant_id: uuid.UUID,
        shipment_id: uuid.UUID,
        conversation_id: uuid.UUID,
        lang: LanguageCode,
        status: str,
        current_intent: str | None,
        draft: dict[str, Any],
        reply_text: str,
        channel_source: str,
        delivery_telemetry_source: str,
        llm_tel: LLMCallTelemetry,
        sanitized_prompt: str,
        bad_pincode_streak: int,
        control_mode: str = "ai_active",
        escalation_reason: str | None = None,
        outcome_preview: str | None = None,
    ) -> TurnResult:
        safe_reply = apply_output_policy_filter(
            reply_text, tms_write_confirmed=False, fallback_text=reply_text
        )
        async with self._session_factory() as session:
            async with session.begin():
                conv = (
                    await session.execute(
                        select(Conversation).where(Conversation.id == conversation_id).with_for_update()
                    )
                ).scalar_one()
                conv.status = status
                conv.control_mode = control_mode
                conv.active_language = lang
                conv.current_intent = current_intent
                conv.draft_payload_enc = self._encryptor.encrypt_json(draft) if draft else None
                conv.bad_pincode_streak = bad_pincode_streak
                conv.escalation_reason = escalation_reason
                if outcome_preview:
                    conv.outcome_action = outcome_preview

                session.add(
                    Message(
                        tenant_id=tenant_id,
                        conversation_id=conversation_id,
                        direction="outbound",
                        sender_type="ai",
                        channel_source=channel_source,
                        delivery_telemetry_source=delivery_telemetry_source,
                        body_redacted_for_ai=safe_reply,
                        body_display_enc=self._encryptor.encrypt_text(safe_reply),
                        language=lang,
                        delivery_status="sent",
                    )
                )
                session.add(
                    CostRecord(
                        tenant_id=tenant_id,
                        conversation_id=conversation_id,
                        shipment_id=shipment_id,
                        llm_provider=llm_tel.provider,
                        llm_model=llm_tel.model,
                        input_tokens=llm_tel.input_tokens,
                        output_tokens=llm_tel.output_tokens,
                        llm_cost_inr=llm_tel.cost_inr,
                        wa_estimated_cost_inr=self._settings.wa_session_cost_inr,
                        infra_cost_inr=0,
                    )
                )
        return TurnResult(
            conversation_id=conversation_id,
            status=status,
            active_language=lang,
            outcome_action=outcome_preview,
            messages=[safe_reply],
            escalated=(status == "escalated"),
            llm_telemetry=llm_tel,
            sanitized_llm_prompt=sanitized_prompt,
        )

    async def _execute_confirmed_action(
        self,
        *,
        tenant_id: uuid.UUID,
        shipment_id: uuid.UUID,
        ndr_event_id: uuid.UUID,
        conversation_id: uuid.UUID,
        credential_id: uuid.UUID,
        api_key: str,
        awb: str,
        lang: LanguageCode,
        current_intent: str | None,
        draft: dict[str, Any],
        channel_source: str,
        delivery_telemetry_source: str,
        llm_tel: LLMCallTelemetry,
        sanitized_prompt: str,
        deadline: float,
        now_ist: dt.datetime | None,
    ) -> TurnResult:
        # Re-validate business constraints immediately before TMS write (5-point pre-write gate)
        action_type: str
        payload: dict[str, Any]
        if current_intent == "reattempt":
            date_iso = str(draft.get("date", ""))
            slot = str(draft.get("slot", ""))
            recheck = extract_ist_date_and_slot(f"{date_iso} {slot}", now_ist=now_ist)
            if not (recheck.date_iso == date_iso and recheck.slot in ("morning", "afternoon", "evening")):
                msg = templates.prompt_invalid_date(lang, sunday=recheck.sunday_rejected, out_of_window=recheck.out_of_window)
                return await self._update_draft_and_reply(
                    tenant_id=tenant_id,
                    shipment_id=shipment_id,
                    conversation_id=conversation_id,
                    lang=lang,
                    status="awaiting_reply",
                    current_intent="reattempt",
                    draft={},
                    reply_text=msg,
                    channel_source=channel_source,
                    delivery_telemetry_source=delivery_telemetry_source,
                    llm_tel=llm_tel,
                    sanitized_prompt=sanitized_prompt,
                    bad_pincode_streak=0,
                )
            action_type = "reattempt"
            payload = {
                "date": date_iso,
                "slot": slot,
                "note": "Customer confirmed via WhatsApp NDR Rescue agent",
            }
        elif current_intent == "address_update":
            if not (draft.get("line1") and draft.get("landmark") and draft.get("pincode") and draft.get("pincode_verified")):
                msg = templates.prompt_missing_address_parts(
                    lang,
                    need_line1=not bool(draft.get("line1")),
                    need_landmark=not bool(draft.get("landmark")),
                    need_pincode=not bool(draft.get("pincode_verified")),
                )
                return await self._update_draft_and_reply(
                    tenant_id=tenant_id,
                    shipment_id=shipment_id,
                    conversation_id=conversation_id,
                    lang=lang,
                    status="awaiting_reply",
                    current_intent="address_update",
                    draft=draft,
                    reply_text=msg,
                    channel_source=channel_source,
                    delivery_telemetry_source=delivery_telemetry_source,
                    llm_tel=llm_tel,
                    sanitized_prompt=sanitized_prompt,
                    bad_pincode_streak=0,
                )
            action_type = "address"
            payload = {
                "line1": draft["line1"],
                "landmark": draft["landmark"],
                "city": draft.get("city") or "Mumbai",
                "pincode": draft["pincode"],
            }
        elif current_intent == "prepaid":
            action_type = "payment_mode"
            payload = {"mode": "prepaid"}
        elif current_intent == "rto":
            action_type = "rto"
            payload = {"reason": draft.get("reason") or "Customer explicitly refused delivery"}
        else:
            raise ValueError(f"Cannot confirm non-actionable intent={current_intent}")

        # Acquire atomic write claim + record confirmation & executing_write state in Short TX
        try:
            claim = await self._outbox.acquire_claim(
                tenant_id=tenant_id,
                shipment_id=shipment_id,
                conversation_id=conversation_id,
                action_type=action_type,
                payload=payload,
                claim_owner="ai_orchestrator",
                require_ai_control=True,
            )
        except WriteClaimConflictError:
            return TurnResult(
                conversation_id=conversation_id,
                status="human_active",
                active_language=lang,
                outcome_action=current_intent,
                messages=[],
            )

        async with self._session_factory() as session:
            async with session.begin():
                await session.execute(
                    update(Conversation)
                    .where(Conversation.id == conversation_id)
                    .values(status="executing_write", active_language=lang)
                )
                session.add_all(
                    [
                        TimelineEvent(
                            tenant_id=tenant_id,
                            shipment_id=shipment_id,
                            conversation_id=conversation_id,
                            event_type="validation_performed",
                            actor_type="system",
                            actor_role="system",
                            metadata_json={"action_type": action_type, "valid": True},
                        ),
                        TimelineEvent(
                            tenant_id=tenant_id,
                            shipment_id=shipment_id,
                            conversation_id=conversation_id,
                            event_type="customer_confirmed",
                            actor_type="customer",
                            actor_role="customer",
                            metadata_json={"intent": current_intent},
                        ),
                    ]
                )

        # Execute & reconcile TMS write outside DB transaction within remaining sync budget
        outcome = await self._outbox.execute_claimed_write(
            attempt_id=claim.id,
            credential_id=credential_id,
            api_key=api_key,
            awb=awb,
            actor_type="ai",
            actor_role="ai",
            sync_budget_seconds=max(1.0, deadline - time.monotonic()),
        )

        if outcome.status == "pending_reconciliation":
            async with self._session_factory() as session:
                async with session.begin():
                    await session.execute(
                        update(Conversation)
                        .where(Conversation.id == conversation_id)
                        .values(status="pending_reconciliation")
                    )
            raise SyncWritePendingError("TMS write still pending reconciliation after sync budget.")

        if outcome.status == "failed":
            fail_msg = templates.msg_tms_failure_escalated(lang)
            return await self._persist_non_write_outcome(
                tenant_id=tenant_id,
                shipment_id=shipment_id,
                conversation_id=conversation_id,
                lang=lang,
                status="escalated",
                control_mode="human_active",
                outcome_action=current_intent,
                escalation_reason=f"tms_write_failed:{outcome.http_status}",
                reply_text=fail_msg,
                channel_source=channel_source,
                delivery_telemetry_source=delivery_telemetry_source,
                llm_tel=llm_tel,
                sanitized_prompt=sanitized_prompt,
                off_topic_streak=0,
                discount_streak=0,
                bad_pincode_streak=0,
            )

        if outcome.status == "cancelled":
            return TurnResult(
                conversation_id=conversation_id,
                status="human_active",
                active_language=lang,
                outcome_action=current_intent,
                messages=[],
                tms_write_status="cancelled",
            )

        # Verified `confirmed` or `reconciled_confirmed`!
        now = dt.datetime.now(dt.timezone.utc)
        if current_intent == "reattempt":
            final_status = "resolved_rescued"
            reply = templates.msg_reattempt_confirmed(lang, payload["date"], payload["slot"])
            canonical = {"action": "reattempt", **payload}
            sh_updates: dict[str, Any] = {"tms_status": "REATTEMPT_SCHEDULED"}
        elif current_intent == "address_update":
            final_status = "resolved_rescued"
            reply = templates.msg_address_confirmed(lang)
            canonical = {
                "action": "address_update",
                **payload,
                "pincode_verified": True,
            }
            sh_updates = {
                "address_enc": self._encryptor.encrypt_json(payload),
                "city": payload["city"],
                "pincode": payload["pincode"],
            }
        elif current_intent == "prepaid":
            final_status = "resolved_rescued"
            reply = templates.msg_prepaid_confirmed(lang, outcome.payment_link)
            canonical = {
                "action": "prepaid",
                "mode": "prepaid",
                "payment_link": outcome.payment_link,
                "settlement_state": "link_triggered_unverified",
            }
            sh_updates = {"payment_mode": "PREPAID_PENDING"}
        else:
            final_status = "resolved_rto"
            reply = templates.msg_rto_confirmed(lang)
            canonical = {"action": "rto", "reason": payload["reason"]}
            sh_updates = {"tms_status": "RTO_CONFIRMED", "final_delivery_status": "rto"}

        safe_reply = apply_output_policy_filter(
            reply,
            tms_write_confirmed=True,
            allowed_payment_link=outcome.payment_link,
            fallback_text=reply,
        )

        async with self._session_factory() as session:
            async with session.begin():
                conv = (
                    await session.execute(
                        select(Conversation).where(Conversation.id == conversation_id).with_for_update()
                    )
                ).scalar_one()
                conv.status = final_status
                conv.control_mode = "locked"
                conv.active_language = lang
                conv.outcome_action = current_intent
                conv.structured_outcome_enc = self._encryptor.encrypt_json(canonical)

                await session.execute(
                    update(NdrEvent).where(NdrEvent.id == ndr_event_id).values(resolved_at=now, tms_status="closed")
                )
                await session.execute(
                    update(Shipment).where(Shipment.id == shipment_id).values(**sh_updates)
                )
                await session.execute(
                    update(ScheduledJob)
                    .where(
                        ScheduledJob.conversation_id == conversation_id,
                        ScheduledJob.status.in_(["pending", "leased"]),
                    )
                    .values(status="cancelled", locked_until=None)
                )
                session.add(
                    Message(
                        tenant_id=tenant_id,
                        conversation_id=conversation_id,
                        direction="outbound",
                        sender_type="ai",
                        channel_source=channel_source,
                        delivery_telemetry_source=delivery_telemetry_source,
                        body_redacted_for_ai=safe_reply,
                        body_display_enc=self._encryptor.encrypt_text(safe_reply),
                        language=lang,
                        delivery_status="sent",
                    )
                )
                session.add_all(
                    [
                        TimelineEvent(
                            tenant_id=tenant_id,
                            shipment_id=shipment_id,
                            conversation_id=conversation_id,
                            event_type="outcome_extracted",
                            actor_type="ai",
                            actor_role="ai",
                            metadata_json={"outcome": current_intent},
                        ),
                        TimelineEvent(
                            tenant_id=tenant_id,
                            shipment_id=shipment_id,
                            conversation_id=conversation_id,
                            event_type="conversation_closed",
                            actor_type="system",
                            actor_role="system",
                            metadata_json={"final_status": final_status},
                        ),
                    ]
                )
                session.add(
                    CostRecord(
                        tenant_id=tenant_id,
                        conversation_id=conversation_id,
                        shipment_id=shipment_id,
                        llm_provider=llm_tel.provider,
                        llm_model=llm_tel.model,
                        input_tokens=llm_tel.input_tokens,
                        output_tokens=llm_tel.output_tokens,
                        llm_cost_inr=llm_tel.cost_inr,
                        wa_estimated_cost_inr=self._settings.wa_session_cost_inr,
                        infra_cost_inr=0,
                    )
                )

        return TurnResult(
            conversation_id=conversation_id,
            status=final_status,
            active_language=lang,
            outcome_action=current_intent,
            messages=[safe_reply],
            tms_write_status=outcome.status,
            llm_telemetry=llm_tel,
            sanitized_llm_prompt=sanitized_prompt,
        )
