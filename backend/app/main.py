from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import text

from app.core.config import get_settings
from app.core.db import get_engine, get_session_factory
from app.core.logging import configure_logging, get_logger

logger = get_logger("main")


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    configure_logging()
    logger.info("backend_starting", enable_eval_hooks=settings.enable_eval_hooks)
    yield
    await get_engine().dispose()
    logger.info("backend_stopped")


app = FastAPI(title="Dellivery NDR Rescue API", version="0.1.0", lifespan=lifespan)

_settings = get_settings()
_origins = [o.strip() for o in _settings.cors_origins.split(",") if o.strip()]
app.add_middleware(
    CORSMiddleware,
    allow_origins=_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/health")
async def health() -> dict[str, object]:
    """Liveness + PostgreSQL connectivity health endpoint."""
    settings = get_settings()
    factory = get_session_factory()
    async with factory() as session:
        await session.execute(text("SELECT 1"))
    return {
        "ok": True,
        "database": "connected",
        "enable_eval_hooks": settings.enable_eval_hooks,
    }
