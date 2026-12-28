"""Phase 4 applicant, service catalog, application lifecycle, history & notes endpoints."""

from __future__ import annotations

from datetime import UTC, date

from fastapi import APIRouter, Depends, Header, Query, Request, Response, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.v1.deps import client_ip
from app.api.v1.deps_tenant import TenantContext, require_header_tenant
from app.core.database import get_db
from app.core.logging import request_id_ctx
from app.models.applications import ServiceCategory
from app.schemas.applications import (
    ApplicantCreateV4Request,
    ApplicantUpdateV4Request,
    ApplicantV4Data,
    ApplicationAssignRequest,
    ApplicationCreateV4Request,
    ApplicationHistoryItemData,
    ApplicationNoteCreateRequest,
    ApplicationNoteData,
    ApplicationOptionalReasonRequest,
    ApplicationReasonRequest,
    ApplicationUpdateV4Request,
    ApplicationV4Data,
    ApplicationVerifyDocumentsRequest,
    ServiceCategoryCreateRequest,
    ServiceCategoryData,
    ServiceCreateRequest,
    ServiceData,
    ServiceUpdateRequest,
)
from app.schemas.common import ApiResponse, ResponseMeta
from app.schemas.tenant import PaginatedData
from app.services import application_service as svc

router = APIRouter(tags=["applications"])


def _meta(request: Request) -> ResponseMeta:
    rid = getattr(request.state, "request_id", None) or request_id_ctx.get()
    return ResponseMeta(request_id=rid)


def _req_id(request: Request) -> str:
    return getattr(request.state, "request_id", None) or request_id_ctx.get()


def _utc(dt):
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


# ================= Applicants =================
@router.post(
    "/applicants", status_code=status.HTTP_201_CREATED, response_model=ApiResponse[ApplicantV4Data]
)
def create_applicant(
    payload: ApplicantCreateV4Request,
    request: Request,
    tctx: TenantContext = Depends(
        require_header_tenant(
            allowed_roles=("CENTRE_OWNER", "CENTRE_MANAGER", "EMPLOYEE"),
            require_active_centre=True,
            enforce_csrf=True,
        )
    ),
    db: Session = Depends(get_db),
) -> ApiResponse[ApplicantV4Data]:
    data = svc.register_applicant(
        db, tenant_id=tctx.tenant_id, actor=tctx.auth.user, payload=payload.model_dump()
    )
    return ApiResponse(success=True, data=ApplicantV4Data(**data), meta=_meta(request))


@router.get("/applicants", response_model=ApiResponse[PaginatedData])
def list_applicants(
    request: Request,
    q: str = "",
    status_filter: str | None = Query(default=None, alias="status"),
    limit: int = 25,
    offset: int = 0,
    tctx: TenantContext = Depends(
        require_header_tenant(
            allowed_roles=("CENTRE_OWNER", "CENTRE_MANAGER", "EMPLOYEE"),
            require_active_centre=True,
        )
    ),
    db: Session = Depends(get_db),
) -> ApiResponse[PaginatedData]:
    items, total = svc.list_applicants_search(
        db, tenant_id=tctx.tenant_id, q=q, status=status_filter, limit=limit, offset=offset
    )
    serialized = [ApplicantV4Data(**i).model_dump(mode="json") for i in items]
    return ApiResponse(
        success=True,
        data=PaginatedData(
            items=serialized, total=total, limit=max(1, min(limit, 100)), offset=max(0, offset)
        ),
        meta=_meta(request),
    )


@router.get("/applicants/{applicant_id}", response_model=ApiResponse[ApplicantV4Data])
def get_applicant(
    applicant_id: str,
    request: Request,
    tctx: TenantContext = Depends(
        require_header_tenant(
            allowed_roles=("CENTRE_OWNER", "CENTRE_MANAGER", "EMPLOYEE"),
            require_active_centre=True,
        )
    ),
    db: Session = Depends(get_db),
) -> ApiResponse[ApplicantV4Data]:
    rec = svc.get_applicant(db, tenant_id=tctx.tenant_id, applicant_id=applicant_id)
    return ApiResponse(
        success=True,
        data=ApplicantV4Data(**svc._serialize_applicant(rec)),
        meta=_meta(request),
    )


@router.patch("/applicants/{applicant_id}", response_model=ApiResponse[ApplicantV4Data])
def update_applicant(
    applicant_id: str,
    payload: ApplicantUpdateV4Request,
    request: Request,
    tctx: TenantContext = Depends(
        require_header_tenant(
            allowed_roles=("CENTRE_OWNER", "CENTRE_MANAGER", "EMPLOYEE"),
            require_active_centre=True,
            enforce_csrf=True,
        )
    ),
    db: Session = Depends(get_db),
) -> ApiResponse[ApplicantV4Data]:
    data = svc.update_applicant(
        db,
        tenant_id=tctx.tenant_id,
        applicant_id=applicant_id,
        updates=payload.model_dump(exclude_unset=True),
    )
    return ApiResponse(success=True, data=ApplicantV4Data(**data), meta=_meta(request))


@router.post("/applicants/{applicant_id}/deactivate", response_model=ApiResponse[ApplicantV4Data])
def deactivate_applicant(
    applicant_id: str,
    request: Request,
    tctx: TenantContext = Depends(
        require_header_tenant(
            allowed_roles=("CENTRE_OWNER", "CENTRE_MANAGER"),
            require_active_centre=True,
            enforce_csrf=True,
        )
    ),
    db: Session = Depends(get_db),
) -> ApiResponse[ApplicantV4Data]:
    data = svc.deactivate_applicant(db, tenant_id=tctx.tenant_id, applicant_id=applicant_id)
    return ApiResponse(success=True, data=ApplicantV4Data(**data), meta=_meta(request))


# ================= Service Categories & Services =================
@router.post(
    "/service-categories",
    status_code=status.HTTP_201_CREATED,
    response_model=ApiResponse[ServiceCategoryData],
)
def create_service_category(
    payload: ServiceCategoryCreateRequest,
    request: Request,
    tctx: TenantContext = Depends(
        require_header_tenant(
            allowed_roles=("CENTRE_OWNER", "CENTRE_MANAGER"),
            require_active_centre=True,
            enforce_csrf=True,
        )
    ),
    db: Session = Depends(get_db),
) -> ApiResponse[ServiceCategoryData]:
    cat = svc.create_service_category(
        db,
        tenant_id=tctx.tenant_id,
        code=payload.code,
        name=payload.name,
        description=payload.description,
    )
    return ApiResponse(
        success=True,
        data=ServiceCategoryData(
            id=cat.id,
            tenant_id=cat.tenant_id,
            code=cat.code,
            name=cat.name,
            description=cat.description,
            is_active=cat.is_active,
        ),
        meta=_meta(request),
    )


@router.get("/service-categories", response_model=ApiResponse[list[ServiceCategoryData]])
def list_service_categories(
    request: Request,
    tctx: TenantContext = Depends(require_header_tenant(require_active_centre=True)),
    db: Session = Depends(get_db),
) -> ApiResponse[list[ServiceCategoryData]]:
    rows = (
        db.execute(
            select(ServiceCategory)
            .where(ServiceCategory.tenant_id == tctx.tenant_id)
            .order_by(ServiceCategory.name.asc())
        )
        .scalars()
        .all()
    )
    return ApiResponse(
        success=True,
        data=[
            ServiceCategoryData(
                id=r.id,
                tenant_id=r.tenant_id,
                code=r.code,
                name=r.name,
                description=r.description,
                is_active=r.is_active,
            )
            for r in rows
        ],
        meta=_meta(request),
    )


@router.get("/services", response_model=ApiResponse[list[ServiceData]])
def list_services(
    request: Request,
    active_only: bool = False,
    tctx: TenantContext = Depends(require_header_tenant(require_active_centre=True)),
    db: Session = Depends(get_db),
) -> ApiResponse[list[ServiceData]]:
    items = svc.list_services(db, tenant_id=tctx.tenant_id, active_only=active_only)
    return ApiResponse(success=True, data=[ServiceData(**i) for i in items], meta=_meta(request))


@router.post(
    "/services", status_code=status.HTTP_201_CREATED, response_model=ApiResponse[ServiceData]
)
def create_service(
    payload: ServiceCreateRequest,
    request: Request,
    tctx: TenantContext = Depends(
        require_header_tenant(
            allowed_roles=("CENTRE_OWNER", "CENTRE_MANAGER"),
            require_active_centre=True,
            enforce_csrf=True,
        )
    ),
    db: Session = Depends(get_db),
) -> ApiResponse[ServiceData]:
    data = svc.create_service_definition(db, tenant_id=tctx.tenant_id, payload=payload.model_dump())
    return ApiResponse(success=True, data=ServiceData(**data), meta=_meta(request))


@router.patch("/services/{service_id}", response_model=ApiResponse[ServiceData])
def update_service(
    service_id: str,
    payload: ServiceUpdateRequest,
    request: Request,
    tctx: TenantContext = Depends(
        require_header_tenant(
            allowed_roles=("CENTRE_OWNER", "CENTRE_MANAGER"),
            require_active_centre=True,
            enforce_csrf=True,
        )
    ),
    db: Session = Depends(get_db),
) -> ApiResponse[ServiceData]:
    data = svc.update_service_definition(
        db,
        tenant_id=tctx.tenant_id,
        service_id=service_id,
        updates=payload.model_dump(exclude_unset=True),
    )
    return ApiResponse(success=True, data=ServiceData(**data), meta=_meta(request))


# ================= Applications & Workflow =================
@router.post(
    "/applications",
    status_code=status.HTTP_201_CREATED,
    response_model=ApiResponse[ApplicationV4Data],
)
def create_application(
    payload: ApplicationCreateV4Request,
    request: Request,
    response: Response,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    tctx: TenantContext = Depends(
        require_header_tenant(
            allowed_roles=("CENTRE_OWNER", "CENTRE_MANAGER", "EMPLOYEE"),
            require_active_centre=True,
            enforce_csrf=True,
        )
    ),
    db: Session = Depends(get_db),
) -> ApiResponse[ApplicationV4Data]:
    data, replayed = svc.create_application_v4(
        db,
        tenant_id=tctx.tenant_id,
        actor=tctx.auth.user,
        applicant_id=payload.applicant_id,
        service_id=payload.service_id,
        priority=payload.priority,
        amount_paise=payload.amount_paise,
        notes_summary=payload.notes_summary,
        idempotency_key=idempotency_key or payload.idempotency_key,
        ip_address=client_ip(request),
        request_id=_req_id(request),
    )
    if replayed:
        response.status_code = status.HTTP_200_OK
    return ApiResponse(success=True, data=ApplicationV4Data(**data), meta=_meta(request))


@router.get("/applications", response_model=ApiResponse[PaginatedData])
def list_applications(
    request: Request,
    q: str = "",
    status_filter: str | None = Query(default=None, alias="status"),
    service_category: str | None = None,
    service_id: str | None = None,
    assigned_to_user_id: str | None = None,
    priority: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    limit: int = 25,
    offset: int = 0,
    tctx: TenantContext = Depends(require_header_tenant(require_active_centre=True)),
    db: Session = Depends(get_db),
) -> ApiResponse[PaginatedData]:
    items, total = svc.search_applications(
        db,
        tenant_id=tctx.tenant_id,
        q=q,
        status=status_filter,
        service_category=service_category,
        service_id=service_id,
        assigned_to_user_id=assigned_to_user_id,
        priority=priority,
        date_from=date_from,
        date_to=date_to,
        limit=limit,
        offset=offset,
    )
    serialized = [ApplicationV4Data(**i).model_dump(mode="json") for i in items]
    return ApiResponse(
        success=True,
        data=PaginatedData(
            items=serialized, total=total, limit=max(1, min(limit, 100)), offset=max(0, offset)
        ),
        meta=_meta(request),
    )


@router.get("/applications/{application_id}", response_model=ApiResponse[ApplicationV4Data])
def get_application(
    application_id: str,
    request: Request,
    tctx: TenantContext = Depends(require_header_tenant(require_active_centre=True)),
    db: Session = Depends(get_db),
) -> ApiResponse[ApplicationV4Data]:
    app_row, aname = svc._get_application_and_applicant(db, tctx.tenant_id, application_id)
    return ApiResponse(
        success=True,
        data=ApplicationV4Data(**svc.serialize_application(db, app_row, aname)),
        meta=_meta(request),
    )


@router.patch("/applications/{application_id}", response_model=ApiResponse[ApplicationV4Data])
def update_application(
    application_id: str,
    payload: ApplicationUpdateV4Request,
    request: Request,
    tctx: TenantContext = Depends(
        require_header_tenant(
            allowed_roles=("CENTRE_OWNER", "CENTRE_MANAGER", "EMPLOYEE"),
            require_active_centre=True,
            enforce_csrf=True,
        )
    ),
    db: Session = Depends(get_db),
) -> ApiResponse[ApplicationV4Data]:
    app_row, aname = svc._get_application_and_applicant(db, tctx.tenant_id, application_id)
    updates = payload.model_dump(exclude_unset=True)
    prev = {k: getattr(app_row, k) for k in updates}
    for k, v in updates.items():
        if v is not None:
            setattr(app_row, k, v.strip() if isinstance(v, str) else v)
    svc._record_app_audit(
        db,
        tenant_id=tctx.tenant_id,
        application_id=app_row.id,
        actor_user_id=tctx.auth.user.id,
        event_type="APPLICATION_UPDATED",
        previous_value=prev,
        new_value=updates,
        ip_address=client_ip(request),
        request_id=_req_id(request),
    )
    db.commit()
    return ApiResponse(
        success=True,
        data=ApplicationV4Data(**svc.serialize_application(db, app_row, aname)),
        meta=_meta(request),
    )


@router.post("/applications/{application_id}/submit", response_model=ApiResponse[ApplicationV4Data])
def submit_application(
    application_id: str,
    request: Request,
    payload: ApplicationOptionalReasonRequest | None = None,
    tctx: TenantContext = Depends(
        require_header_tenant(
            allowed_roles=("CENTRE_OWNER", "CENTRE_MANAGER", "EMPLOYEE"),
            require_active_centre=True,
            enforce_csrf=True,
        )
    ),
    db: Session = Depends(get_db),
) -> ApiResponse[ApplicationV4Data]:
    data = svc.transition_application(
        db,
        tenant_id=tctx.tenant_id,
        application_id=application_id,
        target_status="SUBMITTED",
        actor=tctx.auth.user,
        actor_role=tctx.role_code,
        reason=payload.reason if payload else "",
        ip_address=client_ip(request),
        request_id=_req_id(request),
    )
    return ApiResponse(success=True, data=ApplicationV4Data(**data), meta=_meta(request))


@router.post("/applications/{application_id}/assign", response_model=ApiResponse[ApplicationV4Data])
def assign_application(
    application_id: str,
    payload: ApplicationAssignRequest,
    request: Request,
    tctx: TenantContext = Depends(
        require_header_tenant(
            allowed_roles=("CENTRE_OWNER", "CENTRE_MANAGER"),
            require_active_centre=True,
            enforce_csrf=True,
        )
    ),
    db: Session = Depends(get_db),
) -> ApiResponse[ApplicationV4Data]:
    data = svc.assign_application(
        db,
        tenant_id=tctx.tenant_id,
        application_id=application_id,
        assigned_to_user_id=payload.assigned_to_user_id,
        reason=payload.reason,
        actor=tctx.auth.user,
        ip_address=client_ip(request),
        request_id=_req_id(request),
    )
    return ApiResponse(success=True, data=ApplicationV4Data(**data), meta=_meta(request))


@router.post(
    "/applications/{application_id}/request-documents",
    response_model=ApiResponse[ApplicationV4Data],
)
def request_documents(
    application_id: str,
    payload: ApplicationReasonRequest,
    request: Request,
    tctx: TenantContext = Depends(
        require_header_tenant(
            allowed_roles=("CENTRE_OWNER", "CENTRE_MANAGER", "EMPLOYEE"),
            require_active_centre=True,
            enforce_csrf=True,
        )
    ),
    db: Session = Depends(get_db),
) -> ApiResponse[ApplicationV4Data]:
    data = svc.transition_application(
        db,
        tenant_id=tctx.tenant_id,
        application_id=application_id,
        target_status="DOCUMENT_REQUIRED",
        actor=tctx.auth.user,
        actor_role=tctx.role_code,
        reason=payload.reason,
        ip_address=client_ip(request),
        request_id=_req_id(request),
    )
    return ApiResponse(success=True, data=ApplicationV4Data(**data), meta=_meta(request))


@router.post(
    "/applications/{application_id}/verify-documents",
    response_model=ApiResponse[ApplicationV4Data],
)
def verify_documents(
    application_id: str,
    payload: ApplicationVerifyDocumentsRequest,
    request: Request,
    tctx: TenantContext = Depends(
        require_header_tenant(
            allowed_roles=("CENTRE_OWNER", "CENTRE_MANAGER", "EMPLOYEE"),
            require_active_centre=True,
            enforce_csrf=True,
        )
    ),
    db: Session = Depends(get_db),
) -> ApiResponse[ApplicationV4Data]:
    data = svc.verify_application_documents(
        db,
        tenant_id=tctx.tenant_id,
        application_id=application_id,
        items=[i.model_dump() for i in payload.items],
        reason=payload.reason,
        actor=tctx.auth.user,
        actor_role=tctx.role_code,
        ip_address=client_ip(request),
        request_id=_req_id(request),
    )
    return ApiResponse(success=True, data=ApplicationV4Data(**data), meta=_meta(request))


@router.post(
    "/applications/{application_id}/approve", response_model=ApiResponse[ApplicationV4Data]
)
def approve_application(
    application_id: str,
    request: Request,
    payload: ApplicationOptionalReasonRequest | None = None,
    tctx: TenantContext = Depends(
        require_header_tenant(
            allowed_roles=("CENTRE_OWNER", "CENTRE_MANAGER"),
            require_active_centre=True,
            enforce_csrf=True,
        )
    ),
    db: Session = Depends(get_db),
) -> ApiResponse[ApplicationV4Data]:
    data = svc.transition_application(
        db,
        tenant_id=tctx.tenant_id,
        application_id=application_id,
        target_status="APPROVED",
        actor=tctx.auth.user,
        actor_role=tctx.role_code,
        reason=payload.reason if payload else "",
        ip_address=client_ip(request),
        request_id=_req_id(request),
    )
    return ApiResponse(success=True, data=ApplicationV4Data(**data), meta=_meta(request))


@router.post("/applications/{application_id}/reject", response_model=ApiResponse[ApplicationV4Data])
def reject_application(
    application_id: str,
    payload: ApplicationReasonRequest,
    request: Request,
    tctx: TenantContext = Depends(
        require_header_tenant(
            allowed_roles=("CENTRE_OWNER", "CENTRE_MANAGER"),
            require_active_centre=True,
            enforce_csrf=True,
        )
    ),
    db: Session = Depends(get_db),
) -> ApiResponse[ApplicationV4Data]:
    data = svc.transition_application(
        db,
        tenant_id=tctx.tenant_id,
        application_id=application_id,
        target_status="REJECTED",
        actor=tctx.auth.user,
        actor_role=tctx.role_code,
        reason=payload.reason,
        ip_address=client_ip(request),
        request_id=_req_id(request),
    )
    return ApiResponse(success=True, data=ApplicationV4Data(**data), meta=_meta(request))


@router.post(
    "/applications/{application_id}/complete", response_model=ApiResponse[ApplicationV4Data]
)
def complete_application(
    application_id: str,
    request: Request,
    payload: ApplicationOptionalReasonRequest | None = None,
    tctx: TenantContext = Depends(
        require_header_tenant(
            allowed_roles=("CENTRE_OWNER", "CENTRE_MANAGER"),
            require_active_centre=True,
            enforce_csrf=True,
        )
    ),
    db: Session = Depends(get_db),
) -> ApiResponse[ApplicationV4Data]:
    data = svc.transition_application(
        db,
        tenant_id=tctx.tenant_id,
        application_id=application_id,
        target_status="COMPLETED",
        actor=tctx.auth.user,
        actor_role=tctx.role_code,
        reason=payload.reason if payload else "",
        ip_address=client_ip(request),
        request_id=_req_id(request),
    )
    return ApiResponse(success=True, data=ApplicationV4Data(**data), meta=_meta(request))


# ================= History & Notes =================
@router.get(
    "/applications/{application_id}/history",
    response_model=ApiResponse[list[ApplicationHistoryItemData]],
)
def get_application_history(
    application_id: str,
    request: Request,
    tctx: TenantContext = Depends(require_header_tenant(require_active_centre=True)),
    db: Session = Depends(get_db),
) -> ApiResponse[list[ApplicationHistoryItemData]]:
    items = svc.list_application_history(
        db, tenant_id=tctx.tenant_id, application_id=application_id
    )
    return ApiResponse(
        success=True,
        data=[ApplicationHistoryItemData(**i) for i in items],
        meta=_meta(request),
    )


@router.post(
    "/applications/{application_id}/notes",
    status_code=status.HTTP_201_CREATED,
    response_model=ApiResponse[ApplicationNoteData],
)
def add_note(
    application_id: str,
    payload: ApplicationNoteCreateRequest,
    request: Request,
    tctx: TenantContext = Depends(
        require_header_tenant(
            allowed_roles=("CENTRE_OWNER", "CENTRE_MANAGER", "EMPLOYEE"),
            require_active_centre=True,
            enforce_csrf=True,
        )
    ),
    db: Session = Depends(get_db),
) -> ApiResponse[ApplicationNoteData]:
    note = svc.add_application_note(
        db,
        tenant_id=tctx.tenant_id,
        application_id=application_id,
        actor=tctx.auth.user,
        visibility=payload.visibility,
        content=payload.content,
        ip_address=client_ip(request),
        request_id=_req_id(request),
    )
    return ApiResponse(
        success=True,
        data=ApplicationNoteData(
            id=note.id,
            application_id=note.application_id,
            author_user_id=note.author_user_id,
            visibility=note.visibility,
            content=note.content,
            edited_at=_utc(note.edited_at) if note.edited_at else None,
            created_at=_utc(note.created_at),
        ),
        meta=_meta(request),
    )


@router.get(
    "/applications/{application_id}/notes",
    response_model=ApiResponse[list[ApplicationNoteData]],
)
def list_notes(
    application_id: str,
    request: Request,
    visibility: str | None = None,
    tctx: TenantContext = Depends(require_header_tenant(require_active_centre=True)),
    db: Session = Depends(get_db),
) -> ApiResponse[list[ApplicationNoteData]]:
    notes = svc.list_application_notes(
        db,
        tenant_id=tctx.tenant_id,
        application_id=application_id,
        actor_role=tctx.role_code,
        visibility_filter=visibility.strip().upper() if visibility else None,
    )
    return ApiResponse(
        success=True,
        data=[
            ApplicationNoteData(
                id=n.id,
                application_id=n.application_id,
                author_user_id=n.author_user_id,
                visibility=n.visibility,
                content=n.content,
                edited_at=_utc(n.edited_at) if n.edited_at else None,
                created_at=_utc(n.created_at),
            )
            for n in notes
        ],
        meta=_meta(request),
    )
