"""Phase 3 multi-tenant centre, membership, settings, and business API endpoints."""

from __future__ import annotations

from datetime import UTC

from fastapi import APIRouter, Depends, Request, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.v1.deps import AuthContext, client_ip, get_auth_context, require_csrf
from app.api.v1.deps_tenant import TenantContext, require_tenant
from app.core.config import Settings
from app.core.database import get_db
from app.core.logging import request_id_ctx
from app.models.tenant import Applicant, Application, CentreAuditLog, Document, Payment
from app.schemas.common import ApiResponse, ResponseMeta
from app.schemas.tenant import (
    ApplicantCreateRequest,
    ApplicantData,
    ApplicationCreateRequest,
    ApplicationData,
    ApplicationUpdateRequest,
    CentreAuditLogData,
    CentreCreateRequest,
    CentreData,
    CentreSettingsData,
    CentreSettingsUpdateRequest,
    CentreUpdateRequest,
    DocumentCreateRequest,
    DocumentData,
    DocumentSignedAccessData,
    InvitationCreatedData,
    InvitationCreateRequest,
    InvitationRespondRequest,
    MemberData,
    MemberRoleUpdateRequest,
    MemberSuspendRequest,
    MessageData,
    PaginatedData,
    PaymentCreateRequest,
    PaymentData,
    ReportSummaryData,
)
from app.services import tenant_service as svc

router = APIRouter(tags=["centres"])


def _meta(request: Request) -> ResponseMeta:
    rid = getattr(request.state, "request_id", None) or request_id_ctx.get()
    return ResponseMeta(request_id=rid)


def _req_id(request: Request) -> str:
    return getattr(request.state, "request_id", None) or request_id_ctx.get()


def _utc(dt):
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


# ================= Centre Management =================
@router.post(
    "/centres", status_code=status.HTTP_201_CREATED, response_model=ApiResponse[CentreData]
)
def create_centre(
    payload: CentreCreateRequest,
    request: Request,
    ctx: AuthContext = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> ApiResponse[CentreData]:
    data = svc.create_centre(
        db,
        owner=ctx.user,
        centre_code=payload.centre_code,
        centre_name=payload.centre_name,
        business_email=payload.business_email,
        business_phone=payload.business_phone,
        address=payload.address,
        district=payload.district,
        state=payload.state,
        pincode=payload.pincode,
        ip_address=client_ip(request),
        request_id=_req_id(request),
    )
    return ApiResponse(success=True, data=CentreData(**data), meta=_meta(request))


@router.get("/centres", response_model=ApiResponse[PaginatedData])
def list_centres(
    request: Request,
    limit: int = 20,
    offset: int = 0,
    ctx: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> ApiResponse[PaginatedData]:
    items, total = svc.list_user_centres(db, user_id=ctx.user.id, limit=limit, offset=offset)
    return ApiResponse(
        success=True,
        data=PaginatedData(
            items=items, total=total, limit=max(1, min(limit, 100)), offset=max(0, offset)
        ),
        meta=_meta(request),
    )


@router.get("/centres/{centre_id}", response_model=ApiResponse[CentreData])
def get_centre(
    request: Request,
    tctx: TenantContext = Depends(require_tenant(require_active_centre=False)),
) -> ApiResponse[CentreData]:
    return ApiResponse(
        success=True,
        data=CentreData(**svc._serialize_centre(tctx.centre, my_role=tctx.role_code)),
        meta=_meta(request),
    )


@router.patch("/centres/{centre_id}", response_model=ApiResponse[CentreData])
def update_centre(
    payload: CentreUpdateRequest,
    request: Request,
    tctx: TenantContext = Depends(
        require_tenant(
            allowed_roles=("CENTRE_OWNER", "CENTRE_MANAGER"),
            require_active_centre=False,
            enforce_csrf=True,
        )
    ),
    db: Session = Depends(get_db),
) -> ApiResponse[CentreData]:
    data = svc.update_centre_details(
        db,
        centre=tctx.centre,
        actor=tctx.auth.user,
        my_role=tctx.role_code,
        updates=payload.model_dump(exclude_unset=True),
        ip_address=client_ip(request),
        request_id=_req_id(request),
    )
    return ApiResponse(success=True, data=CentreData(**data), meta=_meta(request))


# ================= Membership & Invitations =================
@router.post(
    "/centres/{centre_id}/invitations",
    status_code=status.HTTP_201_CREATED,
    response_model=ApiResponse[InvitationCreatedData],
)
def invite_member(
    payload: InvitationCreateRequest,
    request: Request,
    tctx: TenantContext = Depends(
        require_tenant(
            allowed_roles=("CENTRE_OWNER", "CENTRE_MANAGER"),
            require_active_centre=True,
            enforce_csrf=True,
        )
    ),
    db: Session = Depends(get_db),
) -> ApiResponse[InvitationCreatedData]:
    settings: Settings = request.app.state.settings
    data = svc.create_invitation(
        db,
        settings=settings,
        centre=tctx.centre,
        actor=tctx.auth.user,
        actor_role=tctx.role_code,
        email=payload.email,
        role_code=payload.role_code,
        ip_address=client_ip(request),
        request_id=_req_id(request),
    )
    return ApiResponse(success=True, data=InvitationCreatedData(**data), meta=_meta(request))


@router.post("/invitations/accept", response_model=ApiResponse[dict])
def accept_invitation(
    payload: InvitationRespondRequest,
    request: Request,
    ctx: AuthContext = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> ApiResponse[dict]:
    data = svc.respond_to_invitation(
        db,
        user=ctx.user,
        token=payload.token,
        accept=True,
        ip_address=client_ip(request),
        request_id=_req_id(request),
    )
    return ApiResponse(success=True, data=data, meta=_meta(request))


@router.post("/invitations/reject", response_model=ApiResponse[dict])
def reject_invitation(
    payload: InvitationRespondRequest,
    request: Request,
    ctx: AuthContext = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> ApiResponse[dict]:
    data = svc.respond_to_invitation(
        db,
        user=ctx.user,
        token=payload.token,
        accept=False,
        ip_address=client_ip(request),
        request_id=_req_id(request),
    )
    return ApiResponse(success=True, data=data, meta=_meta(request))


@router.get("/centres/{centre_id}/members", response_model=ApiResponse[PaginatedData])
def list_members(
    request: Request,
    limit: int = 50,
    offset: int = 0,
    tctx: TenantContext = Depends(require_tenant(require_active_centre=False)),
    db: Session = Depends(get_db),
) -> ApiResponse[PaginatedData]:
    items, total = svc.list_centre_members(db, tenant_id=tctx.tenant_id, limit=limit, offset=offset)
    validated = [MemberData(**i).model_dump(mode="json") for i in items]
    return ApiResponse(
        success=True,
        data=PaginatedData(
            items=validated, total=total, limit=max(1, min(limit, 100)), offset=max(0, offset)
        ),
        meta=_meta(request),
    )


@router.patch(
    "/centres/{centre_id}/members/{user_id}/role", response_model=ApiResponse[MessageData]
)
def update_member_role(
    user_id: str,
    payload: MemberRoleUpdateRequest,
    request: Request,
    tctx: TenantContext = Depends(
        require_tenant(
            allowed_roles=("CENTRE_OWNER",), require_active_centre=True, enforce_csrf=True
        )
    ),
    db: Session = Depends(get_db),
) -> ApiResponse[MessageData]:
    svc.change_member_role(
        db,
        tenant_id=tctx.tenant_id,
        actor=tctx.auth.user,
        target_user_id=user_id,
        new_role=payload.role_code,
        ip_address=client_ip(request),
        request_id=_req_id(request),
    )
    return ApiResponse(
        success=True, data=MessageData(message="Member role updated."), meta=_meta(request)
    )


@router.post(
    "/centres/{centre_id}/members/{user_id}/suspend", response_model=ApiResponse[MessageData]
)
def suspend_member(
    user_id: str,
    payload: MemberSuspendRequest,
    request: Request,
    tctx: TenantContext = Depends(
        require_tenant(
            allowed_roles=("CENTRE_OWNER", "CENTRE_MANAGER"),
            require_active_centre=True,
            enforce_csrf=True,
        )
    ),
    db: Session = Depends(get_db),
) -> ApiResponse[MessageData]:
    svc.suspend_member(
        db,
        tenant_id=tctx.tenant_id,
        actor=tctx.auth.user,
        actor_role=tctx.role_code,
        target_user_id=user_id,
        reason=payload.reason,
        ip_address=client_ip(request),
        request_id=_req_id(request),
    )
    return ApiResponse(
        success=True, data=MessageData(message="Member suspended."), meta=_meta(request)
    )


@router.post(
    "/centres/{centre_id}/members/{user_id}/reactivate", response_model=ApiResponse[MessageData]
)
def reactivate_member(
    user_id: str,
    request: Request,
    tctx: TenantContext = Depends(
        require_tenant(
            allowed_roles=("CENTRE_OWNER", "CENTRE_MANAGER"),
            require_active_centre=True,
            enforce_csrf=True,
        )
    ),
    db: Session = Depends(get_db),
) -> ApiResponse[MessageData]:
    svc.reactivate_member(
        db,
        tenant_id=tctx.tenant_id,
        actor=tctx.auth.user,
        actor_role=tctx.role_code,
        target_user_id=user_id,
        ip_address=client_ip(request),
        request_id=_req_id(request),
    )
    return ApiResponse(
        success=True, data=MessageData(message="Member reactivated."), meta=_meta(request)
    )


@router.delete("/centres/{centre_id}/members/{user_id}", response_model=ApiResponse[MessageData])
def remove_member(
    user_id: str,
    request: Request,
    tctx: TenantContext = Depends(
        require_tenant(
            allowed_roles=("CENTRE_OWNER", "CENTRE_MANAGER"),
            require_active_centre=True,
            enforce_csrf=True,
        )
    ),
    db: Session = Depends(get_db),
) -> ApiResponse[MessageData]:
    svc.remove_member(
        db,
        tenant_id=tctx.tenant_id,
        actor=tctx.auth.user,
        actor_role=tctx.role_code,
        target_user_id=user_id,
        ip_address=client_ip(request),
        request_id=_req_id(request),
    )
    return ApiResponse(
        success=True, data=MessageData(message="Member removed."), meta=_meta(request)
    )


# ================= Centre Settings =================
@router.get("/centres/{centre_id}/settings", response_model=ApiResponse[CentreSettingsData])
def get_settings(
    request: Request,
    tctx: TenantContext = Depends(require_tenant(require_active_centre=False)),
    db: Session = Depends(get_db),
) -> ApiResponse[CentreSettingsData]:
    return ApiResponse(
        success=True,
        data=CentreSettingsData(**svc.get_centre_settings(db, tenant_id=tctx.tenant_id)),
        meta=_meta(request),
    )


@router.patch("/centres/{centre_id}/settings", response_model=ApiResponse[CentreSettingsData])
def update_settings(
    payload: CentreSettingsUpdateRequest,
    request: Request,
    tctx: TenantContext = Depends(
        require_tenant(
            allowed_roles=("CENTRE_OWNER", "CENTRE_MANAGER"),
            require_active_centre=False,
            enforce_csrf=True,
        )
    ),
    db: Session = Depends(get_db),
) -> ApiResponse[CentreSettingsData]:
    data = svc.update_centre_settings(
        db,
        tenant_id=tctx.tenant_id,
        actor=tctx.auth.user,
        updates=payload.model_dump(exclude_unset=True),
        ip_address=client_ip(request),
        request_id=_req_id(request),
    )
    return ApiResponse(success=True, data=CentreSettingsData(**data), meta=_meta(request))


# ================= Applicants, Applications, Documents, Payments, Reports =================
@router.post(
    "/centres/{centre_id}/applicants",
    status_code=status.HTTP_201_CREATED,
    response_model=ApiResponse[ApplicantData],
)
def create_applicant(
    payload: ApplicantCreateRequest,
    request: Request,
    tctx: TenantContext = Depends(
        require_tenant(
            allowed_roles=("CENTRE_OWNER", "CENTRE_MANAGER", "EMPLOYEE"),
            require_active_centre=True,
            enforce_csrf=True,
        )
    ),
    db: Session = Depends(get_db),
) -> ApiResponse[ApplicantData]:
    rec = svc.create_applicant(
        db,
        tenant_id=tctx.tenant_id,
        actor=tctx.auth.user,
        reference_code=payload.reference_code,
        full_name=payload.full_name,
        phone=payload.phone,
        email=payload.email,
    )
    return ApiResponse(
        success=True,
        data=ApplicantData(
            id=rec.id,
            tenant_id=rec.tenant_id,
            reference_code=rec.reference_code,
            full_name=rec.full_name,
            phone=rec.phone,
            email=rec.email,
            created_at=_utc(rec.created_at),
        ),
        meta=_meta(request),
    )


@router.get("/centres/{centre_id}/applicants", response_model=ApiResponse[PaginatedData])
def list_applicants(
    request: Request,
    limit: int = 25,
    offset: int = 0,
    tctx: TenantContext = Depends(require_tenant(require_active_centre=True)),
    db: Session = Depends(get_db),
) -> ApiResponse[PaginatedData]:
    lim, off = max(1, min(limit, 100)), max(0, offset)
    total = db.execute(
        select(func.count(Applicant.id)).where(Applicant.tenant_id == tctx.tenant_id)
    ).scalar_one()
    rows = (
        db.execute(
            select(Applicant)
            .where(Applicant.tenant_id == tctx.tenant_id)
            .order_by(Applicant.created_at.desc())
            .limit(lim)
            .offset(off)
        )
        .scalars()
        .all()
    )
    items = [
        ApplicantData(
            id=r.id,
            tenant_id=r.tenant_id,
            reference_code=r.reference_code,
            full_name=r.full_name,
            phone=r.phone,
            email=r.email,
            created_at=_utc(r.created_at),
        ).model_dump(mode="json")
        for r in rows
    ]
    return ApiResponse(
        success=True,
        data=PaginatedData(items=items, total=int(total), limit=lim, offset=off),
        meta=_meta(request),
    )


@router.post(
    "/centres/{centre_id}/applications",
    status_code=status.HTTP_201_CREATED,
    response_model=ApiResponse[ApplicationData],
)
def create_application(
    payload: ApplicationCreateRequest,
    request: Request,
    tctx: TenantContext = Depends(
        require_tenant(
            allowed_roles=("CENTRE_OWNER", "CENTRE_MANAGER", "EMPLOYEE"),
            require_active_centre=True,
            enforce_csrf=True,
        )
    ),
    db: Session = Depends(get_db),
) -> ApiResponse[ApplicationData]:
    rec = svc.create_application(
        db,
        tenant_id=tctx.tenant_id,
        actor=tctx.auth.user,
        applicant_id=payload.applicant_id,
        service_name=payload.service_name,
        amount_paise=payload.amount_paise,
        ip_address=client_ip(request),
        request_id=_req_id(request),
    )
    return ApiResponse(
        success=True,
        data=ApplicationData(
            id=rec.id,
            tenant_id=rec.tenant_id,
            applicant_id=rec.applicant_id,
            application_number=rec.application_number,
            service_name=rec.service_name,
            amount_paise=rec.amount_paise,
            status=rec.status,
            created_at=_utc(rec.created_at),
            updated_at=_utc(rec.updated_at),
        ),
        meta=_meta(request),
    )


@router.get("/centres/{centre_id}/applications", response_model=ApiResponse[PaginatedData])
def list_applications(
    request: Request,
    limit: int = 25,
    offset: int = 0,
    tctx: TenantContext = Depends(require_tenant(require_active_centre=True)),
    db: Session = Depends(get_db),
) -> ApiResponse[PaginatedData]:
    lim, off = max(1, min(limit, 100)), max(0, offset)
    total = db.execute(
        select(func.count(Application.id)).where(Application.tenant_id == tctx.tenant_id)
    ).scalar_one()
    rows = (
        db.execute(
            select(Application)
            .where(Application.tenant_id == tctx.tenant_id)
            .order_by(Application.created_at.desc())
            .limit(lim)
            .offset(off)
        )
        .scalars()
        .all()
    )
    items = [
        ApplicationData(
            id=r.id,
            tenant_id=r.tenant_id,
            applicant_id=r.applicant_id,
            application_number=r.application_number,
            service_name=r.service_name,
            amount_paise=r.amount_paise,
            status=r.status,
            created_at=_utc(r.created_at),
            updated_at=_utc(r.updated_at),
        ).model_dump(mode="json")
        for r in rows
    ]
    return ApiResponse(
        success=True,
        data=PaginatedData(items=items, total=int(total), limit=lim, offset=off),
        meta=_meta(request),
    )


@router.get(
    "/centres/{centre_id}/applications/{application_id}",
    response_model=ApiResponse[ApplicationData],
)
def get_application(
    application_id: str,
    request: Request,
    tctx: TenantContext = Depends(require_tenant(require_active_centre=True)),
    db: Session = Depends(get_db),
) -> ApiResponse[ApplicationData]:
    rec = svc.get_application_strict(db, tenant_id=tctx.tenant_id, application_id=application_id)
    return ApiResponse(
        success=True,
        data=ApplicationData(
            id=rec.id,
            tenant_id=rec.tenant_id,
            applicant_id=rec.applicant_id,
            application_number=rec.application_number,
            service_name=rec.service_name,
            amount_paise=rec.amount_paise,
            status=rec.status,
            created_at=_utc(rec.created_at),
            updated_at=_utc(rec.updated_at),
        ),
        meta=_meta(request),
    )


@router.patch(
    "/centres/{centre_id}/applications/{application_id}",
    response_model=ApiResponse[ApplicationData],
)
def update_application(
    application_id: str,
    payload: ApplicationUpdateRequest,
    request: Request,
    tctx: TenantContext = Depends(
        require_tenant(
            allowed_roles=("CENTRE_OWNER", "CENTRE_MANAGER", "EMPLOYEE"),
            require_active_centre=True,
            enforce_csrf=True,
        )
    ),
    db: Session = Depends(get_db),
) -> ApiResponse[ApplicationData]:
    rec = svc.get_application_strict(db, tenant_id=tctx.tenant_id, application_id=application_id)
    for field in ("service_name", "amount_paise", "status"):
        val = getattr(payload, field)
        if val is not None:
            setattr(rec, field, val.strip() if isinstance(val, str) else val)
    db.commit()
    return ApiResponse(
        success=True,
        data=ApplicationData(
            id=rec.id,
            tenant_id=rec.tenant_id,
            applicant_id=rec.applicant_id,
            application_number=rec.application_number,
            service_name=rec.service_name,
            amount_paise=rec.amount_paise,
            status=rec.status,
            created_at=_utc(rec.created_at),
            updated_at=_utc(rec.updated_at),
        ),
        meta=_meta(request),
    )


@router.delete(
    "/centres/{centre_id}/applications/{application_id}",
    response_model=ApiResponse[MessageData],
)
def delete_application(
    application_id: str,
    request: Request,
    tctx: TenantContext = Depends(
        require_tenant(
            allowed_roles=("CENTRE_OWNER", "CENTRE_MANAGER"),
            require_active_centre=True,
            enforce_csrf=True,
        )
    ),
    db: Session = Depends(get_db),
) -> ApiResponse[MessageData]:
    rec = svc.get_application_strict(db, tenant_id=tctx.tenant_id, application_id=application_id)
    db.delete(rec)
    svc.record_centre_audit(
        db,
        tenant_id=tctx.tenant_id,
        actor_user_id=tctx.auth.user.id,
        event_type="APPLICATION_DELETED",
        resource_type="application",
        resource_id=application_id,
        ip_address=client_ip(request),
        request_id=_req_id(request),
    )
    db.commit()
    return ApiResponse(
        success=True, data=MessageData(message="Application deleted."), meta=_meta(request)
    )


@router.post(
    "/centres/{centre_id}/applications/{application_id}/documents",
    status_code=status.HTTP_201_CREATED,
    response_model=ApiResponse[DocumentData],
)
def register_document(
    application_id: str,
    payload: DocumentCreateRequest,
    request: Request,
    tctx: TenantContext = Depends(
        require_tenant(
            allowed_roles=("CENTRE_OWNER", "CENTRE_MANAGER", "EMPLOYEE"),
            require_active_centre=True,
            enforce_csrf=True,
        )
    ),
    db: Session = Depends(get_db),
) -> ApiResponse[DocumentData]:
    doc = svc.register_document(
        db,
        tenant_id=tctx.tenant_id,
        application_id=application_id,
        actor=tctx.auth.user,
        original_filename=payload.original_filename,
        content_type=payload.content_type,
        size_bytes=payload.size_bytes,
        sha256_hex=payload.sha256_hex,
        ip_address=client_ip(request),
        request_id=_req_id(request),
    )
    return ApiResponse(
        success=True,
        data=DocumentData(
            id=doc.id,
            tenant_id=doc.tenant_id,
            application_id=doc.application_id,
            storage_key=doc.storage_key,
            original_filename=doc.original_filename,
            content_type=doc.content_type,
            size_bytes=doc.size_bytes,
            sha256_hex=doc.sha256_hex,
            created_at=_utc(doc.created_at),
        ),
        meta=_meta(request),
    )


@router.get(
    "/centres/{centre_id}/documents/{document_id}/access",
    response_model=ApiResponse[DocumentSignedAccessData],
)
def get_document_access(
    document_id: str,
    request: Request,
    tctx: TenantContext = Depends(
        require_tenant(
            allowed_roles=("CENTRE_OWNER", "CENTRE_MANAGER", "EMPLOYEE"),
            require_active_centre=True,
        )
    ),
    db: Session = Depends(get_db),
) -> ApiResponse[DocumentSignedAccessData]:
    settings: Settings = request.app.state.settings
    data = svc.get_document_signed_access(
        db,
        settings=settings,
        tenant_id=tctx.tenant_id,
        document_id=document_id,
        actor=tctx.auth.user,
        ip_address=client_ip(request),
        request_id=_req_id(request),
    )
    return ApiResponse(success=True, data=DocumentSignedAccessData(**data), meta=_meta(request))


@router.delete(
    "/centres/{centre_id}/documents/{document_id}",
    response_model=ApiResponse[MessageData],
)
def delete_document(
    document_id: str,
    request: Request,
    tctx: TenantContext = Depends(
        require_tenant(
            allowed_roles=("CENTRE_OWNER", "CENTRE_MANAGER"),
            require_active_centre=True,
            enforce_csrf=True,
        )
    ),
    db: Session = Depends(get_db),
) -> ApiResponse[MessageData]:
    from app.core.exceptions import NotFoundError

    doc = db.execute(
        select(Document).where(Document.id == document_id, Document.tenant_id == tctx.tenant_id)
    ).scalar_one_or_none()
    if doc is None:
        raise NotFoundError("Document not found.")
    db.delete(doc)
    svc.record_centre_audit(
        db,
        tenant_id=tctx.tenant_id,
        actor_user_id=tctx.auth.user.id,
        event_type="DOCUMENT_DELETED",
        resource_type="document",
        resource_id=document_id,
        ip_address=client_ip(request),
        request_id=_req_id(request),
    )
    db.commit()
    return ApiResponse(
        success=True, data=MessageData(message="Document deleted."), meta=_meta(request)
    )


@router.post(
    "/centres/{centre_id}/payments",
    status_code=status.HTTP_201_CREATED,
    response_model=ApiResponse[PaymentData],
)
def record_payment(
    payload: PaymentCreateRequest,
    request: Request,
    tctx: TenantContext = Depends(
        require_tenant(
            allowed_roles=("CENTRE_OWNER", "CENTRE_MANAGER", "EMPLOYEE", "ACCOUNTANT"),
            require_active_centre=True,
            enforce_csrf=True,
        )
    ),
    db: Session = Depends(get_db),
) -> ApiResponse[PaymentData]:
    pay = svc.record_payment(
        db,
        tenant_id=tctx.tenant_id,
        actor=tctx.auth.user,
        application_id=payload.application_id,
        amount_paise=payload.amount_paise,
        method=payload.method,
        status=payload.status,
        reference_no=payload.reference_no,
        ip_address=client_ip(request),
        request_id=_req_id(request),
    )
    return ApiResponse(
        success=True,
        data=PaymentData(
            id=pay.id,
            tenant_id=pay.tenant_id,
            application_id=pay.application_id,
            amount_paise=pay.amount_paise,
            method=pay.method,
            status=pay.status,
            reference_no=pay.reference_no,
            created_at=_utc(pay.created_at),
        ),
        meta=_meta(request),
    )


@router.get("/centres/{centre_id}/payments", response_model=ApiResponse[PaginatedData])
def list_payments(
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
    lim, off = max(1, min(limit, 100)), max(0, offset)
    total = db.execute(
        select(func.count(Payment.id)).where(Payment.tenant_id == tctx.tenant_id)
    ).scalar_one()
    rows = (
        db.execute(
            select(Payment)
            .where(Payment.tenant_id == tctx.tenant_id)
            .order_by(Payment.created_at.desc())
            .limit(lim)
            .offset(off)
        )
        .scalars()
        .all()
    )
    items = [
        PaymentData(
            id=p.id,
            tenant_id=p.tenant_id,
            application_id=p.application_id,
            amount_paise=p.amount_paise,
            method=p.method,
            status=p.status,
            reference_no=p.reference_no,
            created_at=_utc(p.created_at),
        ).model_dump(mode="json")
        for p in rows
    ]
    return ApiResponse(
        success=True,
        data=PaginatedData(items=items, total=int(total), limit=lim, offset=off),
        meta=_meta(request),
    )


@router.get("/centres/{centre_id}/reports", response_model=ApiResponse[ReportSummaryData])
def get_centre_report(
    request: Request,
    tctx: TenantContext = Depends(
        require_tenant(
            allowed_roles=("CENTRE_OWNER", "CENTRE_MANAGER", "ACCOUNTANT"),
            require_active_centre=True,
        )
    ),
    db: Session = Depends(get_db),
) -> ApiResponse[ReportSummaryData]:
    data = svc.build_centre_report(db, tenant_id=tctx.tenant_id)
    return ApiResponse(success=True, data=ReportSummaryData(**data), meta=_meta(request))


@router.get("/centres/{centre_id}/audit-logs", response_model=ApiResponse[list[CentreAuditLogData]])
def list_centre_audit_logs(
    request: Request,
    limit: int = 50,
    tctx: TenantContext = Depends(
        require_tenant(
            allowed_roles=("CENTRE_OWNER", "CENTRE_MANAGER"),
            require_active_centre=False,
        )
    ),
    db: Session = Depends(get_db),
) -> ApiResponse[list[CentreAuditLogData]]:
    safe_limit = max(1, min(limit, 200))
    rows = (
        db.execute(
            select(CentreAuditLog)
            .where(CentreAuditLog.tenant_id == tctx.tenant_id)
            .order_by(CentreAuditLog.created_at.desc())
            .limit(safe_limit)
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
