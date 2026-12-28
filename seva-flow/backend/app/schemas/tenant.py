"""Pydantic v2 schemas for Phase 3 multi-tenant centres, membership, settings, and resources."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

CentreRoleCode = Literal["CENTRE_OWNER", "CENTRE_MANAGER", "EMPLOYEE", "ACCOUNTANT"]
InvitableRoleCode = Literal["CENTRE_MANAGER", "EMPLOYEE", "ACCOUNTANT"]
AdminCentreStatus = Literal["pending", "active", "suspended", "deactivated"]
AdminVerificationStatus = Literal["unverified", "pending", "verified", "rejected"]
ApplicationStatus = Literal["draft", "submitted", "in_progress", "completed", "cancelled"]
PaymentStatus = Literal["pending", "completed", "failed", "refunded"]


# ================= Centres =================
class CentreCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    centre_code: str = Field(..., min_length=3, max_length=32, pattern=r"^[A-Za-z0-9_-]+$")
    centre_name: str = Field(..., min_length=2, max_length=160)
    business_email: str = Field(..., min_length=5, max_length=254)
    business_phone: str = Field(..., min_length=10, max_length=20)
    address: str = Field(default="", max_length=400)
    district: str = Field(default="", max_length=100)
    state: str = Field(default="", max_length=100)
    pincode: str = Field(default="", max_length=12)


class CentreUpdateRequest(BaseModel):
    # Explicitly forbids status, verification_status, subscription_status, owner_user_id.
    model_config = ConfigDict(extra="forbid")

    centre_name: str | None = Field(default=None, min_length=2, max_length=160)
    business_email: str | None = Field(default=None, min_length=5, max_length=254)
    business_phone: str | None = Field(default=None, min_length=10, max_length=20)
    address: str | None = Field(default=None, max_length=400)
    district: str | None = Field(default=None, max_length=100)
    state: str | None = Field(default=None, max_length=100)
    pincode: str | None = Field(default=None, max_length=12)


class CentreData(BaseModel):
    id: str
    centre_code: str
    centre_name: str
    owner_user_id: str
    business_email: str
    business_phone: str
    address: str
    district: str
    state: str
    pincode: str
    status: str
    verification_status: str
    subscription_status: str
    my_role: str | None = None
    created_at: datetime
    updated_at: datetime


# ================= Membership & Invitations =================
class InvitationCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str = Field(..., min_length=5, max_length=254)
    role_code: InvitableRoleCode


class InvitationCreatedData(BaseModel):
    id: str
    tenant_id: str
    email: str
    role_code: str
    status: str
    expires_at: datetime
    email_sent: bool
    message: str


class InvitationRespondRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    token: str = Field(..., min_length=16, max_length=512)


class MemberData(BaseModel):
    id: str
    tenant_id: str
    user_id: str
    full_name: str
    email: str
    role_code: str
    status: str
    joined_at: datetime
    suspended_at: datetime | None = None
    suspension_reason: str | None = None


class MemberSuspendRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str = Field(..., min_length=3, max_length=300)


class MemberRoleUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role_code: InvitableRoleCode


# ================= Centre Settings =================
class CentreSettingsData(BaseModel):
    tenant_id: str
    display_name: str
    contact_email: str
    contact_phone: str
    address: str
    receipt_prefix: str
    application_prefix: str
    next_application_seq: int
    next_receipt_seq: int
    timezone: str
    notifications: dict[str, Any]
    operational: dict[str, Any]
    updated_at: datetime


class CentreSettingsUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    display_name: str | None = Field(default=None, min_length=2, max_length=160)
    contact_email: str | None = Field(default=None, max_length=254)
    contact_phone: str | None = Field(default=None, max_length=20)
    address: str | None = Field(default=None, max_length=400)
    receipt_prefix: str | None = Field(default=None, min_length=1, max_length=16)
    application_prefix: str | None = Field(default=None, min_length=1, max_length=16)
    timezone: str | None = Field(default=None, min_length=2, max_length=64)
    notifications: dict[str, Any] | None = None
    operational: dict[str, Any] | None = None


# ================= Tenant-Scoped Business Resources =================
class ApplicantCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reference_code: str = Field(..., min_length=2, max_length=48)
    full_name: str = Field(..., min_length=2, max_length=160)
    phone: str | None = Field(default=None, max_length=20)
    email: str | None = Field(default=None, max_length=254)


class ApplicantData(BaseModel):
    id: str
    tenant_id: str
    reference_code: str
    full_name: str
    phone: str | None
    email: str | None
    created_at: datetime


class ApplicationCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    applicant_id: str = Field(..., min_length=36, max_length=36)
    service_name: str = Field(..., min_length=2, max_length=160)
    amount_paise: int = Field(default=0, ge=0, le=100_000_000)


class ApplicationUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    service_name: str | None = Field(default=None, min_length=2, max_length=160)
    amount_paise: int | None = Field(default=None, ge=0, le=100_000_000)
    status: ApplicationStatus | None = None


class ApplicationData(BaseModel):
    id: str
    tenant_id: str
    applicant_id: str
    application_number: str
    service_name: str
    amount_paise: int
    status: str
    created_at: datetime
    updated_at: datetime


class DocumentCreateRequest(BaseModel):
    # Strictly forbids storage_key — server generates canonical private key only.
    model_config = ConfigDict(extra="forbid")

    original_filename: str = Field(..., min_length=1, max_length=120)
    content_type: str = Field(..., min_length=3, max_length=100)
    size_bytes: int = Field(..., ge=0, le=25 * 1024 * 1024)
    sha256_hex: str = Field(..., min_length=64, max_length=64, pattern=r"^[0-9a-fA-F]{64}$")


class DocumentData(BaseModel):
    id: str
    tenant_id: str
    application_id: str
    storage_key: str
    original_filename: str
    content_type: str
    size_bytes: int
    sha256_hex: str
    created_at: datetime


class DocumentSignedAccessData(BaseModel):
    storage_key: str
    signed_url: str
    expires_at: int
    ttl_seconds: int
    provider: str


class PaymentCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    application_id: str = Field(..., min_length=36, max_length=36)
    amount_paise: int = Field(..., ge=0, le=100_000_000)
    method: str = Field(..., min_length=2, max_length=32)
    status: PaymentStatus = "completed"
    reference_no: str | None = Field(default=None, max_length=80)


class PaymentData(BaseModel):
    id: str
    tenant_id: str
    application_id: str
    amount_paise: int
    method: str
    status: str
    reference_no: str | None
    created_at: datetime


class ReportSummaryData(BaseModel):
    tenant_id: str
    total_applicants: int
    total_applications: int
    total_payments_count: int
    total_payments_paise: int
    total_expenses_paise: int
    generated_at: datetime


class CentreAuditLogData(BaseModel):
    id: str
    tenant_id: str | None
    actor_user_id: str | None
    event_type: str
    resource_type: str
    resource_id: str | None
    ip_masked: str | None
    request_id: str | None
    created_at: datetime


# ================= Super Admin Platform =================
class AdminCentreStatusRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: AdminCentreStatus
    verification_status: AdminVerificationStatus | None = None
    reason: str = Field(default="", max_length=300)


class PlatformUsageData(BaseModel):
    total_centres: int
    active_centres: int
    pending_centres: int
    suspended_centres: int
    total_memberships: int
    total_applications: int
    generated_at: datetime


class MessageData(BaseModel):
    message: str


class PaginatedData(BaseModel):
    items: list[Any]
    total: int
    limit: int
    offset: int
