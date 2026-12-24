from __future__ import annotations

import secrets
import uuid

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel
from sqlalchemy import select

from app.core.auth import (
    CSRF_COOKIE_NAME,
    SESSION_COOKIE_NAME,
    AuthenticatedUser,
    create_access_token,
    get_current_user,
    verify_password,
)
from app.core.config import Settings
from app.models.tables import Tenant, User

router = APIRouter(prefix="/api/auth", tags=["auth"])


class LoginRequest(BaseModel):
    email: str | None = None
    password: str | None = None
    demo_role: str | None = None
    tenant_id: str | None = None


class AuthUserResponse(BaseModel):
    id: str
    tenant_id: str
    email: str
    name: str
    role: str
    demo_auth_enabled: bool


@router.get("/config")
async def auth_config(request: Request) -> dict[str, bool]:
    settings: Settings = request.app.state.settings
    return {
        "demo_auth_enabled": settings.demo_auth_enabled,
        "enable_eval_hooks": settings.enable_eval_hooks,
    }


@router.post("/login", response_model=AuthUserResponse)
async def login(
    body: LoginRequest,
    request: Request,
    response: Response,
) -> AuthUserResponse:
    settings: Settings = request.app.state.settings
    session_factory = request.app.state.session_factory

    db_user: User | None = None
    async with session_factory() as session:
        if body.demo_role:
            if not settings.demo_auth_enabled:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Demo role switching is disabled",
                )
            if body.demo_role not in ("ops_head", "ndr_agent", "admin"):
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid role")
            stmt = select(User).where(User.role == body.demo_role, User.is_active.is_(True))
            if body.tenant_id:
                try:
                    stmt = stmt.where(User.tenant_id == uuid.UUID(body.tenant_id))
                except ValueError as exc:
                    raise HTTPException(status_code=400, detail="Invalid tenant_id") from exc
            else:
                # Prefer non-ephemeral pilot tenant first when multiple tenants exist
                stmt = stmt.join(Tenant, Tenant.id == User.tenant_id).order_by(Tenant.created_at.asc())
            db_user = (await session.execute(stmt)).scalars().first()
            if db_user is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail=f"No active seeded demo account found for role '{body.demo_role}'",
                )
        elif body.email and body.password:
            db_user = (
                await session.execute(
                    select(User).where(User.email == body.email.strip().lower(), User.is_active.is_(True))
                )
            ).scalar_one_or_none()
            if db_user is None or not verify_password(body.password, db_user.password_hash):
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="Invalid email or password",
                )
        else:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Provide email & password (or demo_role when demo auth is enabled)",
            )

    auth_user = AuthenticatedUser(
        id=db_user.id,
        tenant_id=db_user.tenant_id,
        email=db_user.email,
        name=db_user.name,
        role=db_user.role,
    )
    token = create_access_token(auth_user, settings)
    csrf_token = secrets.token_urlsafe(24)

    is_https = (
        request.url.scheme == "https"
        or request.headers.get("x-forwarded-proto", "").split(",")[0].strip().lower() == "https"
    )
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token,
        httponly=True,
        samesite="lax",
        secure=is_https,
        path="/",
    )
    response.set_cookie(
        key=CSRF_COOKIE_NAME,
        value=csrf_token,
        httponly=False,
        samesite="lax",
        secure=is_https,
        path="/",
    )
    return AuthUserResponse(
        id=str(auth_user.id),
        tenant_id=str(auth_user.tenant_id),
        email=auth_user.email,
        name=auth_user.name,
        role=auth_user.role,
        demo_auth_enabled=settings.demo_auth_enabled,
    )


@router.post("/logout")
async def logout(response: Response) -> dict[str, bool]:
    response.delete_cookie(SESSION_COOKIE_NAME, path="/")
    response.delete_cookie(CSRF_COOKIE_NAME, path="/")
    return {"ok": True}


@router.get("/me", response_model=AuthUserResponse)
async def me(
    request: Request,
    user: AuthenticatedUser = Depends(get_current_user),
) -> AuthUserResponse:
    settings: Settings = request.app.state.settings
    return AuthUserResponse(
        id=str(user.id),
        tenant_id=str(user.tenant_id),
        email=user.email,
        name=user.name,
        role=user.role,
        demo_auth_enabled=settings.demo_auth_enabled,
    )
