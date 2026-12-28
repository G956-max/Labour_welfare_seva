"""Pydantic v2 schemas for Phase 6 payments, receipts, refunds, expenses, cash & reports."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

PaymentMethod = Literal["CASH", "UPI", "CARD", "BANK_TRANSFER", "OTHER"]
ReportType = Literal[
    "daily_collection",
    "weekly_collection",
    "monthly_collection",
    "application_wise",
    "payment_method",
    "outstanding",
    "refund",
    "expense",
    "profit_and_expense",
    "cash_closing",
]


def _validate_decimal_input(val: object, *, allow_zero: bool = False) -> Decimal:
    if isinstance(val, bool | float):
        raise ValueError("Monetary values must be decimal strings or integers, not float/bool.")
    dec = Decimal(str(val))
    if not dec.is_finite():
        raise ValueError("Invalid monetary amount.")
    if allow_zero and dec < 0:
        raise ValueError("Amount cannot be negative.")
    if not allow_zero and dec <= 0:
        raise ValueError("Amount must be greater than zero.")
    return dec.quantize(Decimal("0.01"))


class PaymentTxCreateRequest(BaseModel):
    # Strictly forbids client-supplied status="SUCCESS" overrides or card/CVV fields.
    model_config = ConfigDict(extra="forbid")

    amount: Decimal
    service_charge_amount: Decimal | None = None
    govt_fee_amount: Decimal | None = None
    currency: Literal["INR"] = "INR"
    method: PaymentMethod
    payment_date: date | None = None
    transaction_reference: str | None = Field(default=None, max_length=120)
    notes: str = Field(default="", max_length=400)
    idempotency_key: str | None = Field(default=None, min_length=4, max_length=80)

    @field_validator("amount", mode="before")
    @classmethod
    def _val_amount(cls, v: object) -> Decimal:
        return _validate_decimal_input(v, allow_zero=False)

    @field_validator("service_charge_amount", "govt_fee_amount", mode="before")
    @classmethod
    def _val_split(cls, v: object) -> Decimal | None:
        if v is None:
            return None
        return _validate_decimal_input(v, allow_zero=True)


class PaymentTxData(BaseModel):
    id: str
    tenant_id: str
    application_id: str
    applicant_id: str
    payment_ref: str
    receipt_number: str | None = None
    amount: str
    service_charge_amount: str
    govt_fee_amount: str
    currency: str
    method: str
    status: str
    is_manual_entry: bool
    provider: str
    transaction_reference: str | None
    payment_date: date
    received_by: str
    notes: str
    remaining_balance: str | None = None
    created_at: datetime


class RefundCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    amount: Decimal
    reason: str = Field(..., min_length=3, max_length=500)
    idempotency_key: str | None = Field(default=None, min_length=4, max_length=80)

    @field_validator("amount", mode="before")
    @classmethod
    def _val_amount(cls, v: object) -> Decimal:
        return _validate_decimal_input(v, allow_zero=False)


class RefundData(BaseModel):
    id: str
    tenant_id: str
    payment_id: str
    refund_reference: str
    refund_type: str
    amount: str
    status: str
    is_manual_refund: bool
    reason: str
    requested_by: str
    approved_by: str | None
    completed_at: datetime | None
    created_at: datetime


class ExpenseCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    category: str = Field(..., min_length=2, max_length=64)
    description: str = Field(..., min_length=2, max_length=400)
    amount: Decimal
    expense_date: date
    payment_method: PaymentMethod
    vendor_name: str = Field(default="", max_length=160)
    reference_no: str | None = Field(default=None, max_length=80)
    attachment_document_id: str | None = Field(default=None, max_length=36)

    @field_validator("amount", mode="before")
    @classmethod
    def _val_amount(cls, v: object) -> Decimal:
        return _validate_decimal_input(v, allow_zero=False)


class ExpenseUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    category: str | None = Field(default=None, min_length=2, max_length=64)
    description: str | None = Field(default=None, min_length=2, max_length=400)
    amount: Decimal | None = None
    expense_date: date | None = None
    payment_method: PaymentMethod | None = None
    vendor_name: str | None = Field(default=None, max_length=160)
    reference_no: str | None = Field(default=None, max_length=80)

    @field_validator("amount", mode="before")
    @classmethod
    def _val_amount(cls, v: object) -> Decimal | None:
        if v is None:
            return None
        return _validate_decimal_input(v, allow_zero=False)


class ExpenseDecisionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: Literal["APPROVED", "REJECTED", "REVERSED"]
    reason: str = Field(default="", max_length=400)


class ExpenseData(BaseModel):
    id: str
    tenant_id: str
    category: str
    description: str
    amount: str
    expense_date: date
    payment_method: str
    vendor_name: str
    reference_no: str | None
    attachment_document_id: str | None
    status: str
    rejection_reason: str | None
    created_by: str
    approved_by: str | None
    created_at: datetime


class CashSessionOpenRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    session_date: date | None = None
    opening_cash: Decimal

    @field_validator("opening_cash", mode="before")
    @classmethod
    def _val_open(cls, v: object) -> Decimal:
        return _validate_decimal_input(v, allow_zero=True)


class CashWithdrawalRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    session_date: date | None = None
    amount: Decimal
    note: str = Field(default="", max_length=300)

    @field_validator("amount", mode="before")
    @classmethod
    def _val_amt(cls, v: object) -> Decimal:
        return _validate_decimal_input(v, allow_zero=False)


class CashSessionCloseRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    session_date: date | None = None
    actual_closing_cash: Decimal
    closing_notes: str = Field(default="", max_length=500)

    @field_validator("actual_closing_cash", mode="before")
    @classmethod
    def _val_close(cls, v: object) -> Decimal:
        return _validate_decimal_input(v, allow_zero=True)


class CashSessionData(BaseModel):
    id: str
    tenant_id: str
    session_date: date
    opening_cash: str
    cash_collections: str
    cash_expenses: str
    cash_refunds: str
    cash_withdrawals: str
    expected_closing_cash: str
    actual_closing_cash: str | None
    cash_difference: str | None
    status: str
    closing_notes: str


class FinancialSummaryData(BaseModel):
    tenant_id: str
    currency: str = "INR"
    today_collection: str
    weekly_collection: str
    monthly_collection: str
    gross_collection: str
    total_refunds: str
    net_collection: str
    pending_payments: str
    outstanding_amount: str
    cash_collection: str
    upi_collection: str
    card_collection: str
    bank_transfer_collection: str
    other_collection: str
    total_approved_expenses: str
    net_surplus: str
    report_label: str = "Management summary from verified DB records — not audited"
