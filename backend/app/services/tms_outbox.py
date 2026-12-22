from __future__ import annotations

import asyncio
import datetime as dt
import random
import time
import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.crypto import FieldEncryptor
from app.core.logging import get_logger
from app.integrations.rate_limiter import RateLimitBudgetExceededError
from app.integrations.tms_client import (
    TmsAmbiguousWriteError,
    TmsCircuitOpenError,
    TmsClient,
    TmsError,
    TmsRateLimitError,
    TmsValidationError,
)
from app.models.tables import (
    Conversation,
    ScheduledJob,
    TimelineEvent,
    TmsWriteAttempt,
)

logger = get_logger("tms_outbox")

ACTIVE_CLAIM_STATUSES = ("pending", "attempted", "uncertain", "pending_reconciliation")


class WriteClaimConflictError(Exception):
    """Raised when an active non-opt-out write claim is already in flight for a shipment."""


@dataclass(frozen=True)
class WriteOutcome:
    write_attempt_id: uuid.UUID
    logical_op_id: uuid.UUID
    idempotency_key: uuid.UUID
    status: str  # confirmed | reconciled_confirmed | pending_reconciliation | failed | cancelled
    http_status: int | None
    payment_link: str | None = None
    error_message: str | None = None


def is_operation_reflected_in_shipment(
    action_type: str,
    intended_payload: dict[str, Any],
    shipment_json: dict[str, Any],
) -> bool:
    """
    Deterministic check against the verified Day 1 `GET /v1/shipments/{awb}` schema:
    - reattempt: status == 'REATTEMPT_SCHEDULED' and next_attempt matches date & slot (or REATTEMPT_SCHEDULED timeline)
    - address: ADDRESS_UPDATED timeline or address.pincode/city matches intended payload
    - payment_mode: payment_mode == 'PREPAID_PENDING'/'PREPAID' and (payment_link non-null or PAYMENT_LINK_SENT timeline)
    - rto: status == 'RTO_CONFIRMED' or RTO_CONFIRMED timeline
    - opt_out: opted_out is True or CUSTOMER_OPTED_OUT timeline
    """
    timeline = shipment_json.get("timeline") or []
    events = {str(item.get("event", "")).upper() for item in timeline if isinstance(item, dict)}

    if action_type == "reattempt":
        next_att = shipment_json.get("next_attempt") or {}
        if (
            shipment_json.get("status") == "REATTEMPT_SCHEDULED"
            and next_att.get("date") == intended_payload.get("date")
            and next_att.get("slot") == intended_payload.get("slot")
        ):
            return True
        if "REATTEMPT_SCHEDULED" in events:
            prefix = f"{intended_payload.get('date')} {intended_payload.get('slot')}"
            return any(
                item.get("event") == "REATTEMPT_SCHEDULED"
                and str(item.get("detail", "")).startswith(prefix)
                for item in timeline
                if isinstance(item, dict)
            )
        return False

    if action_type == "address":
        addr = shipment_json.get("address") or {}
        matches_pin = addr.get("pincode") == intended_payload.get("pincode")
        matches_city = str(addr.get("city", "")).lower() == str(intended_payload.get("city", "")).lower()
        return matches_pin and matches_city and ("ADDRESS_UPDATED" in events or addr.get("landmark") == intended_payload.get("landmark"))

    if action_type == "payment_mode":
        pm = str(shipment_json.get("payment_mode", "")).upper()
        return pm in {"PREPAID_PENDING", "PREPAID"} and (
            bool(shipment_json.get("payment_link")) or "PAYMENT_LINK_SENT" in events
        )

    if action_type == "rto":
        return shipment_json.get("status") == "RTO_CONFIRMED" or "RTO_CONFIRMED" in events

    if action_type == "opt_out":
        return bool(shipment_json.get("opted_out")) or "CUSTOMER_OPTED_OUT" in events

    return False


def _sanitize_response_summary(body: dict[str, Any]) -> dict[str, Any]:
    """Keep operational state fields needed by backend (encrypting full dict via KEY_ENCRYPTION_SECRET)."""
    return {
        "awb": body.get("awb"),
        "status": body.get("status"),
        "next_attempt": body.get("next_attempt"),
        "payment_mode": body.get("payment_mode"),
        "payment_link": body.get("payment_link"),
        "opted_out": body.get("opted_out"),
        "pincode": (body.get("address") or {}).get("pincode") if isinstance(body.get("address"), dict) else None,
        "city": (body.get("address") or {}).get("city") if isinstance(body.get("address"), dict) else None,
    }


class TmsOutboxService:
    """
    Implements atomic write-operation claims, durable outbox persistence, and
    lost-response reconciliation without holding database locks open across network calls.
    """

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        tms_client: TmsClient,
        settings: Settings,
    ) -> None:
        self._session_factory = session_factory
        self._tms = tms_client
        self._settings = settings
        self._encryptor = FieldEncryptor(settings.key_encryption_secret)

    async def acquire_claim(
        self,
        *,
        tenant_id: uuid.UUID,
        shipment_id: uuid.UUID,
        conversation_id: uuid.UUID | None,
        action_type: str,
        payload: dict[str, Any],
        claim_owner: str,
        require_ai_control: bool = False,
    ) -> TmsWriteAttempt:
        """
        Short TX 1: Atomically claim the write operation before any network I/O.
        Raises WriteClaimConflictError if another active write claim exists (unless action_type == 'opt_out').
        """
        logical_op_id = uuid.uuid4()
        idempotency_key = uuid.uuid4()
        payload_enc = self._encryptor.encrypt_json(payload)

        async with self._session_factory() as session:
            try:
                async with session.begin():
                    if conversation_id is not None and require_ai_control:
                        conv = (
                            await session.execute(
                                select(Conversation)
                                .where(Conversation.id == conversation_id)
                                .with_for_update()
                            )
                        ).scalar_one_or_none()
                        if conv is None or conv.control_mode != "ai_active":
                            raise WriteClaimConflictError(
                                "Conversation is no longer under AI control."
                            )

                    attempt = TmsWriteAttempt(
                        tenant_id=tenant_id,
                        shipment_id=shipment_id,
                        conversation_id=conversation_id,
                        logical_op_id=logical_op_id,
                        action_type=action_type,
                        idempotency_key=idempotency_key,
                        claim_owner=claim_owner,
                        request_payload_enc=payload_enc,
                        status="pending",
                    )
                    session.add(attempt)
                    await session.flush()
                    return attempt
            except IntegrityError as exc:
                raise WriteClaimConflictError(
                    f"Active TMS write claim already in flight for shipment_id={shipment_id}"
                ) from exc

    async def cancel_pending_ai_claims(self, shipment_id: uuid.UUID) -> int:
        """Cancel un-dispatched `pending` claims upon human takeover (does NOT alter in-flight `attempted`/`uncertain`)."""
        async with self._session_factory() as session:
            async with session.begin():
                res = await session.execute(
                    update(TmsWriteAttempt)
                    .where(
                        TmsWriteAttempt.shipment_id == shipment_id,
                        TmsWriteAttempt.status == "pending",
                        TmsWriteAttempt.action_type != "opt_out",
                    )
                    .values(status="cancelled")
                )
                return int(res.rowcount or 0)

    async def has_inflight_write(self, shipment_id: uuid.UUID) -> bool:
        async with self._session_factory() as session:
            row = (
                await session.execute(
                    select(TmsWriteAttempt.id).where(
                        TmsWriteAttempt.shipment_id == shipment_id,
                        TmsWriteAttempt.status.in_(["attempted", "uncertain", "pending_reconciliation"]),
                        TmsWriteAttempt.action_type != "opt_out",
                    )
                )
            ).scalar_one_or_none()
            return row is not None

    async def execute_claimed_write(
        self,
        *,
        attempt_id: uuid.UUID,
        credential_id: uuid.UUID,
        api_key: str,
        awb: str,
        actor_type: str = "system",
        actor_id: str | None = None,
        actor_role: str | None = None,
        sync_budget_seconds: float | None = None,
    ) -> WriteOutcome:
        """
        Execute and reconcile a previously claimed `TmsWriteAttempt` outside open DB transactions.
        Reuses the EXACT SAME `idempotency_key` across all retries for `logical_op_id`.
        """
        budget = (
            sync_budget_seconds
            if sync_budget_seconds is not None
            else self._settings.sync_eval_timeout_seconds
        )
        deadline = time.monotonic() + budget

        # Read claim details in a short transaction
        async with self._session_factory() as session:
            row = (
                await session.execute(
                    select(TmsWriteAttempt).where(TmsWriteAttempt.id == attempt_id)
                )
            ).scalar_one()
            if row.status == "cancelled":
                return WriteOutcome(
                    write_attempt_id=row.id,
                    logical_op_id=row.logical_op_id,
                    idempotency_key=row.idempotency_key,
                    status="cancelled",
                    http_status=row.http_status,
                )
            tenant_id = row.tenant_id
            shipment_id = row.shipment_id
            conversation_id = row.conversation_id
            logical_op_id = row.logical_op_id
            action_type = row.action_type
            idempotency_key = row.idempotency_key
            payload = self._encryptor.decrypt_json(row.request_payload_enc)
            retry_count = row.retry_count

        while True:
            # Check if claim was cancelled before dispatching (pending only)
            async with self._session_factory() as session:
                async with session.begin():
                    row = (
                        await session.execute(
                            select(TmsWriteAttempt)
                            .where(TmsWriteAttempt.id == attempt_id)
                            .with_for_update()
                        )
                    ).scalar_one()
                    if row.status == "cancelled":
                        return WriteOutcome(
                            write_attempt_id=row.id,
                            logical_op_id=logical_op_id,
                            idempotency_key=idempotency_key,
                            status="cancelled",
                            http_status=row.http_status,
                        )
                    row.status = "attempted"
                    row.retry_count = retry_count
                    session.add(
                        TimelineEvent(
                            tenant_id=tenant_id,
                            shipment_id=shipment_id,
                            conversation_id=conversation_id,
                            event_type="tms_write_attempted",
                            actor_type=actor_type,
                            actor_id=actor_id,
                            actor_role=actor_role,
                            metadata_json={
                                "action_type": action_type,
                                "logical_op_id": str(logical_op_id),
                                "retry_count": retry_count,
                            },
                        )
                    )

            remaining = max(0.5, deadline - time.monotonic())
            try:
                resp = await self._tms.execute_write_once(
                    tenant_id=tenant_id,
                    credential_id=credential_id,
                    api_key=api_key,
                    shipment_id=shipment_id,
                    operation_id=logical_op_id,
                    awb=awb,
                    action_type=action_type,
                    payload=payload,
                    idempotency_key=idempotency_key,
                    retry_count=retry_count,
                    max_wait_seconds=remaining,
                )
                summary = _sanitize_response_summary(resp.body)
                summary_enc = self._encryptor.encrypt_json(summary)
                async with self._session_factory() as session:
                    async with session.begin():
                        await session.execute(
                            update(TmsWriteAttempt)
                            .where(TmsWriteAttempt.id == attempt_id)
                            .values(
                                status="confirmed",
                                http_status=resp.http_status,
                                response_summary_enc=summary_enc,
                                retry_count=retry_count,
                                last_error=None,
                            )
                        )
                        session.add(
                            TimelineEvent(
                                tenant_id=tenant_id,
                                shipment_id=shipment_id,
                                conversation_id=conversation_id,
                                event_type="tms_write_confirmed",
                                actor_type=actor_type,
                                actor_id=actor_id,
                                actor_role=actor_role,
                                metadata_json={
                                    "action_type": action_type,
                                    "logical_op_id": str(logical_op_id),
                                    "http_status": resp.http_status,
                                },
                            )
                        )
                return WriteOutcome(
                    write_attempt_id=attempt_id,
                    logical_op_id=logical_op_id,
                    idempotency_key=idempotency_key,
                    status="confirmed",
                    http_status=resp.http_status,
                    payment_link=summary.get("payment_link"),
                )

            except TmsValidationError as exc:
                async with self._session_factory() as session:
                    async with session.begin():
                        await session.execute(
                            update(TmsWriteAttempt)
                            .where(TmsWriteAttempt.id == attempt_id)
                            .values(
                                status="failed",
                                http_status=exc.status_code,
                                retry_count=retry_count,
                                last_error=f"{exc.code}: {str(exc)[:180]}",
                            )
                        )
                return WriteOutcome(
                    write_attempt_id=attempt_id,
                    logical_op_id=logical_op_id,
                    idempotency_key=idempotency_key,
                    status="failed",
                    http_status=exc.status_code,
                    error_message=str(exc),
                )

            except (TmsAmbiguousWriteError, TmsRateLimitError, TmsCircuitOpenError, RateLimitBudgetExceededError) as exc:
                err_status = getattr(exc, "http_status", None)
                async with self._session_factory() as session:
                    async with session.begin():
                        await session.execute(
                            update(TmsWriteAttempt)
                            .where(TmsWriteAttempt.id == attempt_id)
                            .values(
                                status="uncertain",
                                http_status=err_status,
                                retry_count=retry_count,
                                last_error=type(exc).__name__,
                            )
                        )

                # Step A: Reconcile actual TMS state via GET /v1/shipments/{awb} before retrying POST!
                if isinstance(exc, TmsAmbiguousWriteError) and time.monotonic() < deadline:
                    try:
                        sh_json = await self._tms.get_shipment(
                            tenant_id=tenant_id,
                            credential_id=credential_id,
                            api_key=api_key,
                            awb=awb,
                            priority="high",
                            operation_id=str(logical_op_id),
                            max_budget_seconds=max(1.0, deadline - time.monotonic()),
                        )
                        if is_operation_reflected_in_shipment(action_type, payload, sh_json):
                            summary = _sanitize_response_summary(sh_json)
                            summary_enc = self._encryptor.encrypt_json(summary)
                            async with self._session_factory() as session:
                                async with session.begin():
                                    await session.execute(
                                        update(TmsWriteAttempt)
                                        .where(TmsWriteAttempt.id == attempt_id)
                                        .values(
                                            status="reconciled_confirmed",
                                            http_status=200,
                                            response_summary_enc=summary_enc,
                                            retry_count=retry_count,
                                            last_error=None,
                                        )
                                    )
                                    session.add(
                                        TimelineEvent(
                                            tenant_id=tenant_id,
                                            shipment_id=shipment_id,
                                            conversation_id=conversation_id,
                                            event_type="tms_write_reconciled",
                                            actor_type="system",
                                            actor_role="system",
                                            metadata_json={
                                                "action_type": action_type,
                                                "logical_op_id": str(logical_op_id),
                                                "reconciled_from": "GET /v1/shipments/{awb}",
                                            },
                                        )
                                    )
                            logger.info(
                                "tms_write_reconciled_confirmed",
                                tenant_id=str(tenant_id),
                                shipment_id=str(shipment_id),
                                operation_id=str(logical_op_id),
                                retry_count=retry_count,
                                outcome_state="reconciled_confirmed",
                            )
                            return WriteOutcome(
                                write_attempt_id=attempt_id,
                                logical_op_id=logical_op_id,
                                idempotency_key=idempotency_key,
                                status="reconciled_confirmed",
                                http_status=200,
                                payment_link=summary.get("payment_link"),
                            )
                    except (TmsError, RateLimitBudgetExceededError):
                        pass

                retry_count += 1
                backoff = min(0.25 * (2 ** min(retry_count - 1, 4)), 3.0) + random.uniform(0.05, 0.25)
                if isinstance(exc, TmsRateLimitError) and exc.retry_after:
                    backoff = max(backoff, exc.retry_after + 0.1)

                if time.monotonic() + backoff >= deadline:
                    # Sync budget exhausted -> hand off cleanly to background reconciler
                    async with self._session_factory() as session:
                        async with session.begin():
                            await session.execute(
                                update(TmsWriteAttempt)
                                .where(TmsWriteAttempt.id == attempt_id)
                                .values(
                                    status="pending_reconciliation",
                                    retry_count=retry_count,
                                    last_error=type(exc).__name__,
                                )
                            )
                            session.add(
                                ScheduledJob(
                                    tenant_id=tenant_id,
                                    job_type="reconcile_write",
                                    conversation_id=conversation_id,
                                    target_ref=attempt_id,
                                    run_at=dt.datetime.now(dt.timezone.utc) + dt.timedelta(seconds=5),
                                    status="pending",
                                )
                            )
                    return WriteOutcome(
                        write_attempt_id=attempt_id,
                        logical_op_id=logical_op_id,
                        idempotency_key=idempotency_key,
                        status="pending_reconciliation",
                        http_status=err_status,
                        error_message=type(exc).__name__,
                    )
                await asyncio.sleep(backoff)
