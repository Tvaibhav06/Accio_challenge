from __future__ import annotations

import asyncio
import contextlib
import os
from contextlib import asynccontextmanager

from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agents.llm_adapter import LLMAdapter
from app.agents.orchestrator import ConversationOrchestrator
from app.api.admin_routes import router as admin_router
from app.api.auth_routes import router as auth_router
from app.api.eval_routes import router as eval_router
from app.api.ops_routes import router as ops_router
from app.api.simulator_routes import router as simulator_router
from app.core.config import Settings, get_settings
from app.core.db import build_engine, get_session_factory
from app.core.logging import configure_logging, get_logger
from app.integrations.rate_limiter import SharedPostgresRateLimiter
from app.integrations.tms_client import TmsClient
from app.services.events import TenantEventBus
from app.services.ingestion import IngestionService
from app.services.tenants import TenantService
from app.services.tms_outbox import TmsOutboxService
from app.workers.job_queue import JobQueueService
from app.workers.runner import WorkerRunner

logger = get_logger("main")


def create_app(
    *,
    settings: Settings | None = None,
    tms_transport=None,
    llm_transport=None,
) -> FastAPI:
    cfg = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app_inst: FastAPI):
        configure_logging()
        engine = build_engine(cfg.database_url)
        session_factory = async_sessionmaker(
            bind=engine,
            class_=AsyncSession,
            expire_on_commit=False,
            autoflush=False,
        )
        rate_limiter = SharedPostgresRateLimiter(
            session_factory,
            rpm_ceiling=cfg.tms_rpm_ceiling,
            high_priority_reserve=cfg.high_priority_reserve_rpm,
            low_priority_max=cfg.low_priority_max_rpm,
        )
        tms_client = TmsClient(
            base_url=cfg.tms_base_url,
            rate_limiter=rate_limiter,
            timeout_seconds=cfg.tms_request_timeout_seconds,
            transport=tms_transport,
        )
        tenant_svc = TenantService(session_factory, cfg)
        outbox = TmsOutboxService(session_factory, tms_client, cfg)
        llm_adapter = LLMAdapter(cfg, transport=llm_transport)
        job_queue = JobQueueService(session_factory)
        event_bus = TenantEventBus(session_factory=session_factory)
        await event_bus.start_pg_listener(cfg.database_url)
        orchestrator = ConversationOrchestrator(
            session_factory=session_factory,
            tms_client=tms_client,
            outbox=outbox,
            llm_adapter=llm_adapter,
            job_queue=job_queue,
            settings=cfg,
            event_bus=event_bus,
        )
        ingestion = IngestionService(
            session_factory=session_factory,
            tms_client=tms_client,
            orchestrator=orchestrator,
            settings=cfg,
            event_bus=event_bus,
        )

        app_inst.state.settings = cfg
        app_inst.state.engine = engine
        app_inst.state.session_factory = session_factory
        app_inst.state.rate_limiter = rate_limiter
        app_inst.state.tms_client = tms_client
        app_inst.state.tenant_svc = tenant_svc
        app_inst.state.outbox = outbox
        app_inst.state.llm_adapter = llm_adapter
        app_inst.state.job_queue = job_queue
        app_inst.state.event_bus = event_bus
        app_inst.state.orchestrator = orchestrator
        app_inst.state.ingestion = ingestion

        worker_stop = asyncio.Event()
        worker_task: asyncio.Task[None] | None = None
        if cfg.enable_embedded_worker:
            embedded_worker = WorkerRunner(
                session_factory=session_factory,
                settings=cfg,
                worker_id=f"{cfg.worker_id}-embedded-pid{os.getpid()}",
                rate_limiter=rate_limiter,
                tms_client=tms_client,
                outbox=outbox,
                llm_adapter=llm_adapter,
                job_queue=job_queue,
                tenant_svc=tenant_svc,
                orchestrator=orchestrator,
                ingestion=ingestion,
                event_bus=event_bus,
                owns_clients=False,
            )
            app_inst.state.worker_runner = embedded_worker
            worker_task = asyncio.create_task(
                embedded_worker.run_loop(worker_stop, interval_seconds=5.0, initial_delay_seconds=1.0),
                name="embedded-worker-loop",
            )

        logger.info(
            "backend_started",
            enable_eval_hooks=cfg.enable_eval_hooks,
            llm_provider=cfg.llm_provider,
            enable_embedded_worker=cfg.enable_embedded_worker,
        )
        yield
        if worker_task is not None:
            worker_stop.set()
            try:
                await asyncio.wait_for(worker_task, timeout=5.0)
            except asyncio.TimeoutError:
                worker_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await worker_task
        await event_bus.stop_pg_listener()
        await llm_adapter.aclose()
        await tms_client.aclose()
        await engine.dispose()
        logger.info("backend_stopped")

    application = FastAPI(title="Dellivery NDR Rescue API", version="0.3.0", lifespan=lifespan)

    @application.middleware("http")
    async def add_security_headers(request: Request, call_next):
        resp = await call_next(request)
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("X-Frame-Options", "DENY")
        resp.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        is_https = (
            request.url.scheme == "https"
            or request.headers.get("x-forwarded-proto", "").split(",")[0].strip().lower() == "https"
        )
        if is_https:
            resp.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
        return resp

    origins = [o.strip() for o in cfg.cors_origins.split(",") if o.strip()]
    application.add_middleware(
        CORSMiddleware,
        allow_origins=origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    application.include_router(eval_router)
    application.include_router(auth_router)
    application.include_router(simulator_router)
    application.include_router(ops_router)
    application.include_router(admin_router)

    @application.get("/health")
    async def health() -> dict[str, object]:
        """Liveness + PostgreSQL connectivity health endpoint."""
        factory = getattr(application.state, "session_factory", None) or get_session_factory()
        async with factory() as session:
            await session.execute(text("SELECT 1"))
        return {
            "ok": True,
            "database": "connected",
            "enable_eval_hooks": cfg.enable_eval_hooks,
        }

    # Serve built React SPA on same origin when frontend/dist exists (API/eval routes untouched)
    dist_dir = Path(__file__).resolve().parents[2] / "frontend" / "dist"
    assets_dir = dist_dir / "assets"
    if assets_dir.is_dir():
        application.mount("/assets", StaticFiles(directory=str(assets_dir)), name="spa-assets")

    if (dist_dir / "index.html").is_file():
        @application.get("/", include_in_schema=False)
        async def serve_spa_root():
            return FileResponse(str(dist_dir / "index.html"))

        @application.get("/{full_path:path}", include_in_schema=False)
        async def serve_spa(full_path: str):
            if full_path.startswith("api/") or full_path == "api" or full_path == "health":
                raise HTTPException(status_code=404, detail="Not found")
            candidate = dist_dir / full_path
            if full_path and candidate.is_file():
                return FileResponse(str(candidate))
            return FileResponse(str(dist_dir / "index.html"))

    return application


app = create_app()
