from __future__ import annotations

import csv
import datetime as dt
import io
import uuid
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, Field
from sqlalchemy import desc, func, select

from app.agents.orchestrator import ConversationOrchestrator
from app.core.auth import AuthenticatedUser, require_roles
from app.core.config import Settings
from app.core.logging import get_logger
from app.integrations.rate_limiter import SharedPostgresRateLimiter
from app.integrations.tms_client import TmsClient, TmsError, TmsValidationError
from app.models.tables import Brand, BrandConfig, ScheduledJob, Tenant, TimelineEvent, TmsWriteAttempt
from app.services.ingestion import IngestionService
from app.services.tenants import TenantService

router = APIRouter(tags=["admin"])
logger = get_logger("admin_routes")


class TmsWebhookPayload(BaseModel):
    event: str = "ndr.created"
    awb: str | None = None
    ndr_id: str | None = None
    tenant_id: str | None = None


class AdminTenantRequest(BaseModel):
    name: str | None = None
    rotate_existing_tenant: bool = False
    api_key: str | None = None


class RegisterWebhookRequest(BaseModel):
    url: str = Field(min_length=8, max_length=512)


class BrandConfigUpdateRequest(BaseModel):
    tone: str = Field(default="warm", pattern="^(warm|concise)$")
    allowed_actions: list[str] = Field(default_factory=lambda: ["reattempt", "address", "payment_mode", "rto"])
    default_language: str = Field(default="en", pattern="^(en|hinglish|hi|ta)$")


@router.post("/api/webhooks/tms", status_code=status.HTTP_202_ACCEPTED)
async def receive_tms_webhook(
    body: TmsWebhookPayload,
    request: Request,
) -> dict[str, bool]:
    """
    Zero-trust webhook receiver: treats payload as an untrusted wake-up signal
    and verifies authoritative NDR + shipment via TMS GET before ingesting.
    """
    if not body.awb:
        return {"accepted": True}

    session_factory = request.app.state.session_factory
    tenant_svc: TenantService = request.app.state.tenant_svc
    tms_client: TmsClient = request.app.state.tms_client
    ingestion: IngestionService = request.app.state.ingestion
    orchestrator: ConversationOrchestrator = request.app.state.orchestrator

    async with session_factory() as session:
        if body.tenant_id:
            try:
                t_uuid = uuid.UUID(body.tenant_id)
                t_rows = [t_uuid]
            except ValueError:
                t_rows = []
        else:
            t_rows = list(
                (await session.execute(select(Tenant.id).where(Tenant.status == "active").limit(5))).scalars().all()
            )

    for t_id in t_rows:
        cred = await tenant_svc.get_active_credential_for_tenant(t_id)
        if cred is None:
            continue
        try:
            ndr_env = await tms_client.list_ndrs(
                tenant_id=t_id,
                credential_id=cred.credential_id,
                api_key=cred.api_key,
                awb=body.awb,
                priority="high",
            )
            items = ndr_env.get("data") or []
            if not items:
                continue
            sh_json = await tms_client.get_shipment(
                tenant_id=t_id,
                credential_id=cred.credential_id,
                api_key=cred.api_key,
                awb=body.awb,
                priority="high",
            )
            res = await ingestion.upsert_ndr_record(
                tenant_id=t_id, ndr_item=items[0], shipment_json=sh_json
            )
            if res.is_new_ndr:
                await orchestrator.start_conversation_for_ndr(
                    tenant_id=t_id,
                    shipment_id=res.shipment_id,
                    ndr_event_id=res.ndr_event_id,
                    brand_name=res.brand_name,
                    item_summary=res.item_summary,
                    channel_source="simulator",
                    delivery_telemetry_source="simulated",
                )
            break
        except (TmsError, TmsValidationError):
            logger.warning("webhook_verify_failed", tenant_id=str(t_id))
            continue

    return {"accepted": True}


@router.get("/api/admin/health")
async def get_admin_health(
    request: Request,
    user: AuthenticatedUser = Depends(require_roles("admin", "ops_head")),
) -> dict[str, Any]:
    settings: Settings = request.app.state.settings
    session_factory = request.app.state.session_factory
    tms_client: TmsClient = request.app.state.tms_client
    rate_limiter: SharedPostgresRateLimiter = request.app.state.rate_limiter
    tenant_svc: TenantService = request.app.state.tenant_svc
    now = dt.datetime.now(dt.timezone.utc)

    tms_ok = False
    tms_error: str | None = None
    try:
        res = await tms_client.health()
        tms_ok = bool(res.get("ok"))
    except Exception as exc:
        tms_ok = False
        tms_error = type(exc).__name__

    cred = await tenant_svc.get_active_credential_for_tenant(user.tenant_id)
    rl_snap = await rate_limiter.inspect(cred.credential_id) if cred else None
    cb_snap = tms_client.inspect_circuit(cred.credential_id) if cred else {
        "state": "unknown",
        "consecutive_failures": 0,
        "failure_threshold": 6,
        "cooldown_remaining_seconds": 0.0,
    }

    async with session_factory() as session:
        tenant = (await session.execute(select(Tenant).where(Tenant.id == user.tenant_id))).scalar_one()
        pending_reconciliations = (
            await session.execute(
                select(func.count(TmsWriteAttempt.id)).where(
                    TmsWriteAttempt.tenant_id == user.tenant_id,
                    TmsWriteAttempt.status.in_(("uncertain", "pending_reconciliation")),
                )
            )
        ).scalar_one()
        pending_tms_writes = (
            await session.execute(
                select(func.count(TmsWriteAttempt.id)).where(
                    TmsWriteAttempt.tenant_id == user.tenant_id,
                    TmsWriteAttempt.status.in_(("pending", "attempted", "uncertain", "pending_reconciliation")),
                )
            )
        ).scalar_one()
        pending_jobs = (
            await session.execute(
                select(func.count(ScheduledJob.id)).where(
                    ScheduledJob.tenant_id == user.tenant_id,
                    ScheduledJob.status == "pending",
                )
            )
        ).scalar_one()
        leased_jobs = (
            await session.execute(
                select(func.count(ScheduledJob.id)).where(
                    ScheduledJob.tenant_id == user.tenant_id,
                    ScheduledJob.status == "leased",
                )
            )
        ).scalar_one()
        failed_jobs = (
            await session.execute(
                select(func.count(ScheduledJob.id)).where(
                    ScheduledJob.tenant_id == user.tenant_id,
                    ScheduledJob.status == "failed",
                )
            )
        ).scalar_one()

        worker_hb = (
            await session.execute(
                select(ScheduledJob)
                .where(
                    ScheduledJob.tenant_id == user.tenant_id,
                    ScheduledJob.job_type == "worker_heartbeat",
                    ScheduledJob.status == "worker_state",
                )
                .order_by(desc(ScheduledJob.run_at))
            )
        ).scalars().first()
        poll_marker = (
            await session.execute(
                select(ScheduledJob)
                .where(
                    ScheduledJob.tenant_id == user.tenant_id,
                    ScheduledJob.job_type == "incremental_poll",
                    ScheduledJob.status == "worker_state",
                )
                .order_by(desc(ScheduledJob.run_at))
            )
        ).scalars().first()
        reconcile_marker = (
            await session.execute(
                select(ScheduledJob)
                .where(
                    ScheduledJob.tenant_id == user.tenant_id,
                    ScheduledJob.job_type == "full_reconcile",
                    ScheduledJob.status == "worker_state",
                )
                .order_by(desc(ScheduledJob.run_at))
            )
        ).scalars().first()

        recent_errors = (
            await session.execute(
                select(TmsWriteAttempt)
                .where(
                    TmsWriteAttempt.tenant_id == user.tenant_id,
                    TmsWriteAttempt.last_error.is_not(None),
                )
                .order_by(desc(TmsWriteAttempt.updated_at))
                .limit(10)
            )
        ).scalars().all()

    worker_alive = bool(worker_hb and worker_hb.locked_until and worker_hb.locked_until > now)
    poll_lag_s = round(max(0.0, (now - poll_marker.run_at).total_seconds()), 1) if poll_marker else None
    cooldown_active = bool(rl_snap and rl_snap.retry_after_until and rl_snap.retry_after_until > now)

    if settings.llm_provider == "local":
        llm_status = "local_deterministic"
        llm_configured = True
    elif settings.llm_api_key:
        llm_status = "configured"
        llm_configured = True
    else:
        llm_status = "missing_api_key"
        llm_configured = False

    return {
        "checked_at": now.isoformat(),
        "database": "connected",
        "tms_reachable": tms_ok,
        "tms_error": tms_error,
        "tenant_id": str(user.tenant_id),
        "tenant_name": tenant.name,
        "has_active_tms_key": cred is not None,
        "rate_limit": {
            "ceiling_rpm": rl_snap.ceiling if rl_snap else settings.tms_rpm_ceiling,
            "high_used": rl_snap.high_used if rl_snap else 0,
            "low_used": rl_snap.low_used if rl_snap else 0,
            "cooldown_active": cooldown_active,
            "retry_after_until": rl_snap.retry_after_until.isoformat() if (rl_snap and rl_snap.retry_after_until) else None,
        },
        "circuit_breaker": cb_snap,
        "worker": {
            "alive": worker_alive,
            "worker_id": worker_hb.worker_id if worker_hb else None,
            "last_heartbeat_at": worker_hb.run_at.isoformat() if worker_hb else None,
        },
        "poller": {
            "last_poll_at": poll_marker.run_at.isoformat() if poll_marker else None,
            "poll_lag_seconds": poll_lag_s,
            "last_full_reconcile_at": reconcile_marker.run_at.isoformat() if reconcile_marker else None,
            "interval_seconds": settings.poll_interval_seconds,
        },
        "webhook": {
            "registered": bool(tenant.webhook_url),
            "url": tenant.webhook_url,
            "registered_at": tenant.webhook_registered_at.isoformat() if tenant.webhook_registered_at else None,
        },
        "queue": {
            "pending_jobs": int(pending_jobs),
            "leased_jobs": int(leased_jobs),
            "failed_jobs": int(failed_jobs),
            "pending_tms_writes": int(pending_tms_writes),
            "pending_reconciliations": int(pending_reconciliations),
        },
        "llm": {
            "provider": settings.llm_provider,
            "model": settings.llm_model,
            "status": llm_status,
            "configured": llm_configured,
            "external_benchmarked": bool(settings.llm_provider != "local" and settings.llm_api_key),
        },
        "recent_errors": [
            {
                "id": str(e.id),
                "action_type": e.action_type,
                "status": e.status,
                "http_status": e.http_status,
                "error": e.last_error,
                "updated_at": e.updated_at.isoformat(),
            }
            for e in recent_errors
        ],
    }


@router.post("/api/admin/tenants")
async def admin_provision_or_rotate_tenant(
    body: AdminTenantRequest,
    request: Request,
    user: AuthenticatedUser = Depends(require_roles("admin")),
) -> dict[str, Any]:
    tms_client: TmsClient = request.app.state.tms_client
    tenant_svc: TenantService = request.app.state.tenant_svc

    api_key = body.api_key
    tms_tenant_id = "manual-key"
    if not api_key:
        try:
            resp = await tms_client.create_sandbox_tenant(body.name or f"ops-{user.tenant_id.hex[:6]}")
            api_key = resp["api_key"]
            tms_tenant_id = str(resp.get("tenant_id", ""))
        except Exception as exc:
            raise HTTPException(status_code=503, detail=f"Failed to provision TMS tenant: {type(exc).__name__}") from exc

    if body.rotate_existing_tenant:
        cred = await tenant_svc.rotate_tenant_key(user.tenant_id, api_key, revoke_existing=True)
        return {
            "tenant_id": str(cred.tenant_id),
            "credential_id": str(cred.credential_id),
            "tms_tenant": tms_tenant_id,
            "rotated": True,
        }

    cred = await tenant_svc.create_tenant_with_key(name=body.name or "new-tenant", api_key=api_key)
    return {
        "tenant_id": str(cred.tenant_id),
        "credential_id": str(cred.credential_id),
        "tms_tenant": tms_tenant_id,
        "rotated": False,
    }


@router.post("/api/admin/register-webhook")
async def admin_register_webhook(
    body: RegisterWebhookRequest,
    request: Request,
    user: AuthenticatedUser = Depends(require_roles("admin")),
) -> dict[str, Any]:
    session_factory = request.app.state.session_factory
    tenant_svc: TenantService = request.app.state.tenant_svc
    tms_client: TmsClient = request.app.state.tms_client

    cred = await tenant_svc.get_active_credential_for_tenant(user.tenant_id)
    if cred is None:
        raise HTTPException(status_code=400, detail="No active TMS credential for tenant")

    try:
        await tms_client.register_webhook(
            tenant_id=user.tenant_id,
            credential_id=cred.credential_id,
            api_key=cred.api_key,
            url=body.url,
        )
    except TmsValidationError as exc:
        raise HTTPException(status_code=502, detail=f"TMS rejected webhook: {exc.code}") from exc
    except TmsError as exc:
        raise HTTPException(status_code=503, detail=f"TMS unreachable: {type(exc).__name__}") from exc

    now = dt.datetime.now(dt.timezone.utc)
    async with session_factory() as session:
        async with session.begin():
            tenant = (await session.execute(select(Tenant).where(Tenant.id == user.tenant_id))).scalar_one()
            tenant.webhook_url = body.url
            tenant.webhook_registered_at = now

    return {"registered": True, "webhook_url": body.url, "registered_at": now.isoformat()}


@router.post("/api/admin/poll-now")
async def admin_poll_now(
    request: Request,
    max_pages: int = 1,
    user: AuthenticatedUser = Depends(require_roles("admin")),
) -> dict[str, int]:
    session_factory = request.app.state.session_factory
    tenant_svc: TenantService = request.app.state.tenant_svc
    ingestion: IngestionService = request.app.state.ingestion

    cred = await tenant_svc.get_active_credential_for_tenant(user.tenant_id)
    if cred is None:
        raise HTTPException(status_code=400, detail="No active TMS credential for tenant")

    try:
        res = await ingestion.poll_incremental(
            tenant_id=user.tenant_id,
            credential_id=cred.credential_id,
            api_key=cred.api_key,
            max_pages=max(1, min(max_pages, 5)),
            auto_start_conversations=True,
        )
        now = dt.datetime.now(dt.timezone.utc)
        async with session_factory() as session:
            async with session.begin():
                marker = (
                    await session.execute(
                        select(ScheduledJob)
                        .where(
                            ScheduledJob.tenant_id == user.tenant_id,
                            ScheduledJob.job_type == "incremental_poll",
                            ScheduledJob.status == "worker_state",
                        )
                        .with_for_update()
                    )
                ).scalars().first()
                if marker is None:
                    session.add(
                        ScheduledJob(
                            tenant_id=user.tenant_id,
                            job_type="incremental_poll",
                            run_at=now,
                            status="worker_state",
                            worker_id=f"admin:{user.id}",
                            locked_until=now + dt.timedelta(minutes=5),
                            attempts=1,
                        )
                    )
                else:
                    marker.run_at = now
                    marker.worker_id = f"admin:{user.id}"
                    marker.attempts += 1
        return res
    except TmsError as exc:
        raise HTTPException(status_code=503, detail=f"Poll failed: {type(exc).__name__}") from exc


@router.get("/api/admin/audit-export")
async def admin_audit_export(
    request: Request,
    format: str = "json",
    user: AuthenticatedUser = Depends(require_roles("admin", "ops_head")),
) -> Any:
    session_factory = request.app.state.session_factory
    async with session_factory() as session:
        events = (
            await session.execute(
                select(TimelineEvent)
                .where(TimelineEvent.tenant_id == user.tenant_id)
                .order_by(desc(TimelineEvent.created_at))
                .limit(500)
            )
        ).scalars().all()

    rows = [
        {
            "id": str(ev.id),
            "shipment_id": str(ev.shipment_id),
            "conversation_id": str(ev.conversation_id) if ev.conversation_id else None,
            "event_type": ev.event_type,
            "actor_type": ev.actor_type,
            "actor_role": ev.actor_role,
            "metadata": ev.metadata_json,
            "created_at": ev.created_at.isoformat(),
        }
        for ev in events
    ]
    if format.lower() == "csv":
        buf = io.StringIO()
        writer = csv.DictWriter(
            buf,
            fieldnames=["id", "shipment_id", "conversation_id", "event_type", "actor_type", "actor_role", "created_at"],
        )
        writer.writeheader()
        for r in rows:
            writer.writerow({k: r[k] for k in writer.fieldnames})
        return Response(
            content=buf.getvalue(),
            media_type="text/csv",
            headers={"Content-Disposition": "attachment; filename=audit_timeline.csv"},
        )
    return {"items": rows, "count": len(rows)}


@router.get("/api/brand-configs")
async def list_brand_configs(
    request: Request,
    user: AuthenticatedUser = Depends(require_roles("ops_head", "admin")),
) -> dict[str, Any]:
    session_factory = request.app.state.session_factory
    async with session_factory() as session:
        brands = (await session.execute(select(Brand).where(Brand.tenant_id == user.tenant_id))).scalars().all()
        cfgs = {
            c.brand_id: c
            for c in (
                await session.execute(select(BrandConfig).where(BrandConfig.tenant_id == user.tenant_id))
            ).scalars().all()
        }
    return {
        "items": [
            {
                "brand_id": str(b.id),
                "brand_name": b.name,
                "tone": cfgs[b.id].tone if b.id in cfgs else "warm",
                "allowed_actions": cfgs[b.id].allowed_actions if b.id in cfgs else ["reattempt", "address", "payment_mode", "rto"],
                "default_language": cfgs[b.id].default_language if b.id in cfgs else "en",
            }
            for b in brands
        ]
    }


@router.put("/api/brand-configs/{brand_id}")
async def update_brand_config(
    brand_id: str,
    body: BrandConfigUpdateRequest,
    request: Request,
    user: AuthenticatedUser = Depends(require_roles("ops_head", "admin")),
) -> dict[str, Any]:
    try:
        b_uuid = uuid.UUID(brand_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail="Brand not found") from exc

    session_factory = request.app.state.session_factory
    async with session_factory() as session:
        async with session.begin():
            brand = (
                await session.execute(select(Brand).where(Brand.id == b_uuid, Brand.tenant_id == user.tenant_id))
            ).scalar_one_or_none()
            if brand is None:
                raise HTTPException(status_code=404, detail="Brand not found")
            cfg = (
                await session.execute(
                    select(BrandConfig).where(BrandConfig.tenant_id == user.tenant_id, BrandConfig.brand_id == b_uuid)
                )
            ).scalar_one_or_none()
            if cfg is None:
                cfg = BrandConfig(
                    tenant_id=user.tenant_id,
                    brand_id=b_uuid,
                    tone=body.tone,
                    allowed_actions=body.allowed_actions,  # type: ignore[arg-type]
                    default_language=body.default_language,
                    updated_by=user.id,
                )
                session.add(cfg)
            else:
                cfg.tone = body.tone
                cfg.allowed_actions = body.allowed_actions  # type: ignore[assignment]
                cfg.default_language = body.default_language
                cfg.updated_by = user.id
    return {
        "brand_id": str(b_uuid),
        "tone": body.tone,
        "allowed_actions": body.allowed_actions,
        "default_language": body.default_language,
    }
