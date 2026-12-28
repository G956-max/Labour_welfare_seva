"""Pydantic v2 schemas for Phase 7 notifications, preferences, consents, templates & usage."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class NotificationItemData(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    tenant_id: str
    category: str
    event_type: str
    title: str
    body: str
    language: str
    reference_type: str | None = None
    reference_id: str | None = None
    is_read: bool
    read_at: datetime | None = None
    created_at: datetime


class UnreadCountData(BaseModel):
    model_config = ConfigDict(extra="forbid")
    unread_count: int


class MarkAllReadData(BaseModel):
    model_config = ConfigDict(extra="forbid")
    marked_count: int


class NotificationPreferencesData(BaseModel):
    model_config = ConfigDict(extra="forbid")

    in_app_enabled: bool
    email_enabled: bool
    sms_enabled: bool
    whatsapp_enabled: bool
    language: str
    category_application: bool
    category_payment: bool
    category_document: bool
    category_system: bool
    category_security: bool


class NotificationPreferencesUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    in_app_enabled: bool | None = None
    email_enabled: bool | None = None
    sms_enabled: bool | None = None
    whatsapp_enabled: bool | None = None
    language: Literal["en", "ta"] | None = None
    category_application: bool | None = None
    category_payment: bool | None = None
    category_document: bool | None = None
    category_system: bool | None = None


class NotificationConsentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    subject_type: Literal["APPLICANT", "USER"]
    subject_id: str = Field(..., min_length=1, max_length=36)
    channel: Literal["EMAIL", "SMS", "WHATSAPP"]
    status: Literal["OPTED_IN", "OPTED_OUT"]
    consent_source: str = Field(default="IN_CENTRE", min_length=2, max_length=64)


class NotificationConsentData(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    subject_type: str
    subject_id: str
    channel: str
    status: str
    consent_source: str
    consent_timestamp: datetime | None = None
    opt_out_timestamp: datetime | None = None


class NotificationTemplateCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    template_name: str = Field(..., min_length=2, max_length=120)
    event_type: str = Field(..., min_length=3, max_length=64)
    channel: Literal["IN_APP", "EMAIL", "SMS", "WHATSAPP"]
    language: Literal["en", "ta"] = "en"
    subject: str = Field(default="", max_length=200)
    body: str = Field(..., min_length=3, max_length=2000)
    provider_template_id: str | None = Field(default=None, max_length=120)
    provider_template_locked: bool = False


class NotificationTemplateUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    subject: str | None = Field(default=None, max_length=200)
    body: str | None = Field(default=None, min_length=3, max_length=2000)
    is_active: bool | None = None


class NotificationTemplateData(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    tenant_id: str | None = None
    template_name: str
    event_type: str
    channel: str
    language: str
    subject: str
    body: str
    provider_template_id: str | None = None
    provider_template_locked: bool
    version: int
    is_active: bool


class NotificationDeliveryData(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    job_id: str
    event_type: str
    channel: str
    language: str
    provider_name: str
    provider_message_id: str | None = None
    status: str
    http_status: int | None = None
    latency_ms: int | None = None
    error_code: str | None = None
    estimated_cost_inr: str
    sent_at: datetime | None = None
    delivered_at: datetime | None = None
    failed_at: datetime | None = None
    created_at: datetime


class NotificationUsageData(BaseModel):
    model_config = ConfigDict(extra="forbid")

    period: str
    monthly_limit: int
    used_count: int
    remaining_count: int
    alert_threshold_pct: int
    alert_active: bool
    channel_counts: dict[str, int]
    status_counts: dict[str, int]
    estimated_cost_inr: str
    cost_note: str
