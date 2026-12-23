from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import secrets
import uuid
from dataclasses import dataclass
from typing import Callable

import jwt
from fastapi import Depends, HTTPException, Request, status
from sqlalchemy import select

from app.core.config import Settings
from app.models.tables import User

SESSION_COOKIE_NAME = "accio_session"
CSRF_COOKIE_NAME = "accio_csrf"
CSRF_HEADER_NAME = "X-CSRF-Token"

VALID_ROLES = ("ops_head", "ndr_agent", "admin")


@dataclass(frozen=True)
class AuthenticatedUser:
    id: uuid.UUID
    tenant_id: uuid.UUID
    email: str
    name: str
    role: str


def hash_password(password: str) -> str:
    salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), 120_000)
    return f"pbkdf2_sha256${salt}${dk.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    try:
        alg, salt, hex_dk = stored_hash.split("$", 2)
        if alg != "pbkdf2_sha256":
            return False
        dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), 120_000)
        return hmac.compare_digest(dk.hex(), hex_dk)
    except ValueError:
        return False


def create_access_token(user: AuthenticatedUser, settings: Settings, ttl_hours: int = 12) -> str:
    now = dt.datetime.now(dt.timezone.utc)
    payload = {
        "sub": str(user.id),
        "tid": str(user.tenant_id),
        "role": user.role,
        "email": user.email,
        "name": user.name,
        "iat": int(now.timestamp()),
        "exp": int((now + dt.timedelta(hours=ttl_hours)).timestamp()),
    }
    return jwt.encode(payload, settings.jwt_secret, algorithm="HS256")


def decode_access_token(token: str, settings: Settings) -> AuthenticatedUser:
    try:
        payload = jwt.decode(token, settings.jwt_secret, algorithms=["HS256"])
        role = str(payload["role"])
        if role not in VALID_ROLES:
            raise ValueError("Invalid role")
        return AuthenticatedUser(
            id=uuid.UUID(str(payload["sub"])),
            tenant_id=uuid.UUID(str(payload["tid"])),
            email=str(payload["email"]),
            name=str(payload["name"]),
            role=role,
        )
    except (jwt.PyJWTError, KeyError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired session token",
        ) from exc


async def get_current_user(request: Request) -> AuthenticatedUser:
    settings: Settings = request.app.state.settings
    session_factory = request.app.state.session_factory

    auth_header = request.headers.get("Authorization", "")
    used_cookie = False
    token: str | None = None

    if auth_header.lower().startswith("bearer "):
        token = auth_header[7:].strip()
    elif SESSION_COOKIE_NAME in request.cookies:
        token = request.cookies.get(SESSION_COOKIE_NAME)
        used_cookie = True

    if not token:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Authentication required")

    # Enforce CSRF protection when authenticating via HttpOnly cookie on state-changing routes
    if used_cookie and request.method.upper() in {"POST", "PUT", "PATCH", "DELETE"}:
        csrf_cookie = request.cookies.get(CSRF_COOKIE_NAME, "")
        csrf_hdr = request.headers.get(CSRF_HEADER_NAME, "")
        if not csrf_cookie or not csrf_hdr or not hmac.compare_digest(csrf_cookie, csrf_hdr):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="CSRF token mismatch")

    claims_user = decode_access_token(token, settings)
    async with session_factory() as session:
        db_user = (
            await session.execute(
                select(User).where(
                    User.id == claims_user.id,
                    User.tenant_id == claims_user.tenant_id,
                    User.is_active.is_(True),
                )
            )
        ).scalar_one_or_none()
        if db_user is None or db_user.role not in VALID_ROLES:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="User inactive or unauthorized")
        return AuthenticatedUser(
            id=db_user.id,
            tenant_id=db_user.tenant_id,
            email=db_user.email,
            name=db_user.name,
            role=db_user.role,
        )


def require_roles(*allowed_roles: str) -> Callable[..., AuthenticatedUser]:
    async def _checker(user: AuthenticatedUser = Depends(get_current_user)) -> AuthenticatedUser:
        if user.role not in allowed_roles:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Role '{user.role}' lacks permission for this action",
            )
        return user

    return _checker
