"""Phase 9 analytics, PDF/CSV/XLSX reports, schedules & rule-based business insights endpoints."""

from __future__ import annotations

from datetime import date
from typing import Any

from fastapi import APIRouter, Depends, Request, Response, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.v1.deps import client_ip
from app.api.v1.deps_tenant import TenantContext, require_header_tenant, require_tenant
from app.core.database import get_db
from app.core.exceptions import AppError, NotFoundError
from app.core.logging import request_id_ctx
from app.models.analytics import GeneratedReportMetadata, ScheduledReport
from app.models.auth import AuthUser
from app.schemas.analytics import ReportGenerateRequest, ReportScheduleCreateRequest
from app.schemas.common import ApiResponse, ResponseMeta
from app.schemas.tenant import PaginatedData
from app.services import analytics_service as svc

router = APIRouter(tags=["Analytics & Reports"])

_FINANCIAL_REPORT_TYPES = frozenset(
    {
        "DAILY_COLLECTION",
        "MONTHLY_FINANCIAL",
        "PAYMENT_METHOD",
        "REFUND",
        "EXPENSE",
        "OUTSTANDING_PAYMENT",
    }
)


def _meta(request: Request) -> ResponseMeta:
    rid = getattr(request.state, "request_id", None) or request_id_ctx.get()
    return ResponseMeta(request_id=rid)


def _req_id(request: Request) -> str:
    return getattr(request.state, "request_id", None) or request_id_ctx.get()


def _rep_dict(r: GeneratedReportMetadata) -> dict[str, Any]:
    return {
        "id": r.id,
        "tenant_id": r.tenant_id,
        "report_type": r.report_type,
        "export_format": r.export_format,
        "date_from": str(r.date_from),
        "date_to": str(r.date_to),
        "sha256_checksum": r.sha256_checksum,
        "row_count": r.row_count,
        "byte_size": r.byte_size,
        "created_at": r.created_at.isoformat() if r.created_at else None,
    }


@router.get("/centres/{centre_id}/analytics/overview", response_model=ApiResponse[dict[str, Any]])
def analytics_overview(
    centre_id: str,
    request: Request,
    preset: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    tctx: TenantContext = Depends(
        require_tenant(
            allowed_roles=("CENTRE_OWNER", "CENTRE_MANAGER", "ACCOUNTANT", "EMPLOYEE"),
            require_active_centre=True,
        )
    ),
    db: Session = Depends(get_db),
) -> ApiResponse[dict[str, Any]]:
    _ = centre_id
    include_fin = tctx.role_code in {"CENTRE_OWNER", "CENTRE_MANAGER", "ACCOUNTANT"}
    data = svc.compute_overview(
        db,
        tenant_id=tctx.tenant_id,
        include_financial=include_fin,
        preset=preset,
        date_from=date_from,
        date_to=date_to,
    )
    return ApiResponse(success=True, data=data, meta=_meta(request))


@router.get(
    "/centres/{centre_id}/analytics/applications", response_model=ApiResponse[dict[str, Any]]
)
def analytics_applications(
    centre_id: str,
    request: Request,
    preset: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    tctx: TenantContext = Depends(
        require_tenant(
            allowed_roles=("CENTRE_OWNER", "CENTRE_MANAGER", "ACCOUNTANT", "EMPLOYEE"),
            require_active_centre=True,
        )
    ),
    db: Session = Depends(get_db),
) -> ApiResponse[dict[str, Any]]:
    _ = centre_id
    data = svc.compute_application_analytics(
        db, tenant_id=tctx.tenant_id, preset=preset, date_from=date_from, date_to=date_to
    )
    return ApiResponse(success=True, data=data, meta=_meta(request))


@router.get("/centres/{centre_id}/analytics/financial", response_model=ApiResponse[dict[str, Any]])
def analytics_financial(
    centre_id: str,
    request: Request,
    preset: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    tctx: TenantContext = Depends(
        require_tenant(
            allowed_roles=("CENTRE_OWNER", "CENTRE_MANAGER", "ACCOUNTANT"),
            require_active_centre=True,
        )
    ),
    db: Session = Depends(get_db),
) -> ApiResponse[dict[str, Any]]:
    _ = centre_id
    data = svc.compute_financial_analytics(
        db, tenant_id=tctx.tenant_id, preset=preset, date_from=date_from, date_to=date_to
    )
    return ApiResponse(success=True, data=data, meta=_meta(request))


@router.get("/centres/{centre_id}/analytics/employees", response_model=ApiResponse[dict[str, Any]])
def analytics_employees(
    centre_id: str,
    request: Request,
    preset: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    tctx: TenantContext = Depends(
        require_tenant(
            allowed_roles=("CENTRE_OWNER", "CENTRE_MANAGER"),
            require_active_centre=True,
        )
    ),
    db: Session = Depends(get_db),
) -> ApiResponse[dict[str, Any]]:
    _ = centre_id
    data = svc.compute_employee_analytics(
        db, tenant_id=tctx.tenant_id, preset=preset, date_from=date_from, date_to=date_to
    )
    return ApiResponse(success=True, data=data, meta=_meta(request))


@router.get("/centres/{centre_id}/analytics/services", response_model=ApiResponse[dict[str, Any]])
def analytics_services(
    centre_id: str,
    request: Request,
    preset: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    tctx: TenantContext = Depends(
        require_tenant(
            allowed_roles=("CENTRE_OWNER", "CENTRE_MANAGER", "ACCOUNTANT", "EMPLOYEE"),
            require_active_centre=True,
        )
    ),
    db: Session = Depends(get_db),
) -> ApiResponse[dict[str, Any]]:
    _ = centre_id
    data = svc.compute_service_analytics(
        db, tenant_id=tctx.tenant_id, preset=preset, date_from=date_from, date_to=date_to
    )
    return ApiResponse(success=True, data=data, meta=_meta(request))


@router.post(
    "/centres/{centre_id}/reports/generate",
    status_code=status.HTTP_201_CREATED,
    response_model=ApiResponse[dict[str, Any]],
)
def generate_report(
    centre_id: str,
    payload: ReportGenerateRequest,
    request: Request,
    tctx: TenantContext = Depends(
        require_tenant(
            allowed_roles=("CENTRE_OWNER", "CENTRE_MANAGER", "ACCOUNTANT"),
            require_active_centre=True,
            enforce_csrf=True,
        )
    ),
    db: Session = Depends(get_db),
) -> ApiResponse[dict[str, Any]]:
    _ = centre_id
    rec = svc.generate_and_record_report(
        db,
        tenant_id=tctx.tenant_id,
        actor_user_id=tctx.auth.user.id,
        actor_name=tctx.auth.user.full_name,
        report_type=payload.report_type,
        export_format=payload.export_format,
        preset=payload.preset,
        date_from=payload.date_from,
        date_to=payload.date_to,
        ip_address=client_ip(request),
        request_id=_req_id(request),
    )
    return ApiResponse(success=True, data=_rep_dict(rec), meta=_meta(request))


@router.get("/centres/{centre_id}/reports/generated", response_model=ApiResponse[PaginatedData])
def list_generated_reports(
    centre_id: str,
    request: Request,
    limit: int = 25,
    offset: int = 0,
    tctx: TenantContext = Depends(
        require_tenant(
            allowed_roles=("CENTRE_OWNER", "CENTRE_MANAGER", "ACCOUNTANT"),
            require_active_centre=True,
        )
    ),
    db: Session = Depends(get_db),
) -> ApiResponse[PaginatedData]:
    _ = centre_id
    limit = max(1, min(limit, 100))
    offset = max(0, offset)
    total = int(
        db.execute(
            select(func.count(GeneratedReportMetadata.id)).where(
                GeneratedReportMetadata.tenant_id == tctx.tenant_id
            )
        ).scalar_one()
    )
    rows = (
        db.execute(
            select(GeneratedReportMetadata)
            .where(GeneratedReportMetadata.tenant_id == tctx.tenant_id)
            .order_by(GeneratedReportMetadata.created_at.desc())
            .limit(limit)
            .offset(offset)
        )
        .scalars()
        .all()
    )
    return ApiResponse(
        success=True,
        data=PaginatedData(
            items=[_rep_dict(r) for r in rows], total=total, limit=limit, offset=offset
        ),
        meta=_meta(request),
    )


@router.get("/reports/{report_id}", response_model=ApiResponse[dict[str, Any]])
def get_report_metadata(
    report_id: str,
    request: Request,
    tctx: TenantContext = Depends(
        require_header_tenant(
            allowed_roles=("CENTRE_OWNER", "CENTRE_MANAGER", "ACCOUNTANT"),
            require_active_centre=True,
        )
    ),
    db: Session = Depends(get_db),
) -> ApiResponse[dict[str, Any]]:
    rec = db.execute(
        select(GeneratedReportMetadata).where(
            GeneratedReportMetadata.tenant_id == tctx.tenant_id,
            GeneratedReportMetadata.id == report_id,
        )
    ).scalar_one_or_none()
    if rec is None:
        raise NotFoundError("Report not found.")
    return ApiResponse(success=True, data=_rep_dict(rec), meta=_meta(request))


@router.get("/reports/{report_id}/download")
def download_report(
    report_id: str,
    request: Request,
    tctx: TenantContext = Depends(
        require_header_tenant(
            allowed_roles=("CENTRE_OWNER", "CENTRE_MANAGER", "ACCOUNTANT"),
            require_active_centre=True,
        )
    ),
    db: Session = Depends(get_db),
) -> Response:
    rec = db.execute(
        select(GeneratedReportMetadata).where(
            GeneratedReportMetadata.tenant_id == tctx.tenant_id,
            GeneratedReportMetadata.id == report_id,
        )
    ).scalar_one_or_none()
    if rec is None:
        raise NotFoundError("Report not found.")
    if rec.report_type in _FINANCIAL_REPORT_TYPES and tctx.role_code == "EMPLOYEE":
        raise AppError("Financial report access denied.", status_code=403)
    author = db.get(AuthUser, rec.generated_by)
    _, _, start_utc, end_utc, _ = svc.resolve_date_range(
        db, tenant_id=tctx.tenant_id, date_from=rec.date_from, date_to=rec.date_to
    )
    data, _, mime = svc.render_report_bytes(
        db,
        tenant_id=tctx.tenant_id,
        report_type=rec.report_type,
        export_format=rec.export_format,
        d_from=rec.date_from,
        d_to=rec.date_to,
        start_utc=start_utc,
        end_utc=end_utc,
        generated_by_name=author.full_name if author else "Authorized User",
    )
    svc.record_report_audit(
        db,
        tenant_id=tctx.tenant_id,
        actor_user_id=tctx.auth.user.id,
        event_type="REPORT_DOWNLOADED",
        resource_type="generated_report",
        resource_id=rec.id,
        ip_address=client_ip(request),
        request_id=_req_id(request),
    )
    db.commit()
    ext = rec.export_format.lower()
    fname = f"sevaflow-{rec.report_type.lower()}-{rec.date_from}.{ext}"
    return Response(
        content=data,
        media_type=mime,
        headers={
            "Content-Disposition": f'attachment; filename="{fname}"',
            "X-Report-Source": "database-live",
        },
    )


@router.post(
    "/centres/{centre_id}/reports/schedules",
    status_code=status.HTTP_201_CREATED,
    response_model=ApiResponse[dict[str, Any]],
)
def create_report_schedule(
    centre_id: str,
    payload: ReportScheduleCreateRequest,
    request: Request,
    tctx: TenantContext = Depends(
        require_tenant(
            allowed_roles=("CENTRE_OWNER", "CENTRE_MANAGER"),
            require_active_centre=True,
            enforce_csrf=True,
        )
    ),
    db: Session = Depends(get_db),
) -> ApiResponse[dict[str, Any]]:
    _ = centre_id
    row = svc.create_schedule(
        db,
        tenant_id=tctx.tenant_id,
        actor_user_id=tctx.auth.user.id,
        report_type=payload.report_type,
        export_format=payload.export_format,
        cadence=payload.cadence,
        recipients=payload.recipients,
    )
    return ApiResponse(
        success=True,
        data={
            "id": row.id,
            "report_type": row.report_type,
            "export_format": row.export_format,
            "cadence": row.cadence,
            "next_run_at": row.next_run_at.isoformat(),
        },
        meta=_meta(request),
    )


@router.get(
    "/centres/{centre_id}/reports/schedules", response_model=ApiResponse[list[dict[str, Any]]]
)
def list_report_schedules(
    centre_id: str,
    request: Request,
    tctx: TenantContext = Depends(
        require_tenant(
            allowed_roles=("CENTRE_OWNER", "CENTRE_MANAGER"),
            require_active_centre=True,
        )
    ),
    db: Session = Depends(get_db),
) -> ApiResponse[list[dict[str, Any]]]:
    _ = centre_id
    rows = (
        db.execute(
            select(ScheduledReport)
            .where(ScheduledReport.tenant_id == tctx.tenant_id)
            .order_by(ScheduledReport.created_at.desc())
        )
        .scalars()
        .all()
    )
    return ApiResponse(
        success=True,
        data=[
            {
                "id": r.id,
                "report_type": r.report_type,
                "export_format": r.export_format,
                "cadence": r.cadence,
                "is_active": r.is_active,
                "next_run_at": r.next_run_at.isoformat(),
            }
            for r in rows
        ],
        meta=_meta(request),
    )


@router.get(
    "/centres/{centre_id}/business-insights", response_model=ApiResponse[list[dict[str, Any]]]
)
def business_insights(
    centre_id: str,
    request: Request,
    tctx: TenantContext = Depends(
        require_tenant(
            allowed_roles=("CENTRE_OWNER", "CENTRE_MANAGER", "ACCOUNTANT"),
            require_active_centre=True,
        )
    ),
    db: Session = Depends(get_db),
) -> ApiResponse[list[dict[str, Any]]]:
    _ = centre_id
    data = svc.compute_business_insights(db, tenant_id=tctx.tenant_id)
    return ApiResponse(success=True, data=data, meta=_meta(request))
