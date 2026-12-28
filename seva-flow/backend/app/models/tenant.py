"""Phase 3 multi-tenant centre, membership, settings, audit, and business ORM models.

Every tenant-owned table enforces:
- mandatory `tenant_id` FK referencing `centres.id`
- composite `UniqueConstraint("tenant_id", "id")` so child tables can bind composite FKs
- composite FKs `(tenant_id, <fk>_id)` preventing cross-tenant references at the DB level
- tenant-leading composite indexes for scalable isolation queries
"""

from __future__ import annotations

from datetime import UTC, date, datetime

from sqlalchemy import (
    CheckConstraint,
    Date,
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

CENTRE_ROLES = ("CENTRE_OWNER", "CENTRE_MANAGER", "EMPLOYEE", "ACCOUNTANT")
CENTRE_STATUSES = ("pending", "active", "suspended", "deactivated")
VERIFICATION_STATUSES = ("unverified", "pending", "verified", "rejected")
SUBSCRIPTION_STATUSES = ("trial", "active", "past_due", "cancelled")


def _utcnow() -> datetime:
    return datetime.now(tz=UTC)


class Centre(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    """Independent E-Sevai centre tenant root."""

    __tablename__ = "centres"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'active', 'suspended', 'deactivated')",
            name="ck_centres_status",
        ),
        CheckConstraint(
            "verification_status IN ('unverified', 'pending', 'verified', 'rejected')",
            name="ck_centres_verification_status",
        ),
        CheckConstraint(
            "subscription_status IN ('trial', 'active', 'past_due', 'cancelled')",
            name="ck_centres_subscription_status",
        ),
        Index("ix_centres_owner_status", "owner_user_id", "status"),
        Index("ix_centres_status_created", "status", "created_at"),
    )

    centre_code: Mapped[str] = mapped_column(String(32), nullable=False, unique=True)
    centre_name: Mapped[str] = mapped_column(String(160), nullable=False)
    owner_user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("auth_users.id", ondelete="RESTRICT"), nullable=False
    )
    business_email: Mapped[str] = mapped_column(String(254), nullable=False)
    business_phone: Mapped[str] = mapped_column(String(20), nullable=False)
    address: Mapped[str] = mapped_column(String(400), nullable=False, default="")
    district: Mapped[str] = mapped_column(String(100), nullable=False, default="")
    state: Mapped[str] = mapped_column(String(100), nullable=False, default="")
    pincode: Mapped[str] = mapped_column(String(12), nullable=False, default="")
    status: Mapped[str] = mapped_column(
        String(24), nullable=False, default="pending", server_default="pending"
    )
    verification_status: Mapped[str] = mapped_column(
        String(24), nullable=False, default="unverified", server_default="unverified"
    )
    subscription_status: Mapped[str] = mapped_column(
        String(24), nullable=False, default="trial", server_default="trial"
    )
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    verified_by: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("auth_users.id", ondelete="SET NULL"), nullable=True
    )
    suspended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    suspension_reason: Mapped[str | None] = mapped_column(String(300), nullable=True)


class CentreMember(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    """Membership binding a user to a centre with an explicit tenant-scoped role."""

    __tablename__ = "centre_members"
    __table_args__ = (
        UniqueConstraint("tenant_id", "user_id", name="uq_centre_member_tenant_user"),
        CheckConstraint(
            "role_code IN ('CENTRE_OWNER', 'CENTRE_MANAGER', 'EMPLOYEE', 'ACCOUNTANT')",
            name="ck_centre_members_role",
        ),
        CheckConstraint(
            "status IN ('active', 'suspended', 'removed')",
            name="ck_centre_members_status",
        ),
        Index("ix_centre_members_user_status", "user_id", "status"),
        Index("ix_centre_members_tenant_status", "tenant_id", "status"),
    )

    tenant_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("centres.id", ondelete="CASCADE"), nullable=False
    )
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("auth_users.id", ondelete="CASCADE"), nullable=False
    )
    role_code: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(
        String(24), nullable=False, default="active", server_default="active"
    )
    invited_by: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("auth_users.id", ondelete="SET NULL"), nullable=True
    )
    joined_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, server_default=func.now()
    )
    suspended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    suspension_reason: Mapped[str | None] = mapped_column(String(300), nullable=True)
    removed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class CentreInvitation(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    """Single-use expiring invitation token (SHA-256 hash stored only)."""

    __tablename__ = "centre_invitations"
    __table_args__ = (
        CheckConstraint(
            "role_code IN ('CENTRE_MANAGER', 'EMPLOYEE', 'ACCOUNTANT')",
            name="ck_centre_invitations_role",
        ),
        CheckConstraint(
            "status IN ('pending', 'accepted', 'rejected', 'expired', 'revoked')",
            name="ck_centre_invitations_status",
        ),
        Index("ix_centre_invitations_tenant_status", "tenant_id", "status"),
        Index("ix_centre_invitations_email_status", "email", "status"),
    )

    tenant_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("centres.id", ondelete="CASCADE"), nullable=False
    )
    email: Mapped[str] = mapped_column(String(254), nullable=False)
    role_code: Mapped[str] = mapped_column(String(32), nullable=False)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    status: Mapped[str] = mapped_column(
        String(24), nullable=False, default="pending", server_default="pending"
    )
    invited_by: Mapped[str] = mapped_column(
        String(36), ForeignKey("auth_users.id", ondelete="RESTRICT"), nullable=False
    )
    accepted_by: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("auth_users.id", ondelete="SET NULL"), nullable=True
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    responded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class CentreSetting(Base, TimestampMixin):
    """Independent per-centre operational and numbering settings."""

    __tablename__ = "centre_settings"

    tenant_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("centres.id", ondelete="CASCADE"), primary_key=True
    )
    display_name: Mapped[str] = mapped_column(String(160), nullable=False)
    contact_email: Mapped[str] = mapped_column(String(254), nullable=False, default="")
    contact_phone: Mapped[str] = mapped_column(String(20), nullable=False, default="")
    address: Mapped[str] = mapped_column(String(400), nullable=False, default="")
    receipt_prefix: Mapped[str] = mapped_column(
        String(16), nullable=False, default="RCP", server_default="RCP"
    )
    application_prefix: Mapped[str] = mapped_column(
        String(16), nullable=False, default="APP", server_default="APP"
    )
    next_application_seq: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default="1"
    )
    next_receipt_seq: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default="1"
    )
    timezone: Mapped[str] = mapped_column(
        String(64), nullable=False, default="Asia/Kolkata", server_default="Asia/Kolkata"
    )
    notifications_json: Mapped[str] = mapped_column(
        Text, nullable=False, default="{}", server_default="{}"
    )
    operational_json: Mapped[str] = mapped_column(
        Text, nullable=False, default="{}", server_default="{}"
    )
    updated_by: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("auth_users.id", ondelete="SET NULL"), nullable=True
    )


class CentreSettingHistory(Base, UUIDPrimaryKeyMixin):
    """Immutable change history for centre settings."""

    __tablename__ = "centre_settings_history"
    __table_args__ = (Index("ix_centre_settings_hist_tenant_ts", "tenant_id", "created_at"),)

    tenant_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("centres.id", ondelete="CASCADE"), nullable=False
    )
    actor_user_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("auth_users.id", ondelete="SET NULL"), nullable=True
    )
    changed_fields_json: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, server_default=func.now()
    )


class CentreAuditLog(Base, UUIDPrimaryKeyMixin):
    """Append-only centre and platform authorization audit log."""

    __tablename__ = "centre_audit_logs"
    __table_args__ = (
        Index("ix_centre_audit_tenant_created", "tenant_id", "created_at"),
        Index("ix_centre_audit_event_created", "event_type", "created_at"),
    )

    tenant_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("centres.id", ondelete="SET NULL"), nullable=True
    )
    actor_user_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("auth_users.id", ondelete="SET NULL"), nullable=True
    )
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    resource_type: Mapped[str] = mapped_column(String(64), nullable=False)
    resource_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    ip_masked: Mapped[str | None] = mapped_column(String(64), nullable=True)
    request_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    metadata_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, server_default=func.now()
    )


# ==================== Tenant-Owned Business Tables ====================
class Applicant(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    __tablename__ = "applicants"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_applicants_tenant_id"),
        UniqueConstraint("tenant_id", "reference_code", name="uq_applicants_tenant_ref"),
        CheckConstraint("status IN ('active', 'deactivated')", name="ck_applicants_status"),
        Index("ix_applicants_tenant_created", "tenant_id", "created_at"),
        Index("ix_applicants_tenant_name", "tenant_id", "full_name"),
    )

    tenant_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("centres.id", ondelete="CASCADE"), nullable=False
    )
    reference_code: Mapped[str] = mapped_column(String(48), nullable=False)
    full_name: Mapped[str] = mapped_column(String(160), nullable=False)
    dob: Mapped[date | None] = mapped_column(Date, nullable=True)
    gender: Mapped[str | None] = mapped_column(String(16), nullable=True)
    phone: Mapped[str | None] = mapped_column(String(20), nullable=True)
    email: Mapped[str | None] = mapped_column(String(254), nullable=True)
    address: Mapped[str] = mapped_column(String(400), nullable=False, default="", server_default="")
    district: Mapped[str] = mapped_column(
        String(100), nullable=False, default="", server_default=""
    )
    state: Mapped[str] = mapped_column(String(100), nullable=False, default="", server_default="")
    pincode: Mapped[str] = mapped_column(String(12), nullable=False, default="", server_default="")
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="active", server_default="active"
    )
    created_by: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("auth_users.id", ondelete="SET NULL"), nullable=True
    )


class EmployeeRecord(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    __tablename__ = "employees"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_employees_tenant_id"),
        UniqueConstraint("tenant_id", "employee_code", name="uq_employees_tenant_code"),
        CheckConstraint("status IN ('active', 'inactive')", name="ck_employees_status"),
        Index("ix_employees_tenant_status", "tenant_id", "status"),
    )

    tenant_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("centres.id", ondelete="CASCADE"), nullable=False
    )
    user_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("auth_users.id", ondelete="SET NULL"), nullable=True
    )
    employee_code: Mapped[str] = mapped_column(String(40), nullable=False)
    full_name: Mapped[str] = mapped_column(String(160), nullable=False)
    designation: Mapped[str] = mapped_column(String(80), nullable=False, default="Operator")
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="active", server_default="active"
    )


class Application(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    __tablename__ = "applications"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_applications_tenant_id"),
        UniqueConstraint("tenant_id", "application_number", name="uq_applications_tenant_num"),
        ForeignKeyConstraint(
            ["tenant_id", "applicant_id"],
            ["applicants.tenant_id", "applicants.id"],
            ondelete="RESTRICT",
            name="fk_applications_applicant_same_tenant",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "assigned_employee_id"],
            ["employees.tenant_id", "employees.id"],
            ondelete="SET NULL",
            name="fk_applications_employee_same_tenant",
        ),
        CheckConstraint(
            "status IN ('DRAFT', 'SUBMITTED', 'UNDER_REVIEW', 'DOCUMENT_REQUIRED', "
            "'DOCUMENT_VERIFICATION', 'APPROVED', 'REJECTED', 'COMPLETED', 'CANCELLED', "
            "'draft', 'submitted', 'in_progress', 'completed', 'cancelled')",
            name="ck_applications_status",
        ),
        CheckConstraint(
            "priority IN ('LOW', 'NORMAL', 'HIGH', 'URGENT')",
            name="ck_applications_priority",
        ),
        CheckConstraint("amount_paise >= 0", name="ck_applications_amount_nonneg"),
        Index("ix_applications_tenant_status_created", "tenant_id", "status", "created_at"),
        Index("ix_applications_tenant_assigned_user", "tenant_id", "assigned_to_user_id"),
        Index("ix_applications_tenant_priority", "tenant_id", "priority"),
    )

    tenant_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("centres.id", ondelete="CASCADE"), nullable=False
    )
    applicant_id: Mapped[str] = mapped_column(String(36), nullable=False)
    assigned_employee_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    assigned_to_user_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("auth_users.id", ondelete="SET NULL"), nullable=True
    )
    service_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    service_category: Mapped[str] = mapped_column(
        String(100), nullable=False, default="General", server_default="General"
    )
    application_number: Mapped[str] = mapped_column(String(48), nullable=False)
    service_name: Mapped[str] = mapped_column(String(160), nullable=False)
    amount_paise: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    priority: Mapped[str] = mapped_column(
        String(16), nullable=False, default="NORMAL", server_default="NORMAL"
    )
    status: Mapped[str] = mapped_column(
        String(24), nullable=False, default="DRAFT", server_default="DRAFT"
    )
    notes_summary: Mapped[str] = mapped_column(
        String(400), nullable=False, default="", server_default=""
    )
    rejection_reason: Mapped[str | None] = mapped_column(String(500), nullable=True)
    document_request_reason: Mapped[str | None] = mapped_column(String(500), nullable=True)
    idempotency_key: Mapped[str | None] = mapped_column(String(80), nullable=True)
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    rejected_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_by: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("auth_users.id", ondelete="SET NULL"), nullable=True
    )


class Document(Base, UUIDPrimaryKeyMixin):
    __tablename__ = "documents"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_documents_tenant_id"),
        ForeignKeyConstraint(
            ["tenant_id", "application_id"],
            ["applications.tenant_id", "applications.id"],
            ondelete="CASCADE",
            name="fk_documents_application_same_tenant",
        ),
        CheckConstraint("size_bytes >= 0", name="ck_documents_size_nonneg"),
        Index("ix_documents_tenant_application", "tenant_id", "application_id"),
    )

    tenant_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("centres.id", ondelete="CASCADE"), nullable=False
    )
    application_id: Mapped[str] = mapped_column(String(36), nullable=False)
    storage_key: Mapped[str] = mapped_column(String(300), nullable=False, unique=True)
    original_filename: Mapped[str] = mapped_column(String(200), nullable=False)
    content_type: Mapped[str] = mapped_column(String(100), nullable=False)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    sha256_hex: Mapped[str] = mapped_column(String(64), nullable=False)
    uploaded_by: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("auth_users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, server_default=func.now()
    )


class Payment(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    __tablename__ = "payments"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_payments_tenant_id"),
        UniqueConstraint("tenant_id", "reference_no", name="uq_payments_tenant_ref"),
        ForeignKeyConstraint(
            ["tenant_id", "application_id"],
            ["applications.tenant_id", "applications.id"],
            ondelete="RESTRICT",
            name="fk_payments_application_same_tenant",
        ),
        CheckConstraint("amount_paise >= 0", name="ck_payments_amount_nonneg"),
        CheckConstraint(
            "status IN ('pending', 'completed', 'failed', 'refunded')",
            name="ck_payments_status",
        ),
        Index("ix_payments_tenant_created", "tenant_id", "created_at"),
    )

    tenant_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("centres.id", ondelete="CASCADE"), nullable=False
    )
    application_id: Mapped[str] = mapped_column(String(36), nullable=False)
    amount_paise: Mapped[int] = mapped_column(Integer, nullable=False)
    method: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(
        String(24), nullable=False, default="pending", server_default="pending"
    )
    reference_no: Mapped[str | None] = mapped_column(String(80), nullable=True)
    recorded_by: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("auth_users.id", ondelete="SET NULL"), nullable=True
    )


class Receipt(Base, UUIDPrimaryKeyMixin):
    __tablename__ = "receipts"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_receipts_tenant_id"),
        UniqueConstraint("tenant_id", "receipt_number", name="uq_receipts_tenant_num"),
        ForeignKeyConstraint(
            ["tenant_id", "payment_id"],
            ["payments.tenant_id", "payments.id"],
            ondelete="RESTRICT",
            name="fk_receipts_payment_same_tenant",
        ),
        Index("ix_receipts_tenant_issued", "tenant_id", "issued_at"),
    )

    tenant_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("centres.id", ondelete="CASCADE"), nullable=False
    )
    payment_id: Mapped[str] = mapped_column(String(36), nullable=False)
    receipt_number: Mapped[str] = mapped_column(String(48), nullable=False)
    issued_by: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("auth_users.id", ondelete="SET NULL"), nullable=True
    )
    issued_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, server_default=func.now()
    )


class Expense(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    __tablename__ = "expenses"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_expenses_tenant_id"),
        CheckConstraint("amount_paise >= 0", name="ck_expenses_amount_nonneg"),
        Index("ix_expenses_tenant_incurred", "tenant_id", "incurred_on"),
    )

    tenant_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("centres.id", ondelete="CASCADE"), nullable=False
    )
    category: Mapped[str] = mapped_column(String(64), nullable=False)
    description: Mapped[str] = mapped_column(String(300), nullable=False, default="")
    amount_paise: Mapped[int] = mapped_column(Integer, nullable=False)
    incurred_on: Mapped[date] = mapped_column(Date, nullable=False)
    recorded_by: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("auth_users.id", ondelete="SET NULL"), nullable=True
    )


class Report(Base, UUIDPrimaryKeyMixin):
    __tablename__ = "reports"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_reports_tenant_id"),
        Index("ix_reports_tenant_created", "tenant_id", "created_at"),
    )

    tenant_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("centres.id", ondelete="CASCADE"), nullable=False
    )
    report_type: Mapped[str] = mapped_column(String(48), nullable=False)
    period_start: Mapped[date] = mapped_column(Date, nullable=False)
    period_end: Mapped[date] = mapped_column(Date, nullable=False)
    summary_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    generated_by: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("auth_users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, server_default=func.now()
    )
