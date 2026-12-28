"""Phase 4 application management, service catalog, numbering, notes & RLS policies.

Revision ID: 0005_application_management
Revises: 0004_multi_tenancy_rls
Create Date: 2026-12-28 09:40:00+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005_application_management"
down_revision: str | Sequence[str] | None = "0004_multi_tenancy_rls"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_NEW_TENANT_TABLES = (
    "service_categories",
    "service_definitions",
    "service_document_requirements",
    "application_number_sequences",
    "application_assignments",
    "application_documents",
    "application_notes",
)

_APPEND_ONLY_TABLES = (
    "application_status_history",
    "application_audit_logs",
)


def _apply_postgres_rls() -> None:
    tenant_expr = "tenant_id = NULLIF(current_setting('app.current_tenant_id', true), '')"
    for table in _NEW_TENANT_TABLES:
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

    for table in _APPEND_ONLY_TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY {table}_select_policy ON {table} FOR SELECT USING ({tenant_expr})"
        )
        op.execute(
            f"CREATE POLICY {table}_insert_policy ON {table} FOR INSERT WITH CHECK ({tenant_expr})"
        )
        op.execute(f"CREATE POLICY {table}_update_policy ON {table} FOR UPDATE USING (false)")
        op.execute(f"CREATE POLICY {table}_delete_policy ON {table} FOR DELETE USING (false)")


def _drop_postgres_rls() -> None:
    for table in (*_NEW_TENANT_TABLES, *_APPEND_ONLY_TABLES):
        for action in ("select", "insert", "update", "delete"):
            op.execute(f"DROP POLICY IF EXISTS {table}_{action}_policy ON {table}")
        op.execute(f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY")


def upgrade() -> None:
    # 1. Extend applicants cleanly without losing existing columns or data.
    with op.batch_alter_table("applicants") as batch:
        batch.add_column(sa.Column("dob", sa.Date(), nullable=True))
        batch.add_column(sa.Column("gender", sa.String(length=16), nullable=True))
        batch.add_column(
            sa.Column("address", sa.String(length=400), nullable=False, server_default="")
        )
        batch.add_column(
            sa.Column("district", sa.String(length=100), nullable=False, server_default="")
        )
        batch.add_column(
            sa.Column("state", sa.String(length=100), nullable=False, server_default="")
        )
        batch.add_column(
            sa.Column("pincode", sa.String(length=12), nullable=False, server_default="")
        )
        batch.add_column(
            sa.Column("status", sa.String(length=20), nullable=False, server_default="active")
        )
        batch.create_check_constraint("ck_applicants_status", "status IN ('active', 'deactivated')")
        batch.create_index("ix_applicants_tenant_name", ["tenant_id", "full_name"])
    op.create_index(
        "uq_applicants_tenant_phone",
        "applicants",
        ["tenant_id", "phone"],
        unique=True,
        postgresql_where=sa.text("phone IS NOT NULL"),
        sqlite_where=sa.text("phone IS NOT NULL"),
    )

    # 2. Extend applications cleanly with lifecycle, priority, assignment & idempotency.
    with op.batch_alter_table("applications") as batch:
        batch.drop_constraint("ck_applications_status", type_="check")
        batch.add_column(sa.Column("assigned_to_user_id", sa.String(length=36), nullable=True))
        batch.add_column(sa.Column("service_id", sa.String(length=36), nullable=True))
        batch.add_column(
            sa.Column(
                "service_category",
                sa.String(length=100),
                nullable=False,
                server_default="General",
            )
        )
        batch.add_column(
            sa.Column("priority", sa.String(length=16), nullable=False, server_default="NORMAL")
        )
        batch.add_column(
            sa.Column("notes_summary", sa.String(length=400), nullable=False, server_default="")
        )
        batch.add_column(sa.Column("rejection_reason", sa.String(length=500), nullable=True))
        batch.add_column(sa.Column("document_request_reason", sa.String(length=500), nullable=True))
        batch.add_column(sa.Column("idempotency_key", sa.String(length=80), nullable=True))
        batch.add_column(sa.Column("submitted_at", sa.DateTime(timezone=True), nullable=True))
        batch.add_column(sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True))
        batch.add_column(sa.Column("rejected_at", sa.DateTime(timezone=True), nullable=True))
        batch.add_column(sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True))
        batch.create_foreign_key(
            "fk_applications_assigned_user",
            "auth_users",
            ["assigned_to_user_id"],
            ["id"],
            ondelete="SET NULL",
        )
        batch.create_check_constraint(
            "ck_applications_status",
            "status IN ('DRAFT', 'SUBMITTED', 'UNDER_REVIEW', 'DOCUMENT_REQUIRED', "
            "'DOCUMENT_VERIFICATION', 'APPROVED', 'REJECTED', 'COMPLETED', 'CANCELLED', "
            "'draft', 'submitted', 'in_progress', 'completed', 'cancelled')",
        )
        batch.create_check_constraint(
            "ck_applications_priority",
            "priority IN ('LOW', 'NORMAL', 'HIGH', 'URGENT')",
        )
        batch.create_index(
            "ix_applications_tenant_assigned_user", ["tenant_id", "assigned_to_user_id"]
        )
        batch.create_index("ix_applications_tenant_priority", ["tenant_id", "priority"])
    op.create_index(
        "uq_applications_tenant_idempotency",
        "applications",
        ["tenant_id", "idempotency_key"],
        unique=True,
        postgresql_where=sa.text("idempotency_key IS NOT NULL"),
        sqlite_where=sa.text("idempotency_key IS NOT NULL"),
    )

    # 3. Service catalog & configurable requirements.
    op.create_table(
        "service_categories",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("tenant_id", sa.String(length=36), nullable=False),
        sa.Column("code", sa.String(length=40), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("description", sa.String(length=300), nullable=False, server_default=""),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(["tenant_id"], ["centres.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_service_categories_tenant_id"),
        sa.UniqueConstraint("tenant_id", "code", name="uq_service_categories_tenant_code"),
    )
    op.create_index(
        "ix_service_categories_tenant_active", "service_categories", ["tenant_id", "is_active"]
    )

    op.create_table(
        "service_definitions",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("tenant_id", sa.String(length=36), nullable=False),
        sa.Column("category_id", sa.String(length=36), nullable=False),
        sa.Column("code", sa.String(length=48), nullable=False),
        sa.Column("name", sa.String(length=160), nullable=False),
        sa.Column("description", sa.String(length=400), nullable=False, server_default=""),
        sa.Column("default_fee_paise", sa.Integer(), nullable=False, server_default="0"),
        sa.Column(
            "require_distinct_approver", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint("default_fee_paise >= 0", name="ck_service_def_fee_nonneg"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "category_id"],
            ["service_categories.tenant_id", "service_categories.id"],
            ondelete="RESTRICT",
            name="fk_service_def_category_same_tenant",
        ),
        sa.ForeignKeyConstraint(["tenant_id"], ["centres.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_service_definitions_tenant_id"),
        sa.UniqueConstraint("tenant_id", "code", name="uq_service_definitions_tenant_code"),
    )
    op.create_index(
        "ix_service_definitions_tenant_active", "service_definitions", ["tenant_id", "is_active"]
    )

    op.create_table(
        "service_document_requirements",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("tenant_id", sa.String(length=36), nullable=False),
        sa.Column("service_id", sa.String(length=36), nullable=False),
        sa.Column("document_type", sa.String(length=64), nullable=False),
        sa.Column("label", sa.String(length=160), nullable=False),
        sa.Column("is_mandatory", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("sort_order", sa.Integer(), nullable=False, server_default="0"),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "service_id"],
            ["service_definitions.tenant_id", "service_definitions.id"],
            ondelete="CASCADE",
            name="fk_svc_doc_req_service_same_tenant",
        ),
        sa.ForeignKeyConstraint(["tenant_id"], ["centres.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_svc_doc_req_tenant_id"),
        sa.UniqueConstraint("tenant_id", "service_id", "document_type", name="uq_svc_doc_req_type"),
    )

    # 4. Atomic numbering sequences.
    op.create_table(
        "application_number_sequences",
        sa.Column("tenant_id", sa.String(length=36), nullable=False),
        sa.Column("year", sa.Integer(), nullable=False),
        sa.Column("prefix", sa.String(length=16), nullable=False, server_default="SF"),
        sa.Column("last_number", sa.Integer(), nullable=False, server_default="0"),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(["tenant_id"], ["centres.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("tenant_id", "year"),
    )

    # 5. Assignments, status history, document requirements, notes & audit logs.
    op.create_table(
        "application_assignments",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("tenant_id", sa.String(length=36), nullable=False),
        sa.Column("application_id", sa.String(length=36), nullable=False),
        sa.Column("assigned_to_user_id", sa.String(length=36), nullable=False),
        sa.Column("previous_user_id", sa.String(length=36), nullable=True),
        sa.Column("assigned_by_user_id", sa.String(length=36), nullable=False),
        sa.Column("reason", sa.String(length=300), nullable=False, server_default=""),
        sa.Column(
            "assigned_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "application_id"],
            ["applications.tenant_id", "applications.id"],
            ondelete="CASCADE",
            name="fk_app_assign_application_same_tenant",
        ),
        sa.ForeignKeyConstraint(["assigned_by_user_id"], ["auth_users.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["assigned_to_user_id"], ["auth_users.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["previous_user_id"], ["auth_users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["tenant_id"], ["centres.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_app_assignments_tenant_app",
        "application_assignments",
        ["tenant_id", "application_id", "assigned_at"],
    )

    op.create_table(
        "application_status_history",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("tenant_id", sa.String(length=36), nullable=False),
        sa.Column("application_id", sa.String(length=36), nullable=False),
        sa.Column("from_status", sa.String(length=32), nullable=True),
        sa.Column("to_status", sa.String(length=32), nullable=False),
        sa.Column("changed_by_user_id", sa.String(length=36), nullable=False),
        sa.Column("reason", sa.String(length=500), nullable=False, server_default=""),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "application_id"],
            ["applications.tenant_id", "applications.id"],
            ondelete="CASCADE",
            name="fk_app_status_hist_application_same_tenant",
        ),
        sa.ForeignKeyConstraint(["changed_by_user_id"], ["auth_users.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["tenant_id"], ["centres.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_app_status_hist_tenant_app",
        "application_status_history",
        ["tenant_id", "application_id", "created_at"],
    )

    op.create_table(
        "application_documents",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("tenant_id", sa.String(length=36), nullable=False),
        sa.Column("application_id", sa.String(length=36), nullable=False),
        sa.Column("requirement_id", sa.String(length=36), nullable=True),
        sa.Column("document_type", sa.String(length=64), nullable=False),
        sa.Column("label", sa.String(length=160), nullable=False),
        sa.Column("is_mandatory", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("status", sa.String(length=24), nullable=False, server_default="MISSING"),
        sa.Column("rejection_reason", sa.String(length=400), nullable=True),
        sa.Column("verified_by_user_id", sa.String(length=36), nullable=True),
        sa.Column("verified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("storage_key", sa.String(length=300), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint(
            "status IN ('MISSING', 'PENDING_REVIEW', 'VERIFIED', 'REJECTED')",
            name="ck_app_documents_status",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "application_id"],
            ["applications.tenant_id", "applications.id"],
            ondelete="CASCADE",
            name="fk_app_docs_application_same_tenant",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "requirement_id"],
            ["service_document_requirements.tenant_id", "service_document_requirements.id"],
            ondelete="SET NULL",
            name="fk_app_docs_req_same_tenant",
        ),
        sa.ForeignKeyConstraint(["tenant_id"], ["centres.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["verified_by_user_id"], ["auth_users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_app_documents_tenant_id"),
    )
    op.create_index(
        "ix_app_documents_tenant_app", "application_documents", ["tenant_id", "application_id"]
    )

    op.create_table(
        "application_notes",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("tenant_id", sa.String(length=36), nullable=False),
        sa.Column("application_id", sa.String(length=36), nullable=False),
        sa.Column("author_user_id", sa.String(length=36), nullable=False),
        sa.Column("visibility", sa.String(length=16), nullable=False, server_default="INTERNAL"),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("edited_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint(
            "visibility IN ('INTERNAL', 'APPLICANT')", name="ck_app_notes_visibility"
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "application_id"],
            ["applications.tenant_id", "applications.id"],
            ondelete="CASCADE",
            name="fk_app_notes_application_same_tenant",
        ),
        sa.ForeignKeyConstraint(["author_user_id"], ["auth_users.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["tenant_id"], ["centres.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_app_notes_tenant_app_vis",
        "application_notes",
        ["tenant_id", "application_id", "visibility"],
    )

    op.create_table(
        "application_audit_logs",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("tenant_id", sa.String(length=36), nullable=False),
        sa.Column("application_id", sa.String(length=36), nullable=False),
        sa.Column("actor_user_id", sa.String(length=36), nullable=True),
        sa.Column("event_type", sa.String(length=64), nullable=False),
        sa.Column("previous_value_json", sa.Text(), nullable=True),
        sa.Column("new_value_json", sa.Text(), nullable=True),
        sa.Column("reason", sa.String(length=500), nullable=True),
        sa.Column("ip_masked", sa.String(length=64), nullable=True),
        sa.Column("request_id", sa.String(length=64), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "application_id"],
            ["applications.tenant_id", "applications.id"],
            ondelete="CASCADE",
            name="fk_app_audit_application_same_tenant",
        ),
        sa.ForeignKeyConstraint(["actor_user_id"], ["auth_users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["tenant_id"], ["centres.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_app_audit_tenant_app_ts",
        "application_audit_logs",
        ["tenant_id", "application_id", "created_at"],
    )
    op.create_index("ix_app_audit_event_ts", "application_audit_logs", ["event_type", "created_at"])

    if op.get_bind().dialect.name == "postgresql":
        _apply_postgres_rls()


def downgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        _drop_postgres_rls()

    op.drop_index("ix_app_audit_event_ts", table_name="application_audit_logs")
    op.drop_index("ix_app_audit_tenant_app_ts", table_name="application_audit_logs")
    op.drop_table("application_audit_logs")
    op.drop_index("ix_app_notes_tenant_app_vis", table_name="application_notes")
    op.drop_table("application_notes")
    op.drop_index("ix_app_documents_tenant_app", table_name="application_documents")
    op.drop_table("application_documents")
    op.drop_index("ix_app_status_hist_tenant_app", table_name="application_status_history")
    op.drop_table("application_status_history")
    op.drop_index("ix_app_assignments_tenant_app", table_name="application_assignments")
    op.drop_table("application_assignments")
    op.drop_table("application_number_sequences")
    op.drop_table("service_document_requirements")
    op.drop_index("ix_service_definitions_tenant_active", table_name="service_definitions")
    op.drop_table("service_definitions")
    op.drop_index("ix_service_categories_tenant_active", table_name="service_categories")
    op.drop_table("service_categories")

    op.drop_index("uq_applications_tenant_idempotency", table_name="applications")
    with op.batch_alter_table("applications") as batch:
        batch.drop_index("ix_applications_tenant_priority")
        batch.drop_index("ix_applications_tenant_assigned_user")
        batch.drop_constraint("ck_applications_priority", type_="check")
        batch.drop_constraint("ck_applications_status", type_="check")
        batch.drop_constraint("fk_applications_assigned_user", type_="foreignkey")
        batch.drop_column("completed_at")
        batch.drop_column("rejected_at")
        batch.drop_column("approved_at")
        batch.drop_column("submitted_at")
        batch.drop_column("idempotency_key")
        batch.drop_column("document_request_reason")
        batch.drop_column("rejection_reason")
        batch.drop_column("notes_summary")
        batch.drop_column("priority")
        batch.drop_column("service_category")
        batch.drop_column("service_id")
        batch.drop_column("assigned_to_user_id")
        batch.create_check_constraint(
            "ck_applications_status",
            "status IN ('draft', 'submitted', 'in_progress', 'completed', 'cancelled')",
        )

    op.drop_index("uq_applicants_tenant_phone", table_name="applicants")
    with op.batch_alter_table("applicants") as batch:
        batch.drop_index("ix_applicants_tenant_name")
        batch.drop_constraint("ck_applicants_status", type_="check")
        batch.drop_column("status")
        batch.drop_column("pincode")
        batch.drop_column("state")
        batch.drop_column("district")
        batch.drop_column("address")
        batch.drop_column("gender")
        batch.drop_column("dob")
