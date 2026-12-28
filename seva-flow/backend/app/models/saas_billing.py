"""Phase 10 SaaS platform administration, subscriptions, billing, metering & support models.

Strictly separate from Phase 6 centre customer payments (`payment_transactions`).
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import (
    BigInteger,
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

MONEY = Numeric(precision=12, scale=2)
PCT = Numeric(precision=5, scale=2)


def _utcnow() -> datetime:
    return datetime.now(tz=UTC)


class SubscriptionPlan(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    __tablename__ = "subscription_plans"
    __table_args__ = (
        CheckConstraint("monthly_price_inr >= 0", name="ck_sub_plan_m_nonneg"),
        CheckConstraint("annual_price_inr >= 0", name="ck_sub_plan_y_nonneg"),
        CheckConstraint("tax_rate_pct >= 0 AND tax_rate_pct <= 100", name="ck_sub_plan_tax"),
    )

    code: Mapped[str] = mapped_column(String(40), nullable=False, unique=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    description: Mapped[str] = mapped_column(String(400), nullable=False, default="")
    monthly_price_inr: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    annual_price_inr: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    tax_rate_pct: Mapped[Decimal] = mapped_column(
        PCT, nullable=False, default=Decimal("0.00"), server_default="0.00"
    )
    trial_days: Mapped[int] = mapped_column(
        Integer, nullable=False, default=14, server_default="14"
    )
    is_custom_enterprise: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )


class PlanEntitlement(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    __tablename__ = "plan_entitlements"
    __table_args__ = (
        UniqueConstraint("plan_id", "entitlement_key", name="uq_plan_entitlement_key"),
    )

    plan_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("subscription_plans.id", ondelete="CASCADE"), nullable=False
    )
    entitlement_key: Mapped[str] = mapped_column(String(64), nullable=False)
    limit_value_int: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    feature_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )


class CentreSubscription(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    __tablename__ = "centre_subscriptions"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_centre_sub_tenant_id"),
        CheckConstraint("billing_cycle IN ('MONTHLY', 'YEARLY')", name="ck_centre_sub_cycle"),
        CheckConstraint(
            "status IN ('TRIAL', 'ACTIVE', 'PAST_DUE', 'PAYMENT_PENDING', "
            "'CANCELLED', 'EXPIRED', 'SUSPENDED')",
            name="ck_centre_sub_status",
        ),
        Index("ix_centre_sub_tenant_status", "tenant_id", "status"),
    )

    tenant_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("centres.id", ondelete="CASCADE"), nullable=False
    )
    plan_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("subscription_plans.id", ondelete="RESTRICT"), nullable=False
    )
    billing_cycle: Mapped[str] = mapped_column(String(16), nullable=False, default="MONTHLY")
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    is_current: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )
    trial_start_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    trial_end_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    current_period_start: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    current_period_end: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    next_billing_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    pending_downgrade_plan_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("subscription_plans.id", ondelete="SET NULL"), nullable=True
    )
    cancel_at_period_end: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    cancellation_reason: Mapped[str | None] = mapped_column(String(400), nullable=True)


class SubscriptionHistory(Base, UUIDPrimaryKeyMixin):
    """Append-only subscription lifecycle audit record."""

    __tablename__ = "subscription_history"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "subscription_id"],
            ["centre_subscriptions.tenant_id", "centre_subscriptions.id"],
            ondelete="CASCADE",
            name="fk_sub_hist_sub_same_tenant",
        ),
        Index("ix_sub_hist_tenant_ts", "tenant_id", "created_at"),
    )

    tenant_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("centres.id", ondelete="CASCADE"), nullable=False
    )
    subscription_id: Mapped[str] = mapped_column(String(36), nullable=False)
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    previous_status: Mapped[str | None] = mapped_column(String(24), nullable=True)
    new_status: Mapped[str | None] = mapped_column(String(24), nullable=True)
    previous_plan_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    new_plan_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    actor_user_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("auth_users.id", ondelete="SET NULL"), nullable=True
    )
    reason: Mapped[str] = mapped_column(String(400), nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, server_default=func.now()
    )


class SubscriptionInvoiceSequence(Base):
    __tablename__ = "subscription_invoice_sequences"

    year: Mapped[int] = mapped_column(Integer, primary_key=True)
    prefix: Mapped[str] = mapped_column(String(16), nullable=False, default="SFINV")
    last_number: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, server_default=func.now()
    )


class SubscriptionInvoice(Base, UUIDPrimaryKeyMixin):
    """Immutable SaaS subscription invoice (separate from centre customer receipts)."""

    __tablename__ = "subscription_invoices"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_sub_inv_tenant_id"),
        Index("uq_sub_inv_idem", "tenant_id", "idempotency_key", unique=True),
        CheckConstraint("currency = 'INR'", name="ck_sub_inv_currency"),
        CheckConstraint("total_amount_inr >= 0", name="ck_sub_inv_total_nonneg"),
        CheckConstraint(
            "status IN ('PENDING', 'PAID', 'FAILED', 'VOID', 'REFUNDED', 'PARTIALLY_REFUNDED')",
            name="ck_sub_inv_status",
        ),
    )

    tenant_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("centres.id", ondelete="CASCADE"), nullable=False
    )
    subscription_id: Mapped[str] = mapped_column(String(36), nullable=False)
    invoice_number: Mapped[str] = mapped_column(String(48), nullable=False, unique=True)
    billing_cycle: Mapped[str] = mapped_column(String(16), nullable=False)
    subtotal_inr: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    discount_inr: Mapped[Decimal] = mapped_column(MONEY, nullable=False, default=Decimal("0.00"))
    taxable_amount_inr: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    tax_rate_pct: Mapped[Decimal] = mapped_column(PCT, nullable=False, default=Decimal("0.00"))
    tax_amount_inr: Mapped[Decimal] = mapped_column(MONEY, nullable=False, default=Decimal("0.00"))
    total_amount_inr: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False, default="INR")
    is_gst_verified_tax_invoice: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="PENDING")
    idempotency_key: Mapped[str | None] = mapped_column(String(100), nullable=True)
    issued_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, server_default=func.now()
    )
    due_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    paid_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class SubscriptionPayment(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    __tablename__ = "subscription_payments"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_sub_pay_tenant_id"),
        Index("uq_sub_pay_idem", "tenant_id", "idempotency_key", unique=True),
        ForeignKeyConstraint(
            ["tenant_id", "invoice_id"],
            ["subscription_invoices.tenant_id", "subscription_invoices.id"],
            ondelete="RESTRICT",
            name="fk_sub_pay_inv_same_tenant",
        ),
        CheckConstraint("amount_inr > 0", name="ck_sub_pay_amt_pos"),
        CheckConstraint(
            "status IN ('CREATED', 'VERIFIED_SUCCESS', 'FAILED', 'REFUNDED')",
            name="ck_sub_pay_status",
        ),
    )

    tenant_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("centres.id", ondelete="CASCADE"), nullable=False
    )
    invoice_id: Mapped[str] = mapped_column(String(36), nullable=False)
    payment_reference: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    provider: Mapped[str] = mapped_column(String(24), nullable=False)
    provider_order_id: Mapped[str | None] = mapped_column(String(120), nullable=True)
    provider_payment_id: Mapped[str | None] = mapped_column(String(120), nullable=True)
    amount_inr: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False, default="INR")
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="CREATED")
    signature_verified: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    idempotency_key: Mapped[str | None] = mapped_column(String(100), nullable=True)
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class SubscriptionRefund(Base, UUIDPrimaryKeyMixin):
    __tablename__ = "subscription_refunds"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "payment_id"],
            ["subscription_payments.tenant_id", "subscription_payments.id"],
            ondelete="RESTRICT",
            name="fk_sub_ref_pay_same_tenant",
        ),
        CheckConstraint("amount_inr > 0", name="ck_sub_ref_amt_pos"),
    )

    tenant_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("centres.id", ondelete="CASCADE"), nullable=False
    )
    payment_id: Mapped[str] = mapped_column(String(36), nullable=False)
    refund_reference: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    amount_inr: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    reason: Mapped[str] = mapped_column(String(400), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="COMPLETED")
    is_manual_refund: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )
    processed_by: Mapped[str] = mapped_column(
        String(36), ForeignKey("auth_users.id", ondelete="RESTRICT"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, server_default=func.now()
    )


class SubscriptionUsageEvent(Base, UUIDPrimaryKeyMixin):
    __tablename__ = "subscription_usage_events"
    __table_args__ = (
        UniqueConstraint("tenant_id", "idempotency_key", name="uq_sub_usage_evt_idem"),
        CheckConstraint("quantity > 0", name="ck_sub_usage_qty_pos"),
    )

    tenant_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("centres.id", ondelete="CASCADE"), nullable=False
    )
    metric_key: Mapped[str] = mapped_column(String(64), nullable=False)
    period_key: Mapped[str] = mapped_column(String(7), nullable=False)
    quantity: Mapped[int] = mapped_column(BigInteger, nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(120), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, server_default=func.now()
    )


class SubscriptionUsageCounter(Base):
    __tablename__ = "subscription_usage_counters"

    tenant_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("centres.id", ondelete="CASCADE"), primary_key=True
    )
    period_key: Mapped[str] = mapped_column(String(7), primary_key=True)
    metric_key: Mapped[str] = mapped_column(String(64), primary_key=True)
    used_value: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, server_default=func.now()
    )


class SubscriptionPlanChange(Base, UUIDPrimaryKeyMixin):
    __tablename__ = "subscription_plan_changes"
    __table_args__ = (
        CheckConstraint("change_type IN ('UPGRADE', 'DOWNGRADE')", name="ck_sub_chg_type"),
        CheckConstraint("effective_mode IN ('IMMEDIATE', 'NEXT_CYCLE')", name="ck_sub_chg_mode"),
    )

    tenant_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("centres.id", ondelete="CASCADE"), nullable=False
    )
    subscription_id: Mapped[str] = mapped_column(String(36), nullable=False)
    from_plan_id: Mapped[str] = mapped_column(String(36), nullable=False)
    to_plan_id: Mapped[str] = mapped_column(String(36), nullable=False)
    change_type: Mapped[str] = mapped_column(String(16), nullable=False)
    price_difference_inr: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    tax_amount_inr: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    effective_mode: Mapped[str] = mapped_column(String(16), nullable=False)
    confirmed_by: Mapped[str] = mapped_column(
        String(36), ForeignKey("auth_users.id", ondelete="RESTRICT"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, server_default=func.now()
    )


class SubscriptionWebhookEvent(Base, UUIDPrimaryKeyMixin):
    __tablename__ = "subscription_webhook_events"
    __table_args__ = (
        UniqueConstraint("provider", "provider_event_id", name="uq_sub_wh_provider_event"),
    )

    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    provider_event_id: Mapped[str] = mapped_column(String(160), nullable=False)
    signature_valid: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    processed: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    outcome: Mapped[str] = mapped_column(String(48), nullable=False, default="RECEIVED")
    payload_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, server_default=func.now()
    )


class PlatformSetting(Base):
    __tablename__ = "platform_settings"

    setting_key: Mapped[str] = mapped_column(String(80), primary_key=True)
    setting_value: Mapped[str] = mapped_column(Text, nullable=False)
    updated_by: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("auth_users.id", ondelete="SET NULL"), nullable=True
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, server_default=func.now()
    )


class SupportTicket(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    __tablename__ = "support_tickets"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_support_ticket_tenant_id"),
        CheckConstraint(
            "status IN ('OPEN', 'IN_PROGRESS', 'WAITING_FOR_CUSTOMER', 'RESOLVED', 'CLOSED')",
            name="ck_support_status",
        ),
        CheckConstraint("priority IN ('LOW', 'NORMAL', 'HIGH', 'URGENT')", name="ck_support_prio"),
    )

    tenant_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("centres.id", ondelete="CASCADE"), nullable=False
    )
    created_by: Mapped[str] = mapped_column(
        String(36), ForeignKey("auth_users.id", ondelete="RESTRICT"), nullable=False
    )
    category: Mapped[str] = mapped_column(String(48), nullable=False)
    subject: Mapped[str] = mapped_column(String(180), nullable=False)
    priority: Mapped[str] = mapped_column(String(16), nullable=False, default="NORMAL")
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="OPEN")
    assigned_to_user_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("auth_users.id", ondelete="SET NULL"), nullable=True
    )


class SupportTicketMessage(Base, UUIDPrimaryKeyMixin):
    __tablename__ = "support_ticket_messages"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "ticket_id"],
            ["support_tickets.tenant_id", "support_tickets.id"],
            ondelete="CASCADE",
            name="fk_support_msg_ticket_same_tenant",
        ),
        CheckConstraint("visibility IN ('INTERNAL', 'PUBLIC')", name="ck_support_msg_vis"),
    )

    tenant_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("centres.id", ondelete="CASCADE"), nullable=False
    )
    ticket_id: Mapped[str] = mapped_column(String(36), nullable=False)
    author_user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("auth_users.id", ondelete="RESTRICT"), nullable=False
    )
    visibility: Mapped[str] = mapped_column(String(16), nullable=False, default="PUBLIC")
    body: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, server_default=func.now()
    )


class PlatformAuditLog(Base, UUIDPrimaryKeyMixin):
    """Append-only platform administration, billing & support security log."""

    __tablename__ = "platform_audit_logs"
    __table_args__ = (
        Index("ix_plat_audit_ts", "created_at"),
        Index("ix_plat_audit_event_ts", "event_type", "created_at"),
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
    ip_masked: Mapped[str | None] = mapped_column(String(64), nullable=True)
    request_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    metadata_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, server_default=func.now()
    )
