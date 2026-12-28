"""Phase 10 SaaS platform administration, subscriptions, billing, metering, support & RLS.

Revision ID: 0011_saas_billing
Revises: 0010_analytics_bi
Create Date: 2026-12-28 18:00:00+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0011_saas_billing"
down_revision: str | Sequence[str] | None = "0010_analytics_bi"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TENANT_CRUD_TABLES = (
    "centre_subscriptions",
    "subscription_invoices",
    "subscription_payments",
    "subscription_refunds",
    "subscription_usage_events",
    "subscription_usage_counters",
    "subscription_plan_changes",
    "support_tickets",
    "support_ticket_messages",
)


def _apply_postgres_rls() -> None:
    expr = "tenant_id = NULLIF(current_setting('app.current_tenant_id', true), '')"
    adm = "current_setting('app.is_platform_admin', true) = 'true'"
    for table in _TENANT_CRUD_TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY {table}_select_policy ON {table} FOR SELECT USING ({expr} OR {adm})"
        )
        op.execute(
            f"CREATE POLICY {table}_insert_policy ON {table} FOR INSERT WITH CHECK ({expr} OR {adm})"
        )
        op.execute(
            f"CREATE POLICY {table}_update_policy ON {table} "
            f"FOR UPDATE USING ({expr} OR {adm}) WITH CHECK ({expr} OR {adm})"
        )
        op.execute(
            f"CREATE POLICY {table}_delete_policy ON {table} FOR DELETE USING ({expr} OR {adm})"
        )

    for table in ("subscription_history", "platform_audit_logs"):
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY {table}_select_policy ON {table} FOR SELECT USING ({expr} OR {adm})"
        )
        op.execute(
            f"CREATE POLICY {table}_insert_policy ON {table} "
            f"FOR INSERT WITH CHECK (tenant_id IS NULL OR {expr} OR {adm})"
        )
        op.execute(f"CREATE POLICY {table}_update_policy ON {table} FOR UPDATE USING (false)")
        op.execute(f"CREATE POLICY {table}_delete_policy ON {table} FOR DELETE USING (false)")


def _drop_postgres_rls() -> None:
    for table in (*_TENANT_CRUD_TABLES, "subscription_history", "platform_audit_logs"):
        for action in ("select", "insert", "update", "delete"):
            op.execute(f"DROP POLICY IF EXISTS {table}_{action}_policy ON {table}")
        op.execute(f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY")


def upgrade() -> None:
    money = sa.Numeric(precision=12, scale=2)
    pct = sa.Numeric(precision=5, scale=2)

    op.create_table(
        "subscription_plans",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("code", sa.String(length=40), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("description", sa.String(length=400), nullable=False, server_default=""),
        sa.Column("monthly_price_inr", money, nullable=False),
        sa.Column("annual_price_inr", money, nullable=False),
        sa.Column("tax_rate_pct", pct, nullable=False, server_default="0.00"),
        sa.Column("trial_days", sa.Integer(), nullable=False, server_default="14"),
        sa.Column("is_custom_enterprise", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint("monthly_price_inr >= 0", name="ck_sub_plan_m_nonneg"),
        sa.CheckConstraint("annual_price_inr >= 0", name="ck_sub_plan_y_nonneg"),
        sa.CheckConstraint("tax_rate_pct >= 0 AND tax_rate_pct <= 100", name="ck_sub_plan_tax"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("code"),
    )

    op.create_table(
        "plan_entitlements",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("plan_id", sa.String(length=36), nullable=False),
        sa.Column("entitlement_key", sa.String(length=64), nullable=False),
        sa.Column("limit_value_int", sa.BigInteger(), nullable=True),
        sa.Column("feature_enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(["plan_id"], ["subscription_plans.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("plan_id", "entitlement_key", name="uq_plan_entitlement_key"),
    )

    op.create_table(
        "centre_subscriptions",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("tenant_id", sa.String(length=36), nullable=False),
        sa.Column("plan_id", sa.String(length=36), nullable=False),
        sa.Column("billing_cycle", sa.String(length=16), nullable=False, server_default="MONTHLY"),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("is_current", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("trial_start_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("trial_end_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("current_period_start", sa.DateTime(timezone=True), nullable=False),
        sa.Column("current_period_end", sa.DateTime(timezone=True), nullable=False),
        sa.Column("next_billing_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("pending_downgrade_plan_id", sa.String(length=36), nullable=True),
        sa.Column("cancel_at_period_end", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("cancelled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("cancellation_reason", sa.String(length=400), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint("billing_cycle IN ('MONTHLY', 'YEARLY')", name="ck_centre_sub_cycle"),
        sa.CheckConstraint(
            "status IN ('TRIAL', 'ACTIVE', 'PAST_DUE', 'PAYMENT_PENDING', "
            "'CANCELLED', 'EXPIRED', 'SUSPENDED')",
            name="ck_centre_sub_status",
        ),
        sa.ForeignKeyConstraint(
            ["pending_downgrade_plan_id"], ["subscription_plans.id"], ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(["plan_id"], ["subscription_plans.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["tenant_id"], ["centres.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_centre_sub_tenant_id"),
    )
    op.create_index("ix_centre_sub_tenant_status", "centre_subscriptions", ["tenant_id", "status"])

    op.create_table(
        "subscription_history",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("tenant_id", sa.String(length=36), nullable=False),
        sa.Column("subscription_id", sa.String(length=36), nullable=False),
        sa.Column("event_type", sa.String(length=64), nullable=False),
        sa.Column("previous_status", sa.String(length=24), nullable=True),
        sa.Column("new_status", sa.String(length=24), nullable=True),
        sa.Column("previous_plan_id", sa.String(length=36), nullable=True),
        sa.Column("new_plan_id", sa.String(length=36), nullable=True),
        sa.Column("actor_user_id", sa.String(length=36), nullable=True),
        sa.Column("reason", sa.String(length=400), nullable=False, server_default=""),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(["actor_user_id"], ["auth_users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "subscription_id"],
            ["centre_subscriptions.tenant_id", "centre_subscriptions.id"],
            ondelete="CASCADE",
            name="fk_sub_hist_sub_same_tenant",
        ),
        sa.ForeignKeyConstraint(["tenant_id"], ["centres.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_sub_hist_tenant_ts", "subscription_history", ["tenant_id", "created_at"])

    op.create_table(
        "subscription_invoice_sequences",
        sa.Column("year", sa.Integer(), nullable=False),
        sa.Column("prefix", sa.String(length=16), nullable=False, server_default="SFINV"),
        sa.Column("last_number", sa.Integer(), nullable=False, server_default="0"),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.PrimaryKeyConstraint("year"),
    )

    op.create_table(
        "subscription_invoices",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("tenant_id", sa.String(length=36), nullable=False),
        sa.Column("subscription_id", sa.String(length=36), nullable=False),
        sa.Column("invoice_number", sa.String(length=48), nullable=False),
        sa.Column("billing_cycle", sa.String(length=16), nullable=False),
        sa.Column("subtotal_inr", money, nullable=False),
        sa.Column("discount_inr", money, nullable=False, server_default="0.00"),
        sa.Column("taxable_amount_inr", money, nullable=False),
        sa.Column("tax_rate_pct", pct, nullable=False, server_default="0.00"),
        sa.Column("tax_amount_inr", money, nullable=False, server_default="0.00"),
        sa.Column("total_amount_inr", money, nullable=False),
        sa.Column("currency", sa.String(length=3), nullable=False, server_default="INR"),
        sa.Column(
            "is_gst_verified_tax_invoice", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
        sa.Column("status", sa.String(length=24), nullable=False, server_default="PENDING"),
        sa.Column("idempotency_key", sa.String(length=100), nullable=True),
        sa.Column(
            "issued_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("due_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("paid_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("currency = 'INR'", name="ck_sub_inv_currency"),
        sa.CheckConstraint("total_amount_inr >= 0", name="ck_sub_inv_total_nonneg"),
        sa.CheckConstraint(
            "status IN ('PENDING', 'PAID', 'FAILED', 'VOID', 'REFUNDED', 'PARTIALLY_REFUNDED')",
            name="ck_sub_inv_status",
        ),
        sa.ForeignKeyConstraint(["tenant_id"], ["centres.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("invoice_number"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_sub_inv_tenant_id"),
    )
    op.create_index(
        "uq_sub_inv_idem",
        "subscription_invoices",
        ["tenant_id", "idempotency_key"],
        unique=True,
    )

    op.create_table(
        "subscription_payments",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("tenant_id", sa.String(length=36), nullable=False),
        sa.Column("invoice_id", sa.String(length=36), nullable=False),
        sa.Column("payment_reference", sa.String(length=64), nullable=False),
        sa.Column("provider", sa.String(length=24), nullable=False),
        sa.Column("provider_order_id", sa.String(length=120), nullable=True),
        sa.Column("provider_payment_id", sa.String(length=120), nullable=True),
        sa.Column("amount_inr", money, nullable=False),
        sa.Column("currency", sa.String(length=3), nullable=False, server_default="INR"),
        sa.Column("status", sa.String(length=24), nullable=False, server_default="CREATED"),
        sa.Column("signature_verified", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("idempotency_key", sa.String(length=100), nullable=True),
        sa.Column("verified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint("amount_inr > 0", name="ck_sub_pay_amt_pos"),
        sa.CheckConstraint(
            "status IN ('CREATED', 'VERIFIED_SUCCESS', 'FAILED', 'REFUNDED')",
            name="ck_sub_pay_status",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "invoice_id"],
            ["subscription_invoices.tenant_id", "subscription_invoices.id"],
            ondelete="RESTRICT",
            name="fk_sub_pay_inv_same_tenant",
        ),
        sa.ForeignKeyConstraint(["tenant_id"], ["centres.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("payment_reference"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_sub_pay_tenant_id"),
    )
    op.create_index(
        "uq_sub_pay_idem", "subscription_payments", ["tenant_id", "idempotency_key"], unique=True
    )

    op.create_table(
        "subscription_refunds",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("tenant_id", sa.String(length=36), nullable=False),
        sa.Column("payment_id", sa.String(length=36), nullable=False),
        sa.Column("refund_reference", sa.String(length=64), nullable=False),
        sa.Column("amount_inr", money, nullable=False),
        sa.Column("reason", sa.String(length=400), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False, server_default="COMPLETED"),
        sa.Column("is_manual_refund", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("processed_by", sa.String(length=36), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint("amount_inr > 0", name="ck_sub_ref_amt_pos"),
        sa.ForeignKeyConstraint(["processed_by"], ["auth_users.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "payment_id"],
            ["subscription_payments.tenant_id", "subscription_payments.id"],
            ondelete="RESTRICT",
            name="fk_sub_ref_pay_same_tenant",
        ),
        sa.ForeignKeyConstraint(["tenant_id"], ["centres.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("refund_reference"),
    )

    op.create_table(
        "subscription_usage_events",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("tenant_id", sa.String(length=36), nullable=False),
        sa.Column("metric_key", sa.String(length=64), nullable=False),
        sa.Column("period_key", sa.String(length=7), nullable=False),
        sa.Column("quantity", sa.BigInteger(), nullable=False),
        sa.Column("idempotency_key", sa.String(length=120), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint("quantity > 0", name="ck_sub_usage_qty_pos"),
        sa.ForeignKeyConstraint(["tenant_id"], ["centres.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "idempotency_key", name="uq_sub_usage_evt_idem"),
    )

    op.create_table(
        "subscription_usage_counters",
        sa.Column("tenant_id", sa.String(length=36), nullable=False),
        sa.Column("period_key", sa.String(length=7), nullable=False),
        sa.Column("metric_key", sa.String(length=64), nullable=False),
        sa.Column("used_value", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(["tenant_id"], ["centres.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("tenant_id", "period_key", "metric_key"),
    )

    op.create_table(
        "subscription_plan_changes",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("tenant_id", sa.String(length=36), nullable=False),
        sa.Column("subscription_id", sa.String(length=36), nullable=False),
        sa.Column("from_plan_id", sa.String(length=36), nullable=False),
        sa.Column("to_plan_id", sa.String(length=36), nullable=False),
        sa.Column("change_type", sa.String(length=16), nullable=False),
        sa.Column("price_difference_inr", money, nullable=False),
        sa.Column("tax_amount_inr", money, nullable=False),
        sa.Column("effective_mode", sa.String(length=16), nullable=False),
        sa.Column("confirmed_by", sa.String(length=36), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint("change_type IN ('UPGRADE', 'DOWNGRADE')", name="ck_sub_chg_type"),
        sa.CheckConstraint("effective_mode IN ('IMMEDIATE', 'NEXT_CYCLE')", name="ck_sub_chg_mode"),
        sa.ForeignKeyConstraint(["confirmed_by"], ["auth_users.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["tenant_id"], ["centres.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )

    op.create_table(
        "subscription_webhook_events",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("provider", sa.String(length=32), nullable=False),
        sa.Column("provider_event_id", sa.String(length=160), nullable=False),
        sa.Column("signature_valid", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("processed", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("outcome", sa.String(length=48), nullable=False, server_default="RECEIVED"),
        sa.Column("payload_sha256", sa.String(length=64), nullable=False),
        sa.Column(
            "received_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("provider", "provider_event_id", name="uq_sub_wh_provider_event"),
    )

    op.create_table(
        "platform_settings",
        sa.Column("setting_key", sa.String(length=80), nullable=False),
        sa.Column("setting_value", sa.Text(), nullable=False),
        sa.Column("updated_by", sa.String(length=36), nullable=True),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(["updated_by"], ["auth_users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("setting_key"),
    )

    op.create_table(
        "support_tickets",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("tenant_id", sa.String(length=36), nullable=False),
        sa.Column("created_by", sa.String(length=36), nullable=False),
        sa.Column("category", sa.String(length=48), nullable=False),
        sa.Column("subject", sa.String(length=180), nullable=False),
        sa.Column("priority", sa.String(length=16), nullable=False, server_default="NORMAL"),
        sa.Column("status", sa.String(length=24), nullable=False, server_default="OPEN"),
        sa.Column("assigned_to_user_id", sa.String(length=36), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint(
            "status IN ('OPEN', 'IN_PROGRESS', 'WAITING_FOR_CUSTOMER', 'RESOLVED', 'CLOSED')",
            name="ck_support_status",
        ),
        sa.CheckConstraint(
            "priority IN ('LOW', 'NORMAL', 'HIGH', 'URGENT')", name="ck_support_prio"
        ),
        sa.ForeignKeyConstraint(["assigned_to_user_id"], ["auth_users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["created_by"], ["auth_users.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["tenant_id"], ["centres.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_support_ticket_tenant_id"),
    )

    op.create_table(
        "support_ticket_messages",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("tenant_id", sa.String(length=36), nullable=False),
        sa.Column("ticket_id", sa.String(length=36), nullable=False),
        sa.Column("author_user_id", sa.String(length=36), nullable=False),
        sa.Column("visibility", sa.String(length=16), nullable=False, server_default="PUBLIC"),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint("visibility IN ('INTERNAL', 'PUBLIC')", name="ck_support_msg_vis"),
        sa.ForeignKeyConstraint(["author_user_id"], ["auth_users.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "ticket_id"],
            ["support_tickets.tenant_id", "support_tickets.id"],
            ondelete="CASCADE",
            name="fk_support_msg_ticket_same_tenant",
        ),
        sa.ForeignKeyConstraint(["tenant_id"], ["centres.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )

    op.create_table(
        "platform_audit_logs",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("tenant_id", sa.String(length=36), nullable=True),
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
        sa.ForeignKeyConstraint(["tenant_id"], ["centres.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_plat_audit_ts", "platform_audit_logs", ["created_at"])
    op.create_index("ix_plat_audit_event_ts", "platform_audit_logs", ["event_type", "created_at"])

    if op.get_bind().dialect.name == "postgresql":
        _apply_postgres_rls()


def downgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        _drop_postgres_rls()

    op.drop_index("ix_plat_audit_event_ts", table_name="platform_audit_logs")
    op.drop_index("ix_plat_audit_ts", table_name="platform_audit_logs")
    op.drop_table("platform_audit_logs")
    op.drop_table("support_ticket_messages")
    op.drop_table("support_tickets")
    op.drop_table("platform_settings")
    op.drop_table("subscription_webhook_events")
    op.drop_table("subscription_plan_changes")
    op.drop_table("subscription_usage_counters")
    op.drop_table("subscription_usage_events")
    op.drop_table("subscription_refunds")
    op.drop_index("uq_sub_pay_idem", table_name="subscription_payments")
    op.drop_table("subscription_payments")
    op.drop_index("uq_sub_inv_idem", table_name="subscription_invoices")
    op.drop_table("subscription_invoices")
    op.drop_table("subscription_invoice_sequences")
    op.drop_index("ix_sub_hist_tenant_ts", table_name="subscription_history")
    op.drop_table("subscription_history")
    op.drop_index("ix_centre_sub_tenant_status", table_name="centre_subscriptions")
    op.drop_table("centre_subscriptions")
    op.drop_table("plan_entitlements")
    op.drop_table("subscription_plans")
