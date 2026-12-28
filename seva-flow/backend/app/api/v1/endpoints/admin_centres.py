"""Phase 3 Super Admin platform management endpoints (MFA enforced, least-privilege)."""

from __future__ import annotations

from datetime import UTC

from fastapi import APIRouter, Depends, Request
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.v1.deps import AuthContext, client_ip
from app.api.v1.deps_tenant import require_super_admin_mfa
from app.core.database import get_db
from app.core.logging import request_id_ctx
from app.models.tenant import Centre, CentreAuditLog
from app.schemas.common import ApiResponse, ResponseMeta
from app.schemas.tenant import (
    AdminCentreStatusRequest,
    CentreAuditLogData,
    CentreData,
    PaginatedData,
    PlatformUsageData,
)
from app.services import tenant_service as svc

router = APIRouter(prefix="/admin", tags=["platform-admin"])


def _meta(request: Request) -> ResponseMeta:
    rid = getattr(request.state, "request_id", None) or request_id_ctx.get()
    return ResponseMeta(request_id=rid)


def _req_id(request: Request) -> str:
    return getattr(request.state, "request_id", None) or request_id_ctx.get()


def _utc(dt):
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


@router.get("/centres", response_model=ApiResponse[PaginatedData])
def admin_list_centres(
    request: Request,
    limit: int = 25,
    offset: int = 0,
    _ctx: AuthContext = Depends(require_super_admin_mfa),
    db: Session = Depends(get_db),
) -> ApiResponse[PaginatedData]:
    lim, off = max(1, min(limit, 100)), max(0, offset)
    total = db.execute(select(func.count(Centre.id))).scalar_one()
    rows = (
        db.execute(select(Centre).order_by(Centre.created_at.desc()).limit(lim).offset(off))
        .scalars()
        .all()
    )
    items = [CentreData(**svc._serialize_centre(c)).model_dump(mode="json") for c in rows]
    return ApiResponse(
        success=True,
        data=PaginatedData(items=items, total=int(total), limit=lim, offset=off),
        meta=_meta(request),
    )


@router.patch("/centres/{centre_id}/status", response_model=ApiResponse[CentreData])
def admin_update_centre_status(
    centre_id: str,
    payload: AdminCentreStatusRequest,
    request: Request,
    ctx: AuthContext = Depends(require_super_admin_mfa),
    db: Session = Depends(get_db),
) -> ApiResponse[CentreData]:
    data = svc.admin_update_centre_status(
        db,
        actor=ctx.user,
        centre_id=centre_id,
        new_status=payload.status,
        verification_status=payload.verification_status,
        reason=payload.reason,
        ip_address=client_ip(request),
        request_id=_req_id(request),
    )
    return ApiResponse(success=True, data=CentreData(**data), meta=_meta(request))


@router.get("/platform/usage", response_model=ApiResponse[PlatformUsageData])
def admin_platform_usage(
    request: Request,
    _ctx: AuthContext = Depends(require_super_admin_mfa),
    db: Session = Depends(get_db),
) -> ApiResponse[PlatformUsageData]:
    return ApiResponse(
        success=True,
        data=PlatformUsageData(**svc.get_platform_usage(db)),
        meta=_meta(request),
    )


@router.get("/security-events", response_model=ApiResponse[list[CentreAuditLogData]])
def admin_security_events(
    request: Request,
    limit: int = 100,
    _ctx: AuthContext = Depends(require_super_admin_mfa),
    db: Session = Depends(get_db),
) -> ApiResponse[list[CentreAuditLogData]]:
    safe_limit = max(1, min(limit, 200))
    rows = (
        db.execute(
            select(CentreAuditLog).order_by(CentreAuditLog.created_at.desc()).limit(safe_limit)
        )
        .scalars()
        .all()
    )
    items = [
        CentreAuditLogData(
            id=r.id,
            tenant_id=r.tenant_id,
            actor_user_id=r.actor_user_id,
            event_type=r.event_type,
            resource_type=r.resource_type,
            resource_id=r.resource_id,
            ip_masked=r.ip_masked,
            request_id=r.request_id,
            created_at=_utc(r.created_at),
        )
        for r in rows
    ]
    return ApiResponse(success=True, data=items, meta=_meta(request))
