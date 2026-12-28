"""Phase 5 secure document upload, metadata, download, delete & quota endpoints."""

from __future__ import annotations

from datetime import UTC

from fastapi import APIRouter, Depends, File, Form, Header, Request, Response, UploadFile, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.v1.deps import client_ip
from app.api.v1.deps_tenant import TenantContext, require_header_tenant, require_tenant
from app.core.config import Settings
from app.core.database import get_db
from app.core.logging import request_id_ctx
from app.models.applications import ApplicationDocument
from app.schemas.common import ApiResponse, ResponseMeta
from app.schemas.documents import (
    CentreStorageQuotaData,
    CentreStorageUsageData,
    DocumentDownloadUrlData,
    StoredDocumentData,
)
from app.schemas.tenant import MessageData
from app.services import document_service as svc
from app.services.malware_scanner import MalwareScanner

router = APIRouter(tags=["documents"])


def _meta(request: Request) -> ResponseMeta:
    rid = getattr(request.state, "request_id", None) or request_id_ctx.get()
    return ResponseMeta(request_id=rid)


def _req_id(request: Request) -> str:
    return getattr(request.state, "request_id", None) or request_id_ctx.get()


def _utc(dt):
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


@router.post(
    "/applications/{application_id}/documents/upload",
    status_code=status.HTTP_201_CREATED,
    response_model=ApiResponse[StoredDocumentData],
)
def upload_document(
    application_id: str,
    request: Request,
    response: Response,
    file: UploadFile = File(...),
    document_type: str = Form(default="SUPPORTING"),
    document_category: str = Form(default="SUPPORTING"),
    label: str | None = Form(default=None),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    tctx: TenantContext = Depends(
        require_header_tenant(
            allowed_roles=("CENTRE_OWNER", "CENTRE_MANAGER", "EMPLOYEE"),
            require_active_centre=True,
            enforce_csrf=True,
        )
    ),
    db: Session = Depends(get_db),
) -> ApiResponse[StoredDocumentData]:
    settings: Settings = request.app.state.settings
    try:
        data, replayed = svc.upload_application_document(
            db,
            settings=settings,
            tenant_id=tctx.tenant_id,
            application_id=application_id,
            actor=tctx.auth.user,
            actor_role=tctx.role_code,
            filename=file.filename or "",
            declared_content_type=file.content_type,
            source_stream=file.file,
            document_type=document_type,
            document_category=document_category,
            label=label,
            idempotency_key=idempotency_key,
            ip_address=client_ip(request),
            request_id=_req_id(request),
        )
    finally:
        file.file.close()
    if replayed:
        response.status_code = status.HTTP_200_OK
    return ApiResponse(success=True, data=StoredDocumentData(**data), meta=_meta(request))


@router.get(
    "/applications/{application_id}/documents",
    response_model=ApiResponse[list[StoredDocumentData]],
)
def list_application_documents(
    application_id: str,
    request: Request,
    tctx: TenantContext = Depends(
        require_header_tenant(
            allowed_roles=("CENTRE_OWNER", "CENTRE_MANAGER", "EMPLOYEE"),
            require_active_centre=True,
        )
    ),
    db: Session = Depends(get_db),
) -> ApiResponse[list[StoredDocumentData]]:
    svc._check_application_access(
        db,
        tenant_id=tctx.tenant_id,
        application_id=application_id,
        actor=tctx.auth.user,
        actor_role=tctx.role_code,
    )
    rows = (
        db.execute(
            select(ApplicationDocument)
            .where(
                ApplicationDocument.tenant_id == tctx.tenant_id,
                ApplicationDocument.application_id == application_id,
                ApplicationDocument.deleted_at.is_(None),
            )
            .order_by(ApplicationDocument.created_at.desc())
        )
        .scalars()
        .all()
    )
    return ApiResponse(
        success=True,
        data=[StoredDocumentData(**svc.serialize_document(r)) for r in rows],
        meta=_meta(request),
    )


@router.get("/documents/{document_id}", response_model=ApiResponse[StoredDocumentData])
def get_document_metadata(
    document_id: str,
    request: Request,
    tctx: TenantContext = Depends(
        require_header_tenant(
            allowed_roles=("CENTRE_OWNER", "CENTRE_MANAGER", "EMPLOYEE"),
            require_active_centre=True,
        )
    ),
    db: Session = Depends(get_db),
) -> ApiResponse[StoredDocumentData]:
    doc = svc.get_document_strict(
        db,
        tenant_id=tctx.tenant_id,
        document_id=document_id,
        actor=tctx.auth.user,
        actor_role=tctx.role_code,
    )
    return ApiResponse(
        success=True,
        data=StoredDocumentData(**svc.serialize_document(doc)),
        meta=_meta(request),
    )


@router.get(
    "/documents/{document_id}/download", response_model=ApiResponse[DocumentDownloadUrlData]
)
def download_document(
    document_id: str,
    request: Request,
    tctx: TenantContext = Depends(
        require_header_tenant(
            allowed_roles=("CENTRE_OWNER", "CENTRE_MANAGER", "EMPLOYEE"),
            require_active_centre=True,
        )
    ),
    db: Session = Depends(get_db),
) -> ApiResponse[DocumentDownloadUrlData]:
    settings: Settings = request.app.state.settings
    data = svc.authorize_document_download(
        db,
        settings=settings,
        tenant_id=tctx.tenant_id,
        document_id=document_id,
        actor=tctx.auth.user,
        actor_role=tctx.role_code,
        ip_address=client_ip(request),
        request_id=_req_id(request),
    )
    return ApiResponse(success=True, data=DocumentDownloadUrlData(**data), meta=_meta(request))


@router.delete("/documents/{document_id}", response_model=ApiResponse[MessageData])
def delete_document(
    document_id: str,
    request: Request,
    tctx: TenantContext = Depends(
        require_header_tenant(
            allowed_roles=("CENTRE_OWNER", "CENTRE_MANAGER"),
            require_active_centre=True,
            enforce_csrf=True,
        )
    ),
    db: Session = Depends(get_db),
) -> ApiResponse[MessageData]:
    res = svc.soft_delete_document(
        db,
        tenant_id=tctx.tenant_id,
        document_id=document_id,
        actor=tctx.auth.user,
        actor_role=tctx.role_code,
        ip_address=client_ip(request),
        request_id=_req_id(request),
    )
    return ApiResponse(success=True, data=MessageData(**res), meta=_meta(request))


@router.get(
    "/centres/{centre_id}/storage-usage", response_model=ApiResponse[CentreStorageUsageData]
)
def get_centre_storage_usage(
    request: Request,
    tctx: TenantContext = Depends(
        require_tenant(
            allowed_roles=("CENTRE_OWNER", "CENTRE_MANAGER", "ACCOUNTANT"),
            require_active_centre=False,
        )
    ),
    db: Session = Depends(get_db),
) -> ApiResponse[CentreStorageUsageData]:
    settings: Settings = request.app.state.settings
    quota = svc.ensure_quota_row(db, tenant_id=tctx.tenant_id, settings=settings)
    db.commit()
    remaining = max(
        0, quota.max_storage_bytes - quota.used_storage_bytes - quota.reserved_storage_bytes
    )
    return ApiResponse(
        success=True,
        data=CentreStorageUsageData(
            tenant_id=quota.tenant_id,
            used_storage_bytes=quota.used_storage_bytes,
            reserved_storage_bytes=quota.reserved_storage_bytes,
            max_storage_bytes=quota.max_storage_bytes,
            remaining_storage_bytes=remaining,
            document_count=quota.document_count,
            total_uploaded_files=quota.total_uploaded_files,
            updated_at=_utc(quota.updated_at),
        ),
        meta=_meta(request),
    )


@router.get(
    "/centres/{centre_id}/storage-quota", response_model=ApiResponse[CentreStorageQuotaData]
)
def get_centre_storage_quota(
    request: Request,
    tctx: TenantContext = Depends(
        require_tenant(
            allowed_roles=("CENTRE_OWNER", "CENTRE_MANAGER", "ACCOUNTANT"),
            require_active_centre=False,
        )
    ),
    db: Session = Depends(get_db),
) -> ApiResponse[CentreStorageQuotaData]:
    settings: Settings = request.app.state.settings
    quota = svc.ensure_quota_row(db, tenant_id=tctx.tenant_id, settings=settings)
    db.commit()
    return ApiResponse(
        success=True,
        data=CentreStorageQuotaData(
            tenant_id=quota.tenant_id,
            max_storage_bytes=quota.max_storage_bytes,
            default_retention_days=quota.default_retention_days,
            max_single_file_bytes=settings.document_max_file_bytes,
            storage_backend=settings.storage_backend,
            malware_scanner_configured=MalwareScanner(settings).is_configured,
        ),
        meta=_meta(request),
    )
