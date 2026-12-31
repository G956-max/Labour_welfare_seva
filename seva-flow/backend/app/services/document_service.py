"""Phase 5 document upload, quota reservation, scanning, download, deletion & worker services."""

from __future__ import annotations

import io
import json
import uuid
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from typing import Any, BinaryIO

from sqlalchemy import case, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.auth_security import mask_ip
from app.core.config import Settings
from app.core.database import DatabaseManager
from app.core.exceptions import AppError, NotFoundError
from app.core.tenancy import run_in_tenant_context
from app.models.applications import (
    ApplicationDocument,
    CentreStorageQuota,
    DocumentAuditLog,
    DocumentJob,
)
from app.models.auth import AuthUser
from app.models.tenant import Application
from app.services.file_validation import (
    FileValidationError,
    process_image_copy,
    spool_and_validate_upload,
)
from app.services.malware_scanner import MalwareScanner
from app.services.notification_service import NotificationService
from app.services.storage_service import (
    StorageNotConfiguredError,
    StorageSecurityError,
    TenantStorageService,
    build_versioned_object_key,
    sanitize_filename,
)
from app.utils.redaction import redact_value


def _utcnow() -> datetime:
    return datetime.now(tz=UTC)


def _utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


def record_document_audit(
    db: Session,
    *,
    tenant_id: str,
    event_type: str,
    outcome: str = "SUCCESS",
    application_id: str | None = None,
    document_id: str | None = None,
    actor_user_id: str | None = None,
    ip_address: str | None = None,
    request_id: str | None = None,
    metadata: dict[str, Any] | None = None,
) -> None:
    safe_meta = json.dumps(redact_value(metadata or {})) if metadata else None
    db.add(
        DocumentAuditLog(
            tenant_id=tenant_id,
            application_id=application_id,
            document_id=document_id,
            actor_user_id=actor_user_id,
            event_type=event_type,
            outcome=outcome,
            ip_masked=mask_ip(ip_address),
            request_id=request_id,
            metadata_json=safe_meta,
        )
    )


def ensure_quota_row(db: Session, *, tenant_id: str, settings: Settings) -> CentreStorageQuota:
    quota = db.get(CentreStorageQuota, tenant_id)
    if quota is not None:
        return quota
    try:
        with db.begin_nested():
            quota = CentreStorageQuota(
                tenant_id=tenant_id,
                max_storage_bytes=settings.centre_default_storage_quota_bytes,
                default_retention_days=settings.document_default_retention_days,
            )
            db.add(quota)
            db.flush()
        return quota
    except IntegrityError:
        existing = db.get(CentreStorageQuota, tenant_id)
        if existing is None:
            raise
        return existing


def reserve_quota(db: Session, *, tenant_id: str, byte_count: int, settings: Settings) -> None:
    """Atomically reserve quota bytes so concurrent uploads cannot exceed max_storage_bytes."""
    ensure_quota_row(db, tenant_id=tenant_id, settings=settings)
    db.flush()
    res = db.execute(
        update(CentreStorageQuota)
        .where(
            CentreStorageQuota.tenant_id == tenant_id,
            (
                CentreStorageQuota.used_storage_bytes
                + CentreStorageQuota.reserved_storage_bytes
                + byte_count
            )
            <= CentreStorageQuota.max_storage_bytes,
        )
        .values(
            reserved_storage_bytes=CentreStorageQuota.reserved_storage_bytes + byte_count,
            updated_at=_utcnow(),
        )
    )
    if (res.rowcount or 0) == 0:
        raise AppError(
            "Centre storage quota exceeded. Free space or upgrade quota before uploading.",
            status_code=413,
            code="STORAGE_QUOTA_EXCEEDED",
        )


def release_reserved_quota(db: Session, *, tenant_id: str, byte_count: int) -> None:
    db.execute(
        update(CentreStorageQuota)
        .where(
            CentreStorageQuota.tenant_id == tenant_id,
            CentreStorageQuota.reserved_storage_bytes >= byte_count,
        )
        .values(
            reserved_storage_bytes=CentreStorageQuota.reserved_storage_bytes - byte_count,
            updated_at=_utcnow(),
        )
    )


def finalize_reserved_quota(db: Session, *, tenant_id: str, byte_count: int) -> None:
    db.execute(
        update(CentreStorageQuota)
        .where(CentreStorageQuota.tenant_id == tenant_id)
        .values(
            reserved_storage_bytes=case(
                (
                    CentreStorageQuota.reserved_storage_bytes >= byte_count,
                    CentreStorageQuota.reserved_storage_bytes - byte_count,
                ),
                else_=0,
            ),
            used_storage_bytes=CentreStorageQuota.used_storage_bytes + byte_count,
            document_count=CentreStorageQuota.document_count + 1,
            total_uploaded_files=CentreStorageQuota.total_uploaded_files + 1,
            updated_at=_utcnow(),
        )
    )


def release_used_quota(db: Session, *, tenant_id: str, byte_count: int) -> None:
    db.execute(
        update(CentreStorageQuota)
        .where(CentreStorageQuota.tenant_id == tenant_id)
        .values(
            used_storage_bytes=case(
                (
                    CentreStorageQuota.used_storage_bytes >= byte_count,
                    CentreStorageQuota.used_storage_bytes - byte_count,
                ),
                else_=0,
            ),
            document_count=case(
                (CentreStorageQuota.document_count >= 1, CentreStorageQuota.document_count - 1),
                else_=0,
            ),
            updated_at=_utcnow(),
        )
    )


def enqueue_job(
    db: Session,
    *,
    tenant_id: str,
    job_type: str,
    idempotency_key: str,
    document_id: str | None = None,
    payload: dict[str, Any] | None = None,
) -> None:
    exists = db.execute(
        select(DocumentJob.id).where(DocumentJob.idempotency_key == idempotency_key)
    ).scalar_one_or_none()
    if exists is not None:
        return
    db.add(
        DocumentJob(
            tenant_id=tenant_id,
            document_id=document_id,
            job_type=job_type,
            status="PENDING",
            idempotency_key=idempotency_key,
            payload_json=json.dumps(redact_value(payload or {})),
        )
    )


def serialize_document(
    doc: ApplicationDocument, *, duplicate_match: bool = False
) -> dict[str, Any]:
    return {
        "id": doc.id,
        "tenant_id": doc.tenant_id,
        "application_id": doc.application_id,
        "document_type": doc.document_type,
        "label": doc.label,
        "document_category": doc.document_category,
        "original_filename": doc.original_filename,
        "detected_mime_type": doc.detected_mime_type,
        "file_size_bytes": doc.file_size_bytes,
        "checksum_sha256": doc.checksum_sha256,
        "scan_status": doc.scan_status,
        "scan_result": doc.scan_result,
        "scan_completed_at": _utc(doc.scan_completed_at),
        "version_number": doc.version_number,
        "has_thumbnail": bool(doc.thumbnail_object_key),
        "has_processed_copy": bool(doc.processed_object_key),
        "retention_until": _utc(doc.retention_until),
        "deleted_at": _utc(doc.deleted_at),
        "duplicate_in_tenant": duplicate_match,
        "created_at": _utc(doc.created_at),
        "updated_at": _utc(doc.updated_at),
    }


def _check_application_access(
    db: Session,
    *,
    tenant_id: str,
    application_id: str,
    actor: AuthUser,
    actor_role: str,
) -> Application:
    app_row = db.execute(
        select(Application).where(
            Application.id == application_id, Application.tenant_id == tenant_id
        )
    ).scalar_one_or_none()
    if app_row is None:
        raise NotFoundError("Application not found.")
    if actor_role == "ACCOUNTANT":
        raise AppError(
            "Accountant role cannot access customer documents.", status_code=403, code="FORBIDDEN"
        )
    if (
        actor_role == "EMPLOYEE"
        and app_row.assigned_to_user_id is not None
        and app_row.assigned_to_user_id != actor.id
        and app_row.created_by != actor.id
    ):
        raise AppError(
            "Employees can only access documents for their assigned or created applications.",
            status_code=403,
            code="FORBIDDEN",
        )
    return app_row


def upload_application_document(
    db: Session,
    *,
    settings: Settings,
    tenant_id: str,
    application_id: str,
    actor: AuthUser,
    actor_role: str,
    filename: str,
    declared_content_type: str | None,
    source_stream: BinaryIO,
    document_type: str,
    document_category: str,
    label: str | None,
    idempotency_key: str | None,
    ip_address: str | None,
    request_id: str | None,
) -> tuple[dict[str, Any], bool]:
    app_row = _check_application_access(
        db,
        tenant_id=tenant_id,
        application_id=application_id,
        actor=actor,
        actor_role=actor_role,
    )

    clean_idem = (idempotency_key or "").strip() or None
    if clean_idem:
        existing = db.execute(
            select(ApplicationDocument).where(
                ApplicationDocument.tenant_id == tenant_id,
                ApplicationDocument.idempotency_key == clean_idem,
                ApplicationDocument.deleted_at.is_(None),
            )
        ).scalar_one_or_none()
        if existing is not None:
            return serialize_document(existing), True

    try:
        clean_name = sanitize_filename(filename)
    except StorageSecurityError as exc:
        record_document_audit(
            db,
            tenant_id=tenant_id,
            application_id=app_row.id,
            actor_user_id=actor.id,
            event_type="DOCUMENT_UPLOAD_REJECTED",
            outcome="DENIED",
            ip_address=ip_address,
            request_id=request_id,
            metadata={"reason": "unsafe_filename"},
        )
        db.commit()
        raise AppError(str(exc), status_code=422, code="INVALID_FILENAME") from exc

    try:
        spool, info = spool_and_validate_upload(
            source_stream,
            filename=clean_name,
            declared_content_type=declared_content_type,
            max_bytes=settings.document_max_file_bytes,
        )
    except FileValidationError as exc:
        record_document_audit(
            db,
            tenant_id=tenant_id,
            application_id=app_row.id,
            actor_user_id=actor.id,
            event_type="DOCUMENT_UPLOAD_REJECTED",
            outcome="FAILED",
            ip_address=ip_address,
            request_id=request_id,
            metadata={"reason": "validation_failed"},
        )
        db.commit()
        raise AppError(str(exc), status_code=422, code="INVALID_FILE") from exc

    storage = TenantStorageService(settings)
    reserved = False
    object_key: str | None = None
    doc_id = str(uuid.uuid4())
    try:
        # Tenant-scoped duplicate check (never discloses other tenants' files).
        dup_exists = (
            db.execute(
                select(ApplicationDocument.id).where(
                    ApplicationDocument.tenant_id == tenant_id,
                    ApplicationDocument.checksum_sha256 == info.checksum_sha256,
                    ApplicationDocument.deleted_at.is_(None),
                )
            ).first()
            is not None
        )

        try:
            reserve_quota(
                db, tenant_id=tenant_id, byte_count=info.file_size_bytes, settings=settings
            )
            db.commit()
            reserved = True
        except AppError as exc:
            record_document_audit(
                db,
                tenant_id=tenant_id,
                application_id=app_row.id,
                actor_user_id=actor.id,
                event_type="STORAGE_QUOTA_EXCEEDED",
                outcome="DENIED",
                ip_address=ip_address,
                request_id=request_id,
                metadata={"requested_bytes": info.file_size_bytes},
            )
            db.commit()
            raise exc

        # Version numbering strictly scoped to (tenant_id, application_id, document_type).
        clean_type = document_type.strip().upper()[:64] or "SUPPORTING"
        prev_max_ver = db.execute(
            select(func.coalesce(func.max(ApplicationDocument.version_number), 0)).where(
                ApplicationDocument.tenant_id == tenant_id,
                ApplicationDocument.application_id == app_row.id,
                ApplicationDocument.document_type == clean_type,
            )
        ).scalar_one()
        version_no = int(prev_max_ver) + 1
        object_key = build_versioned_object_key(
            centre_id=tenant_id,
            application_id=app_row.id,
            document_id=doc_id,
            version_number=version_no,
        )

        record_document_audit(
            db,
            tenant_id=tenant_id,
            application_id=app_row.id,
            document_id=doc_id,
            actor_user_id=actor.id,
            event_type="DOCUMENT_UPLOAD_INITIATED",
            ip_address=ip_address,
            request_id=request_id,
            metadata={"size_bytes": info.file_size_bytes, "mime": info.detected_mime_type},
        )
        db.commit()

        # Upload raw original bytes to private storage and VERIFY object metadata via head_object!
        try:
            storage.put_object_stream(
                centre_id=tenant_id,
                object_key=object_key,
                stream=spool,
                content_type=info.detected_mime_type,
                content_length=info.file_size_bytes,
            )
            stored_size = storage.head_object(centre_id=tenant_id, object_key=object_key)
            if stored_size != info.file_size_bytes:
                raise RuntimeError("Uploaded object verification failed (size mismatch).")
        except StorageNotConfiguredError as exc:
            release_reserved_quota(db, tenant_id=tenant_id, byte_count=info.file_size_bytes)
            db.commit()
            reserved = False
            raise AppError(str(exc), status_code=503, code="STORAGE_NOT_CONFIGURED") from exc
        except Exception as exc:
            if object_key:
                with suppress(Exception):
                    storage.delete_object(centre_id=tenant_id, object_key=object_key)
            release_reserved_quota(db, tenant_id=tenant_id, byte_count=info.file_size_bytes)
            db.commit()
            reserved = False
            raise AppError(
                "Document upload could not be verified in cloud storage.",
                status_code=502,
                code="STORAGE_UPLOAD_FAILED",
            ) from exc

        quota = ensure_quota_row(db, tenant_id=tenant_id, settings=settings)
        doc = ApplicationDocument(
            id=doc_id,
            tenant_id=tenant_id,
            application_id=app_row.id,
            uploaded_by=actor.id,
            document_type=clean_type,
            label=(label or clean_name).strip()[:160],
            document_category=document_category.strip().upper()[:64] or "SUPPORTING",
            is_mandatory=False,
            status="PENDING_REVIEW",
            original_filename=clean_name,
            object_key=object_key,
            detected_mime_type=info.detected_mime_type,
            file_size_bytes=info.file_size_bytes,
            checksum_sha256=info.checksum_sha256,
            scan_status="PENDING_SCAN",
            version_number=version_no,
            idempotency_key=clean_idem,
            retention_until=_utcnow() + timedelta(days=quota.default_retention_days),
        )
        db.add(doc)
        finalize_reserved_quota(db, tenant_id=tenant_id, byte_count=info.file_size_bytes)
        reserved = False
        enqueue_job(
            db,
            tenant_id=tenant_id,
            job_type="SCAN_DOCUMENT",
            document_id=doc.id,
            idempotency_key=f"scan:{doc.id}:v{version_no}",
        )
        if info.detected_mime_type in {"image/jpeg", "image/png"}:
            enqueue_job(
                db,
                tenant_id=tenant_id,
                job_type="PROCESS_IMAGE",
                document_id=doc.id,
                idempotency_key=f"procimg:{doc.id}:v{version_no}",
            )
        record_document_audit(
            db,
            tenant_id=tenant_id,
            application_id=app_row.id,
            document_id=doc.id,
            actor_user_id=actor.id,
            event_type="DOCUMENT_UPLOAD_COMPLETED",
            ip_address=ip_address,
            request_id=request_id,
            metadata={"size_bytes": info.file_size_bytes, "version": version_no},
        )
        db.commit()
        result = serialize_document(doc, duplicate_match=dup_exists)
        NotificationService().emit_application_event(
            db,
            settings=settings,
            tenant_id=tenant_id,
            event_type="DOCUMENT_UPLOADED",
            application_id=app_row.id,
            extra_vars={"document_label": doc.label or doc.document_type},
            event_key_suffix=f"{doc.id}-v{version_no}",
            request_id=request_id,
        )
        return result, False
    except Exception:
        if reserved:
            release_reserved_quota(db, tenant_id=tenant_id, byte_count=info.file_size_bytes)
            db.commit()
        raise
    finally:
        spool.close()


def get_document_strict(
    db: Session,
    *,
    tenant_id: str,
    document_id: str,
    actor: AuthUser,
    actor_role: str,
) -> ApplicationDocument:
    doc = db.execute(
        select(ApplicationDocument).where(
            ApplicationDocument.id == document_id,
            ApplicationDocument.tenant_id == tenant_id,
            ApplicationDocument.deleted_at.is_(None),
        )
    ).scalar_one_or_none()
    if doc is None:
        raise NotFoundError("Document not found.")
    _check_application_access(
        db,
        tenant_id=tenant_id,
        application_id=doc.application_id,
        actor=actor,
        actor_role=actor_role,
    )
    return doc


def authorize_document_download(
    db: Session,
    *,
    settings: Settings,
    tenant_id: str,
    document_id: str,
    actor: AuthUser,
    actor_role: str,
    ip_address: str | None,
    request_id: str | None,
) -> dict[str, Any]:
    doc = get_document_strict(
        db, tenant_id=tenant_id, document_id=document_id, actor=actor, actor_role=actor_role
    )
    if doc.scan_status == "INFECTED":
        record_document_audit(
            db,
            tenant_id=tenant_id,
            application_id=doc.application_id,
            document_id=doc.id,
            actor_user_id=actor.id,
            event_type="DOCUMENT_DOWNLOAD_BLOCKED_INFECTED",
            outcome="DENIED",
            ip_address=ip_address,
            request_id=request_id,
        )
        db.commit()
        raise AppError(
            "Document is blocked due to detected malware.",
            status_code=403,
            code="DOCUMENT_INFECTED",
        )
    if doc.scan_status != "CLEAN" or not doc.object_key:
        record_document_audit(
            db,
            tenant_id=tenant_id,
            application_id=doc.application_id,
            document_id=doc.id,
            actor_user_id=actor.id,
            event_type="DOCUMENT_DOWNLOAD_BLOCKED_UNSCANNED",
            outcome="DENIED",
            ip_address=ip_address,
            request_id=request_id,
            metadata={"scan_status": doc.scan_status},
        )
        db.commit()
        raise AppError(
            "Document is not available for download until security scanning completes cleanly.",
            status_code=403,
            code="DOCUMENT_NOT_CLEAN",
        )

    storage = TenantStorageService(settings)
    try:
        signed = storage.create_signed_download_descriptor(
            centre_id=tenant_id, storage_key=doc.object_key
        )
    except StorageNotConfiguredError as exc:
        raise AppError(str(exc), status_code=503, code="STORAGE_NOT_CONFIGURED") from exc

    record_document_audit(
        db,
        tenant_id=tenant_id,
        application_id=doc.application_id,
        document_id=doc.id,
        actor_user_id=actor.id,
        event_type="DOCUMENT_DOWNLOAD_AUTHORIZED",
        ip_address=ip_address,
        request_id=request_id,
        # Signed URL is intentionally NOT logged.
        metadata={"ttl_seconds": signed.ttl_seconds, "provider": signed.provider},
    )
    db.commit()
    return {
        "document_id": doc.id,
        "signed_url": signed.signed_url,
        "expires_at": signed.expires_at,
        "ttl_seconds": signed.ttl_seconds,
        "provider": signed.provider,
    }


def soft_delete_document(
    db: Session,
    *,
    tenant_id: str,
    document_id: str,
    actor: AuthUser,
    actor_role: str,
    ip_address: str | None,
    request_id: str | None,
) -> dict[str, Any]:
    doc = get_document_strict(
        db, tenant_id=tenant_id, document_id=document_id, actor=actor, actor_role=actor_role
    )
    now = _utcnow()
    doc.deleted_at = now
    doc.scan_status = "DELETED"
    doc.permanent_delete_pending = bool(doc.object_key)
    if doc.file_size_bytes > 0:
        release_used_quota(db, tenant_id=tenant_id, byte_count=doc.file_size_bytes)
    if doc.object_key:
        enqueue_job(
            db,
            tenant_id=tenant_id,
            job_type="DELETE_OBJECT",
            document_id=doc.id,
            idempotency_key=f"del:{doc.id}:{int(now.timestamp())}",
            payload={
                "keys": [
                    k
                    for k in (doc.object_key, doc.processed_object_key, doc.thumbnail_object_key)
                    if k
                ]
            },
        )
    record_document_audit(
        db,
        tenant_id=tenant_id,
        application_id=doc.application_id,
        document_id=doc.id,
        actor_user_id=actor.id,
        event_type="DOCUMENT_DELETED",
        ip_address=ip_address,
        request_id=request_id,
    )
    db.commit()
    return {"message": "Document marked deleted and queued for storage cleanup."}


# ==================== Tenant-Scoped Background Worker ====================
def process_document_job(
    db_manager: DatabaseManager,
    *,
    settings: Settings,
    job_id: str,
    tenant_id: str,
) -> str:
    """Execute one persisted document job inside strict tenant context with retry handling."""

    def _run(db: Session, safe_tid: str) -> str:
        job = db.execute(
            select(DocumentJob).where(DocumentJob.id == job_id, DocumentJob.tenant_id == safe_tid)
        ).scalar_one_or_none()
        if job is None or job.status == "COMPLETED":
            return "SKIPPED"
        job.status = "RUNNING"
        job.attempts += 1
        storage = TenantStorageService(settings)

        try:
            if job.job_type == "SCAN_DOCUMENT":
                doc = db.get(ApplicationDocument, job.document_id)
                if doc is None or not doc.object_key:
                    job.status = "COMPLETED"
                    job.completed_at = _utcnow()
                    return "SKIPPED"
                raw = storage.get_object_bytes(centre_id=safe_tid, object_key=doc.object_key)
                res = MalwareScanner(settings).scan_stream(io.BytesIO(raw))
                doc.scan_status = res.status
                doc.scan_result = res.detail
                doc.scan_completed_at = _utcnow()
                record_document_audit(
                    db,
                    tenant_id=safe_tid,
                    application_id=doc.application_id,
                    document_id=doc.id,
                    event_type=(
                        "MALWARE_SCAN_COMPLETED"
                        if res.status in {"CLEAN", "INFECTED"}
                        else "MALWARE_SCAN_FAILED"
                    ),
                    outcome="SUCCESS" if res.status == "CLEAN" else "FAILED",
                    metadata={"scan_status": res.status, "detail": res.detail},
                )
            elif job.job_type == "PROCESS_IMAGE":
                doc = db.get(ApplicationDocument, job.document_id)
                if (
                    doc is None
                    or not doc.object_key
                    or doc.detected_mime_type not in {"image/jpeg", "image/png"}
                ):
                    job.status = "COMPLETED"
                    job.completed_at = _utcnow()
                    return "SKIPPED"
                raw = storage.get_object_bytes(centre_id=safe_tid, object_key=doc.object_key)
                copies = process_image_copy(raw, doc.detected_mime_type)
                proc_key = build_versioned_object_key(
                    centre_id=safe_tid,
                    application_id=doc.application_id,
                    document_id=doc.id,
                    version_number=doc.version_number,
                    variant="proc",
                )
                thumb_key = build_versioned_object_key(
                    centre_id=safe_tid,
                    application_id=doc.application_id,
                    document_id=doc.id,
                    version_number=doc.version_number,
                    variant="thumb",
                )
                storage.put_object_stream(
                    centre_id=safe_tid,
                    object_key=proc_key,
                    stream=io.BytesIO(copies.processed_bytes),
                    content_type=copies.processed_mime,
                    content_length=len(copies.processed_bytes),
                )
                storage.put_object_stream(
                    centre_id=safe_tid,
                    object_key=thumb_key,
                    stream=io.BytesIO(copies.thumbnail_bytes),
                    content_type=copies.thumbnail_mime,
                    content_length=len(copies.thumbnail_bytes),
                )
                doc.processed_object_key = proc_key
                doc.thumbnail_object_key = thumb_key
            elif job.job_type == "DELETE_OBJECT":
                payload = json.loads(job.payload_json or "{}")
                for key in payload.get("keys", []):
                    if not storage.delete_object(centre_id=safe_tid, object_key=key):
                        raise RuntimeError("Storage delete failed; will retry.")
                doc = db.get(ApplicationDocument, job.document_id) if job.document_id else None
                if doc is not None:
                    doc.permanent_delete_pending = False
            elif job.job_type == "RECONCILE_ORPHANS":
                db_keys = set()
                rows = db.execute(
                    select(
                        ApplicationDocument.object_key,
                        ApplicationDocument.processed_object_key,
                        ApplicationDocument.thumbnail_object_key,
                    ).where(
                        ApplicationDocument.tenant_id == safe_tid,
                        ApplicationDocument.deleted_at.is_(None),
                    )
                ).all()
                for ok, pk, tk in rows:
                    for k in (ok, pk, tk):
                        if k:
                            db_keys.add(k)
                removed = 0
                for key in storage.list_keys_for_tenant(centre_id=safe_tid):
                    if key not in db_keys and storage.delete_object(
                        centre_id=safe_tid, object_key=key
                    ):
                        removed += 1
                record_document_audit(
                    db,
                    tenant_id=safe_tid,
                    event_type="ORPHAN_OBJECTS_RECONCILED",
                    metadata={"removed_count": removed},
                )
            job.status = "COMPLETED"
            job.completed_at = _utcnow()
            job.last_error = None
            return "COMPLETED"
        except Exception as exc:
            job.last_error = f"{type(exc).__name__}: {str(exc)[:300]}"
            job.status = "PENDING" if job.attempts < job.max_attempts else "FAILED"
            return job.status

    return run_in_tenant_context(db_manager, tenant_id=tenant_id, job=_run)
