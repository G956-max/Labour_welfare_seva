"""Phase 7 notifications, preferences, consents, templates, queue, deliveries & audit models."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin


def _utcnow() -> datetime:
    return datetime.now(tz=UTC)


class Notification(Base, UUIDPrimaryKeyMixin):
    """Per-user, tenant-isolated in-app notification inbox record."""

    __tablename__ = "notifications"
    __table_args__ = (
        CheckConstraint(
            "category IN ('APPLICATION', 'PAYMENT', 'DOCUMENT', 'SYSTEM', 'SECURITY')",
            name="ck_notif_category",
        ),
        CheckConstraint("language IN ('en', 'ta')", name="ck_notif_language"),
        Index("ix_notif_tenant_user_created", "tenant_id", "user_id", "created_at"),
        Index("ix_notif_tenant_user_read", "tenant_id", "user_id", "is_read"),
        Index(
            "uq_notif_tenant_idempotency",
            "tenant_id",
            "idempotency_key",
            unique=True,
        ),
    )

    tenant_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("centres.id", ondelete="CASCADE"), nullable=False
    )
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("auth_users.id", ondelete="CASCADE"), nullable=False
    )
    category: Mapped[str] = mapped_column(String(24), nullable=False)
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    title: Mapped[str] = mapped_column(String(180), nullable=False)
    body: Mapped[str] = mapped_column(String(600), nullable=False)
    language: Mapped[str] = mapped_column(
        String(8), nullable=False, default="en", server_default="en"
    )
    reference_type: Mapped[str | None] = mapped_column(String(48), nullable=True)
    reference_id: Mapped[str | None] = mapped_column(String(80), nullable=True)
    is_read: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    idempotency_key: Mapped[str | None] = mapped_column(String(120), nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, server_default=func.now()
    )


class NotificationPreference(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    """Per-user communication preferences scoped to a centre."""

    __tablename__ = "notification_preferences"
    __table_args__ = (
        UniqueConstraint("tenant_id", "user_id", name="uq_notif_pref_tenant_user"),
        CheckConstraint("language IN ('en', 'ta')", name="ck_notif_pref_language"),
    )

    tenant_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("centres.id", ondelete="CASCADE"), nullable=False
    )
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("auth_users.id", ondelete="CASCADE"), nullable=False
    )
    in_app_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )
    email_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )
    sms_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    whatsapp_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    language: Mapped[str] = mapped_column(
        String(8), nullable=False, default="en", server_default="en"
    )
    category_application: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )
    category_payment: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )
    category_document: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )
    category_system: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )
    category_security: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )


class NotificationConsent(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    """Explicit opt-in / opt-out consent tracking for email, SMS, and WhatsApp."""

    __tablename__ = "notification_consents"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "subject_type",
            "subject_id",
            "channel",
            name="uq_notif_consent_subject_channel",
        ),
        CheckConstraint("subject_type IN ('APPLICANT', 'USER')", name="ck_notif_consent_subj"),
        CheckConstraint("channel IN ('EMAIL', 'SMS', 'WHATSAPP')", name="ck_notif_consent_ch"),
        CheckConstraint("status IN ('OPTED_IN', 'OPTED_OUT')", name="ck_notif_consent_status"),
        Index("ix_notif_consent_tenant_subject", "tenant_id", "subject_type", "subject_id"),
    )

    tenant_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("centres.id", ondelete="CASCADE"), nullable=False
    )
    subject_type: Mapped[str] = mapped_column(String(16), nullable=False)
    subject_id: Mapped[str] = mapped_column(String(36), nullable=False)
    channel: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    consent_source: Mapped[str] = mapped_column(String(64), nullable=False, default="IN_CENTRE")
    consent_timestamp: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    opt_out_timestamp: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    updated_by_user_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("auth_users.id", ondelete="SET NULL"), nullable=True
    )


class NotificationTemplate(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    """Versioned platform-default (tenant_id NULL) or centre-scoped notification templates."""

    __tablename__ = "notification_templates"
    __table_args__ = (
        CheckConstraint(
            "channel IN ('IN_APP', 'EMAIL', 'SMS', 'WHATSAPP')", name="ck_notif_tpl_ch"
        ),
        CheckConstraint("language IN ('en', 'ta')", name="ck_notif_tpl_lang"),
        CheckConstraint("version >= 1", name="ck_notif_tpl_ver"),
        Index(
            "ix_notif_tpl_lookup",
            "tenant_id",
            "event_type",
            "channel",
            "language",
            "is_active",
        ),
    )

    tenant_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("centres.id", ondelete="CASCADE"), nullable=True
    )
    template_name: Mapped[str] = mapped_column(String(120), nullable=False)
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    channel: Mapped[str] = mapped_column(String(16), nullable=False)
    language: Mapped[str] = mapped_column(String(8), nullable=False, default="en")
    subject: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    body: Mapped[str] = mapped_column(Text, nullable=False)
    provider_template_id: Mapped[str | None] = mapped_column(String(120), nullable=True)
    provider_template_locked: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )
    created_by: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("auth_users.id", ondelete="SET NULL"), nullable=True
    )


class NotificationJob(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    """Persistent DB-backed notification dispatch queue with retry & dead-letter tracking."""

    __tablename__ = "notification_jobs"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_notif_job_tenant_id"),
        Index("uq_notif_job_tenant_idem", "tenant_id", "idempotency_key", unique=True),
        Index("ix_notif_job_tenant_status_run", "tenant_id", "status", "next_run_at"),
        CheckConstraint(
            "channel IN ('IN_APP', 'EMAIL', 'SMS', 'WHATSAPP')", name="ck_notif_job_ch"
        ),
        CheckConstraint("recipient_type IN ('USER', 'APPLICANT')", name="ck_notif_job_rcpt_type"),
        CheckConstraint("language IN ('en', 'ta')", name="ck_notif_job_lang"),
        CheckConstraint(
            "status IN ('QUEUED', 'PROCESSING', 'SENT', 'DELIVERED', 'FAILED', "
            "'RETRY_PENDING', 'DEAD_LETTER', 'CANCELLED', 'UNKNOWN')",
            name="ck_notif_job_status",
        ),
    )

    tenant_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("centres.id", ondelete="CASCADE"), nullable=False
    )
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    channel: Mapped[str] = mapped_column(String(16), nullable=False)
    recipient_type: Mapped[str] = mapped_column(String(16), nullable=False)
    recipient_user_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("auth_users.id", ondelete="SET NULL"), nullable=True
    )
    recipient_applicant_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("applicants.id", ondelete="SET NULL"), nullable=True
    )
    recipient_destination_masked: Mapped[str] = mapped_column(
        String(120), nullable=False, default=""
    )
    language: Mapped[str] = mapped_column(String(8), nullable=False, default="en")
    template_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("notification_templates.id", ondelete="SET NULL"), nullable=True
    )
    provider_template_id: Mapped[str | None] = mapped_column(String(120), nullable=True)
    rendered_subject: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    rendered_body: Mapped[str] = mapped_column(Text, nullable=False)
    variables_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    reference_type: Mapped[str | None] = mapped_column(String(48), nullable=True)
    reference_id: Mapped[str | None] = mapped_column(String(80), nullable=True)
    idempotency_key: Mapped[str] = mapped_column(String(140), nullable=False)
    status: Mapped[str] = mapped_column(
        String(24), nullable=False, default="QUEUED", server_default="QUEUED"
    )
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    max_attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, default=4, server_default="4"
    )
    next_run_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, server_default=func.now()
    )
    last_error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    last_error_message: Mapped[str | None] = mapped_column(String(300), nullable=True)
    provider_name: Mapped[str] = mapped_column(
        String(32), nullable=False, default="NONE", server_default="NONE"
    )
    provider_message_id: Mapped[str | None] = mapped_column(String(160), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class NotificationDelivery(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    """Delivery ledger separating provider acceptance (SENT) from confirmed DELIVERED."""

    __tablename__ = "notification_deliveries"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "job_id"],
            ["notification_jobs.tenant_id", "notification_jobs.id"],
            ondelete="CASCADE",
            name="fk_notif_deliv_job_same_tenant",
        ),
        CheckConstraint(
            "channel IN ('IN_APP', 'EMAIL', 'SMS', 'WHATSAPP')", name="ck_notif_deliv_ch"
        ),
        CheckConstraint("language IN ('en', 'ta')", name="ck_notif_deliv_lang"),
        CheckConstraint(
            "status IN ('QUEUED', 'PROCESSING', 'SENT', 'DELIVERED', 'FAILED', "
            "'RETRY_PENDING', 'DEAD_LETTER', 'CANCELLED', 'UNKNOWN')",
            name="ck_notif_deliv_status",
        ),
        Index("ix_notif_deliv_tenant_ts", "tenant_id", "created_at"),
        Index("ix_notif_deliv_tenant_status", "tenant_id", "status"),
        Index("ix_notif_deliv_provider_msg", "provider_name", "provider_message_id"),
    )

    tenant_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("centres.id", ondelete="CASCADE"), nullable=False
    )
    job_id: Mapped[str] = mapped_column(String(36), nullable=False)
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    channel: Mapped[str] = mapped_column(String(16), nullable=False)
    language: Mapped[str] = mapped_column(String(8), nullable=False, default="en")
    provider_name: Mapped[str] = mapped_column(String(32), nullable=False)
    provider_message_id: Mapped[str | None] = mapped_column(String(160), nullable=True)
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    http_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_detail: Mapped[str | None] = mapped_column(String(300), nullable=True)
    estimated_cost_inr: Mapped[Decimal] = mapped_column(
        Numeric(10, 4), nullable=False, default=Decimal("0.0000"), server_default="0.0000"
    )
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    failed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class CentreNotificationQuota(Base):
    """Per-centre monthly messaging quota and estimated cost counter."""

    __tablename__ = "centre_notification_quotas"
    __table_args__ = (
        CheckConstraint("monthly_limit >= 0", name="ck_notif_quota_limit"),
        CheckConstraint("used_count >= 0", name="ck_notif_quota_used"),
    )

    tenant_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("centres.id", ondelete="CASCADE"), primary_key=True
    )
    monthly_limit: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1000, server_default="1000"
    )
    current_period: Mapped[str] = mapped_column(String(7), nullable=False)
    used_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    email_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    sms_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    whatsapp_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    in_app_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    alert_threshold_pct: Mapped[int] = mapped_column(
        Integer, nullable=False, default=80, server_default="80"
    )
    estimated_cost_inr: Mapped[Decimal] = mapped_column(
        Numeric(12, 4), nullable=False, default=Decimal("0.0000"), server_default="0.0000"
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_utcnow,
        onupdate=_utcnow,
        server_default=func.now(),
    )


class NotificationWebhookEvent(Base, UUIDPrimaryKeyMixin):
    """Deduplicated webhook reception log for email/SMS/WhatsApp delivery callbacks."""

    __tablename__ = "notification_webhook_events"
    __table_args__ = (
        UniqueConstraint("provider", "provider_event_id", name="uq_notif_wh_provider_event"),
    )

    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    provider_event_id: Mapped[str] = mapped_column(String(160), nullable=False)
    event_timestamp: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    signature_valid: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    processed: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    outcome: Mapped[str] = mapped_column(
        String(48), nullable=False, default="RECEIVED", server_default="RECEIVED"
    )
    payload_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, server_default=func.now()
    )


class NotificationAuditLog(Base, UUIDPrimaryKeyMixin):
    """Append-only notification security, consent, template, quota & webhook audit trail."""

    __tablename__ = "notification_audit_logs"
    __table_args__ = (
        Index("ix_notif_audit_tenant_ts", "tenant_id", "created_at"),
        Index("ix_notif_audit_event_ts", "event_type", "created_at"),
    )

    tenant_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("centres.id", ondelete="SET NULL"), nullable=True
    )
    actor_user_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("auth_users.id", ondelete="SET NULL"), nullable=True
    )
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    resource_type: Mapped[str] = mapped_column(String(48), nullable=False)
    resource_id: Mapped[str | None] = mapped_column(String(120), nullable=True)
    outcome: Mapped[str] = mapped_column(
        String(24), nullable=False, default="SUCCESS", server_default="SUCCESS"
    )
    ip_masked: Mapped[str | None] = mapped_column(String(64), nullable=True)
    request_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    metadata_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, server_default=func.now()
    )
