from __future__ import annotations

import datetime as dt
import uuid
from dataclasses import dataclass

from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.crypto import FieldEncryptor, hmac_sha256
from app.models.tables import Tenant, TenantCredential


@dataclass(frozen=True)
class ResolvedCredential:
    tenant_id: uuid.UUID
    credential_id: uuid.UUID
    api_key: str
    is_ephemeral: bool


class TenantService:
    """Manages persistent tenant UUIDs, HMAC key lookup, key rotation, and ephemeral expiry."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession], settings: Settings) -> None:
        self._session_factory = session_factory
        self._settings = settings
        self._encryptor = FieldEncryptor(settings.key_encryption_secret)

    async def create_tenant_with_key(
        self,
        *,
        name: str,
        api_key: str,
        is_ephemeral: bool = False,
        ttl_hours: int | None = None,
        existing_tenant_id: uuid.UUID | None = None,
    ) -> ResolvedCredential:
        now = dt.datetime.now(dt.timezone.utc)
        expires_at = now + dt.timedelta(hours=ttl_hours) if ttl_hours is not None else None
        key_hmac = hmac_sha256(api_key, self._settings.tenant_hmac_secret)
        encrypted = self._encryptor.encrypt_text(api_key)

        async with self._session_factory() as session:
            async with session.begin():
                existing = (
                    await session.execute(
                        select(TenantCredential).where(TenantCredential.api_key_hmac == key_hmac)
                    )
                ).scalar_one_or_none()
                if existing is not None:
                    return ResolvedCredential(
                        tenant_id=existing.tenant_id,
                        credential_id=existing.id,
                        api_key=api_key,
                        is_ephemeral=existing.is_ephemeral,
                    )

                tenant: Tenant | None = None
                if existing_tenant_id is not None:
                    tenant = (
                        await session.execute(select(Tenant).where(Tenant.id == existing_tenant_id))
                    ).scalar_one_or_none()
                if tenant is None:
                    tenant = Tenant(name=name, status="active")
                    session.add(tenant)
                    await session.flush()

                cred = TenantCredential(
                    tenant_id=tenant.id,
                    api_key_hmac=key_hmac,
                    encrypted_api_key=encrypted,
                    is_ephemeral=is_ephemeral,
                    expires_at=expires_at,
                )
                session.add(cred)
                await session.flush()
                return ResolvedCredential(
                    tenant_id=tenant.id,
                    credential_id=cred.id,
                    api_key=api_key,
                    is_ephemeral=is_ephemeral,
                )

    async def resolve_by_api_key(self, api_key: str) -> ResolvedCredential | None:
        """Resolve persistent tenant_id & active credential via HMAC-SHA256 without storing raw key."""
        now = dt.datetime.now(dt.timezone.utc)
        key_hmac = hmac_sha256(api_key, self._settings.tenant_hmac_secret)
        async with self._session_factory() as session:
            cred = (
                await session.execute(
                    select(TenantCredential).where(TenantCredential.api_key_hmac == key_hmac)
                )
            ).scalar_one_or_none()
            if cred is None:
                return None
            if cred.revoked_at is not None:
                return None
            if cred.expires_at is not None and now >= cred.expires_at:
                return None
            return ResolvedCredential(
                tenant_id=cred.tenant_id,
                credential_id=cred.id,
                api_key=api_key,
                is_ephemeral=cred.is_ephemeral,
            )

    async def rotate_tenant_key(
        self,
        tenant_id: uuid.UUID,
        new_api_key: str,
        *,
        revoke_existing: bool = True,
    ) -> ResolvedCredential:
        """Add a rotated credential while preserving the logical tenant_id UUID."""
        now = dt.datetime.now(dt.timezone.utc)
        key_hmac = hmac_sha256(new_api_key, self._settings.tenant_hmac_secret)
        encrypted = self._encryptor.encrypt_text(new_api_key)

        async with self._session_factory() as session:
            async with session.begin():
                tenant = (
                    await session.execute(select(Tenant).where(Tenant.id == tenant_id))
                ).scalar_one_or_none()
                if tenant is None:
                    raise ValueError(f"Tenant {tenant_id} not found")

                if revoke_existing:
                    await session.execute(
                        update(TenantCredential)
                        .where(
                            TenantCredential.tenant_id == tenant_id,
                            TenantCredential.revoked_at.is_(None),
                        )
                        .values(revoked_at=now)
                    )

                cred = TenantCredential(
                    tenant_id=tenant_id,
                    api_key_hmac=key_hmac,
                    encrypted_api_key=encrypted,
                    is_ephemeral=False,
                )
                session.add(cred)
                await session.flush()
                return ResolvedCredential(
                    tenant_id=tenant_id,
                    credential_id=cred.id,
                    api_key=new_api_key,
                    is_ephemeral=False,
                )

    async def get_active_credential_for_tenant(
        self, tenant_id: uuid.UUID, *, include_ephemeral: bool = True
    ) -> ResolvedCredential | None:
        now = dt.datetime.now(dt.timezone.utc)
        async with self._session_factory() as session:
            stmt = select(TenantCredential).where(
                TenantCredential.tenant_id == tenant_id,
                TenantCredential.revoked_at.is_(None),
            )
            if not include_ephemeral:
                stmt = stmt.where(TenantCredential.is_ephemeral.is_(False))
            cred = (
                await session.execute(stmt.order_by(TenantCredential.created_at.desc()))
            ).scalars().first()
            if cred is None:
                return None
            if cred.expires_at is not None and now >= cred.expires_at:
                return None
            plaintext_key = self._encryptor.decrypt_text(cred.encrypted_api_key)
            return ResolvedCredential(
                tenant_id=cred.tenant_id,
                credential_id=cred.id,
                api_key=plaintext_key,
                is_ephemeral=cred.is_ephemeral,
            )

    async def cleanup_expired_ephemeral_credentials(self) -> int:
        now = dt.datetime.now(dt.timezone.utc)
        async with self._session_factory() as session:
            async with session.begin():
                res = await session.execute(
                    delete(TenantCredential).where(
                        TenantCredential.is_ephemeral.is_(True),
                        TenantCredential.expires_at.is_not(None),
                        TenantCredential.expires_at <= now,
                    )
                )
                return int(res.rowcount or 0)
