"""Phase 4 normalized service catalog, numbering, workflow, document, note & audit models."""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin


def _utcnow() -> datetime:
    return datetime.now(tz=UTC)


class ServiceCategory(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    __tablename__ = "service_categories"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_service_categories_tenant_id"),
        UniqueConstraint("tenant_id", "code", name="uq_service_categories_tenant_code"),
        Index("ix_service_categories_tenant_active", "tenant_id", "is_active"),
    )

    tenant_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("centres.id", ondelete="CASCADE"), nullable=False
    )
    code: Mapped[str] = mapped_column(String(40), nullable=False)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    description: Mapped[str] = mapped_column(String(300), nullable=False, default="")
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )


class ServiceDefinition(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    __tablename__ = "service_definitions"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_service_definitions_tenant_id"),
        UniqueConstraint("tenant_id", "code", name="uq_service_definitions_tenant_code"),
        ForeignKeyConstraint(
            ["tenant_id", "category_id"],
            ["service_categories.tenant_id", "service_categories.id"],
            ondelete="RESTRICT",
            name="fk_service_def_category_same_tenant",
        ),
        CheckConstraint("default_fee_paise >= 0", name="ck_service_def_fee_nonneg"),
        Index("ix_service_definitions_tenant_active", "tenant_id", "is_active"),
    )

    tenant_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("centres.id", ondelete="CASCADE"), nullable=False
    )
    category_id: Mapped[str] = mapped_column(String(36), nullable=False)
    code: Mapped[str] = mapped_column(String(48), nullable=False)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    description: Mapped[str] = mapped_column(String(400), nullable=False, default="")
    default_fee_paise: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    require_distinct_approver: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )


class ServiceDocumentRequirement(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    __tablename__ = "service_document_requirements"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_svc_doc_req_tenant_id"),
        UniqueConstraint("tenant_id", "service_id", "document_type", name="uq_svc_doc_req_type"),
        ForeignKeyConstraint(
            ["tenant_id", "service_id"],
            ["service_definitions.tenant_id", "service_definitions.id"],
            ondelete="CASCADE",
            name="fk_svc_doc_req_service_same_tenant",
        ),
    )

    tenant_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("centres.id", ondelete="CASCADE"), nullable=False
    )
    service_id: Mapped[str] = mapped_column(String(36), nullable=False)
    document_type: Mapped[str] = mapped_column(String(64), nullable=False)
    label: Mapped[str] = mapped_column(String(160), nullable=False)
    is_mandatory: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")


class ApplicationNumberSequence(Base):
    """Concurrency-safe per-tenant yearly sequence for human-readable application numbers."""

    __tablename__ = "application_number_sequences"

    tenant_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("centres.id", ondelete="CASCADE"), primary_key=True
    )
    year: Mapped[int] = mapped_column(Integer, primary_key=True)
    prefix: Mapped[str] = mapped_column(String(16), nullable=False, default="SF")
    last_number: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, server_default=func.now()
    )


class ApplicationAssignment(Base, UUIDPrimaryKeyMixin):
    __tablename__ = "application_assignments"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "application_id"],
            ["applications.tenant_id", "applications.id"],
            ondelete="CASCADE",
            name="fk_app_assign_application_same_tenant",
        ),
        Index("ix_app_assignments_tenant_app", "tenant_id", "application_id", "assigned_at"),
    )

    tenant_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("centres.id", ondelete="CASCADE"), nullable=False
    )
    application_id: Mapped[str] = mapped_column(String(36), nullable=False)
    assigned_to_user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("auth_users.id", ondelete="RESTRICT"), nullable=False
    )
    previous_user_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("auth_users.id", ondelete="SET NULL"), nullable=True
    )
    assigned_by_user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("auth_users.id", ondelete="RESTRICT"), nullable=False
    )
    reason: Mapped[str] = mapped_column(String(300), nullable=False, default="")
    assigned_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, server_default=func.now()
    )


class ApplicationStatusHistory(Base, UUIDPrimaryKeyMixin):
    """Append-only lifecycle transition log."""

    __tablename__ = "application_status_history"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "application_id"],
            ["applications.tenant_id", "applications.id"],
            ondelete="CASCADE",
            name="fk_app_status_hist_application_same_tenant",
        ),
        Index("ix_app_status_hist_tenant_app", "tenant_id", "application_id", "created_at"),
    )

    tenant_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("centres.id", ondelete="CASCADE"), nullable=False
    )
    application_id: Mapped[str] = mapped_column(String(36), nullable=False)
    from_status: Mapped[str | None] = mapped_column(String(32), nullable=True)
    to_status: Mapped[str] = mapped_column(String(32), nullable=False)
    changed_by_user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("auth_users.id", ondelete="RESTRICT"), nullable=False
    )
    reason: Mapped[str] = mapped_column(String(500), nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, server_default=func.now()
    )


class ApplicationDocument(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    """Document requirement metadata, private R2 object tracking, scan state & versioning."""

    __tablename__ = "application_documents"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_app_documents_tenant_id"),
        ForeignKeyConstraint(
            ["tenant_id", "application_id"],
            ["applications.tenant_id", "applications.id"],
            ondelete="CASCADE",
            name="fk_app_docs_application_same_tenant",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "requirement_id"],
            ["service_document_requirements.tenant_id", "service_document_requirements.id"],
            ondelete="SET NULL",
            name="fk_app_docs_req_same_tenant",
        ),
        CheckConstraint(
            "status IN ('MISSING', 'PENDING_REVIEW', 'VERIFIED', 'REJECTED')",
            name="ck_app_documents_status",
        ),
        CheckConstraint(
            "scan_status IN ('PENDING_UPLOAD', 'QUARANTINED', 'PENDING_SCAN', "
            "'CLEAN', 'INFECTED', 'SCAN_FAILED', 'REJECTED', 'DELETED')",
            name="ck_app_documents_scan_status",
        ),
        CheckConstraint("file_size_bytes >= 0", name="ck_app_documents_size_nonneg"),
        CheckConstraint("version_number >= 1", name="ck_app_documents_version_pos"),
        Index("ix_app_documents_tenant_app", "tenant_id", "application_id"),
        Index("ix_app_documents_tenant_checksum", "tenant_id", "checksum_sha256"),
        Index("ix_app_documents_tenant_scan_status", "tenant_id", "scan_status"),
    )

    tenant_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("centres.id", ondelete="CASCADE"), nullable=False
    )
    application_id: Mapped[str] = mapped_column(String(36), nullable=False)
    requirement_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    uploaded_by: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("auth_users.id", ondelete="SET NULL"), nullable=True
    )
    document_type: Mapped[str] = mapped_column(String(64), nullable=False)
    label: Mapped[str] = mapped_column(String(160), nullable=False)
    is_mandatory: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )
    status: Mapped[str] = mapped_column(
        String(24), nullable=False, default="MISSING", server_default="MISSING"
    )
    rejection_reason: Mapped[str | None] = mapped_column(String(400), nullable=True)
    verified_by_user_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("auth_users.id", ondelete="SET NULL"), nullable=True
    )
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Legacy alias kept nullable; canonical R2 object key lives in `object_key`.
    storage_key: Mapped[str | None] = mapped_column(String(300), nullable=True)
    original_filename: Mapped[str | None] = mapped_column(String(200), nullable=True)
    object_key: Mapped[str | None] = mapped_column(String(360), nullable=True, unique=True)
    processed_object_key: Mapped[str | None] = mapped_column(String(360), nullable=True)
    thumbnail_object_key: Mapped[str | None] = mapped_column(String(360), nullable=True)
    detected_mime_type: Mapped[str | None] = mapped_column(String(100), nullable=True)
    file_size_bytes: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default="0"
    )
    checksum_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    document_category: Mapped[str] = mapped_column(
        String(64), nullable=False, default="SUPPORTING", server_default="SUPPORTING"
    )
    scan_status: Mapped[str] = mapped_column(
        String(24), nullable=False, default="PENDING_UPLOAD", server_default="PENDING_UPLOAD"
    )
    scan_result: Mapped[str | None] = mapped_column(String(300), nullable=True)
    scan_completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    version_number: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default="1"
    )
    idempotency_key: Mapped[str | None] = mapped_column(String(80), nullable=True)
    retention_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    permanent_delete_pending: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    delete_attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )


class ApplicationNote(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    """Separate INTERNAL staff notes vs APPLICANT-visible notes."""

    __tablename__ = "application_notes"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "application_id"],
            ["applications.tenant_id", "applications.id"],
            ondelete="CASCADE",
            name="fk_app_notes_application_same_tenant",
        ),
        CheckConstraint("visibility IN ('INTERNAL', 'APPLICANT')", name="ck_app_notes_visibility"),
        Index("ix_app_notes_tenant_app_vis", "tenant_id", "application_id", "visibility"),
    )

    tenant_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("centres.id", ondelete="CASCADE"), nullable=False
    )
    application_id: Mapped[str] = mapped_column(String(36), nullable=False)
    author_user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("auth_users.id", ondelete="RESTRICT"), nullable=False
    )
    visibility: Mapped[str] = mapped_column(String(16), nullable=False, default="INTERNAL")
    content: Mapped[str] = mapped_column(Text, nullable=False)
    edited_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ApplicationAuditLog(Base, UUIDPrimaryKeyMixin):
    """Append-only application timeline & security audit log."""

    __tablename__ = "application_audit_logs"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "application_id"],
            ["applications.tenant_id", "applications.id"],
            ondelete="CASCADE",
            name="fk_app_audit_application_same_tenant",
        ),
        Index("ix_app_audit_tenant_app_ts", "tenant_id", "application_id", "created_at"),
        Index("ix_app_audit_event_ts", "event_type", "created_at"),
    )

    tenant_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("centres.id", ondelete="CASCADE"), nullable=False
    )
    application_id: Mapped[str] = mapped_column(String(36), nullable=False)
    actor_user_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("auth_users.id", ondelete="SET NULL"), nullable=True
    )
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    previous_value_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    new_value_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    reason: Mapped[str | None] = mapped_column(String(500), nullable=True)
    ip_masked: Mapped[str | None] = mapped_column(String(64), nullable=True)
    request_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, server_default=func.now()
    )


class CentreStorageQuota(Base):
    """Per-centre storage quota & reservation counters preventing concurrent bypass."""

    __tablename__ = "centre_storage_quotas"
    __table_args__ = (
        CheckConstraint("max_storage_bytes >= 0", name="ck_quota_max_nonneg"),
        CheckConstraint("used_storage_bytes >= 0", name="ck_quota_used_nonneg"),
        CheckConstraint("reserved_storage_bytes >= 0", name="ck_quota_reserved_nonneg"),
        CheckConstraint("document_count >= 0", name="ck_quota_doc_count_nonneg"),
        CheckConstraint("total_uploaded_files >= 0", name="ck_quota_total_files_nonneg"),
    )

    tenant_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("centres.id", ondelete="CASCADE"), primary_key=True
    )
    max_storage_bytes: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=524_288_000, server_default="524288000"
    )
    used_storage_bytes: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default="0"
    )
    reserved_storage_bytes: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default="0"
    )
    document_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    total_uploaded_files: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    default_retention_days: Mapped[int] = mapped_column(
        Integer, nullable=False, default=2555, server_default="2555"
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, server_default=func.now()
    )


class DocumentAuditLog(Base, UUIDPrimaryKeyMixin):
    """Append-only document security audit log (never stores bytes, secrets, or signed URLs)."""

    __tablename__ = "document_audit_logs"
    __table_args__ = (
        Index("ix_doc_audit_tenant_ts", "tenant_id", "created_at"),
        Index("ix_doc_audit_doc_ts", "document_id", "created_at"),
    )

    tenant_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("centres.id", ondelete="CASCADE"), nullable=False
    )
    application_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    document_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    actor_user_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("auth_users.id", ondelete="SET NULL"), nullable=True
    )
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    outcome: Mapped[str] = mapped_column(
        String(24), nullable=False, default="SUCCESS", server_default="SUCCESS"
    )
    ip_masked: Mapped[str | None] = mapped_column(String(64), nullable=True)
    request_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    metadata_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, server_default=func.now()
    )


class DocumentJob(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    """Persistent DB-backed background task queue carrying trusted tenant_id."""

    __tablename__ = "document_jobs"
    __table_args__ = (
        UniqueConstraint("idempotency_key", name="uq_doc_jobs_idempotency"),
        CheckConstraint(
            "job_type IN ('SCAN_DOCUMENT', 'PROCESS_IMAGE', 'DELETE_OBJECT', 'RECONCILE_ORPHANS')",
            name="ck_doc_jobs_type",
        ),
        CheckConstraint(
            "status IN ('PENDING', 'RUNNING', 'COMPLETED', 'FAILED')",
            name="ck_doc_jobs_status",
        ),
        Index("ix_doc_jobs_tenant_status", "tenant_id", "status", "created_at"),
    )

    tenant_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("centres.id", ondelete="CASCADE"), nullable=False
    )
    document_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    job_type: Mapped[str] = mapped_column(String(40), nullable=False)
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="PENDING", server_default="PENDING"
    )
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    max_attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, default=3, server_default="3"
    )
    idempotency_key: Mapped[str] = mapped_column(String(120), nullable=False)
    payload_json: Mapped[str] = mapped_column(
        Text, nullable=False, default="{}", server_default="{}"
    )
    last_error: Mapped[str | None] = mapped_column(String(400), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
