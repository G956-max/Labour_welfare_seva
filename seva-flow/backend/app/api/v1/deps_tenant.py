"""Centralized Phase 3 tenant resolution, membership RBAC, and Super Admin MFA dependencies."""

from __future__ import annotations

from collections.abc import Generator
from dataclasses import dataclass

from fastapi import Depends, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.v1.deps import AuthContext, client_ip, get_auth_context, require_csrf
from app.core.config import Settings
from app.core.database import get_db
from app.core.exceptions import AppError
from app.core.logging import request_id_ctx
from app.core.tenancy import apply_pg_tenant_context, clear_pg_tenant_context, validate_tenant_id
from app.models.tenant import Centre, CentreMember
from app.services.auth_service import is_mfa_enabled
from app.services.tenant_service import record_centre_audit


@dataclass(frozen=True)
class TenantContext:
    auth: AuthContext
    centre: Centre
    membership: CentreMember
    tenant_id: str
    role_code: str


def _req_id(request: Request) -> str:
    return getattr(request.state, "request_id", None) or request_id_ctx.get()


def _resolve_tenant(
    centre_id: str,
    request: Request,
    ctx: AuthContext,
    db: Session,
    *,
    require_active_centre: bool,
    allowed_roles: tuple[str, ...] | None,
) -> Generator[TenantContext, None, None]:
    # 1. Strict centre_id format validation.
    try:
        safe_cid = validate_tenant_id(centre_id)
    except ValueError as exc:
        raise AppError(
            "Invalid centre identifier.", status_code=400, code="INVALID_CENTRE_ID"
        ) from exc

    # 2. Prevent untrusted header overrides of resolved tenant context.
    for hdr in ("x-tenant-id", "x-centre-id"):
        claimed = request.headers.get(hdr, "").strip()
        if claimed and claimed != safe_cid:
            record_centre_audit(
                db,
                tenant_id=None,
                actor_user_id=ctx.user.id,
                event_type="UNAUTHORIZED_TENANT_OVERRIDE_ATTEMPT",
                resource_type="centre",
                resource_id=safe_cid,
                ip_address=client_ip(request),
                request_id=_req_id(request),
                metadata={"header": hdr},
            )
            db.commit()
            raise AppError(
                "Tenant context header does not match requested centre.",
                status_code=403,
                code="TENANT_CONTEXT_MISMATCH",
            )

    # 3. Bind PG transaction-local context before querying tenant-scoped tables.
    apply_pg_tenant_context(db, tenant_id=safe_cid, user_id=ctx.user.id, is_platform_admin=False)
    try:
        centre = db.get(Centre, safe_cid)
        if centre is None:
            record_centre_audit(
                db,
                tenant_id=None,
                actor_user_id=ctx.user.id,
                event_type="UNAUTHORIZED_TENANT_ACCESS",
                resource_type="centre",
                resource_id=safe_cid,
                ip_address=client_ip(request),
                request_id=_req_id(request),
            )
            db.commit()
            raise AppError("Centre access denied.", status_code=403, code="TENANT_ACCESS_DENIED")

        membership = db.execute(
            select(CentreMember).where(
                CentreMember.tenant_id == safe_cid,
                CentreMember.user_id == ctx.user.id,
            )
        ).scalar_one_or_none()
        if membership is None or membership.status != "active":
            record_centre_audit(
                db,
                tenant_id=None,
                actor_user_id=ctx.user.id,
                event_type="UNAUTHORIZED_TENANT_ACCESS",
                resource_type="centre",
                resource_id=safe_cid,
                ip_address=client_ip(request),
                request_id=_req_id(request),
                metadata={"membership_status": membership.status if membership else "none"},
            )
            db.commit()
            raise AppError("Centre access denied.", status_code=403, code="TENANT_ACCESS_DENIED")

        if require_active_centre and centre.status != "active":
            raise AppError(
                f"Centre is currently {centre.status} and cannot perform this operation.",
                status_code=403,
                code="CENTRE_INACTIVE",
            )

        if allowed_roles is not None and membership.role_code not in allowed_roles:
            raise AppError(
                "Insufficient centre role permissions.",
                status_code=403,
                code="FORBIDDEN",
            )

        yield TenantContext(
            auth=ctx,
            centre=centre,
            membership=membership,
            tenant_id=safe_cid,
            role_code=membership.role_code,
        )
    finally:
        clear_pg_tenant_context(db)


def require_tenant(
    *,
    allowed_roles: tuple[str, ...] | None = None,
    require_active_centre: bool = True,
    enforce_csrf: bool = False,
):
    """Build a FastAPI dependency that resolves & enforces strict tenant isolation."""
    auth_dep = require_csrf if enforce_csrf else get_auth_context

    def _dep(
        centre_id: str,
        request: Request,
        ctx: AuthContext = Depends(auth_dep),
        db: Session = Depends(get_db),
    ) -> Generator[TenantContext, None, None]:
        yield from _resolve_tenant(
            centre_id,
            request,
            ctx,
            db,
            require_active_centre=require_active_centre,
            allowed_roles=allowed_roles,
        )

    return _dep


def require_header_tenant(
    *,
    allowed_roles: tuple[str, ...] | None = None,
    require_active_centre: bool = True,
    enforce_csrf: bool = False,
):
    """Resolve trusted tenant for un-nested /api/v1/{applicants,services,applications} routes.

    Accepts X-Centre-ID / X-Tenant-ID (verified against active DB membership), or falls back
    strictly when the user holds exactly one active centre membership.
    """
    auth_dep = require_csrf if enforce_csrf else get_auth_context

    def _dep(
        request: Request,
        ctx: AuthContext = Depends(auth_dep),
        db: Session = Depends(get_db),
    ) -> Generator[TenantContext, None, None]:
        h_centre = request.headers.get("x-centre-id", "").strip()
        h_tenant = request.headers.get("x-tenant-id", "").strip()
        if h_centre and h_tenant and h_centre != h_tenant:
            raise AppError(
                "Conflicting X-Centre-ID and X-Tenant-ID headers.",
                status_code=403,
                code="TENANT_CONTEXT_MISMATCH",
            )
        chosen = h_centre or h_tenant
        if not chosen:
            apply_pg_tenant_context(
                db, tenant_id=None, user_id=ctx.user.id, is_platform_admin=False
            )
            memberships = (
                db.execute(
                    select(CentreMember.tenant_id).where(
                        CentreMember.user_id == ctx.user.id,
                        CentreMember.status == "active",
                    )
                )
                .scalars()
                .all()
            )
            if len(memberships) == 0:
                raise AppError(
                    "No active centre membership found.",
                    status_code=403,
                    code="TENANT_ACCESS_DENIED",
                )
            if len(memberships) > 1:
                raise AppError(
                    "Multiple centres found; specify X-Centre-ID header.",
                    status_code=400,
                    code="TENANT_CONTEXT_REQUIRED",
                )
            chosen = memberships[0]

        yield from _resolve_tenant(
            chosen,
            request,
            ctx,
            db,
            require_active_centre=require_active_centre,
            allowed_roles=allowed_roles,
        )

    return _dep


def require_super_admin_mfa(
    request: Request,
    ctx: AuthContext = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> Generator[AuthContext, None, None]:
    """Platform-level Super Admin dependency enforcing mandatory MFA when enabled."""
    if "SUPER_ADMIN" not in ctx.roles:
        raise AppError(
            "Platform administrator privileges required.", status_code=403, code="FORBIDDEN"
        )
    settings: Settings = request.app.state.settings
    if settings.require_mfa_for_super_admin and not is_mfa_enabled(db, ctx.user.id):
        raise AppError(
            "Super Admin accounts must enroll and enable MFA before accessing platform controls.",
            status_code=403,
            code="MFA_REQUIRED",
        )
    apply_pg_tenant_context(db, tenant_id=None, user_id=ctx.user.id, is_platform_admin=True)
    try:
        yield ctx
    finally:
        clear_pg_tenant_context(db)
