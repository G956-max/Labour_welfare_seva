"""Phase 3 multi-tenant centre, membership, settings, business tables, and PostgreSQL RLS.

Revision ID: 0004_multi_tenancy_rls
Revises: 0003_auth_security
Create Date: 2026-12-28 09:30:00+00:00

Pre-migration safety note:
- This migration creates NEW tenant tables only; it never modifies, deletes, or
  reassigns any existing Phase 1 / Phase 2 rows.
- PostgreSQL Row-Level Security (RLS) with FORCE ROW LEVEL SECURITY and explicit
  per-command policies (SELECT, INSERT, UPDATE, DELETE) is applied when migrating
  against PostgreSQL. SQLite test runs skip PG-specific RLS DDL.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004_multi_tenancy_rls"
down_revision: str | Sequence[str] | None = "0003_auth_security"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_STRICT_TENANT_TABLES = (
    "centre_settings",
    "applicants",
    "employees",
    "applications",
    "documents",
    "payments",
    "receipts",
    "expenses",
    "reports",
)

_ALL_RLS_TABLES = (
    "centres",
    "centre_members",
    "centre_invitations",
    "centre_settings",
    "centre_settings_history",
    "centre_audit_logs",
    "applicants",
    "employees",
    "applications",
    "documents",
    "payments",
    "receipts",
    "expenses",
    "reports",
)


def _apply_postgres_rls() -> None:
    tenant_expr = "tenant_id = NULLIF(current_setting('app.current_tenant_id', true), '')"
    user_expr = "NULLIF(current_setting('app.current_user_id', true), '')"
    admin_expr = "COALESCE(current_setting('app.is_platform_admin', true), 'false') = 'true'"

    for table in _ALL_RLS_TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")

    # centres: members see their centres; owners can insert pending/unverified centres only.
    op.execute(
        f"""
        CREATE POLICY centres_select_policy ON centres
            FOR SELECT USING (
                id = NULLIF(current_setting('app.current_tenant_id', true), '')
                OR owner_user_id = {user_expr}
                OR {admin_expr}
                OR EXISTS (
                    SELECT 1 FROM centre_members m
                    WHERE m.tenant_id = centres.id
                      AND m.user_id = {user_expr}
                      AND m.status = 'active'
                )
            )
        """  # noqa: S608
    )
    op.execute(
        f"""
        CREATE POLICY centres_insert_policy ON centres
            FOR INSERT WITH CHECK (
                owner_user_id = {user_expr}
                AND status = 'pending'
                AND verification_status = 'unverified'
            )
        """
    )
    op.execute(
        f"""
        CREATE POLICY centres_update_policy ON centres
            FOR UPDATE
            USING (
                id = NULLIF(current_setting('app.current_tenant_id', true), '')
                OR {admin_expr}
            )
            WITH CHECK (
                id = NULLIF(current_setting('app.current_tenant_id', true), '')
                OR {admin_expr}
            )
        """
    )
    op.execute("CREATE POLICY centres_delete_policy ON centres FOR DELETE USING (false)")

    # centre_members: tenant scope + self lookup so users can discover their own centres.
    op.execute(
        f"""
        CREATE POLICY centre_members_select_policy ON centre_members
            FOR SELECT USING ({tenant_expr} OR user_id = {user_expr} OR {admin_expr})
        """
    )
    op.execute(
        f"CREATE POLICY centre_members_insert_policy ON centre_members "
        f"FOR INSERT WITH CHECK ({tenant_expr})"
    )
    op.execute(
        f"CREATE POLICY centre_members_update_policy ON centre_members "
        f"FOR UPDATE USING ({tenant_expr}) WITH CHECK ({tenant_expr})"
    )
    op.execute(
        f"CREATE POLICY centre_members_delete_policy ON centre_members "
        f"FOR DELETE USING ({tenant_expr})"
    )

    # centre_invitations: tenant scope OR exact token_hash GUC for accept/reject flows.
    invite_hash_expr = (
        "token_hash = NULLIF(current_setting('app.current_invite_token_hash', true), '')"
    )
    op.execute(
        f"""
        CREATE POLICY centre_invitations_select_policy ON centre_invitations
            FOR SELECT USING ({tenant_expr} OR {invite_hash_expr} OR {admin_expr})
        """
    )
    op.execute(
        f"CREATE POLICY centre_invitations_insert_policy ON centre_invitations "
        f"FOR INSERT WITH CHECK ({tenant_expr})"
    )
    op.execute(
        f"""
        CREATE POLICY centre_invitations_update_policy ON centre_invitations
            FOR UPDATE
            USING ({tenant_expr} OR {invite_hash_expr})
            WITH CHECK ({tenant_expr} OR {invite_hash_expr})
        """
    )
    op.execute(
        f"CREATE POLICY centre_invitations_delete_policy ON centre_invitations "
        f"FOR DELETE USING ({tenant_expr})"
    )

    # centre_settings_history: tenant-scoped insert/select, immutable (no UPDATE/DELETE).
    op.execute(
        f"CREATE POLICY centre_settings_history_select_policy ON centre_settings_history "
        f"FOR SELECT USING ({tenant_expr} OR {admin_expr})"
    )
    op.execute(
        f"CREATE POLICY centre_settings_history_insert_policy ON centre_settings_history "
        f"FOR INSERT WITH CHECK ({tenant_expr})"
    )
    op.execute(
        "CREATE POLICY centre_settings_history_update_policy ON centre_settings_history "
        "FOR UPDATE USING (false)"
    )
    op.execute(
        "CREATE POLICY centre_settings_history_delete_policy ON centre_settings_history "
        "FOR DELETE USING (false)"
    )

    # centre_audit_logs: tenant-scoped + platform admin, immutable (no UPDATE/DELETE).
    op.execute(
        f"""
        CREATE POLICY centre_audit_logs_select_policy ON centre_audit_logs
            FOR SELECT USING ({tenant_expr} OR {admin_expr})
        """
    )
    op.execute(
        f"""
        CREATE POLICY centre_audit_logs_insert_policy ON centre_audit_logs
            FOR INSERT WITH CHECK ({tenant_expr} OR {admin_expr})
        """
    )
    op.execute(
        "CREATE POLICY centre_audit_logs_update_policy ON centre_audit_logs "
        "FOR UPDATE USING (false)"
    )
    op.execute(
        "CREATE POLICY centre_audit_logs_delete_policy ON centre_audit_logs "
        "FOR DELETE USING (false)"
    )

    # All strictly tenant-owned tables: separate SELECT/INSERT/UPDATE/DELETE policies.
    for table in _STRICT_TENANT_TABLES:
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


def _drop_postgres_rls() -> None:
    for table in _ALL_RLS_TABLES:
        for action in ("select", "insert", "update", "delete"):
            op.execute(f"DROP POLICY IF EXISTS {table}_{action}_policy ON {table}")
        op.execute(f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY")


def upgrade() -> None:
    op.create_table(
        "centres",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("centre_code", sa.String(length=32), nullable=False),
        sa.Column("centre_name", sa.String(length=160), nullable=False),
        sa.Column("owner_user_id", sa.String(length=36), nullable=False),
        sa.Column("business_email", sa.String(length=254), nullable=False),
        sa.Column("business_phone", sa.String(length=20), nullable=False),
        sa.Column("address", sa.String(length=400), nullable=False, server_default=""),
        sa.Column("district", sa.String(length=100), nullable=False, server_default=""),
        sa.Column("state", sa.String(length=100), nullable=False, server_default=""),
        sa.Column("pincode", sa.String(length=12), nullable=False, server_default=""),
        sa.Column("status", sa.String(length=24), nullable=False, server_default="pending"),
        sa.Column(
            "verification_status",
            sa.String(length=24),
            nullable=False,
            server_default="unverified",
        ),
        sa.Column(
            "subscription_status", sa.String(length=24), nullable=False, server_default="trial"
        ),
        sa.Column("verified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("verified_by", sa.String(length=36), nullable=True),
        sa.Column("suspended_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("suspension_reason", sa.String(length=300), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'active', 'suspended', 'deactivated')",
            name="ck_centres_status",
        ),
        sa.CheckConstraint(
            "verification_status IN ('unverified', 'pending', 'verified', 'rejected')",
            name="ck_centres_verification_status",
        ),
        sa.CheckConstraint(
            "subscription_status IN ('trial', 'active', 'past_due', 'cancelled')",
            name="ck_centres_subscription_status",
        ),
        sa.ForeignKeyConstraint(["owner_user_id"], ["auth_users.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["verified_by"], ["auth_users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("centre_code"),
    )
    op.create_index("ix_centres_owner_status", "centres", ["owner_user_id", "status"])
    op.create_index("ix_centres_status_created", "centres", ["status", "created_at"])

    op.create_table(
        "centre_members",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("tenant_id", sa.String(length=36), nullable=False),
        sa.Column("user_id", sa.String(length=36), nullable=False),
        sa.Column("role_code", sa.String(length=32), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False, server_default="active"),
        sa.Column("invited_by", sa.String(length=36), nullable=True),
        sa.Column(
            "joined_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("suspended_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("suspension_reason", sa.String(length=300), nullable=True),
        sa.Column("removed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint(
            "role_code IN ('CENTRE_OWNER', 'CENTRE_MANAGER', 'EMPLOYEE', 'ACCOUNTANT')",
            name="ck_centre_members_role",
        ),
        sa.CheckConstraint(
            "status IN ('active', 'suspended', 'removed')",
            name="ck_centre_members_status",
        ),
        sa.ForeignKeyConstraint(["invited_by"], ["auth_users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["tenant_id"], ["centres.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["auth_users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "user_id", name="uq_centre_member_tenant_user"),
    )
    op.create_index("ix_centre_members_user_status", "centre_members", ["user_id", "status"])
    op.create_index("ix_centre_members_tenant_status", "centre_members", ["tenant_id", "status"])

    op.create_table(
        "centre_invitations",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("tenant_id", sa.String(length=36), nullable=False),
        sa.Column("email", sa.String(length=254), nullable=False),
        sa.Column("role_code", sa.String(length=32), nullable=False),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False, server_default="pending"),
        sa.Column("invited_by", sa.String(length=36), nullable=False),
        sa.Column("accepted_by", sa.String(length=36), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("responded_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint(
            "role_code IN ('CENTRE_MANAGER', 'EMPLOYEE', 'ACCOUNTANT')",
            name="ck_centre_invitations_role",
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'accepted', 'rejected', 'expired', 'revoked')",
            name="ck_centre_invitations_status",
        ),
        sa.ForeignKeyConstraint(["accepted_by"], ["auth_users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["invited_by"], ["auth_users.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["tenant_id"], ["centres.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("token_hash"),
    )
    op.create_index(
        "ix_centre_invitations_tenant_status", "centre_invitations", ["tenant_id", "status"]
    )
    op.create_index("ix_centre_invitations_email_status", "centre_invitations", ["email", "status"])

    op.create_table(
        "centre_settings",
        sa.Column("tenant_id", sa.String(length=36), nullable=False),
        sa.Column("display_name", sa.String(length=160), nullable=False),
        sa.Column("contact_email", sa.String(length=254), nullable=False, server_default=""),
        sa.Column("contact_phone", sa.String(length=20), nullable=False, server_default=""),
        sa.Column("address", sa.String(length=400), nullable=False, server_default=""),
        sa.Column("receipt_prefix", sa.String(length=16), nullable=False, server_default="RCP"),
        sa.Column("application_prefix", sa.String(length=16), nullable=False, server_default="APP"),
        sa.Column("next_application_seq", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("next_receipt_seq", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("timezone", sa.String(length=64), nullable=False, server_default="Asia/Kolkata"),
        sa.Column("notifications_json", sa.Text(), nullable=False, server_default="{}"),
        sa.Column("operational_json", sa.Text(), nullable=False, server_default="{}"),
        sa.Column("updated_by", sa.String(length=36), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(["tenant_id"], ["centres.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["updated_by"], ["auth_users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("tenant_id"),
    )

    op.create_table(
        "centre_settings_history",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("tenant_id", sa.String(length=36), nullable=False),
        sa.Column("actor_user_id", sa.String(length=36), nullable=True),
        sa.Column("changed_fields_json", sa.Text(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(["actor_user_id"], ["auth_users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["tenant_id"], ["centres.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_centre_settings_hist_tenant_ts",
        "centre_settings_history",
        ["tenant_id", "created_at"],
    )

    op.create_table(
        "centre_audit_logs",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("tenant_id", sa.String(length=36), nullable=True),
        sa.Column("actor_user_id", sa.String(length=36), nullable=True),
        sa.Column("event_type", sa.String(length=64), nullable=False),
        sa.Column("resource_type", sa.String(length=64), nullable=False),
        sa.Column("resource_id", sa.String(length=128), nullable=True),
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
        "ix_centre_audit_tenant_created", "centre_audit_logs", ["tenant_id", "created_at"]
    )
    op.create_index(
        "ix_centre_audit_event_created", "centre_audit_logs", ["event_type", "created_at"]
    )

    op.create_table(
        "applicants",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("tenant_id", sa.String(length=36), nullable=False),
        sa.Column("reference_code", sa.String(length=48), nullable=False),
        sa.Column("full_name", sa.String(length=160), nullable=False),
        sa.Column("phone", sa.String(length=20), nullable=True),
        sa.Column("email", sa.String(length=254), nullable=True),
        sa.Column("created_by", sa.String(length=36), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(["created_by"], ["auth_users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["tenant_id"], ["centres.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_applicants_tenant_id"),
        sa.UniqueConstraint("tenant_id", "reference_code", name="uq_applicants_tenant_ref"),
    )
    op.create_index("ix_applicants_tenant_created", "applicants", ["tenant_id", "created_at"])

    op.create_table(
        "employees",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("tenant_id", sa.String(length=36), nullable=False),
        sa.Column("user_id", sa.String(length=36), nullable=True),
        sa.Column("employee_code", sa.String(length=40), nullable=False),
        sa.Column("full_name", sa.String(length=160), nullable=False),
        sa.Column("designation", sa.String(length=80), nullable=False, server_default="Operator"),
        sa.Column("status", sa.String(length=20), nullable=False, server_default="active"),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint("status IN ('active', 'inactive')", name="ck_employees_status"),
        sa.ForeignKeyConstraint(["tenant_id"], ["centres.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["auth_users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_employees_tenant_id"),
        sa.UniqueConstraint("tenant_id", "employee_code", name="uq_employees_tenant_code"),
    )
    op.create_index("ix_employees_tenant_status", "employees", ["tenant_id", "status"])

    op.create_table(
        "applications",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("tenant_id", sa.String(length=36), nullable=False),
        sa.Column("applicant_id", sa.String(length=36), nullable=False),
        sa.Column("assigned_employee_id", sa.String(length=36), nullable=True),
        sa.Column("application_number", sa.String(length=48), nullable=False),
        sa.Column("service_name", sa.String(length=160), nullable=False),
        sa.Column("amount_paise", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("status", sa.String(length=24), nullable=False, server_default="draft"),
        sa.Column("created_by", sa.String(length=36), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint(
            "status IN ('draft', 'submitted', 'in_progress', 'completed', 'cancelled')",
            name="ck_applications_status",
        ),
        sa.CheckConstraint("amount_paise >= 0", name="ck_applications_amount_nonneg"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "applicant_id"],
            ["applicants.tenant_id", "applicants.id"],
            ondelete="RESTRICT",
            name="fk_applications_applicant_same_tenant",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "assigned_employee_id"],
            ["employees.tenant_id", "employees.id"],
            ondelete="SET NULL",
            name="fk_applications_employee_same_tenant",
        ),
        sa.ForeignKeyConstraint(["created_by"], ["auth_users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["tenant_id"], ["centres.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_applications_tenant_id"),
        sa.UniqueConstraint("tenant_id", "application_number", name="uq_applications_tenant_num"),
    )
    op.create_index(
        "ix_applications_tenant_status_created",
        "applications",
        ["tenant_id", "status", "created_at"],
    )

    op.create_table(
        "documents",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("tenant_id", sa.String(length=36), nullable=False),
        sa.Column("application_id", sa.String(length=36), nullable=False),
        sa.Column("storage_key", sa.String(length=300), nullable=False),
        sa.Column("original_filename", sa.String(length=200), nullable=False),
        sa.Column("content_type", sa.String(length=100), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("sha256_hex", sa.String(length=64), nullable=False),
        sa.Column("uploaded_by", sa.String(length=36), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint("size_bytes >= 0", name="ck_documents_size_nonneg"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "application_id"],
            ["applications.tenant_id", "applications.id"],
            ondelete="CASCADE",
            name="fk_documents_application_same_tenant",
        ),
        sa.ForeignKeyConstraint(["tenant_id"], ["centres.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["uploaded_by"], ["auth_users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("storage_key"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_documents_tenant_id"),
    )
    op.create_index("ix_documents_tenant_application", "documents", ["tenant_id", "application_id"])

    op.create_table(
        "payments",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("tenant_id", sa.String(length=36), nullable=False),
        sa.Column("application_id", sa.String(length=36), nullable=False),
        sa.Column("amount_paise", sa.Integer(), nullable=False),
        sa.Column("method", sa.String(length=32), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False, server_default="pending"),
        sa.Column("reference_no", sa.String(length=80), nullable=True),
        sa.Column("recorded_by", sa.String(length=36), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint("amount_paise >= 0", name="ck_payments_amount_nonneg"),
        sa.CheckConstraint(
            "status IN ('pending', 'completed', 'failed', 'refunded')",
            name="ck_payments_status",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "application_id"],
            ["applications.tenant_id", "applications.id"],
            ondelete="RESTRICT",
            name="fk_payments_application_same_tenant",
        ),
        sa.ForeignKeyConstraint(["recorded_by"], ["auth_users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["tenant_id"], ["centres.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_payments_tenant_id"),
        sa.UniqueConstraint("tenant_id", "reference_no", name="uq_payments_tenant_ref"),
    )
    op.create_index("ix_payments_tenant_created", "payments", ["tenant_id", "created_at"])

    op.create_table(
        "receipts",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("tenant_id", sa.String(length=36), nullable=False),
        sa.Column("payment_id", sa.String(length=36), nullable=False),
        sa.Column("receipt_number", sa.String(length=48), nullable=False),
        sa.Column("issued_by", sa.String(length=36), nullable=True),
        sa.Column(
            "issued_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "payment_id"],
            ["payments.tenant_id", "payments.id"],
            ondelete="RESTRICT",
            name="fk_receipts_payment_same_tenant",
        ),
        sa.ForeignKeyConstraint(["issued_by"], ["auth_users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["tenant_id"], ["centres.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_receipts_tenant_id"),
        sa.UniqueConstraint("tenant_id", "receipt_number", name="uq_receipts_tenant_num"),
    )
    op.create_index("ix_receipts_tenant_issued", "receipts", ["tenant_id", "issued_at"])

    op.create_table(
        "expenses",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("tenant_id", sa.String(length=36), nullable=False),
        sa.Column("category", sa.String(length=64), nullable=False),
        sa.Column("description", sa.String(length=300), nullable=False, server_default=""),
        sa.Column("amount_paise", sa.Integer(), nullable=False),
        sa.Column("incurred_on", sa.Date(), nullable=False),
        sa.Column("recorded_by", sa.String(length=36), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint("amount_paise >= 0", name="ck_expenses_amount_nonneg"),
        sa.ForeignKeyConstraint(["recorded_by"], ["auth_users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["tenant_id"], ["centres.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_expenses_tenant_id"),
    )
    op.create_index("ix_expenses_tenant_incurred", "expenses", ["tenant_id", "incurred_on"])

    op.create_table(
        "reports",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("tenant_id", sa.String(length=36), nullable=False),
        sa.Column("report_type", sa.String(length=48), nullable=False),
        sa.Column("period_start", sa.Date(), nullable=False),
        sa.Column("period_end", sa.Date(), nullable=False),
        sa.Column("summary_json", sa.Text(), nullable=False, server_default="{}"),
        sa.Column("generated_by", sa.String(length=36), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(["generated_by"], ["auth_users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["tenant_id"], ["centres.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_reports_tenant_id"),
    )
    op.create_index("ix_reports_tenant_created", "reports", ["tenant_id", "created_at"])

    if op.get_bind().dialect.name == "postgresql":
        _apply_postgres_rls()


def downgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        _drop_postgres_rls()

    op.drop_index("ix_reports_tenant_created", table_name="reports")
    op.drop_table("reports")
    op.drop_index("ix_expenses_tenant_incurred", table_name="expenses")
    op.drop_table("expenses")
    op.drop_index("ix_receipts_tenant_issued", table_name="receipts")
    op.drop_table("receipts")
    op.drop_index("ix_payments_tenant_created", table_name="payments")
    op.drop_table("payments")
    op.drop_index("ix_documents_tenant_application", table_name="documents")
    op.drop_table("documents")
    op.drop_index("ix_applications_tenant_status_created", table_name="applications")
    op.drop_table("applications")
    op.drop_index("ix_employees_tenant_status", table_name="employees")
    op.drop_table("employees")
    op.drop_index("ix_applicants_tenant_created", table_name="applicants")
    op.drop_table("applicants")
    op.drop_index("ix_centre_audit_event_created", table_name="centre_audit_logs")
    op.drop_index("ix_centre_audit_tenant_created", table_name="centre_audit_logs")
    op.drop_table("centre_audit_logs")
    op.drop_index("ix_centre_settings_hist_tenant_ts", table_name="centre_settings_history")
    op.drop_table("centre_settings_history")
    op.drop_table("centre_settings")
    op.drop_index("ix_centre_invitations_email_status", table_name="centre_invitations")
    op.drop_index("ix_centre_invitations_tenant_status", table_name="centre_invitations")
    op.drop_table("centre_invitations")
    op.drop_index("ix_centre_members_tenant_status", table_name="centre_members")
    op.drop_index("ix_centre_members_user_status", table_name="centre_members")
    op.drop_table("centre_members")
    op.drop_index("ix_centres_status_created", table_name="centres")
    op.drop_index("ix_centres_owner_status", table_name="centres")
    op.drop_table("centres")
