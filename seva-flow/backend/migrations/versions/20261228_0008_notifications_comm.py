"""Phase 7 notifications, consents, templates, queue, deliveries, quotas & RLS policies.

Revision ID: 0008_notifications_comm
Revises: 0007_financial_management
Create Date: 2026-12-28 11:05:00+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0008_notifications_comm"
down_revision: str | Sequence[str] | None = "0007_financial_management"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TENANT_CRUD_TABLES = (
    "notifications",
    "notification_preferences",
    "notification_consents",
    "notification_jobs",
    "notification_deliveries",
    "centre_notification_quotas",
)


def _apply_postgres_rls() -> None:
    expr = "tenant_id = NULLIF(current_setting('app.current_tenant_id', true), '')"
    for table in _TENANT_CRUD_TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(f"CREATE POLICY {table}_select_policy ON {table} FOR SELECT USING ({expr})")
        op.execute(f"CREATE POLICY {table}_insert_policy ON {table} FOR INSERT WITH CHECK ({expr})")
        op.execute(
            f"CREATE POLICY {table}_update_policy ON {table} "
            f"FOR UPDATE USING ({expr}) WITH CHECK ({expr})"
        )
        op.execute(f"CREATE POLICY {table}_delete_policy ON {table} FOR DELETE USING ({expr})")

    # Platform defaults (tenant_id IS NULL) are readable by all, writable only by platform admin.
    op.execute("ALTER TABLE notification_templates ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE notification_templates FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY notification_templates_select_policy ON notification_templates "
        f"FOR SELECT USING (tenant_id IS NULL OR {expr})"
    )
    op.execute(
        "CREATE POLICY notification_templates_insert_policy ON notification_templates "
        f"FOR INSERT WITH CHECK ({expr})"
    )
    op.execute(
        "CREATE POLICY notification_templates_update_policy ON notification_templates "
        f"FOR UPDATE USING ({expr}) WITH CHECK ({expr})"
    )
    op.execute(
        "CREATE POLICY notification_templates_delete_policy ON notification_templates "
        f"FOR DELETE USING ({expr})"
    )

    # Append-only audit log (allow NULL tenant_id inserts for rejected unattributed webhooks).
    admin_expr = "current_setting('app.is_platform_admin', true) = 'true'"
    op.execute("ALTER TABLE notification_audit_logs ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE notification_audit_logs FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY notification_audit_logs_select_policy ON notification_audit_logs "
        f"FOR SELECT USING ({expr} OR {admin_expr})"
    )
    op.execute(
        "CREATE POLICY notification_audit_logs_insert_policy ON notification_audit_logs "
        f"FOR INSERT WITH CHECK (tenant_id IS NULL OR {expr})"
    )
    op.execute(
        "CREATE POLICY notification_audit_logs_update_policy ON notification_audit_logs "
        "FOR UPDATE USING (false)"
    )
    op.execute(
        "CREATE POLICY notification_audit_logs_delete_policy ON notification_audit_logs "
        "FOR DELETE USING (false)"
    )


def _drop_postgres_rls() -> None:
    for table in (*_TENANT_CRUD_TABLES, "notification_templates", "notification_audit_logs"):
        for action in ("select", "insert", "update", "delete"):
            op.execute(f"DROP POLICY IF EXISTS {table}_{action}_policy ON {table}")
        op.execute(f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY")


def upgrade() -> None:
    op.create_table(
        "notifications",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("tenant_id", sa.String(length=36), nullable=False),
        sa.Column("user_id", sa.String(length=36), nullable=False),
        sa.Column("category", sa.String(length=24), nullable=False),
        sa.Column("event_type", sa.String(length=64), nullable=False),
        sa.Column("title", sa.String(length=180), nullable=False),
        sa.Column("body", sa.String(length=600), nullable=False),
        sa.Column("language", sa.String(length=8), nullable=False, server_default="en"),
        sa.Column("reference_type", sa.String(length=48), nullable=True),
        sa.Column("reference_id", sa.String(length=80), nullable=True),
        sa.Column("is_read", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("read_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("idempotency_key", sa.String(length=120), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint(
            "category IN ('APPLICATION', 'PAYMENT', 'DOCUMENT', 'SYSTEM', 'SECURITY')",
            name="ck_notif_category",
        ),
        sa.CheckConstraint("language IN ('en', 'ta')", name="ck_notif_language"),
        sa.ForeignKeyConstraint(["tenant_id"], ["centres.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["auth_users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_notif_tenant_user_created", "notifications", ["tenant_id", "user_id", "created_at"]
    )
    op.create_index(
        "ix_notif_tenant_user_read", "notifications", ["tenant_id", "user_id", "is_read"]
    )
    op.create_index(
        "uq_notif_tenant_idempotency",
        "notifications",
        ["tenant_id", "idempotency_key"],
        unique=True,
    )

    op.create_table(
        "notification_preferences",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("tenant_id", sa.String(length=36), nullable=False),
        sa.Column("user_id", sa.String(length=36), nullable=False),
        sa.Column("in_app_enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("email_enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("sms_enabled", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("whatsapp_enabled", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("language", sa.String(length=8), nullable=False, server_default="en"),
        sa.Column("category_application", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("category_payment", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("category_document", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("category_system", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("category_security", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint("language IN ('en', 'ta')", name="ck_notif_pref_language"),
        sa.ForeignKeyConstraint(["tenant_id"], ["centres.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["auth_users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "user_id", name="uq_notif_pref_tenant_user"),
    )

    op.create_table(
        "notification_consents",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("tenant_id", sa.String(length=36), nullable=False),
        sa.Column("subject_type", sa.String(length=16), nullable=False),
        sa.Column("subject_id", sa.String(length=36), nullable=False),
        sa.Column("channel", sa.String(length=16), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column(
            "consent_source", sa.String(length=64), nullable=False, server_default="IN_CENTRE"
        ),
        sa.Column("consent_timestamp", sa.DateTime(timezone=True), nullable=True),
        sa.Column("opt_out_timestamp", sa.DateTime(timezone=True), nullable=True),
        sa.Column("updated_by_user_id", sa.String(length=36), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint("subject_type IN ('APPLICANT', 'USER')", name="ck_notif_consent_subj"),
        sa.CheckConstraint("channel IN ('EMAIL', 'SMS', 'WHATSAPP')", name="ck_notif_consent_ch"),
        sa.CheckConstraint("status IN ('OPTED_IN', 'OPTED_OUT')", name="ck_notif_consent_status"),
        sa.ForeignKeyConstraint(["tenant_id"], ["centres.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["updated_by_user_id"], ["auth_users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "tenant_id",
            "subject_type",
            "subject_id",
            "channel",
            name="uq_notif_consent_subject_channel",
        ),
    )
    op.create_index(
        "ix_notif_consent_tenant_subject",
        "notification_consents",
        ["tenant_id", "subject_type", "subject_id"],
    )

    op.create_table(
        "notification_templates",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("tenant_id", sa.String(length=36), nullable=True),
        sa.Column("template_name", sa.String(length=120), nullable=False),
        sa.Column("event_type", sa.String(length=64), nullable=False),
        sa.Column("channel", sa.String(length=16), nullable=False),
        sa.Column("language", sa.String(length=8), nullable=False, server_default="en"),
        sa.Column("subject", sa.String(length=200), nullable=False, server_default=""),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("provider_template_id", sa.String(length=120), nullable=True),
        sa.Column(
            "provider_template_locked", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("created_by", sa.String(length=36), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint(
            "channel IN ('IN_APP', 'EMAIL', 'SMS', 'WHATSAPP')", name="ck_notif_tpl_ch"
        ),
        sa.CheckConstraint("language IN ('en', 'ta')", name="ck_notif_tpl_lang"),
        sa.CheckConstraint("version >= 1", name="ck_notif_tpl_ver"),
        sa.ForeignKeyConstraint(["created_by"], ["auth_users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["tenant_id"], ["centres.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_notif_tpl_lookup",
        "notification_templates",
        ["tenant_id", "event_type", "channel", "language", "is_active"],
    )

    op.create_table(
        "notification_jobs",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("tenant_id", sa.String(length=36), nullable=False),
        sa.Column("event_type", sa.String(length=64), nullable=False),
        sa.Column("channel", sa.String(length=16), nullable=False),
        sa.Column("recipient_type", sa.String(length=16), nullable=False),
        sa.Column("recipient_user_id", sa.String(length=36), nullable=True),
        sa.Column("recipient_applicant_id", sa.String(length=36), nullable=True),
        sa.Column(
            "recipient_destination_masked",
            sa.String(length=120),
            nullable=False,
            server_default="",
        ),
        sa.Column("language", sa.String(length=8), nullable=False, server_default="en"),
        sa.Column("template_id", sa.String(length=36), nullable=True),
        sa.Column("provider_template_id", sa.String(length=120), nullable=True),
        sa.Column("rendered_subject", sa.String(length=200), nullable=False, server_default=""),
        sa.Column("rendered_body", sa.Text(), nullable=False),
        sa.Column("variables_json", sa.Text(), nullable=True),
        sa.Column("reference_type", sa.String(length=48), nullable=True),
        sa.Column("reference_id", sa.String(length=80), nullable=True),
        sa.Column("idempotency_key", sa.String(length=140), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False, server_default="QUEUED"),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("max_attempts", sa.Integer(), nullable=False, server_default="4"),
        sa.Column(
            "next_run_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("last_error_code", sa.String(length=64), nullable=True),
        sa.Column("last_error_message", sa.String(length=300), nullable=True),
        sa.Column("provider_name", sa.String(length=32), nullable=False, server_default="NONE"),
        sa.Column("provider_message_id", sa.String(length=160), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint(
            "channel IN ('IN_APP', 'EMAIL', 'SMS', 'WHATSAPP')", name="ck_notif_job_ch"
        ),
        sa.CheckConstraint(
            "recipient_type IN ('USER', 'APPLICANT')", name="ck_notif_job_rcpt_type"
        ),
        sa.CheckConstraint("language IN ('en', 'ta')", name="ck_notif_job_lang"),
        sa.CheckConstraint(
            "status IN ('QUEUED', 'PROCESSING', 'SENT', 'DELIVERED', 'FAILED', "
            "'RETRY_PENDING', 'DEAD_LETTER', 'CANCELLED', 'UNKNOWN')",
            name="ck_notif_job_status",
        ),
        sa.ForeignKeyConstraint(["recipient_applicant_id"], ["applicants.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["recipient_user_id"], ["auth_users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(
            ["template_id"], ["notification_templates.id"], ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(["tenant_id"], ["centres.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_notif_job_tenant_id"),
    )
    op.create_index(
        "uq_notif_job_tenant_idem",
        "notification_jobs",
        ["tenant_id", "idempotency_key"],
        unique=True,
    )
    op.create_index(
        "ix_notif_job_tenant_status_run",
        "notification_jobs",
        ["tenant_id", "status", "next_run_at"],
    )

    op.create_table(
        "notification_deliveries",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("tenant_id", sa.String(length=36), nullable=False),
        sa.Column("job_id", sa.String(length=36), nullable=False),
        sa.Column("event_type", sa.String(length=64), nullable=False),
        sa.Column("channel", sa.String(length=16), nullable=False),
        sa.Column("language", sa.String(length=8), nullable=False, server_default="en"),
        sa.Column("provider_name", sa.String(length=32), nullable=False),
        sa.Column("provider_message_id", sa.String(length=160), nullable=True),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("http_status", sa.Integer(), nullable=True),
        sa.Column("latency_ms", sa.Integer(), nullable=True),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("error_detail", sa.String(length=300), nullable=True),
        sa.Column(
            "estimated_cost_inr",
            sa.Numeric(precision=10, scale=4),
            nullable=False,
            server_default="0.0000",
        ),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("delivered_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("failed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint(
            "channel IN ('IN_APP', 'EMAIL', 'SMS', 'WHATSAPP')", name="ck_notif_deliv_ch"
        ),
        sa.CheckConstraint("language IN ('en', 'ta')", name="ck_notif_deliv_lang"),
        sa.CheckConstraint(
            "status IN ('QUEUED', 'PROCESSING', 'SENT', 'DELIVERED', 'FAILED', "
            "'RETRY_PENDING', 'DEAD_LETTER', 'CANCELLED', 'UNKNOWN')",
            name="ck_notif_deliv_status",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "job_id"],
            ["notification_jobs.tenant_id", "notification_jobs.id"],
            ondelete="CASCADE",
            name="fk_notif_deliv_job_same_tenant",
        ),
        sa.ForeignKeyConstraint(["tenant_id"], ["centres.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_notif_deliv_tenant_ts", "notification_deliveries", ["tenant_id", "created_at"]
    )
    op.create_index(
        "ix_notif_deliv_tenant_status", "notification_deliveries", ["tenant_id", "status"]
    )
    op.create_index(
        "ix_notif_deliv_provider_msg",
        "notification_deliveries",
        ["provider_name", "provider_message_id"],
    )

    op.create_table(
        "centre_notification_quotas",
        sa.Column("tenant_id", sa.String(length=36), nullable=False),
        sa.Column("monthly_limit", sa.Integer(), nullable=False, server_default="1000"),
        sa.Column("current_period", sa.String(length=7), nullable=False),
        sa.Column("used_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("email_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("sms_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("whatsapp_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("in_app_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("alert_threshold_pct", sa.Integer(), nullable=False, server_default="80"),
        sa.Column(
            "estimated_cost_inr",
            sa.Numeric(precision=12, scale=4),
            nullable=False,
            server_default="0.0000",
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint("monthly_limit >= 0", name="ck_notif_quota_limit"),
        sa.CheckConstraint("used_count >= 0", name="ck_notif_quota_used"),
        sa.ForeignKeyConstraint(["tenant_id"], ["centres.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("tenant_id"),
    )

    op.create_table(
        "notification_webhook_events",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("provider", sa.String(length=32), nullable=False),
        sa.Column("provider_event_id", sa.String(length=160), nullable=False),
        sa.Column("event_timestamp", sa.DateTime(timezone=True), nullable=True),
        sa.Column("signature_valid", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("processed", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("outcome", sa.String(length=48), nullable=False, server_default="RECEIVED"),
        sa.Column("payload_sha256", sa.String(length=64), nullable=False),
        sa.Column(
            "received_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("provider", "provider_event_id", name="uq_notif_wh_provider_event"),
    )

    op.create_table(
        "notification_audit_logs",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("tenant_id", sa.String(length=36), nullable=True),
        sa.Column("actor_user_id", sa.String(length=36), nullable=True),
        sa.Column("event_type", sa.String(length=64), nullable=False),
        sa.Column("resource_type", sa.String(length=48), nullable=False),
        sa.Column("resource_id", sa.String(length=120), nullable=True),
        sa.Column("outcome", sa.String(length=24), nullable=False, server_default="SUCCESS"),
        sa.Column("ip_masked", sa.String(length=64), nullable=True),
        sa.Column("request_id", sa.String(length=64), nullable=True),
        sa.Column("metadata_json", sa.Text(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(["actor_user_id"], ["auth_users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["tenant_id"], ["centres.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_notif_audit_tenant_ts", "notification_audit_logs", ["tenant_id", "created_at"]
    )
    op.create_index(
        "ix_notif_audit_event_ts", "notification_audit_logs", ["event_type", "created_at"]
    )

    if op.get_bind().dialect.name == "postgresql":
        _apply_postgres_rls()


def downgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        _drop_postgres_rls()

    op.drop_index("ix_notif_audit_event_ts", table_name="notification_audit_logs")
    op.drop_index("ix_notif_audit_tenant_ts", table_name="notification_audit_logs")
    op.drop_table("notification_audit_logs")
    op.drop_table("notification_webhook_events")
    op.drop_table("centre_notification_quotas")
    op.drop_index("ix_notif_deliv_provider_msg", table_name="notification_deliveries")
    op.drop_index("ix_notif_deliv_tenant_status", table_name="notification_deliveries")
    op.drop_index("ix_notif_deliv_tenant_ts", table_name="notification_deliveries")
    op.drop_table("notification_deliveries")
    op.drop_index("ix_notif_job_tenant_status_run", table_name="notification_jobs")
    op.drop_index("uq_notif_job_tenant_idem", table_name="notification_jobs")
    op.drop_table("notification_jobs")
    op.drop_index("ix_notif_tpl_lookup", table_name="notification_templates")
    op.drop_table("notification_templates")
    op.drop_index("ix_notif_consent_tenant_subject", table_name="notification_consents")
    op.drop_table("notification_consents")
    op.drop_table("notification_preferences")
    op.drop_index("uq_notif_tenant_idempotency", table_name="notifications")
    op.drop_index("ix_notif_tenant_user_read", table_name="notifications")
    op.drop_index("ix_notif_tenant_user_created", table_name="notifications")
    op.drop_table("notifications")
