#!/usr/bin/env python3
"""
Explicit CLI utility to provision a Dellivery TMS sandbox tenant and persist its
UUID, HMAC-SHA256 credential lookup, and encrypted API key into PostgreSQL.

Never auto-runs on app startup and never prints or logs the plaintext API key.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.core.config import get_settings  # noqa: E402
from app.core.db import get_engine, get_session_factory  # noqa: E402
from app.integrations.rate_limiter import SharedPostgresRateLimiter  # noqa: E402
from app.integrations.tms_client import TmsClient  # noqa: E402
from app.services.tenants import TenantService  # noqa: E402


async def _create(name: str, api_key: str | None, ephemeral: bool, ttl_hours: int | None) -> None:
    settings = get_settings()
    factory = get_session_factory()
    tenant_svc = TenantService(factory, settings)

    if api_key:
        resolved = await tenant_svc.create_tenant_with_key(
            name=name,
            api_key=api_key,
            is_ephemeral=ephemeral,
            ttl_hours=ttl_hours,
        )
        tms_tenant_id = "existing-key"
    else:
        limiter = SharedPostgresRateLimiter(factory, rpm_ceiling=settings.tms_rpm_ceiling)
        tms = TmsClient(base_url=settings.tms_base_url, rate_limiter=limiter)
        try:
            resp = await tms.create_sandbox_tenant(name)
        finally:
            await tms.aclose()
        resolved = await tenant_svc.create_tenant_with_key(
            name=name,
            api_key=resp["api_key"],
            is_ephemeral=ephemeral,
            ttl_hours=ttl_hours,
        )
        tms_tenant_id = str(resp.get("tenant_id", "unknown"))

    await get_engine().dispose()
    print(
        f"Provisioned tenant_id={resolved.tenant_id} credential_id={resolved.credential_id} "
        f"tms_tenant={tms_tenant_id} (plaintext API key encrypted at rest; not displayed)"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Provision a sandbox tenant safely.")
    parser.add_argument("--name", default="dellivery-pilot")
    parser.add_argument("--api-key", default="", help="Optional existing TMS Bearer key to store encrypted.")
    parser.add_argument("--ephemeral", action="store_true")
    parser.add_argument("--ttl-hours", type=int, default=None)
    args = parser.parse_args()

    asyncio.run(_create(args.name, args.api_key or None, args.ephemeral, args.ttl_hours))


if __name__ == "__main__":
    main()
