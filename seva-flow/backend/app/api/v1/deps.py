"""Centralized FastAPI dependencies for authentication, CSRF, and deny-by-default RBAC."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

import jwt
from fastapi import Depends, Request
from sqlalchemy.orm import Session

from app.core.auth_security import constant_time_equal, decode_jwt_token
from app.core.config import Settings
from app.core.database import get_db
from app.core.exceptions import AppError
from app.models.auth import AuthUser, UserSession
from app.services.auth_service import get_user_roles_and_permissions


@dataclass(frozen=True)
class AuthContext:
    user: AuthUser
    session: UserSession
    roles: list[str]
    permissions: list[str]
    auth_via_cookie: bool


def _as_utc(dt: datetime) -> datetime:
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


def client_ip(request: Request) -> str:
    settings: Settings | None = getattr(request.app.state, "settings", None)
    if settings and settings.trust_proxy_headers:
        vercel_ip = request.headers.get("x-vercel-forwarded-for", "").split(",")[0].strip()
        if vercel_ip:
            return vercel_ip
        fwd = request.headers.get("x-forwarded-for", "").split(",")[0].strip()
        if fwd:
            return fwd
    return request.client.host if request.client else "unknown"


def get_auth_context(request: Request, db: Session = Depends(get_db)) -> AuthContext:
    """Authenticate via Authorization Bearer header OR HttpOnly cookie, verified against DB."""
    settings: Settings = request.app.state.settings
    auth_header = request.headers.get("authorization", "")
    token: str | None = None
    via_cookie = False

    if auth_header.lower().startswith("bearer "):
        token = auth_header[7:].strip()
    else:
        cookie_tok = request.cookies.get(settings.access_cookie_name)
        if cookie_tok:
            token = cookie_tok
            via_cookie = True

    if not token:
        raise AppError("Authentication required.", status_code=401, code="UNAUTHORIZED")

    try:
        claims = decode_jwt_token(token, settings=settings, expected_type="access")
    except jwt.ExpiredSignatureError as exc:
        raise AppError("Access token expired.", status_code=401, code="TOKEN_EXPIRED") from exc
    except jwt.PyJWTError as exc:
        raise AppError("Invalid access token.", status_code=401, code="INVALID_TOKEN") from exc

    session = db.get(UserSession, str(claims["sid"]))
    now = datetime.now(tz=UTC)
    if (
        session is None
        or session.user_id != str(claims["sub"])
        or session.revoked_at is not None
        or _as_utc(session.expires_at) < now
    ):
        raise AppError("Session is no longer active.", status_code=401, code="SESSION_REVOKED")

    user = db.get(AuthUser, session.user_id)
    if user is None or user.status != "active":
        raise AppError("Account is not active.", status_code=401, code="ACCOUNT_INACTIVE")

    # Always resolve roles & permissions from PostgreSQL/DB (never trust JWT claims alone).
    roles, perms = get_user_roles_and_permissions(db, user.id)
    return AuthContext(
        user=user,
        session=session,
        roles=roles,
        permissions=perms,
        auth_via_cookie=via_cookie,
    )


def require_csrf(request: Request, ctx: AuthContext = Depends(get_auth_context)) -> AuthContext:
    """Enforce double-submit CSRF verification for cookie-authenticated mutations."""
    if ctx.auth_via_cookie and request.method in {"POST", "PUT", "PATCH", "DELETE"}:
        settings: Settings = request.app.state.settings
        cookie_csrf = request.cookies.get(settings.csrf_cookie_name, "")
        header_csrf = request.headers.get("x-csrf-token", "")
        if not cookie_csrf or not header_csrf or not constant_time_equal(cookie_csrf, header_csrf):
            raise AppError("CSRF validation failed.", status_code=403, code="CSRF_FAILED")
    return ctx


def require_roles(*allowed_roles: str):
    """Deny-by-default DB role check."""

    def _checker(ctx: AuthContext = Depends(require_csrf)) -> AuthContext:
        if not any(role in allowed_roles for role in ctx.roles):
            raise AppError("Insufficient permissions.", status_code=403, code="FORBIDDEN")
        return ctx

    return _checker


def require_permission(permission_code: str):
    """Deny-by-default DB permission check."""

    def _checker(ctx: AuthContext = Depends(require_csrf)) -> AuthContext:
        if permission_code not in ctx.permissions:
            raise AppError("Insufficient permissions.", status_code=403, code="FORBIDDEN")
        return ctx

    return _checker
