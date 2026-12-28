"""Phase 9 analytics report metadata, schedules, jobs, rule-based insights & access audit."""

from __future__ import annotations

from datetime import UTC, date, datetime

from sqlalchemy import (
    Boolean,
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


def _utcnow() -> datetime:
    return datetime.now(tz=UTC)


class GeneratedReportMetadata(Base, UUIDPrimaryKeyMixin):
    """Metadata for generated PDF/CSV/XLSX reports (no duplicated operational rows)."""

    __tablename__ = "generated_report_metadata"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_gen_rep_tenant_id"),
        CheckConstraint("export_format IN ('PDF', 'CSV', 'XLSX')", name="ck_gen_rep_fmt"),
        Index("ix_gen_rep_tenant_created", "tenant_id", "created_at"),
    )

    tenant_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("centres.id", ondelete="CASCADE"), nullable=False
    )
    report_type: Mapped[str] = mapped_column(String(48), nullable=False)
    export_format: Mapped[str] = mapped_column(String(8), nullable=False)
    date_from: Mapped[date] = mapped_column(Date, nullable=False)
    date_to: Mapped[date] = mapped_column(Date, nullable=False)
    object_key: Mapped[str | None] = mapped_column(String(512), nullable=True, unique=True)
    sha256_checksum: Mapped[str] = mapped_column(String(64), nullable=False)
    row_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    byte_size: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    generated_by: Mapped[str] = mapped_column(
        String(36), ForeignKey("auth_users.id", ondelete="RESTRICT"), nullable=False
    )
    retention_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, server_default=func.now()
    )


class ScheduledReport(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    """Centre-specific recurring report schedule (deduplicated per type/format/cadence)."""

    __tablename__ = "scheduled_reports"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_sched_rep_tenant_id"),
        UniqueConstraint(
            "tenant_id", "report_type", "export_format", "cadence", name="uq_sched_rep_unique"
        ),
        CheckConstraint("export_format IN ('PDF', 'CSV', 'XLSX')", name="ck_sched_rep_fmt"),
        CheckConstraint("cadence IN ('DAILY', 'WEEKLY', 'MONTHLY')", name="ck_sched_rep_cad"),
    )

    tenant_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("centres.id", ondelete="CASCADE"), nullable=False
    )
    report_type: Mapped[str] = mapped_column(String(48), nullable=False)
    export_format: Mapped[str] = mapped_column(String(8), nullable=False)
    cadence: Mapped[str] = mapped_column(String(16), nullable=False)
    recipients_json: Mapped[str] = mapped_column(
        Text, nullable=False, default="[]", server_default="[]"
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    next_run_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_by: Mapped[str] = mapped_column(
        String(36), ForeignKey("auth_users.id", ondelete="RESTRICT"), nullable=False
    )


class ReportGenerationJob(Base, UUIDPrimaryKeyMixin):
    __tablename__ = "report_generation_jobs"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "schedule_id"],
            ["scheduled_reports.tenant_id", "scheduled_reports.id"],
            ondelete="SET NULL",
            name="fk_rep_job_sched_same_tenant",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "report_id"],
            ["generated_report_metadata.tenant_id", "generated_report_metadata.id"],
            ondelete="SET NULL",
            name="fk_rep_job_rep_same_tenant",
        ),
        CheckConstraint(
            "status IN ('QUEUED', 'PROCESSING', 'COMPLETED', 'FAILED')", name="ck_rep_job_status"
        ),
    )

    tenant_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("centres.id", ondelete="CASCADE"), nullable=False
    )
    schedule_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    report_type: Mapped[str] = mapped_column(String(48), nullable=False)
    export_format: Mapped[str] = mapped_column(String(8), nullable=False)
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="QUEUED", server_default="QUEUED"
    )
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    report_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    error_message: Mapped[str | None] = mapped_column(String(300), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, server_default=func.now()
    )
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class BusinessInsightRecord(Base, UUIDPrimaryKeyMixin):
    """Rule-based factual insight snapshot computed strictly from real DB records."""

    __tablename__ = "business_insight_records"
    __table_args__ = (
        CheckConstraint("severity IN ('INFO', 'WARNING')", name="ck_insight_sev"),
        Index("ix_insight_tenant_ts", "tenant_id", "generated_at"),
    )

    tenant_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("centres.id", ondelete="CASCADE"), nullable=False
    )
    insight_code: Mapped[str] = mapped_column(String(64), nullable=False)
    severity: Mapped[str] = mapped_column(String(16), nullable=False, default="INFO")
    title: Mapped[str] = mapped_column(String(160), nullable=False)
    detail: Mapped[str] = mapped_column(String(400), nullable=False)
    metric_current: Mapped[str] = mapped_column(String(48), nullable=False)
    metric_previous: Mapped[str] = mapped_column(String(48), nullable=False)
    comparison_period: Mapped[str] = mapped_column(String(80), nullable=False)
    generated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, server_default=func.now()
    )


class ReportAccessAuditLog(Base, UUIDPrimaryKeyMixin):
    """Append-only audit trail for analytics queries, report exports & downloads."""

    __tablename__ = "report_access_audit_logs"
    __table_args__ = (
        Index("ix_rep_audit_tenant_ts", "tenant_id", "created_at"),
        Index("ix_rep_audit_event_ts", "event_type", "created_at"),
    )

    tenant_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("centres.id", ondelete="CASCADE"), nullable=False
    )
    actor_user_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("auth_users.id", ondelete="SET NULL"), nullable=True
    )
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    resource_type: Mapped[str] = mapped_column(String(48), nullable=False)
    resource_id: Mapped[str | None] = mapped_column(String(120), nullable=True)
    ip_masked: Mapped[str | None] = mapped_column(String(64), nullable=True)
    request_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    metadata_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, server_default=func.now()
    )
