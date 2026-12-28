"""Phase 6 commercial-grade financial models using NUMERIC(12,2) Decimal precision.

Existing Phase 3 `payments`, `receipts`, and `expenses` tables remain untouched for
backward compatibility; Phase 6 uses normalized ledger tables with composite tenant FKs,
idempotency constraints, immutable receipts, append-only cash & audit logs, and PG RLS.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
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

MONEY = Numeric(12, 2, asdecimal=True)
PAYMENT_METHODS = ("CASH", "UPI", "CARD", "BANK_TRANSFER", "OTHER")
PAYMENT_STATUSES = (
    "PENDING",
    "PROCESSING",
    "SUCCESS",
    "FAILED",
    "PARTIALLY_PAID",
    "REFUNDED",
    "PARTIALLY_REFUNDED",
    "CANCELLED",
)
DEFAULT_EXPENSE_CATEGORIES = (
    ("RENT", "Rent"),
    ("ELECTRICITY", "Electricity"),
    ("INTERNET", "Internet"),
    ("SALARY", "Employee Salary"),
    ("PRINTING", "Printing"),
    ("STATIONERY", "Stationery"),
    ("MAINTENANCE", "Maintenance"),
    ("TRANSPORT", "Transport"),
    ("OTHER", "Other"),
)


def _utcnow() -> datetime:
    return datetime.now(tz=UTC)


class ReceiptNumberSequence(Base):
    """Concurrency-safe per-tenant yearly receipt number sequence."""

    __tablename__ = "receipt_number_sequences"

    tenant_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("centres.id", ondelete="CASCADE"), primary_key=True
    )
    year: Mapped[int] = mapped_column(Integer, primary_key=True)
    prefix: Mapped[str] = mapped_column(String(16), nullable=False, default="RCP")
    last_number: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, server_default=func.now()
    )


class PaymentTransaction(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    __tablename__ = "payment_transactions"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_pay_tx_tenant_id"),
        UniqueConstraint("tenant_id", "payment_ref", name="uq_pay_tx_tenant_ref"),
        ForeignKeyConstraint(
            ["tenant_id", "application_id"],
            ["applications.tenant_id", "applications.id"],
            ondelete="RESTRICT",
            name="fk_pay_tx_app_same_tenant",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "applicant_id"],
            ["applicants.tenant_id", "applicants.id"],
            ondelete="RESTRICT",
            name="fk_pay_tx_applicant_same_tenant",
        ),
        CheckConstraint("amount > 0", name="ck_pay_tx_amount_pos"),
        CheckConstraint("service_charge_amount >= 0", name="ck_pay_tx_svc_nonneg"),
        CheckConstraint("govt_fee_amount >= 0", name="ck_pay_tx_govt_nonneg"),
        CheckConstraint("currency = 'INR'", name="ck_pay_tx_currency_inr"),
        CheckConstraint(
            "method IN ('CASH', 'UPI', 'CARD', 'BANK_TRANSFER', 'OTHER')",
            name="ck_pay_tx_method",
        ),
        CheckConstraint(
            "status IN ('PENDING', 'PROCESSING', 'SUCCESS', 'FAILED', "
            "'PARTIALLY_PAID', 'REFUNDED', 'PARTIALLY_REFUNDED', 'CANCELLED')",
            name="ck_pay_tx_status",
        ),
        Index("ix_pay_tx_tenant_date", "tenant_id", "payment_date"),
        Index("ix_pay_tx_tenant_app", "tenant_id", "application_id"),
        Index("ix_pay_tx_tenant_status", "tenant_id", "status"),
    )

    tenant_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("centres.id", ondelete="CASCADE"), nullable=False
    )
    application_id: Mapped[str] = mapped_column(String(36), nullable=False)
    applicant_id: Mapped[str] = mapped_column(String(36), nullable=False)
    payment_ref: Mapped[str] = mapped_column(String(64), nullable=False)
    amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    service_charge_amount: Mapped[Decimal] = mapped_column(
        MONEY, nullable=False, default=Decimal("0.00"), server_default="0.00"
    )
    govt_fee_amount: Mapped[Decimal] = mapped_column(
        MONEY, nullable=False, default=Decimal("0.00"), server_default="0.00"
    )
    currency: Mapped[str] = mapped_column(
        String(3), nullable=False, default="INR", server_default="INR"
    )
    method: Mapped[str] = mapped_column(String(24), nullable=False)
    status: Mapped[str] = mapped_column(
        String(24), nullable=False, default="PENDING", server_default="PENDING"
    )
    is_manual_entry: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )
    provider: Mapped[str] = mapped_column(
        String(32), nullable=False, default="MANUAL", server_default="MANUAL"
    )
    provider_reference: Mapped[str | None] = mapped_column(String(120), nullable=True)
    transaction_reference: Mapped[str | None] = mapped_column(String(120), nullable=True)
    idempotency_key: Mapped[str | None] = mapped_column(String(80), nullable=True)
    payment_date: Mapped[date] = mapped_column(Date, nullable=False)
    received_by: Mapped[str] = mapped_column(
        String(36), ForeignKey("auth_users.id", ondelete="RESTRICT"), nullable=False
    )
    verified_by: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("auth_users.id", ondelete="SET NULL"), nullable=True
    )
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    notes: Mapped[str] = mapped_column(String(400), nullable=False, default="", server_default="")
    cancellation_reason: Mapped[str | None] = mapped_column(String(400), nullable=True)


class PaymentAllocation(Base, UUIDPrimaryKeyMixin):
    __tablename__ = "payment_allocations"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "payment_id"],
            ["payment_transactions.tenant_id", "payment_transactions.id"],
            ondelete="CASCADE",
            name="fk_pay_alloc_payment_same_tenant",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "application_id"],
            ["applications.tenant_id", "applications.id"],
            ondelete="RESTRICT",
            name="fk_pay_alloc_app_same_tenant",
        ),
        CheckConstraint("allocated_amount > 0", name="ck_pay_alloc_pos"),
        Index("ix_pay_alloc_tenant_app", "tenant_id", "application_id"),
    )

    tenant_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("centres.id", ondelete="CASCADE"), nullable=False
    )
    payment_id: Mapped[str] = mapped_column(String(36), nullable=False)
    application_id: Mapped[str] = mapped_column(String(36), nullable=False)
    allocated_amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, server_default=func.now()
    )


class PaymentReceipt(Base, UUIDPrimaryKeyMixin):
    """Immutable issued receipt snapshot (never silently edited)."""

    __tablename__ = "payment_receipts"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_pay_receipts_tenant_id"),
        UniqueConstraint("tenant_id", "receipt_number", name="uq_pay_receipts_tenant_num"),
        UniqueConstraint("payment_id", name="uq_pay_receipts_payment"),
        ForeignKeyConstraint(
            ["tenant_id", "payment_id"],
            ["payment_transactions.tenant_id", "payment_transactions.id"],
            ondelete="RESTRICT",
            name="fk_pay_receipt_payment_same_tenant",
        ),
        CheckConstraint("status IN ('ISSUED', 'CANCELLED', 'ADJUSTED')", name="ck_pay_rcpt_status"),
        Index("ix_pay_receipts_tenant_issued", "tenant_id", "issued_at"),
    )

    tenant_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("centres.id", ondelete="CASCADE"), nullable=False
    )
    payment_id: Mapped[str] = mapped_column(String(36), nullable=False)
    receipt_number: Mapped[str] = mapped_column(String(48), nullable=False)
    amount_received: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    service_charge_amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    govt_fee_amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    previous_paid_amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    remaining_balance: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="ISSUED", server_default="ISSUED"
    )
    adjustment_reason: Mapped[str | None] = mapped_column(String(400), nullable=True)
    issued_by: Mapped[str] = mapped_column(
        String(36), ForeignKey("auth_users.id", ondelete="RESTRICT"), nullable=False
    )
    issued_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, server_default=func.now()
    )


class RefundTransaction(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    __tablename__ = "refund_transactions"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "payment_id"],
            ["payment_transactions.tenant_id", "payment_transactions.id"],
            ondelete="RESTRICT",
            name="fk_refund_payment_same_tenant",
        ),
        CheckConstraint("amount > 0", name="ck_refund_amount_pos"),
        CheckConstraint("refund_type IN ('FULL', 'PARTIAL')", name="ck_refund_type"),
        CheckConstraint(
            "status IN ('REQUESTED', 'APPROVED', 'COMPLETED', 'REJECTED')",
            name="ck_refund_status",
        ),
        Index("ix_refund_tenant_payment", "tenant_id", "payment_id"),
    )

    tenant_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("centres.id", ondelete="CASCADE"), nullable=False
    )
    payment_id: Mapped[str] = mapped_column(String(36), nullable=False)
    refund_reference: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    refund_type: Mapped[str] = mapped_column(String(16), nullable=False)
    amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="REQUESTED", server_default="REQUESTED"
    )
    is_manual_refund: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )
    reason: Mapped[str] = mapped_column(String(500), nullable=False)
    idempotency_key: Mapped[str | None] = mapped_column(String(80), nullable=True)
    requested_by: Mapped[str] = mapped_column(
        String(36), ForeignKey("auth_users.id", ondelete="RESTRICT"), nullable=False
    )
    approved_by: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("auth_users.id", ondelete="SET NULL"), nullable=True
    )
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ExpenseCategory(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    __tablename__ = "expense_categories"
    __table_args__ = (UniqueConstraint("tenant_id", "code", name="uq_exp_cat_tenant_code"),)

    tenant_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("centres.id", ondelete="CASCADE"), nullable=False
    )
    code: Mapped[str] = mapped_column(String(40), nullable=False)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )


class CentreExpense(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    __tablename__ = "centre_expenses"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_centre_exp_tenant_id"),
        CheckConstraint("amount > 0", name="ck_centre_exp_amount_pos"),
        CheckConstraint(
            "payment_method IN ('CASH', 'UPI', 'CARD', 'BANK_TRANSFER', 'OTHER')",
            name="ck_centre_exp_method",
        ),
        CheckConstraint(
            "status IN ('PENDING', 'APPROVED', 'REJECTED', 'REVERSED')",
            name="ck_centre_exp_status",
        ),
        Index("ix_centre_exp_tenant_date", "tenant_id", "expense_date"),
        Index("ix_centre_exp_tenant_status", "tenant_id", "status"),
    )

    tenant_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("centres.id", ondelete="CASCADE"), nullable=False
    )
    category: Mapped[str] = mapped_column(String(64), nullable=False)
    description: Mapped[str] = mapped_column(String(400), nullable=False)
    amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    expense_date: Mapped[date] = mapped_column(Date, nullable=False)
    payment_method: Mapped[str] = mapped_column(String(24), nullable=False)
    vendor_name: Mapped[str] = mapped_column(String(160), nullable=False, default="")
    reference_no: Mapped[str | None] = mapped_column(String(80), nullable=True)
    attachment_document_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="PENDING", server_default="PENDING"
    )
    rejection_reason: Mapped[str | None] = mapped_column(String(400), nullable=True)
    created_by: Mapped[str] = mapped_column(
        String(36), ForeignKey("auth_users.id", ondelete="RESTRICT"), nullable=False
    )
    approved_by: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("auth_users.id", ondelete="SET NULL"), nullable=True
    )
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ExpenseApproval(Base, UUIDPrimaryKeyMixin):
    __tablename__ = "expense_approvals"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "expense_id"],
            ["centre_expenses.tenant_id", "centre_expenses.id"],
            ondelete="CASCADE",
            name="fk_exp_appr_expense_same_tenant",
        ),
        CheckConstraint("decision IN ('APPROVED', 'REJECTED', 'REVERSED')", name="ck_exp_appr_dec"),
    )

    tenant_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("centres.id", ondelete="CASCADE"), nullable=False
    )
    expense_id: Mapped[str] = mapped_column(String(36), nullable=False)
    decided_by: Mapped[str] = mapped_column(
        String(36), ForeignKey("auth_users.id", ondelete="RESTRICT"), nullable=False
    )
    decision: Mapped[str] = mapped_column(String(20), nullable=False)
    reason: Mapped[str] = mapped_column(String(400), nullable=False, default="")
    decided_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, server_default=func.now()
    )


class DailyCashSession(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    __tablename__ = "daily_cash_sessions"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_cash_sess_tenant_id"),
        UniqueConstraint("tenant_id", "session_date", name="uq_cash_sess_tenant_date"),
        CheckConstraint("opening_cash >= 0", name="ck_cash_sess_open_nonneg"),
        CheckConstraint("status IN ('OPEN', 'CLOSED')", name="ck_cash_sess_status"),
    )

    tenant_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("centres.id", ondelete="CASCADE"), nullable=False
    )
    session_date: Mapped[date] = mapped_column(Date, nullable=False)
    opening_cash: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    cash_collections: Mapped[Decimal] = mapped_column(
        MONEY, nullable=False, default=Decimal("0.00"), server_default="0.00"
    )
    cash_expenses: Mapped[Decimal] = mapped_column(
        MONEY, nullable=False, default=Decimal("0.00"), server_default="0.00"
    )
    cash_refunds: Mapped[Decimal] = mapped_column(
        MONEY, nullable=False, default=Decimal("0.00"), server_default="0.00"
    )
    cash_withdrawals: Mapped[Decimal] = mapped_column(
        MONEY, nullable=False, default=Decimal("0.00"), server_default="0.00"
    )
    expected_closing_cash: Mapped[Decimal] = mapped_column(
        MONEY, nullable=False, default=Decimal("0.00"), server_default="0.00"
    )
    actual_closing_cash: Mapped[Decimal | None] = mapped_column(MONEY, nullable=True)
    cash_difference: Mapped[Decimal | None] = mapped_column(MONEY, nullable=True)
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="OPEN", server_default="OPEN"
    )
    opened_by: Mapped[str] = mapped_column(
        String(36), ForeignKey("auth_users.id", ondelete="RESTRICT"), nullable=False
    )
    closed_by: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("auth_users.id", ondelete="SET NULL"), nullable=True
    )
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    closing_notes: Mapped[str] = mapped_column(String(500), nullable=False, default="")


class CashMovement(Base, UUIDPrimaryKeyMixin):
    """Append-only physical cash ledger (UPI/BANK_TRANSFER/CARD never enter here)."""

    __tablename__ = "cash_movements"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "session_id"],
            ["daily_cash_sessions.tenant_id", "daily_cash_sessions.id"],
            ondelete="RESTRICT",
            name="fk_cash_mov_session_same_tenant",
        ),
        CheckConstraint("amount > 0", name="ck_cash_mov_amount_pos"),
        CheckConstraint(
            "movement_type IN ('COLLECTION', 'EXPENSE', 'REFUND', 'WITHDRAWAL', 'ADJUSTMENT')",
            name="ck_cash_mov_type",
        ),
        Index("ix_cash_mov_tenant_session", "tenant_id", "session_id"),
    )

    tenant_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("centres.id", ondelete="CASCADE"), nullable=False
    )
    session_id: Mapped[str] = mapped_column(String(36), nullable=False)
    movement_type: Mapped[str] = mapped_column(String(24), nullable=False)
    amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    reference_type: Mapped[str] = mapped_column(String(40), nullable=False)
    reference_id: Mapped[str] = mapped_column(String(64), nullable=False)
    note: Mapped[str] = mapped_column(String(300), nullable=False, default="")
    recorded_by: Mapped[str] = mapped_column(
        String(36), ForeignKey("auth_users.id", ondelete="RESTRICT"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, server_default=func.now()
    )


class FinancialAuditLog(Base, UUIDPrimaryKeyMixin):
    """Append-only financial audit trail (no secrets, tokens, card data, or CVV)."""

    __tablename__ = "financial_audit_logs"
    __table_args__ = (
        Index("ix_fin_audit_tenant_ts", "tenant_id", "created_at"),
        Index("ix_fin_audit_event_ts", "event_type", "created_at"),
    )

    tenant_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("centres.id", ondelete="CASCADE"), nullable=False
    )
    actor_user_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("auth_users.id", ondelete="SET NULL"), nullable=True
    )
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    resource_type: Mapped[str] = mapped_column(String(48), nullable=False)
    resource_id: Mapped[str | None] = mapped_column(String(80), nullable=True)
    outcome: Mapped[str] = mapped_column(
        String(24), nullable=False, default="SUCCESS", server_default="SUCCESS"
    )
    ip_masked: Mapped[str | None] = mapped_column(String(64), nullable=True)
    request_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    metadata_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, server_default=func.now()
    )


class PaymentWebhookEvent(Base, UUIDPrimaryKeyMixin):
    """Idempotent webhook deduplication ledger for future Razorpay/Cashfree providers."""

    __tablename__ = "payment_webhook_events"
    __table_args__ = (
        UniqueConstraint("provider", "provider_event_id", name="uq_webhook_provider_event"),
    )

    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    provider_event_id: Mapped[str] = mapped_column(String(120), nullable=False)
    signature_valid: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    processed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    payload_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, server_default=func.now()
    )
