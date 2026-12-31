"""Pydantic v2 schemas for Phase 10 SaaS plans, subscriptions, billing, metering & support."""

from __future__ import annotations

from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

BillingCycle = Literal["MONTHLY", "YEARLY"]
SupportStatus = Literal["OPEN", "IN_PROGRESS", "WAITING_FOR_CUSTOMER", "RESOLVED", "CLOSED"]
SupportPriority = Literal["LOW", "NORMAL", "HIGH", "URGENT"]


class PlanEntitlementInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    entitlement_key: str = Field(..., min_length=2, max_length=64)
    limit_value_int: int | None = Field(default=None, ge=0)
    feature_enabled: bool = True


class PlanCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: str = Field(..., min_length=2, max_length=40)
    name: str = Field(..., min_length=2, max_length=120)
    description: str = Field(default="", max_length=400)
    monthly_price_inr: Decimal = Field(..., ge=Decimal("0.00"))
    annual_price_inr: Decimal = Field(..., ge=Decimal("0.00"))
    tax_rate_pct: Decimal = Field(default=Decimal("0.00"), ge=Decimal("0.00"), le=Decimal("100.00"))
    trial_days: int = Field(default=14, ge=0, le=90)
    is_custom_enterprise: bool = False
    entitlements: list[PlanEntitlementInput] = Field(default_factory=list)


class PlanUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=2, max_length=120)
    description: str | None = Field(default=None, max_length=400)
    monthly_price_inr: Decimal | None = Field(default=None, ge=Decimal("0.00"))
    annual_price_inr: Decimal | None = Field(default=None, ge=Decimal("0.00"))
    tax_rate_pct: Decimal | None = Field(default=None, ge=Decimal("0.00"), le=Decimal("100.00"))
    trial_days: int | None = Field(default=None, ge=0, le=90)
    is_active: bool | None = None
    entitlements: list[PlanEntitlementInput] | None = None


class StartTrialRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    plan_code: str = Field(..., min_length=2, max_length=40)
    billing_cycle: BillingCycle = "MONTHLY"


class SubscriptionCheckoutRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    plan_code: str = Field(..., min_length=2, max_length=40)
    billing_cycle: BillingCycle = "MONTHLY"
    discount_inr: Decimal = Field(default=Decimal("0.00"), ge=Decimal("0.00"))
    idempotency_key: str | None = Field(default=None, max_length=100)


class PlanChangeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    target_plan_code: str = Field(..., min_length=2, max_length=40)
    confirmed: bool = False
    paid_invoice_id: str | None = Field(default=None, max_length=64)


class CancelSubscriptionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str = Field(default="", max_length=400)
    immediate: bool = False


class SupportTicketCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    category: str = Field(..., min_length=2, max_length=48)
    subject: str = Field(..., min_length=3, max_length=180)
    message: str = Field(..., min_length=3, max_length=2000)
    priority: SupportPriority = "NORMAL"


class SupportMessageCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    body: str = Field(..., min_length=1, max_length=2000)
    visibility: Literal["PUBLIC", "INTERNAL"] = "PUBLIC"
