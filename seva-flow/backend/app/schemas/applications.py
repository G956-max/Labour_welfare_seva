"""Pydantic v2 schemas for Phase 4 applicant, service catalog, and application management."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

AppPriority = Literal["LOW", "NORMAL", "HIGH", "URGENT"]
AppStatus = Literal[
    "DRAFT",
    "SUBMITTED",
    "UNDER_REVIEW",
    "DOCUMENT_REQUIRED",
    "DOCUMENT_VERIFICATION",
    "APPROVED",
    "REJECTED",
    "COMPLETED",
    "CANCELLED",
]
DocStatus = Literal["MISSING", "PENDING_REVIEW", "VERIFIED", "REJECTED"]
NoteVisibility = Literal["INTERNAL", "APPLICANT"]


# ================= Applicants =================
class ApplicantCreateV4Request(BaseModel):
    # extra="forbid" ensures Aadhaar or unapproved PII fields cannot be silently accepted/stored.
    model_config = ConfigDict(extra="forbid")

    full_name: str = Field(..., min_length=2, max_length=160)
    dob: date | None = None
    gender: Literal["M", "F", "OTHER"] | None = None
    mobile: str = Field(..., min_length=10, max_length=20)
    email: str | None = Field(default=None, max_length=254)
    address: str = Field(default="", max_length=400)
    district: str = Field(default="", max_length=100)
    state: str = Field(default="", max_length=100)
    pincode: str = Field(default="", max_length=12)


class ApplicantUpdateV4Request(BaseModel):
    model_config = ConfigDict(extra="forbid")

    full_name: str | None = Field(default=None, min_length=2, max_length=160)
    dob: date | None = None
    gender: Literal["M", "F", "OTHER"] | None = None
    mobile: str | None = Field(default=None, min_length=10, max_length=20)
    email: str | None = Field(default=None, max_length=254)
    address: str | None = Field(default=None, max_length=400)
    district: str | None = Field(default=None, max_length=100)
    state: str | None = Field(default=None, max_length=100)
    pincode: str | None = Field(default=None, max_length=12)


class ApplicantV4Data(BaseModel):
    id: str
    tenant_id: str
    reference_code: str
    full_name: str
    dob: date | None
    gender: str | None
    mobile: str | None
    email: str | None
    address: str
    district: str
    state: str
    pincode: str
    status: str
    created_at: datetime
    updated_at: datetime


# ================= Service Catalog =================
class ServiceCategoryCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: str = Field(..., min_length=2, max_length=40, pattern=r"^[A-Za-z0-9_-]+$")
    name: str = Field(..., min_length=2, max_length=120)
    description: str = Field(default="", max_length=300)


class ServiceCategoryData(BaseModel):
    id: str
    tenant_id: str
    code: str
    name: str
    description: str
    is_active: bool


class DocumentRequirementInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    document_type: str = Field(..., min_length=2, max_length=64)
    label: str = Field(..., min_length=2, max_length=160)
    is_mandatory: bool = True
    sort_order: int = 0


class DocumentRequirementData(BaseModel):
    id: str
    document_type: str
    label: str
    is_mandatory: bool
    sort_order: int


class ServiceCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    category_id: str = Field(..., min_length=36, max_length=36)
    code: str = Field(..., min_length=2, max_length=48, pattern=r"^[A-Za-z0-9_-]+$")
    name: str = Field(..., min_length=2, max_length=160)
    description: str = Field(default="", max_length=400)
    default_fee_paise: int = Field(default=0, ge=0, le=100_000_000)
    require_distinct_approver: bool = False
    document_requirements: list[DocumentRequirementInput] = Field(default_factory=list)


class ServiceUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=2, max_length=160)
    description: str | None = Field(default=None, max_length=400)
    default_fee_paise: int | None = Field(default=None, ge=0, le=100_000_000)
    require_distinct_approver: bool | None = None
    is_active: bool | None = None


class ServiceData(BaseModel):
    id: str
    tenant_id: str
    category_id: str
    category_name: str
    code: str
    name: str
    description: str
    default_fee_paise: int
    require_distinct_approver: bool
    is_active: bool
    document_requirements: list[DocumentRequirementData]


# ================= Applications =================
class ApplicationCreateV4Request(BaseModel):
    # Status is intentionally NOT accepted from client; server initializes DRAFT.
    model_config = ConfigDict(extra="forbid")

    applicant_id: str = Field(..., min_length=36, max_length=36)
    service_id: str = Field(..., min_length=36, max_length=36)
    priority: AppPriority = "NORMAL"
    amount_paise: int | None = Field(default=None, ge=0, le=100_000_000)
    notes_summary: str = Field(default="", max_length=400)
    idempotency_key: str | None = Field(default=None, min_length=4, max_length=80)


class ApplicationUpdateV4Request(BaseModel):
    # Arbitrary status changes are forbidden; use workflow transition endpoints.
    model_config = ConfigDict(extra="forbid")

    priority: AppPriority | None = None
    amount_paise: int | None = Field(default=None, ge=0, le=100_000_000)
    notes_summary: str | None = Field(default=None, max_length=400)


class ApplicationAssignRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    assigned_to_user_id: str = Field(..., min_length=36, max_length=36)
    reason: str = Field(default="", max_length=300)


class ApplicationReasonRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str = Field(..., min_length=3, max_length=500)


class ApplicationOptionalReasonRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str = Field(default="", max_length=500)


class DocumentVerifyItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    document_id: str = Field(..., min_length=36, max_length=36)
    status: Literal["PENDING_REVIEW", "VERIFIED", "REJECTED"]
    rejection_reason: str | None = Field(default=None, max_length=400)


class ApplicationVerifyDocumentsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[DocumentVerifyItem] = Field(..., min_length=1)
    reason: str = Field(default="", max_length=500)


class ApplicationDocumentData(BaseModel):
    id: str
    document_type: str
    label: str
    is_mandatory: bool
    status: str
    rejection_reason: str | None
    verified_by_user_id: str | None
    verified_at: datetime | None


class ApplicationV4Data(BaseModel):
    id: str
    tenant_id: str
    application_number: str
    applicant_id: str
    applicant_name: str
    service_id: str | None
    service_category: str
    service_name: str
    amount_paise: int
    priority: str
    status: str
    assigned_to_user_id: str | None
    notes_summary: str
    rejection_reason: str | None
    document_request_reason: str | None
    submitted_at: datetime | None
    approved_at: datetime | None
    rejected_at: datetime | None
    completed_at: datetime | None
    created_at: datetime
    updated_at: datetime
    documents: list[ApplicationDocumentData] = Field(default_factory=list)


class ApplicationHistoryItemData(BaseModel):
    id: str
    event_type: str
    actor_user_id: str | None
    previous_value: dict[str, Any] | None
    new_value: dict[str, Any] | None
    reason: str | None
    created_at: datetime


class ApplicationNoteCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    visibility: NoteVisibility = "INTERNAL"
    content: str = Field(..., min_length=1, max_length=2000)


class ApplicationNoteData(BaseModel):
    id: str
    application_id: str
    author_user_id: str
    visibility: str
    content: str
    edited_at: datetime | None
    created_at: datetime
