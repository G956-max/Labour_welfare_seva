"""Phase 9 analytics metadata, scheduled reports, jobs, business insights & RLS policies.

Revision ID: 0010_analytics_bi
Revises: 0009_employee_workforce
Create Date: 2026-12-28 17:45:00+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0010_analytics_bi"
down_revision: str | Sequence[str] | None = "0009_employee_workforce"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TENANT_CRUD_TABLES = (
    "generated_report_metadata",
    "scheduled_reports",
    "report_generation_jobs",
    "business_insight_records",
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

    op.execute("ALTER TABLE report_access_audit_logs ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE report_access_audit_logs FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY report_access_audit_logs_select_policy ON report_access_audit_logs "
        f"FOR SELECT USING ({expr})"
    )
    op.execute(
        "CREATE POLICY report_access_audit_logs_insert_policy ON report_access_audit_logs "
        f"FOR INSERT WITH CHECK ({expr})"
    )
    op.execute(
        "CREATE POLICY report_access_audit_logs_update_policy ON report_access_audit_logs "
        "FOR UPDATE USING (false)"
    )
    op.execute(
        "CREATE POLICY report_access_audit_logs_delete_policy ON report_access_audit_logs "
        "FOR DELETE USING (false)"
    )


def _drop_postgres_rls() -> None:
    for table in (*_TENANT_CRUD_TABLES, "report_access_audit_logs"):
        for action in ("select", "insert", "update", "delete"):
            op.execute(f"DROP POLICY IF EXISTS {table}_{action}_policy ON {table}")
        op.execute(f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY")


def upgrade() -> None:
    op.create_table(
        "generated_report_metadata",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("tenant_id", sa.String(length=36), nullable=False),
        sa.Column("report_type", sa.String(length=48), nullable=False),
        sa.Column("export_format", sa.String(length=8), nullable=False),
        sa.Column("date_from", sa.Date(), nullable=False),
        sa.Column("date_to", sa.Date(), nullable=False),
        sa.Column("object_key", sa.String(length=512), nullable=True),
        sa.Column("sha256_checksum", sa.String(length=64), nullable=False),
        sa.Column("row_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("byte_size", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("generated_by", sa.String(length=36), nullable=False),
        sa.Column("retention_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint("export_format IN ('PDF', 'CSV', 'XLSX')", name="ck_gen_rep_fmt"),
        sa.ForeignKeyConstraint(["generated_by"], ["auth_users.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["tenant_id"], ["centres.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("object_key"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_gen_rep_tenant_id"),
    )
    op.create_index(
        "ix_gen_rep_tenant_created", "generated_report_metadata", ["tenant_id", "created_at"]
    )

    op.create_table(
        "scheduled_reports",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("tenant_id", sa.String(length=36), nullable=False),
        sa.Column("report_type", sa.String(length=48), nullable=False),
        sa.Column("export_format", sa.String(length=8), nullable=False),
        sa.Column("cadence", sa.String(length=16), nullable=False),
        sa.Column("recipients_json", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("last_run_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("next_run_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_by", sa.String(length=36), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint("export_format IN ('PDF', 'CSV', 'XLSX')", name="ck_sched_rep_fmt"),
        sa.CheckConstraint("cadence IN ('DAILY', 'WEEKLY', 'MONTHLY')", name="ck_sched_rep_cad"),
        sa.ForeignKeyConstraint(["created_by"], ["auth_users.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["tenant_id"], ["centres.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_sched_rep_tenant_id"),
        sa.UniqueConstraint(
            "tenant_id", "report_type", "export_format", "cadence", name="uq_sched_rep_unique"
        ),
    )

    op.create_table(
        "report_generation_jobs",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("tenant_id", sa.String(length=36), nullable=False),
        sa.Column("schedule_id", sa.String(length=36), nullable=True),
        sa.Column("report_type", sa.String(length=48), nullable=False),
        sa.Column("export_format", sa.String(length=8), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False, server_default="QUEUED"),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("report_id", sa.String(length=36), nullable=True),
        sa.Column("error_message", sa.String(length=300), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('QUEUED', 'PROCESSING', 'COMPLETED', 'FAILED')", name="ck_rep_job_status"
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "report_id"],
            ["generated_report_metadata.tenant_id", "generated_report_metadata.id"],
            ondelete="SET NULL",
            name="fk_rep_job_rep_same_tenant",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "schedule_id"],
            ["scheduled_reports.tenant_id", "scheduled_reports.id"],
            ondelete="SET NULL",
            name="fk_rep_job_sched_same_tenant",
        ),
        sa.ForeignKeyConstraint(["tenant_id"], ["centres.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )

    op.create_table(
        "business_insight_records",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("tenant_id", sa.String(length=36), nullable=False),
        sa.Column("insight_code", sa.String(length=64), nullable=False),
        sa.Column("severity", sa.String(length=16), nullable=False, server_default="INFO"),
        sa.Column("title", sa.String(length=160), nullable=False),
        sa.Column("detail", sa.String(length=400), nullable=False),
        sa.Column("metric_current", sa.String(length=48), nullable=False),
        sa.Column("metric_previous", sa.String(length=48), nullable=False),
        sa.Column("comparison_period", sa.String(length=80), nullable=False),
        sa.Column(
            "generated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint("severity IN ('INFO', 'WARNING')", name="ck_insight_sev"),
        sa.ForeignKeyConstraint(["tenant_id"], ["centres.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_insight_tenant_ts", "business_insight_records", ["tenant_id", "generated_at"]
    )

    op.create_table(
        "report_access_audit_logs",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("tenant_id", sa.String(length=36), nullable=False),
        sa.Column("actor_user_id", sa.String(length=36), nullable=True),
        sa.Column("event_type", sa.String(length=64), nullable=False),
        sa.Column("resource_type", sa.String(length=48), nullable=False),
        sa.Column("resource_id", sa.String(length=120), nullable=True),
        sa.Column("ip_masked", sa.String(length=64), nullable=True),
        sa.Column("request_id", sa.String(length=64), nullable=True),
        sa.Column("metadata_json", sa.Text(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(["actor_user_id"], ["auth_users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["tenant_id"], ["centres.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_rep_audit_tenant_ts", "report_access_audit_logs", ["tenant_id", "created_at"]
    )
    op.create_index(
        "ix_rep_audit_event_ts", "report_access_audit_logs", ["event_type", "created_at"]
    )

    if op.get_bind().dialect.name == "postgresql":
        _apply_postgres_rls()


def downgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        _drop_postgres_rls()

    op.drop_index("ix_rep_audit_event_ts", table_name="report_access_audit_logs")
    op.drop_index("ix_rep_audit_tenant_ts", table_name="report_access_audit_logs")
    op.drop_table("report_access_audit_logs")
    op.drop_index("ix_insight_tenant_ts", table_name="business_insight_records")
    op.drop_table("business_insight_records")
    op.drop_table("report_generation_jobs")
    op.drop_table("scheduled_reports")
    op.drop_index("ix_gen_rep_tenant_created", table_name="generated_report_metadata")
    op.drop_table("generated_report_metadata")
