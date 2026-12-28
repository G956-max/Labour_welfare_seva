"""Pydantic v2 schemas for Phase 9 analytics, reports, schedules & business insights."""

from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

ExportFormat = Literal["PDF", "CSV", "XLSX"]
Cadence = Literal["DAILY", "WEEKLY", "MONTHLY"]
ReportType = Literal[
    "DAILY_APPLICATION",
    "MONTHLY_APPLICATION",
    "APPLICATION_STATUS",
    "SERVICE_WISE",
    "EMPLOYEE_WORKLOAD",
    "ATTENDANCE",
    "DAILY_COLLECTION",
    "MONTHLY_FINANCIAL",
    "PAYMENT_METHOD",
    "REFUND",
    "EXPENSE",
    "OUTSTANDING_PAYMENT",
    "DOCUMENT_STORAGE",
    "NOTIFICATION_DELIVERY",
]


class ReportGenerateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    report_type: ReportType
    export_format: ExportFormat = "PDF"
    date_from: date | None = None
    date_to: date | None = None
    preset: str | None = None


class ReportScheduleCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    report_type: ReportType
    export_format: ExportFormat = "CSV"
    cadence: Cadence = "WEEKLY"
    recipients: list[str] = Field(default_factory=list, max_length=20)
