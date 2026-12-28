"""Phase 5 document cloud storage metadata, quotas, audit logs & job queue.

Revision ID: 0006_document_cloud_storage
Revises: 0005_application_management
Create Date: 2026-12-28 09:50:00+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0006_document_cloud_storage"
down_revision: str | Sequence[str] | None = "0005_application_management"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _apply_postgres_rls() -> None:
    tenant_expr = "tenant_id = NULLIF(current_setting('app.current_tenant_id', true), '')"
    for table in ("centre_storage_quotas", "document_jobs"):
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY {table}_select_policy ON {table} FOR SELECT USING ({tenant_expr})"
        )
        op.execute(
            f"CREATE POLICY {table}_insert_policy ON {table} FOR INSERT WITH CHECK ({tenant_expr})"
        )
        op.execute(
            f"CREATE POLICY {table}_update_policy ON {table} "
            f"FOR UPDATE USING ({tenant_expr}) WITH CHECK ({tenant_expr})"
        )
        op.execute(
            f"CREATE POLICY {table}_delete_policy ON {table} FOR DELETE USING ({tenant_expr})"
        )

    op.execute("ALTER TABLE document_audit_logs ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE document_audit_logs FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY document_audit_logs_select_policy ON document_audit_logs "
        f"FOR SELECT USING ({tenant_expr})"
    )
    op.execute(
        f"CREATE POLICY document_audit_logs_insert_policy ON document_audit_logs "
        f"FOR INSERT WITH CHECK ({tenant_expr})"
    )
    op.execute(
        "CREATE POLICY document_audit_logs_update_policy ON document_audit_logs FOR UPDATE USING (false)"
    )
    op.execute(
        "CREATE POLICY document_audit_logs_delete_policy ON document_audit_logs FOR DELETE USING (false)"
    )


def _drop_postgres_rls() -> None:
    for table in ("centre_storage_quotas", "document_jobs", "document_audit_logs"):
        for action in ("select", "insert", "update", "delete"):
            op.execute(f"DROP POLICY IF EXISTS {table}_{action}_policy ON {table}")
        op.execute(f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY")


def upgrade() -> None:
    # 1. Extend existing application_documents table non-destructively.
    with op.batch_alter_table("application_documents") as batch:
        batch.add_column(sa.Column("uploaded_by", sa.String(length=36), nullable=True))
        batch.add_column(sa.Column("original_filename", sa.String(length=200), nullable=True))
        batch.add_column(sa.Column("object_key", sa.String(length=360), nullable=True))
        batch.add_column(sa.Column("processed_object_key", sa.String(length=360), nullable=True))
        batch.add_column(sa.Column("thumbnail_object_key", sa.String(length=360), nullable=True))
        batch.add_column(sa.Column("detected_mime_type", sa.String(length=100), nullable=True))
        batch.add_column(
            sa.Column("file_size_bytes", sa.BigInteger(), nullable=False, server_default="0")
        )
        batch.add_column(sa.Column("checksum_sha256", sa.String(length=64), nullable=True))
        batch.add_column(
            sa.Column(
                "document_category",
                sa.String(length=64),
                nullable=False,
                server_default="SUPPORTING",
            )
        )
        batch.add_column(
            sa.Column(
                "scan_status",
                sa.String(length=24),
                nullable=False,
                server_default="PENDING_UPLOAD",
            )
        )
        batch.add_column(sa.Column("scan_result", sa.String(length=300), nullable=True))
        batch.add_column(sa.Column("scan_completed_at", sa.DateTime(timezone=True), nullable=True))
        batch.add_column(
            sa.Column("version_number", sa.Integer(), nullable=False, server_default="1")
        )
        batch.add_column(sa.Column("idempotency_key", sa.String(length=80), nullable=True))
        batch.add_column(sa.Column("retention_until", sa.DateTime(timezone=True), nullable=True))
        batch.add_column(sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True))
        batch.add_column(
            sa.Column(
                "permanent_delete_pending",
                sa.Boolean(),
                nullable=False,
                server_default=sa.false(),
            )
        )
        batch.add_column(
            sa.Column("delete_attempts", sa.Integer(), nullable=False, server_default="0")
        )
        batch.create_foreign_key(
            "fk_app_docs_uploaded_by", "auth_users", ["uploaded_by"], ["id"], ondelete="SET NULL"
        )
        batch.create_unique_constraint("uq_app_docs_object_key", ["object_key"])
        batch.create_check_constraint(
            "ck_app_documents_scan_status",
            "scan_status IN ('PENDING_UPLOAD', 'QUARANTINED', 'PENDING_SCAN', "
            "'CLEAN', 'INFECTED', 'SCAN_FAILED', 'REJECTED', 'DELETED')",
        )
        batch.create_check_constraint("ck_app_documents_size_nonneg", "file_size_bytes >= 0")
        batch.create_check_constraint("ck_app_documents_version_pos", "version_number >= 1")
        batch.create_index("ix_app_documents_tenant_checksum", ["tenant_id", "checksum_sha256"])
        batch.create_index("ix_app_documents_tenant_scan_status", ["tenant_id", "scan_status"])
    op.create_index(
        "uq_app_docs_tenant_idempotency",
        "application_documents",
        ["tenant_id", "idempotency_key"],
        unique=True,
        postgresql_where=sa.text("idempotency_key IS NOT NULL"),
        sqlite_where=sa.text("idempotency_key IS NOT NULL"),
    )

    # 2. Centre storage quotas & atomic reservation counters.
    op.create_table(
        "centre_storage_quotas",
        sa.Column("tenant_id", sa.String(length=36), nullable=False),
        sa.Column("max_storage_bytes", sa.BigInteger(), nullable=False, server_default="524288000"),
        sa.Column("used_storage_bytes", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("reserved_storage_bytes", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("document_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("total_uploaded_files", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("default_retention_days", sa.Integer(), nullable=False, server_default="2555"),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint("max_storage_bytes >= 0", name="ck_quota_max_nonneg"),
        sa.CheckConstraint("used_storage_bytes >= 0", name="ck_quota_used_nonneg"),
        sa.CheckConstraint("reserved_storage_bytes >= 0", name="ck_quota_reserved_nonneg"),
        sa.CheckConstraint("document_count >= 0", name="ck_quota_doc_count_nonneg"),
        sa.CheckConstraint("total_uploaded_files >= 0", name="ck_quota_total_files_nonneg"),
        sa.ForeignKeyConstraint(["tenant_id"], ["centres.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("tenant_id"),
    )

    # 3. Append-only document audit log.
    op.create_table(
        "document_audit_logs",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("tenant_id", sa.String(length=36), nullable=False),
        sa.Column("application_id", sa.String(length=36), nullable=True),
        sa.Column("document_id", sa.String(length=36), nullable=True),
        sa.Column("actor_user_id", sa.String(length=36), nullable=True),
        sa.Column("event_type", sa.String(length=64), nullable=False),
        sa.Column("outcome", sa.String(length=24), nullable=False, server_default="SUCCESS"),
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
    op.create_index("ix_doc_audit_tenant_ts", "document_audit_logs", ["tenant_id", "created_at"])
    op.create_index("ix_doc_audit_doc_ts", "document_audit_logs", ["document_id", "created_at"])

    # 4. Persistent tenant-scoped background job queue.
    op.create_table(
        "document_jobs",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("tenant_id", sa.String(length=36), nullable=False),
        sa.Column("document_id", sa.String(length=36), nullable=True),
        sa.Column("job_type", sa.String(length=40), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False, server_default="PENDING"),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("max_attempts", sa.Integer(), nullable=False, server_default="3"),
        sa.Column("idempotency_key", sa.String(length=120), nullable=False),
        sa.Column("payload_json", sa.Text(), nullable=False, server_default="{}"),
        sa.Column("last_error", sa.String(length=400), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint(
            "job_type IN ('SCAN_DOCUMENT', 'PROCESS_IMAGE', 'DELETE_OBJECT', 'RECONCILE_ORPHANS')",
            name="ck_doc_jobs_type",
        ),
        sa.CheckConstraint(
            "status IN ('PENDING', 'RUNNING', 'COMPLETED', 'FAILED')",
            name="ck_doc_jobs_status",
        ),
        sa.ForeignKeyConstraint(["tenant_id"], ["centres.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("idempotency_key", name="uq_doc_jobs_idempotency"),
    )
    op.create_index(
        "ix_doc_jobs_tenant_status", "document_jobs", ["tenant_id", "status", "created_at"]
    )

    if op.get_bind().dialect.name == "postgresql":
        _apply_postgres_rls()


def downgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        _drop_postgres_rls()

    op.drop_index("ix_doc_jobs_tenant_status", table_name="document_jobs")
    op.drop_table("document_jobs")
    op.drop_index("ix_doc_audit_doc_ts", table_name="document_audit_logs")
    op.drop_index("ix_doc_audit_tenant_ts", table_name="document_audit_logs")
    op.drop_table("document_audit_logs")
    op.drop_table("centre_storage_quotas")

    op.drop_index("uq_app_docs_tenant_idempotency", table_name="application_documents")
    with op.batch_alter_table("application_documents") as batch:
        batch.drop_index("ix_app_documents_tenant_scan_status")
        batch.drop_index("ix_app_documents_tenant_checksum")
        batch.drop_constraint("ck_app_documents_version_pos", type_="check")
        batch.drop_constraint("ck_app_documents_size_nonneg", type_="check")
        batch.drop_constraint("ck_app_documents_scan_status", type_="check")
        batch.drop_constraint("uq_app_docs_object_key", type_="unique")
        batch.drop_constraint("fk_app_docs_uploaded_by", type_="foreignkey")
        for col in (
            "delete_attempts",
            "permanent_delete_pending",
            "deleted_at",
            "retention_until",
            "idempotency_key",
            "version_number",
            "scan_completed_at",
            "scan_result",
            "scan_status",
            "document_category",
            "checksum_sha256",
            "file_size_bytes",
            "detected_mime_type",
            "thumbnail_object_key",
            "processed_object_key",
            "object_key",
            "original_filename",
            "uploaded_by",
        ):
            batch.drop_column(col)
