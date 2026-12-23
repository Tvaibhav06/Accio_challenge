from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import text

from app.agents.llm_adapter import LLMAdapter
from app.agents.orchestrator import ConversationOrchestrator
from app.api.eval_routes import router as eval_router
from app.core.config import Settings, get_settings
from app.core.db import build_engine, get_session_factory
from app.core.logging import configure_logging, get_logger
from app.integrations.rate_limiter import SharedPostgresRateLimiter
from app.integrations.tms_client import TmsClient
from app.services.tenants import TenantService
from app.services.tms_outbox import TmsOutboxService
from app.workers.job_queue import JobQueueService
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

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
        orchestrator = ConversationOrchestrator(
            session_factory=session_factory,
            tms_client=tms_client,
            outbox=outbox,
            llm_adapter=llm_adapter,
            job_queue=job_queue,
            settings=cfg,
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
        app_inst.state.orchestrator = orchestrator

        logger.info("backend_started", enable_eval_hooks=cfg.enable_eval_hooks, llm_provider=cfg.llm_provider)
        yield
        await llm_adapter.aclose()
        await tms_client.aclose()
        await engine.dispose()
        logger.info("backend_stopped")

    application = FastAPI(title="Dellivery NDR Rescue API", version="0.2.0", lifespan=lifespan)
    origins = [o.strip() for o in cfg.cors_origins.split(",") if o.strip()]
    application.add_middleware(
        CORSMiddleware,
        allow_origins=origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    application.include_router(eval_router)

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

    return application


app = create_app()
