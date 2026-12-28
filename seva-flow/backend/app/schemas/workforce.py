"""Pydantic v2 schemas for Phase 8 employees, permissions, attendance, leave, shifts & payroll."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

EmploymentType = Literal["FULL_TIME", "PART_TIME", "CONTRACT", "TEMPORARY"]
EmploymentStatus = Literal["ACTIVE", "INACTIVE", "ON_LEAVE", "TERMINATED"]
AttendanceStatus = Literal[
    "PRESENT", "ABSENT", "HALF_DAY", "LATE", "ON_LEAVE", "HOLIDAY", "WEEKLY_OFF"
]
LeaveCode = Literal["CASUAL_LEAVE", "SICK_LEAVE", "EARNED_LEAVE", "UNPAID_LEAVE", "OTHER"]
PayMethod = Literal["CASH", "UPI", "CARD", "BANK_TRANSFER", "OTHER"]


class EmployeeCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    user_id: str | None = Field(default=None, max_length=36)
    employee_code: str = Field(..., min_length=2, max_length=40)
    full_name: str = Field(..., min_length=2, max_length=160)
    email: str = Field(default="", max_length=254)
    phone: str = Field(default="", max_length=20)
    designation: str = Field(default="Operator", min_length=2, max_length=80)
    department: str = Field(default="Operations", min_length=2, max_length=80)
    joining_date: date
    employment_type: EmploymentType = "FULL_TIME"
    reporting_manager_id: str | None = Field(default=None, max_length=36)
    shift_id: str | None = Field(default=None, max_length=36)
    basic_salary: Decimal = Field(default=Decimal("0.00"), ge=Decimal("0.00"))
    default_allowances: Decimal = Field(default=Decimal("0.00"), ge=Decimal("0.00"))
    notes: str = Field(default="", max_length=400)


class EmployeeUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    full_name: str | None = Field(default=None, min_length=2, max_length=160)
    email: str | None = Field(default=None, max_length=254)
    phone: str | None = Field(default=None, max_length=20)
    designation: str | None = Field(default=None, min_length=2, max_length=80)
    department: str | None = Field(default=None, min_length=2, max_length=80)
    employment_type: EmploymentType | None = None
    status: EmploymentStatus | None = None
    reporting_manager_id: str | None = Field(default=None, max_length=36)
    shift_id: str | None = Field(default=None, max_length=36)
    basic_salary: Decimal | None = Field(default=None, ge=Decimal("0.00"))
    default_allowances: Decimal | None = Field(default=None, ge=Decimal("0.00"))
    notes: str | None = Field(default=None, max_length=400)


class EmployeeInviteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str = Field(..., min_length=5, max_length=254)
    role_code: Literal["CENTRE_MANAGER", "EMPLOYEE", "ACCOUNTANT"] = "EMPLOYEE"
    full_name: str = Field(default="", max_length=160)
    designation: str = Field(default="Operator", max_length=80)


class EmployeeInviteAcceptRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    token: str = Field(..., min_length=16, max_length=256)
    employee_code: str | None = Field(default=None, max_length=40)


class PermissionAssignRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    permission_code: str = Field(..., min_length=3, max_length=64)
    is_granted: bool = True


class ScheduleUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    timezone: str = Field(default="Asia/Kolkata", min_length=3, max_length=64)
    default_start_time: str = Field(..., pattern=r"^\d{2}:\d{2}$")
    default_end_time: str = Field(..., pattern=r"^\d{2}:\d{2}$")
    break_minutes: int = Field(default=60, ge=0, le=240)
    grace_minutes: int = Field(default=15, ge=0, le=120)
    weekly_off_days: str = Field(default="6", max_length=32)
    holiday_dates: list[str] = Field(default_factory=list)


class ShiftCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(..., min_length=2, max_length=80)
    start_time: str = Field(..., pattern=r"^\d{2}:\d{2}$")
    end_time: str = Field(..., pattern=r"^\d{2}:\d{2}$")
    is_overnight: bool = False
    break_minutes: int = Field(default=60, ge=0, le=240)
    grace_minutes: int = Field(default=15, ge=0, le=120)
    overtime_eligible: bool = False


class AttendancePunchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    employee_id: str | None = Field(default=None, max_length=36)
    attendance_date: date | None = None
    notes: str = Field(default="", max_length=300)


class AttendanceCorrectionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    new_status: AttendanceStatus
    check_in_at: datetime | None = None
    check_out_at: datetime | None = None
    reason: str = Field(..., min_length=3, max_length=400)


class LeaveTypeCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: LeaveCode
    name: str = Field(..., min_length=2, max_length=80)
    annual_quota_days: Decimal = Field(default=Decimal("12.0"), ge=Decimal("0.0"))
    is_paid: bool = True


class LeaveRequestCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    employee_id: str = Field(..., min_length=1, max_length=36)
    leave_type_id: str = Field(..., min_length=1, max_length=36)
    start_date: date
    end_date: date
    reason: str = Field(..., min_length=3, max_length=400)


class LeaveDecisionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str = Field(default="", max_length=400)


class PayrollGenerateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    payroll_month: str = Field(..., pattern=r"^\d{4}-(0[1-9]|1[0-2])$")
    employee_id: str | None = Field(default=None, max_length=36)
    incentives: Decimal = Field(default=Decimal("0.00"), ge=Decimal("0.00"))
    overtime_pay: Decimal = Field(default=Decimal("0.00"), ge=Decimal("0.00"))
    other_earnings: Decimal = Field(default=Decimal("0.00"), ge=Decimal("0.00"))
    other_deductions: Decimal = Field(default=Decimal("0.00"), ge=Decimal("0.00"))
    apply_unpaid_leave_deduction: bool = True
    apply_advance_recovery: bool = True
    preview_only: bool = False


class PayrollAdjustmentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    adjustment_type: Literal["ADDITION", "DEDUCTION"]
    amount: Decimal = Field(..., gt=Decimal("0.00"))
    reason: str = Field(..., min_length=3, max_length=400)


class SalaryPaymentCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    amount: Decimal = Field(..., gt=Decimal("0.00"))
    payment_date: date | None = None
    method: PayMethod = "BANK_TRANSFER"
    transaction_reference: str | None = Field(default=None, max_length=120)
    notes: str = Field(default="", max_length=300)
    idempotency_key: str | None = Field(default=None, max_length=80)


class AdvanceCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    employee_id: str = Field(..., min_length=1, max_length=36)
    amount: Decimal = Field(..., gt=Decimal("0.00"))
    monthly_recovery_amount: Decimal = Field(..., gt=Decimal("0.00"))
    advance_date: date | None = None
    reason: str = Field(..., min_length=3, max_length=400)
