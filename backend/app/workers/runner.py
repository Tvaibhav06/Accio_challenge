from __future__ import annotations

import asyncio
import datetime as dt
import os
import signal
import sys
import uuid
from typing import Any

import httpx
from sqlalchemy import desc, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agents.llm_adapter import LLMAdapter
from app.agents.orchestrator import ConversationOrchestrator
from app.core.config import Settings, get_settings
from app.core.crypto import FieldEncryptor
from app.core.db import build_engine
from app.core.logging import configure_logging, get_logger
from app.integrations.rate_limiter import SharedPostgresRateLimiter
from app.integrations.tms_client import TmsClient
from app.models.tables import (
    Conversation,
    NdrEvent,
    OptOut,
    ScheduledJob,
    Shipment,
    Tenant,
    TenantCredential,
    TimelineEvent,
    TmsWriteAttempt,
)
from app.services.events import TenantEventBus
from app.services.ingestion import IngestionService
from app.services.tenants import TenantService
from app.services.tms_outbox import TmsOutboxService
from app.workers.job_queue import JobQueueService

logger = get_logger("worker_runner")


class WorkerRunner:
    """
    Standalone PostgreSQL-leased background worker process.

    Executes:
    1. `FOR UPDATE SKIP LOCKED` scheduled jobs (`no_reply_reminder`, `no_reply_escalate`, `reconcile_write`).
    2. Retries unsynced fail-closed `opt_outs` against TMS `/opt-out`.
    3. Periodic incremental NDR polling & periodic full sweep under `LOW_PRIORITY_MAX_RPM`.
    4. Ephemeral evaluation credential TTL cleanup.
    5. Persistent worker heartbeat & poller timestamps in `scheduled_jobs` (`status='worker_state'`).
    """

    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        settings: Settings,
        tms_transport: httpx.AsyncBaseTransport | None = None,
        llm_transport: httpx.AsyncBaseTransport | None = None,
        worker_id: str | None = None,
        rate_limiter: SharedPostgresRateLimiter | None = None,
        tms_client: TmsClient | None = None,
        outbox: TmsOutboxService | None = None,
        llm_adapter: LLMAdapter | None = None,
        job_queue: JobQueueService | None = None,
        tenant_svc: TenantService | None = None,
        orchestrator: ConversationOrchestrator | None = None,
        ingestion: IngestionService | None = None,
        event_bus: TenantEventBus | None = None,
        owns_clients: bool = True,
    ) -> None:
        self._session_factory = session_factory
        self._settings = settings
        self._worker_id = worker_id or f"{settings.worker_id}-pid{os.getpid()}"
        self._owns_clients = owns_clients
        self._encryptor = FieldEncryptor(settings.key_encryption_secret)
        self._events = event_bus or TenantEventBus(session_factory=session_factory)
        self._rate_limiter = rate_limiter or SharedPostgresRateLimiter(
            session_factory,
            rpm_ceiling=settings.tms_rpm_ceiling,
            high_priority_reserve=settings.high_priority_reserve_rpm,
            low_priority_max=settings.low_priority_max_rpm,
        )
        self._tms = tms_client or TmsClient(
            base_url=settings.tms_base_url,
            rate_limiter=self._rate_limiter,
            timeout_seconds=settings.tms_request_timeout_seconds,
            transport=tms_transport,
        )
        self._outbox = outbox or TmsOutboxService(session_factory, self._tms, settings)
        self._llm = llm_adapter or LLMAdapter(settings, transport=llm_transport)
        self._jobs = job_queue or JobQueueService(session_factory)
        self._tenant_svc = tenant_svc or TenantService(session_factory, settings)
        self._orchestrator = orchestrator or ConversationOrchestrator(
            session_factory=session_factory,
            tms_client=self._tms,
            outbox=self._outbox,
            llm_adapter=self._llm,
            job_queue=self._jobs,
            settings=settings,
            event_bus=self._events,
        )
        self._ingestion = ingestion or IngestionService(
            session_factory=session_factory,
            tms_client=self._tms,
            orchestrator=self._orchestrator,
            settings=settings,
            event_bus=self._events,
        )

    async def aclose(self) -> None:
        if self._owns_clients:
            await self._llm.aclose()
            await self._tms.aclose()

    async def _try_claim_poll_slot(
        self,
        *,
        tenant_id: uuid.UUID,
        marker_type: str,
        min_interval_seconds: float,
        now: dt.datetime,
        ttl_seconds: int,
    ) -> bool:
        """
        Atomically claim a tenant poll/reconcile interval using a transaction-scoped
        PostgreSQL advisory lock + persistent `worker_state` timestamp row.
        Prevents duplicate TMS polling across overlapping deploys or multiple loops.
        """
        lock_key = f"worker-poll:{tenant_id}:{marker_type}"
        locked_until = now + dt.timedelta(seconds=ttl_seconds)
        async with self._session_factory() as session:
            async with session.begin():
                got_lock = (
                    await session.execute(
                        text("SELECT pg_try_advisory_xact_lock(hashtext(:k))"),
                        {"k": lock_key},
                    )
                ).scalar_one()
                if not got_lock:
                    return False

                row = (
                    await session.execute(
                        select(ScheduledJob)
                        .where(
                            ScheduledJob.tenant_id == tenant_id,
                            ScheduledJob.job_type == marker_type,
                            ScheduledJob.status == "worker_state",
                        )
                        .order_by(desc(ScheduledJob.run_at))
                    )
                ).scalars().first()
                if row is not None and (now - row.run_at).total_seconds() < min_interval_seconds:
                    return False

                if row is None:
                    session.add(
                        ScheduledJob(
                            tenant_id=tenant_id,
                            job_type=marker_type,
                            run_at=now,
                            status="worker_state",
                            worker_id=self._worker_id,
                            locked_until=locked_until,
                            attempts=1,
                        )
                    )
                else:
                    row.run_at = now
                    row.worker_id = self._worker_id
                    row.locked_until = locked_until
                    row.attempts += 1
                return True

    async def _record_worker_marker(
        self,
        *,
        tenant_id: uuid.UUID,
        marker_type: str,
        now: dt.datetime,
        ttl_seconds: int = 45,
    ) -> None:
        """Upsert persistent non-pending worker status marker row in `scheduled_jobs`."""
        locked_until = now + dt.timedelta(seconds=ttl_seconds)
        async with self._session_factory() as session:
            async with session.begin():
                row = (
                    await session.execute(
                        select(ScheduledJob)
                        .where(
                            ScheduledJob.tenant_id == tenant_id,
                            ScheduledJob.job_type == marker_type,
                            ScheduledJob.status == "worker_state",
                        )
                        .with_for_update()
                    )
                ).scalars().first()
                if row is None:
                    session.add(
                        ScheduledJob(
                            tenant_id=tenant_id,
                            job_type=marker_type,
                            run_at=now,
                            status="worker_state",
                            worker_id=self._worker_id,
                            locked_until=locked_until,
                            attempts=1,
                        )
                    )
                else:
                    row.run_at = now
                    row.worker_id = self._worker_id
                    row.locked_until = locked_until
                    row.attempts += 1

    async def _finalize_reconciled_write(
        self, *, attempt_id: uuid.UUID, status_val: str, payment_link: str | None
    ) -> None:
        now = dt.datetime.now(dt.timezone.utc)
        async with self._session_factory() as session:
            async with session.begin():
                attempt = (
                    await session.execute(
                        select(TmsWriteAttempt).where(TmsWriteAttempt.id == attempt_id)
                    )
                ).scalar_one_or_none()
                if attempt is None:
                    return
                sh = (
                    await session.execute(
                        select(Shipment).where(Shipment.id == attempt.shipment_id).with_for_update()
                    )
                ).scalar_one()
                payload = self._encryptor.decrypt_json(attempt.request_payload_enc)
                conv = (
                    await session.execute(
                        select(Conversation)
                        .where(Conversation.id == attempt.conversation_id)
                        .with_for_update()
                    )
                    if attempt.conversation_id
                    else None
                )
                conv_row = conv.scalar_one_or_none() if conv else None

                if status_val in ("confirmed", "reconciled_confirmed"):
                    action = attempt.action_type
                    if action == "reattempt":
                        final_status, canonical_action = "resolved_rescued", "reattempt"
                        sh.tms_status = "REATTEMPT_SCHEDULED"
                    elif action == "address":
                        final_status, canonical_action = "resolved_rescued", "address_update"
                        sh.address_enc = self._encryptor.encrypt_json(payload)
                        sh.city = payload.get("city")
                        sh.pincode = payload.get("pincode")
                    elif action == "payment_mode":
                        final_status, canonical_action = "resolved_rescued", "prepaid"
                        sh.payment_mode = "PREPAID_PENDING"
                    elif action == "rto":
                        final_status, canonical_action = "resolved_rto", "rto"
                        sh.tms_status = "RTO_CONFIRMED"
                        sh.final_delivery_status = "rto"
                    else:
                        final_status, canonical_action = "opted_out", "opt_out"
                        sh.opted_out = True
                        await session.execute(
                            update(OptOut)
                            .where(OptOut.shipment_id == sh.id)
                            .values(tms_synced=True)
                        )

                    if conv_row is not None:
                        conv_row.status = final_status
                        conv_row.control_mode = "locked"
                        conv_row.outcome_action = canonical_action
                        conv_row.structured_outcome_enc = self._encryptor.encrypt_json(
                            {"action": canonical_action, **payload, "payment_link": payment_link}
                        )
                        await session.execute(
                            update(NdrEvent)
                            .where(NdrEvent.id == conv_row.ndr_event_id)
                            .values(resolved_at=now, tms_status="closed")
                        )
                        await session.execute(
                            update(ScheduledJob)
                            .where(
                                ScheduledJob.conversation_id == conv_row.id,
                                ScheduledJob.status.in_(["pending", "leased"]),
                            )
                            .values(status="cancelled", locked_until=None)
                        )
                    session.add(
                        TimelineEvent(
                            tenant_id=attempt.tenant_id,
                            shipment_id=sh.id,
                            conversation_id=conv_row.id if conv_row else None,
                            event_type="conversation_closed",
                            actor_type="system",
                            actor_id=self._worker_id,
                            actor_role="worker",
                            metadata_json={"final_status": final_status, "reconciled_async": True},
                        )
                    )
                    t_id, awb_val, ev_status = attempt.tenant_id, sh.awb, final_status
                else:
                    if conv_row is not None:
                        conv_row.status = "escalated"
                        conv_row.control_mode = "human_active"
                        conv_row.escalation_reason = f"async_reconcile_failed:{status_val}"
                    t_id, awb_val, ev_status = attempt.tenant_id, sh.awb, "escalated"

        await self._events.apublish(
            t_id,
            "tms_write.updated",
            {"awb": awb_val, "action_type": attempt.action_type, "status": status_val},
        )
        await self._events.apublish(
            t_id,
            "conversation.updated",
            {"awb": awb_val, "status": ev_status},
        )
        await self._events.apublish(t_id, "metrics.updated", {"awb": awb_val})

    async def process_due_jobs(self, *, limit: int = 10) -> int:
        jobs = await self._jobs.lease_due_jobs(
            worker_id=self._worker_id,
            limit=limit,
            lease_seconds=self._settings.worker_lease_seconds,
            job_types=["no_reply_reminder", "no_reply_escalate", "reconcile_write"],
        )
        processed = 0
        for job in jobs:
            try:
                if job.job_type == "no_reply_reminder" and job.conversation_id:
                    await self._orchestrator.process_no_reply_reminder(
                        conversation_id=job.conversation_id,
                        channel_source="simulator",
                        delivery_telemetry_source="simulated",
                    )
                    await self._jobs.mark_completed(job.id)
                    processed += 1
                elif job.job_type == "no_reply_escalate" and job.conversation_id:
                    await self._orchestrator.process_no_reply_escalate(
                        conversation_id=job.conversation_id
                    )
                    await self._jobs.mark_completed(job.id)
                    processed += 1
                elif job.job_type == "reconcile_write" and job.target_ref:
                    async with self._session_factory() as session:
                        attempt = (
                            await session.execute(
                                select(TmsWriteAttempt).where(TmsWriteAttempt.id == job.target_ref)
                            )
                        ).scalar_one_or_none()
                        if attempt is None or attempt.status in ("confirmed", "reconciled_confirmed", "cancelled", "failed"):
                            await self._jobs.mark_completed(job.id)
                            processed += 1
                            continue
                        sh = (
                            await session.execute(select(Shipment).where(Shipment.id == attempt.shipment_id))
                        ).scalar_one()
                    cred = await self._tenant_svc.get_active_credential_for_tenant(attempt.tenant_id)
                    if cred is None:
                        await self._jobs.mark_retry_or_failed(job.id, retry_delay_seconds=30.0)
                        continue
                    outcome = await self._outbox.execute_claimed_write(
                        attempt_id=attempt.id,
                        credential_id=cred.credential_id,
                        api_key=cred.api_key,
                        awb=sh.awb,
                        actor_type="system",
                        actor_id=self._worker_id,
                        actor_role="worker",
                        sync_budget_seconds=12.0,
                    )
                    if outcome.status == "pending_reconciliation":
                        await self._jobs.mark_retry_or_failed(job.id, retry_delay_seconds=15.0, max_attempts=10)
                    else:
                        await self._finalize_reconciled_write(
                            attempt_id=attempt.id,
                            status_val=outcome.status,
                            payment_link=outcome.payment_link,
                        )
                        await self._jobs.mark_completed(job.id)
                        processed += 1
                else:
                    await self._jobs.mark_completed(job.id)
                    processed += 1
            except Exception as exc:
                logger.warning(
                    "worker_job_error",
                    job_id=str(job.id),
                    job_type=job.job_type,
                    error_type=type(exc).__name__,
                )
                await self._jobs.mark_retry_or_failed(job.id, retry_delay_seconds=10.0)
        return processed

    async def sync_pending_opt_outs(self, *, limit: int = 10) -> int:
        async with self._session_factory() as session:
            rows = (
                await session.execute(
                    select(OptOut, Shipment)
                    .join(Shipment, Shipment.id == OptOut.shipment_id)
                    .where(OptOut.tms_synced.is_(False))
                    .limit(limit)
                )
            ).all()
        synced = 0
        for oo, sh in rows:
            cred = await self._tenant_svc.get_active_credential_for_tenant(oo.tenant_id)
            if cred is None:
                continue
            try:
                claim = await self._outbox.acquire_claim(
                    tenant_id=oo.tenant_id,
                    shipment_id=sh.id,
                    conversation_id=None,
                    action_type="opt_out",
                    payload={},
                    claim_owner=self._worker_id,
                    require_ai_control=False,
                )
                out = await self._outbox.execute_claimed_write(
                    attempt_id=claim.id,
                    credential_id=cred.credential_id,
                    api_key=cred.api_key,
                    awb=sh.awb,
                    actor_type="system",
                    actor_id=self._worker_id,
                    actor_role="worker",
                    sync_budget_seconds=10.0,
                )
                if out.status in ("confirmed", "reconciled_confirmed"):
                    async with self._session_factory() as session:
                        async with session.begin():
                            await session.execute(
                                update(OptOut).where(OptOut.id == oo.id).values(tms_synced=True)
                            )
                    synced += 1
            except Exception:
                continue
        return synced

    async def run_once(
        self,
        *,
        run_poll: bool = True,
        run_full_reconcile: bool = False,
    ) -> dict[str, int]:
        now = dt.datetime.now(dt.timezone.utc)
        jobs_done = await self.process_due_jobs(limit=20)
        opt_outs_synced = await self.sync_pending_opt_outs(limit=10)
        expired_cleaned = await self._tenant_svc.cleanup_expired_ephemeral_credentials()

        polled_new = 0
        async with self._session_factory() as session:
            active_tenants = (
                await session.execute(select(Tenant).where(Tenant.status == "active"))
            ).scalars().all()

        for tenant in active_tenants:
            try:
                cred = await self._tenant_svc.get_active_credential_for_tenant(
                    tenant.id, include_ephemeral=False
                )
            except Exception as exc:
                logger.warning(
                    "worker_tenant_cred_error",
                    tenant_id=str(tenant.id),
                    error=type(exc).__name__,
                )
                continue
            if cred is None or cred.is_ephemeral:
                continue
            await self._record_worker_marker(tenant_id=tenant.id, marker_type="worker_heartbeat", now=now, ttl_seconds=90)

            if run_poll:
                try:
                    claimed = await self._try_claim_poll_slot(
                        tenant_id=tenant.id,
                        marker_type="incremental_poll",
                        min_interval_seconds=float(self._settings.poll_interval_seconds),
                        now=now,
                        ttl_seconds=max(120, self._settings.poll_interval_seconds * 2),
                    )
                    if claimed:
                        res = await self._ingestion.poll_incremental(
                            tenant_id=tenant.id,
                            credential_id=cred.credential_id,
                            api_key=cred.api_key,
                            max_pages=self._settings.poll_pages_per_tick,
                            auto_start_conversations=True,
                        )
                        polled_new += res["new_ndrs"]
                except Exception as exc:
                    logger.warning("worker_poll_error", tenant_id=str(tenant.id), error=type(exc).__name__)

            if run_full_reconcile:
                try:
                    claimed_full = await self._try_claim_poll_slot(
                        tenant_id=tenant.id,
                        marker_type="full_reconcile",
                        min_interval_seconds=float(self._settings.full_reconcile_interval_minutes * 60),
                        now=now,
                        ttl_seconds=max(3600, self._settings.full_reconcile_interval_minutes * 120),
                    )
                    if claimed_full:
                        items = await self._tms.iter_all_open_ndrs(
                            tenant_id=tenant.id,
                            credential_id=cred.credential_id,
                            api_key=cred.api_key,
                            per_page=50,
                            max_pages=None,
                            priority="low",
                        )
                        for item in items:
                            await self._ingestion.upsert_ndr_record(tenant_id=tenant.id, ndr_item=item)
                except Exception as exc:
                    logger.warning("worker_full_reconcile_error", tenant_id=str(tenant.id), error=type(exc).__name__)

        return {
            "jobs_done": jobs_done,
            "opt_outs_synced": opt_outs_synced,
            "expired_creds_cleaned": expired_cleaned,
            "polled_new_ndrs": polled_new,
        }


    async def run_loop(
        self,
        stop_event: asyncio.Event,
        *,
        interval_seconds: float = 5.0,
        initial_delay_seconds: float = 0.0,
    ) -> None:
        """Run worker ticks until `stop_event` is set, usable standalone or embedded in FastAPI."""
        if initial_delay_seconds > 0:
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=initial_delay_seconds)
                return
            except asyncio.TimeoutError:
                pass

        last_full = dt.datetime.now(dt.timezone.utc)
        logger.info("worker_runner_started", worker_id=self._worker_id, embedded=not self._owns_clients)
        while not stop_event.is_set():
            now = dt.datetime.now(dt.timezone.utc)
            do_full = (
                (now - last_full).total_seconds() >= self._settings.full_reconcile_interval_minutes * 60
            )
            try:
                await self.run_once(run_poll=True, run_full_reconcile=do_full)
                if do_full:
                    last_full = now
            except Exception as exc:
                logger.warning("worker_loop_iteration_error", error=type(exc).__name__)
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=interval_seconds)
            except asyncio.TimeoutError:
                continue
        logger.info("worker_runner_stopped", worker_id=self._worker_id)


async def run_worker_forever(settings: Settings | None = None) -> None:
    cfg = settings or get_settings()
    configure_logging()
    engine = build_engine(cfg.database_url)
    session_factory = async_sessionmaker(
        bind=engine, class_=AsyncSession, expire_on_commit=False, autoflush=False
    )
    runner = WorkerRunner(session_factory=session_factory, settings=cfg)
    stop_event = asyncio.Event()

    loop = asyncio.get_running_loop()
    for sig_name in ("SIGINT", "SIGTERM"):
        sig = getattr(signal, sig_name, None)
        if sig is not None:
            try:
                loop.add_signal_handler(sig, stop_event.set)
            except NotImplementedError:
                pass

    try:
        await runner.run_loop(stop_event, interval_seconds=5.0, initial_delay_seconds=0.0)
    finally:
        await runner.aclose()
        await engine.dispose()


def main() -> None:
    try:
        asyncio.run(run_worker_forever())
    except KeyboardInterrupt:
        sys.exit(0)


if __name__ == "__main__":
    main()
