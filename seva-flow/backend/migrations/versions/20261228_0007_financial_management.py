"""Phase 6 payments, receipts, refunds, expenses, daily cash & financial audit schema.

Revision ID: 0007_financial_management
Revises: 0006_document_cloud_storage
Create Date: 2026-12-28 10:15:00+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0007_financial_management"
down_revision: str | Sequence[str] | None = "0006_document_cloud_storage"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TENANT_CRUD_TABLES = (
    "receipt_number_sequences",
    "payment_transactions",
    "payment_allocations",
    "payment_receipts",
    "refund_transactions",
    "expense_categories",
    "centre_expenses",
    "daily_cash_sessions",
)

_APPEND_ONLY_TABLES = (
    "expense_approvals",
    "cash_movements",
    "financial_audit_logs",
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

    for table in _APPEND_ONLY_TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(f"CREATE POLICY {table}_select_policy ON {table} FOR SELECT USING ({expr})")
        op.execute(f"CREATE POLICY {table}_insert_policy ON {table} FOR INSERT WITH CHECK ({expr})")
        op.execute(f"CREATE POLICY {table}_update_policy ON {table} FOR UPDATE USING (false)")
        op.execute(f"CREATE POLICY {table}_delete_policy ON {table} FOR DELETE USING (false)")


def _drop_postgres_rls() -> None:
    for table in (*_TENANT_CRUD_TABLES, *_APPEND_ONLY_TABLES):
        for action in ("select", "insert", "update", "delete"):
            op.execute(f"DROP POLICY IF EXISTS {table}_{action}_policy ON {table}")
        op.execute(f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY")


def upgrade() -> None:
    money = sa.Numeric(precision=12, scale=2)

    op.create_table(
        "receipt_number_sequences",
        sa.Column("tenant_id", sa.String(length=36), nullable=False),
        sa.Column("year", sa.Integer(), nullable=False),
        sa.Column("prefix", sa.String(length=16), nullable=False, server_default="RCP"),
        sa.Column("last_number", sa.Integer(), nullable=False, server_default="0"),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(["tenant_id"], ["centres.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("tenant_id", "year"),
    )

    op.create_table(
        "payment_transactions",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("tenant_id", sa.String(length=36), nullable=False),
        sa.Column("application_id", sa.String(length=36), nullable=False),
        sa.Column("applicant_id", sa.String(length=36), nullable=False),
        sa.Column("payment_ref", sa.String(length=64), nullable=False),
        sa.Column("amount", money, nullable=False),
        sa.Column("service_charge_amount", money, nullable=False, server_default="0.00"),
        sa.Column("govt_fee_amount", money, nullable=False, server_default="0.00"),
        sa.Column("currency", sa.String(length=3), nullable=False, server_default="INR"),
        sa.Column("method", sa.String(length=24), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False, server_default="PENDING"),
        sa.Column("is_manual_entry", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("provider", sa.String(length=32), nullable=False, server_default="MANUAL"),
        sa.Column("provider_reference", sa.String(length=120), nullable=True),
        sa.Column("transaction_reference", sa.String(length=120), nullable=True),
        sa.Column("idempotency_key", sa.String(length=80), nullable=True),
        sa.Column("payment_date", sa.Date(), nullable=False),
        sa.Column("received_by", sa.String(length=36), nullable=False),
        sa.Column("verified_by", sa.String(length=36), nullable=True),
        sa.Column("verified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("notes", sa.String(length=400), nullable=False, server_default=""),
        sa.Column("cancellation_reason", sa.String(length=400), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint("amount > 0", name="ck_pay_tx_amount_pos"),
        sa.CheckConstraint("service_charge_amount >= 0", name="ck_pay_tx_svc_nonneg"),
        sa.CheckConstraint("govt_fee_amount >= 0", name="ck_pay_tx_govt_nonneg"),
        sa.CheckConstraint("currency = 'INR'", name="ck_pay_tx_currency_inr"),
        sa.CheckConstraint(
            "method IN ('CASH', 'UPI', 'CARD', 'BANK_TRANSFER', 'OTHER')",
            name="ck_pay_tx_method",
        ),
        sa.CheckConstraint(
            "status IN ('PENDING', 'PROCESSING', 'SUCCESS', 'FAILED', "
            "'PARTIALLY_PAID', 'REFUNDED', 'PARTIALLY_REFUNDED', 'CANCELLED')",
            name="ck_pay_tx_status",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "application_id"],
            ["applications.tenant_id", "applications.id"],
            ondelete="RESTRICT",
            name="fk_pay_tx_app_same_tenant",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "applicant_id"],
            ["applicants.tenant_id", "applicants.id"],
            ondelete="RESTRICT",
            name="fk_pay_tx_applicant_same_tenant",
        ),
        sa.ForeignKeyConstraint(["received_by"], ["auth_users.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["tenant_id"], ["centres.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["verified_by"], ["auth_users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_pay_tx_tenant_id"),
        sa.UniqueConstraint("tenant_id", "payment_ref", name="uq_pay_tx_tenant_ref"),
    )
    op.create_index("ix_pay_tx_tenant_date", "payment_transactions", ["tenant_id", "payment_date"])
    op.create_index("ix_pay_tx_tenant_app", "payment_transactions", ["tenant_id", "application_id"])
    op.create_index("ix_pay_tx_tenant_status", "payment_transactions", ["tenant_id", "status"])
    op.create_index(
        "uq_pay_tx_tenant_idempotency",
        "payment_transactions",
        ["tenant_id", "idempotency_key"],
        unique=True,
        postgresql_where=sa.text("idempotency_key IS NOT NULL"),
        sqlite_where=sa.text("idempotency_key IS NOT NULL"),
    )

    op.create_table(
        "payment_allocations",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("tenant_id", sa.String(length=36), nullable=False),
        sa.Column("payment_id", sa.String(length=36), nullable=False),
        sa.Column("application_id", sa.String(length=36), nullable=False),
        sa.Column("allocated_amount", money, nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint("allocated_amount > 0", name="ck_pay_alloc_pos"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "payment_id"],
            ["payment_transactions.tenant_id", "payment_transactions.id"],
            ondelete="CASCADE",
            name="fk_pay_alloc_payment_same_tenant",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "application_id"],
            ["applications.tenant_id", "applications.id"],
            ondelete="RESTRICT",
            name="fk_pay_alloc_app_same_tenant",
        ),
        sa.ForeignKeyConstraint(["tenant_id"], ["centres.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_pay_alloc_tenant_app", "payment_allocations", ["tenant_id", "application_id"]
    )

    op.create_table(
        "payment_receipts",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("tenant_id", sa.String(length=36), nullable=False),
        sa.Column("payment_id", sa.String(length=36), nullable=False),
        sa.Column("receipt_number", sa.String(length=48), nullable=False),
        sa.Column("amount_received", money, nullable=False),
        sa.Column("service_charge_amount", money, nullable=False),
        sa.Column("govt_fee_amount", money, nullable=False),
        sa.Column("previous_paid_amount", money, nullable=False),
        sa.Column("remaining_balance", money, nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False, server_default="ISSUED"),
        sa.Column("adjustment_reason", sa.String(length=400), nullable=True),
        sa.Column("issued_by", sa.String(length=36), nullable=False),
        sa.Column(
            "issued_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint(
            "status IN ('ISSUED', 'CANCELLED', 'ADJUSTED')", name="ck_pay_rcpt_status"
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "payment_id"],
            ["payment_transactions.tenant_id", "payment_transactions.id"],
            ondelete="RESTRICT",
            name="fk_pay_receipt_payment_same_tenant",
        ),
        sa.ForeignKeyConstraint(["issued_by"], ["auth_users.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["tenant_id"], ["centres.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("payment_id", name="uq_pay_receipts_payment"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_pay_receipts_tenant_id"),
        sa.UniqueConstraint("tenant_id", "receipt_number", name="uq_pay_receipts_tenant_num"),
    )
    op.create_index("ix_pay_receipts_tenant_issued", "payment_receipts", ["tenant_id", "issued_at"])

    op.create_table(
        "refund_transactions",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("tenant_id", sa.String(length=36), nullable=False),
        sa.Column("payment_id", sa.String(length=36), nullable=False),
        sa.Column("refund_reference", sa.String(length=64), nullable=False),
        sa.Column("refund_type", sa.String(length=16), nullable=False),
        sa.Column("amount", money, nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False, server_default="REQUESTED"),
        sa.Column("is_manual_refund", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("reason", sa.String(length=500), nullable=False),
        sa.Column("idempotency_key", sa.String(length=80), nullable=True),
        sa.Column("requested_by", sa.String(length=36), nullable=False),
        sa.Column("approved_by", sa.String(length=36), nullable=True),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint("amount > 0", name="ck_refund_amount_pos"),
        sa.CheckConstraint("refund_type IN ('FULL', 'PARTIAL')", name="ck_refund_type"),
        sa.CheckConstraint(
            "status IN ('REQUESTED', 'APPROVED', 'COMPLETED', 'REJECTED')",
            name="ck_refund_status",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "payment_id"],
            ["payment_transactions.tenant_id", "payment_transactions.id"],
            ondelete="RESTRICT",
            name="fk_refund_payment_same_tenant",
        ),
        sa.ForeignKeyConstraint(["approved_by"], ["auth_users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["requested_by"], ["auth_users.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["tenant_id"], ["centres.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("refund_reference"),
    )
    op.create_index("ix_refund_tenant_payment", "refund_transactions", ["tenant_id", "payment_id"])
    op.create_index(
        "uq_refund_tenant_idempotency",
        "refund_transactions",
        ["tenant_id", "idempotency_key"],
        unique=True,
        postgresql_where=sa.text("idempotency_key IS NOT NULL"),
        sqlite_where=sa.text("idempotency_key IS NOT NULL"),
    )

    op.create_table(
        "expense_categories",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("tenant_id", sa.String(length=36), nullable=False),
        sa.Column("code", sa.String(length=40), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(["tenant_id"], ["centres.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "code", name="uq_exp_cat_tenant_code"),
    )

    op.create_table(
        "centre_expenses",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("tenant_id", sa.String(length=36), nullable=False),
        sa.Column("category", sa.String(length=64), nullable=False),
        sa.Column("description", sa.String(length=400), nullable=False),
        sa.Column("amount", money, nullable=False),
        sa.Column("expense_date", sa.Date(), nullable=False),
        sa.Column("payment_method", sa.String(length=24), nullable=False),
        sa.Column("vendor_name", sa.String(length=160), nullable=False, server_default=""),
        sa.Column("reference_no", sa.String(length=80), nullable=True),
        sa.Column("attachment_document_id", sa.String(length=36), nullable=True),
        sa.Column("status", sa.String(length=20), nullable=False, server_default="PENDING"),
        sa.Column("rejection_reason", sa.String(length=400), nullable=True),
        sa.Column("created_by", sa.String(length=36), nullable=False),
        sa.Column("approved_by", sa.String(length=36), nullable=True),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint("amount > 0", name="ck_centre_exp_amount_pos"),
        sa.CheckConstraint(
            "payment_method IN ('CASH', 'UPI', 'CARD', 'BANK_TRANSFER', 'OTHER')",
            name="ck_centre_exp_method",
        ),
        sa.CheckConstraint(
            "status IN ('PENDING', 'APPROVED', 'REJECTED', 'REVERSED')",
            name="ck_centre_exp_status",
        ),
        sa.ForeignKeyConstraint(["approved_by"], ["auth_users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["created_by"], ["auth_users.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["tenant_id"], ["centres.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_centre_exp_tenant_id"),
    )
    op.create_index("ix_centre_exp_tenant_date", "centre_expenses", ["tenant_id", "expense_date"])
    op.create_index("ix_centre_exp_tenant_status", "centre_expenses", ["tenant_id", "status"])

    op.create_table(
        "expense_approvals",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("tenant_id", sa.String(length=36), nullable=False),
        sa.Column("expense_id", sa.String(length=36), nullable=False),
        sa.Column("decided_by", sa.String(length=36), nullable=False),
        sa.Column("decision", sa.String(length=20), nullable=False),
        sa.Column("reason", sa.String(length=400), nullable=False, server_default=""),
        sa.Column(
            "decided_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint(
            "decision IN ('APPROVED', 'REJECTED', 'REVERSED')", name="ck_exp_appr_dec"
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "expense_id"],
            ["centre_expenses.tenant_id", "centre_expenses.id"],
            ondelete="CASCADE",
            name="fk_exp_appr_expense_same_tenant",
        ),
        sa.ForeignKeyConstraint(["decided_by"], ["auth_users.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["tenant_id"], ["centres.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )

    op.create_table(
        "daily_cash_sessions",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("tenant_id", sa.String(length=36), nullable=False),
        sa.Column("session_date", sa.Date(), nullable=False),
        sa.Column("opening_cash", money, nullable=False),
        sa.Column("cash_collections", money, nullable=False, server_default="0.00"),
        sa.Column("cash_expenses", money, nullable=False, server_default="0.00"),
        sa.Column("cash_refunds", money, nullable=False, server_default="0.00"),
        sa.Column("cash_withdrawals", money, nullable=False, server_default="0.00"),
        sa.Column("expected_closing_cash", money, nullable=False, server_default="0.00"),
        sa.Column("actual_closing_cash", money, nullable=True),
        sa.Column("cash_difference", money, nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="OPEN"),
        sa.Column("opened_by", sa.String(length=36), nullable=False),
        sa.Column("closed_by", sa.String(length=36), nullable=True),
        sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("closing_notes", sa.String(length=500), nullable=False, server_default=""),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint("opening_cash >= 0", name="ck_cash_sess_open_nonneg"),
        sa.CheckConstraint("status IN ('OPEN', 'CLOSED')", name="ck_cash_sess_status"),
        sa.ForeignKeyConstraint(["closed_by"], ["auth_users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["opened_by"], ["auth_users.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["tenant_id"], ["centres.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_cash_sess_tenant_id"),
        sa.UniqueConstraint("tenant_id", "session_date", name="uq_cash_sess_tenant_date"),
    )

    op.create_table(
        "cash_movements",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("tenant_id", sa.String(length=36), nullable=False),
        sa.Column("session_id", sa.String(length=36), nullable=False),
        sa.Column("movement_type", sa.String(length=24), nullable=False),
        sa.Column("amount", money, nullable=False),
        sa.Column("reference_type", sa.String(length=40), nullable=False),
        sa.Column("reference_id", sa.String(length=64), nullable=False),
        sa.Column("note", sa.String(length=300), nullable=False, server_default=""),
        sa.Column("recorded_by", sa.String(length=36), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint("amount > 0", name="ck_cash_mov_amount_pos"),
        sa.CheckConstraint(
            "movement_type IN ('COLLECTION', 'EXPENSE', 'REFUND', 'WITHDRAWAL', 'ADJUSTMENT')",
            name="ck_cash_mov_type",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "session_id"],
            ["daily_cash_sessions.tenant_id", "daily_cash_sessions.id"],
            ondelete="RESTRICT",
            name="fk_cash_mov_session_same_tenant",
        ),
        sa.ForeignKeyConstraint(["recorded_by"], ["auth_users.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["tenant_id"], ["centres.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_cash_mov_tenant_session", "cash_movements", ["tenant_id", "session_id"])

    op.create_table(
        "financial_audit_logs",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("tenant_id", sa.String(length=36), nullable=False),
        sa.Column("actor_user_id", sa.String(length=36), nullable=True),
        sa.Column("event_type", sa.String(length=64), nullable=False),
        sa.Column("resource_type", sa.String(length=48), nullable=False),
        sa.Column("resource_id", sa.String(length=80), nullable=True),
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
    op.create_index("ix_fin_audit_tenant_ts", "financial_audit_logs", ["tenant_id", "created_at"])
    op.create_index("ix_fin_audit_event_ts", "financial_audit_logs", ["event_type", "created_at"])

    op.create_table(
        "payment_webhook_events",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("provider", sa.String(length=32), nullable=False),
        sa.Column("provider_event_id", sa.String(length=120), nullable=False),
        sa.Column("signature_valid", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("processed", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("payload_sha256", sa.String(length=64), nullable=False),
        sa.Column(
            "received_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("provider", "provider_event_id", name="uq_webhook_provider_event"),
    )

    if op.get_bind().dialect.name == "postgresql":
        _apply_postgres_rls()


def downgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        _drop_postgres_rls()

    op.drop_table("payment_webhook_events")
    op.drop_index("ix_fin_audit_event_ts", table_name="financial_audit_logs")
    op.drop_index("ix_fin_audit_tenant_ts", table_name="financial_audit_logs")
    op.drop_table("financial_audit_logs")
    op.drop_index("ix_cash_mov_tenant_session", table_name="cash_movements")
    op.drop_table("cash_movements")
    op.drop_table("daily_cash_sessions")
    op.drop_table("expense_approvals")
    op.drop_index("ix_centre_exp_tenant_status", table_name="centre_expenses")
    op.drop_index("ix_centre_exp_tenant_date", table_name="centre_expenses")
    op.drop_table("centre_expenses")
    op.drop_table("expense_categories")
    op.drop_index("uq_refund_tenant_idempotency", table_name="refund_transactions")
    op.drop_index("ix_refund_tenant_payment", table_name="refund_transactions")
    op.drop_table("refund_transactions")
    op.drop_index("ix_pay_receipts_tenant_issued", table_name="payment_receipts")
    op.drop_table("payment_receipts")
    op.drop_index("ix_pay_alloc_tenant_app", table_name="payment_allocations")
    op.drop_table("payment_allocations")
    op.drop_index("uq_pay_tx_tenant_idempotency", table_name="payment_transactions")
    op.drop_index("ix_pay_tx_tenant_status", table_name="payment_transactions")
    op.drop_index("ix_pay_tx_tenant_app", table_name="payment_transactions")
    op.drop_index("ix_pay_tx_tenant_date", table_name="payment_transactions")
    op.drop_table("payment_transactions")
    op.drop_table("receipt_number_sequences")
