"""Phase 8 employee management, permissions, attendance, leave, shifts, payroll & advances."""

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

MONEY = Numeric(precision=12, scale=2)


def _utcnow() -> datetime:
    return datetime.now(tz=UTC)


class CentreWorkingSchedule(Base, TimestampMixin):
    """Per-centre working hours, weekly off weekdays (0=Mon..6=Sun), and holiday calendar."""

    __tablename__ = "centre_working_schedules"

    tenant_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("centres.id", ondelete="CASCADE"), primary_key=True
    )
    timezone: Mapped[str] = mapped_column(
        String(64), nullable=False, default="Asia/Kolkata", server_default="Asia/Kolkata"
    )
    default_start_time: Mapped[str] = mapped_column(
        String(5), nullable=False, default="09:30", server_default="09:30"
    )
    default_end_time: Mapped[str] = mapped_column(
        String(5), nullable=False, default="18:30", server_default="18:30"
    )
    break_minutes: Mapped[int] = mapped_column(
        Integer, nullable=False, default=60, server_default="60"
    )
    grace_minutes: Mapped[int] = mapped_column(
        Integer, nullable=False, default=15, server_default="15"
    )
    weekly_off_days: Mapped[str] = mapped_column(
        String(32), nullable=False, default="6", server_default="6"
    )
    holiday_dates_json: Mapped[str] = mapped_column(
        Text, nullable=False, default="[]", server_default="[]"
    )


class EmployeeShift(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    __tablename__ = "employee_shifts"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_emp_shifts_tenant_id"),
        UniqueConstraint("tenant_id", "name", name="uq_emp_shifts_tenant_name"),
        CheckConstraint("break_minutes >= 0 AND break_minutes <= 240", name="ck_shift_break"),
        CheckConstraint("grace_minutes >= 0 AND grace_minutes <= 120", name="ck_shift_grace"),
    )

    tenant_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("centres.id", ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(80), nullable=False)
    start_time: Mapped[str] = mapped_column(String(5), nullable=False)
    end_time: Mapped[str] = mapped_column(String(5), nullable=False)
    is_overnight: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    break_minutes: Mapped[int] = mapped_column(
        Integer, nullable=False, default=60, server_default="60"
    )
    grace_minutes: Mapped[int] = mapped_column(
        Integer, nullable=False, default=15, server_default="15"
    )
    overtime_eligible: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )


class CentreEmployee(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    """Full tenant-isolated employee HR profile (no plaintext Aadhaar/biometric/GPS fields)."""

    __tablename__ = "centre_employees"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_centre_emp_tenant_id"),
        UniqueConstraint("tenant_id", "employee_code", name="uq_centre_emp_tenant_code"),
        ForeignKeyConstraint(
            ["tenant_id", "shift_id"],
            ["employee_shifts.tenant_id", "employee_shifts.id"],
            ondelete="SET NULL",
            name="fk_centre_emp_shift_same_tenant",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "reporting_manager_id"],
            ["centre_employees.tenant_id", "centre_employees.id"],
            ondelete="SET NULL",
            name="fk_centre_emp_mgr_same_tenant",
        ),
        CheckConstraint(
            "employment_type IN ('FULL_TIME', 'PART_TIME', 'CONTRACT', 'TEMPORARY')",
            name="ck_centre_emp_type",
        ),
        CheckConstraint(
            "status IN ('ACTIVE', 'INACTIVE', 'ON_LEAVE', 'TERMINATED')",
            name="ck_centre_emp_status",
        ),
        CheckConstraint("basic_salary >= 0", name="ck_centre_emp_basic_nonneg"),
        CheckConstraint("default_allowances >= 0", name="ck_centre_emp_allow_nonneg"),
        Index("ix_centre_emp_tenant_status", "tenant_id", "status"),
        Index("ix_centre_emp_tenant_user", "tenant_id", "user_id"),
    )

    tenant_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("centres.id", ondelete="CASCADE"), nullable=False
    )
    user_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("auth_users.id", ondelete="SET NULL"), nullable=True
    )
    employee_code: Mapped[str] = mapped_column(String(40), nullable=False)
    full_name: Mapped[str] = mapped_column(String(160), nullable=False)
    email: Mapped[str] = mapped_column(String(254), nullable=False, default="")
    phone: Mapped[str] = mapped_column(String(20), nullable=False, default="")
    designation: Mapped[str] = mapped_column(String(80), nullable=False, default="Operator")
    department: Mapped[str] = mapped_column(String(80), nullable=False, default="Operations")
    joining_date: Mapped[date] = mapped_column(Date, nullable=False)
    employment_type: Mapped[str] = mapped_column(
        String(20), nullable=False, default="FULL_TIME", server_default="FULL_TIME"
    )
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="ACTIVE", server_default="ACTIVE"
    )
    reporting_manager_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    shift_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    basic_salary: Mapped[Decimal] = mapped_column(
        MONEY, nullable=False, default=Decimal("0.00"), server_default="0.00"
    )
    default_allowances: Mapped[Decimal] = mapped_column(
        MONEY, nullable=False, default=Decimal("0.00"), server_default="0.00"
    )
    terminated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    notes: Mapped[str] = mapped_column(String(400), nullable=False, default="", server_default="")


class EmployeePermission(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    """Per-employee centre-scoped granular permission override (deny-by-default)."""

    __tablename__ = "employee_permissions"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "employee_id",
            "permission_code",
            name="uq_emp_perm_tenant_emp_code",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "employee_id"],
            ["centre_employees.tenant_id", "centre_employees.id"],
            ondelete="CASCADE",
            name="fk_emp_perm_emp_same_tenant",
        ),
    )

    tenant_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("centres.id", ondelete="CASCADE"), nullable=False
    )
    employee_id: Mapped[str] = mapped_column(String(36), nullable=False)
    permission_code: Mapped[str] = mapped_column(String(64), nullable=False)
    is_granted: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )
    granted_by: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("auth_users.id", ondelete="SET NULL"), nullable=True
    )


class EmployeeAttendance(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    __tablename__ = "employee_attendance"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_emp_att_tenant_id"),
        UniqueConstraint("tenant_id", "employee_id", "attendance_date", name="uq_emp_att_day"),
        ForeignKeyConstraint(
            ["tenant_id", "employee_id"],
            ["centre_employees.tenant_id", "centre_employees.id"],
            ondelete="CASCADE",
            name="fk_emp_att_emp_same_tenant",
        ),
        CheckConstraint(
            "status IN ('PRESENT', 'ABSENT', 'HALF_DAY', 'LATE', 'ON_LEAVE', "
            "'HOLIDAY', 'WEEKLY_OFF')",
            name="ck_emp_att_status",
        ),
        CheckConstraint("working_minutes >= 0", name="ck_emp_att_work_nonneg"),
        Index("ix_emp_att_tenant_date", "tenant_id", "attendance_date"),
    )

    tenant_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("centres.id", ondelete="CASCADE"), nullable=False
    )
    employee_id: Mapped[str] = mapped_column(String(36), nullable=False)
    attendance_date: Mapped[date] = mapped_column(Date, nullable=False)
    check_in_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    check_out_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    working_minutes: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    marked_by: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("auth_users.id", ondelete="SET NULL"), nullable=True
    )
    is_approved: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    approved_by: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("auth_users.id", ondelete="SET NULL"), nullable=True
    )
    notes: Mapped[str] = mapped_column(String(300), nullable=False, default="", server_default="")


class AttendanceCorrection(Base, UUIDPrimaryKeyMixin):
    """Append-only history of every manual attendance change."""

    __tablename__ = "attendance_corrections"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "attendance_id"],
            ["employee_attendance.tenant_id", "employee_attendance.id"],
            ondelete="CASCADE",
            name="fk_att_corr_att_same_tenant",
        ),
        Index("ix_att_corr_tenant_att", "tenant_id", "attendance_id"),
    )

    tenant_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("centres.id", ondelete="CASCADE"), nullable=False
    )
    attendance_id: Mapped[str] = mapped_column(String(36), nullable=False)
    previous_status: Mapped[str] = mapped_column(String(20), nullable=False)
    new_status: Mapped[str] = mapped_column(String(20), nullable=False)
    previous_check_in: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    new_check_in: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    previous_check_out: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    new_check_out: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    reason: Mapped[str] = mapped_column(String(400), nullable=False)
    corrected_by: Mapped[str] = mapped_column(
        String(36), ForeignKey("auth_users.id", ondelete="RESTRICT"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, server_default=func.now()
    )


class LeaveType(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    __tablename__ = "leave_types"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_leave_types_tenant_id"),
        UniqueConstraint("tenant_id", "code", name="uq_leave_types_tenant_code"),
        CheckConstraint(
            "code IN ('CASUAL_LEAVE', 'SICK_LEAVE', 'EARNED_LEAVE', 'UNPAID_LEAVE', 'OTHER')",
            name="ck_leave_types_code",
        ),
    )

    tenant_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("centres.id", ondelete="CASCADE"), nullable=False
    )
    code: Mapped[str] = mapped_column(String(32), nullable=False)
    name: Mapped[str] = mapped_column(String(80), nullable=False)
    annual_quota_days: Mapped[Decimal] = mapped_column(
        Numeric(precision=5, scale=1), nullable=False, default=Decimal("0.0")
    )
    is_paid: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )


class EmployeeLeaveBalance(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    __tablename__ = "employee_leave_balances"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "employee_id",
            "leave_type_id",
            "year",
            name="uq_emp_leave_bal_key",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "employee_id"],
            ["centre_employees.tenant_id", "centre_employees.id"],
            ondelete="CASCADE",
            name="fk_leave_bal_emp_same_tenant",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "leave_type_id"],
            ["leave_types.tenant_id", "leave_types.id"],
            ondelete="RESTRICT",
            name="fk_leave_bal_type_same_tenant",
        ),
    )

    tenant_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("centres.id", ondelete="CASCADE"), nullable=False
    )
    employee_id: Mapped[str] = mapped_column(String(36), nullable=False)
    leave_type_id: Mapped[str] = mapped_column(String(36), nullable=False)
    year: Mapped[int] = mapped_column(Integer, nullable=False)
    allocated_days: Mapped[Decimal] = mapped_column(
        Numeric(precision=5, scale=1), nullable=False, default=Decimal("0.0")
    )
    used_days: Mapped[Decimal] = mapped_column(
        Numeric(precision=5, scale=1), nullable=False, default=Decimal("0.0")
    )


class EmployeeLeaveRequest(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    __tablename__ = "employee_leave_requests"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "employee_id"],
            ["centre_employees.tenant_id", "centre_employees.id"],
            ondelete="CASCADE",
            name="fk_leave_req_emp_same_tenant",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "leave_type_id"],
            ["leave_types.tenant_id", "leave_types.id"],
            ondelete="RESTRICT",
            name="fk_leave_req_type_same_tenant",
        ),
        CheckConstraint(
            "status IN ('PENDING', 'APPROVED', 'REJECTED', 'CANCELLED')",
            name="ck_leave_req_status",
        ),
        CheckConstraint("end_date >= start_date", name="ck_leave_req_dates"),
        CheckConstraint("total_days > 0", name="ck_leave_req_days_pos"),
        Index("ix_leave_req_tenant_emp_dates", "tenant_id", "employee_id", "start_date"),
    )

    tenant_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("centres.id", ondelete="CASCADE"), nullable=False
    )
    employee_id: Mapped[str] = mapped_column(String(36), nullable=False)
    leave_type_id: Mapped[str] = mapped_column(String(36), nullable=False)
    start_date: Mapped[date] = mapped_column(Date, nullable=False)
    end_date: Mapped[date] = mapped_column(Date, nullable=False)
    total_days: Mapped[Decimal] = mapped_column(Numeric(precision=5, scale=1), nullable=False)
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="PENDING", server_default="PENDING"
    )
    reason: Mapped[str] = mapped_column(String(400), nullable=False)
    decision_reason: Mapped[str | None] = mapped_column(String(400), nullable=True)
    decided_by: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("auth_users.id", ondelete="SET NULL"), nullable=True
    )
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class PayrollRecord(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    __tablename__ = "payroll_records"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_payroll_tenant_id"),
        UniqueConstraint("tenant_id", "employee_id", "payroll_month", name="uq_payroll_emp_month"),
        ForeignKeyConstraint(
            ["tenant_id", "employee_id"],
            ["centre_employees.tenant_id", "centre_employees.id"],
            ondelete="RESTRICT",
            name="fk_payroll_emp_same_tenant",
        ),
        CheckConstraint(
            "status IN ('DRAFT', 'APPROVED', 'PARTIALLY_PAID', 'PAID', 'CANCELLED')",
            name="ck_payroll_status",
        ),
        CheckConstraint("gross_salary >= 0", name="ck_payroll_gross_nonneg"),
        CheckConstraint("total_deductions >= 0", name="ck_payroll_ded_nonneg"),
        CheckConstraint("net_salary >= 0", name="ck_payroll_net_nonneg"),
        CheckConstraint("paid_amount >= 0", name="ck_payroll_paid_nonneg"),
        Index("ix_payroll_tenant_month", "tenant_id", "payroll_month"),
    )

    tenant_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("centres.id", ondelete="CASCADE"), nullable=False
    )
    employee_id: Mapped[str] = mapped_column(String(36), nullable=False)
    payroll_month: Mapped[str] = mapped_column(String(7), nullable=False)
    basic_salary: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    allowances: Mapped[Decimal] = mapped_column(MONEY, nullable=False, default=Decimal("0.00"))
    incentives: Mapped[Decimal] = mapped_column(MONEY, nullable=False, default=Decimal("0.00"))
    overtime_pay: Mapped[Decimal] = mapped_column(MONEY, nullable=False, default=Decimal("0.00"))
    other_earnings: Mapped[Decimal] = mapped_column(MONEY, nullable=False, default=Decimal("0.00"))
    gross_salary: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    leave_deductions: Mapped[Decimal] = mapped_column(
        MONEY, nullable=False, default=Decimal("0.00")
    )
    advance_recovery: Mapped[Decimal] = mapped_column(
        MONEY, nullable=False, default=Decimal("0.00")
    )
    other_deductions: Mapped[Decimal] = mapped_column(
        MONEY, nullable=False, default=Decimal("0.00")
    )
    total_deductions: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    net_salary: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    paid_amount: Mapped[Decimal] = mapped_column(
        MONEY, nullable=False, default=Decimal("0.00"), server_default="0.00"
    )
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="DRAFT", server_default="DRAFT"
    )
    is_locked: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    approved_by: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("auth_users.id", ondelete="SET NULL"), nullable=True
    )
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_by: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("auth_users.id", ondelete="SET NULL"), nullable=True
    )


class PayrollComponent(Base, UUIDPrimaryKeyMixin):
    __tablename__ = "payroll_components"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "payroll_id"],
            ["payroll_records.tenant_id", "payroll_records.id"],
            ondelete="CASCADE",
            name="fk_pay_comp_payroll_same_tenant",
        ),
        CheckConstraint("component_type IN ('EARNING', 'DEDUCTION')", name="ck_pay_comp_type"),
        CheckConstraint("amount >= 0", name="ck_pay_comp_amt_nonneg"),
    )

    tenant_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("centres.id", ondelete="CASCADE"), nullable=False
    )
    payroll_id: Mapped[str] = mapped_column(String(36), nullable=False)
    component_type: Mapped[str] = mapped_column(String(16), nullable=False)
    name: Mapped[str] = mapped_column(String(80), nullable=False)
    amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)


class PayrollAdjustment(Base, UUIDPrimaryKeyMixin):
    """Append-only audited post-approval payroll adjustment ledger."""

    __tablename__ = "payroll_adjustments"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "payroll_id"],
            ["payroll_records.tenant_id", "payroll_records.id"],
            ondelete="RESTRICT",
            name="fk_pay_adj_payroll_same_tenant",
        ),
        CheckConstraint("adjustment_type IN ('ADDITION', 'DEDUCTION')", name="ck_pay_adj_type"),
        CheckConstraint("amount > 0", name="ck_pay_adj_amt_pos"),
    )

    tenant_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("centres.id", ondelete="CASCADE"), nullable=False
    )
    payroll_id: Mapped[str] = mapped_column(String(36), nullable=False)
    adjustment_type: Mapped[str] = mapped_column(String(16), nullable=False)
    amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    reason: Mapped[str] = mapped_column(String(400), nullable=False)
    created_by: Mapped[str] = mapped_column(
        String(36), ForeignKey("auth_users.id", ondelete="RESTRICT"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, server_default=func.now()
    )


class SalaryPayment(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    """Salary disbursement ledger linked strictly to approved payroll records."""

    __tablename__ = "salary_payments"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "payroll_id"],
            ["payroll_records.tenant_id", "payroll_records.id"],
            ondelete="RESTRICT",
            name="fk_sal_pay_payroll_same_tenant",
        ),
        Index("uq_sal_pay_tenant_idem", "tenant_id", "idempotency_key", unique=True),
        CheckConstraint("amount > 0", name="ck_sal_pay_amt_pos"),
        CheckConstraint(
            "method IN ('CASH', 'UPI', 'CARD', 'BANK_TRANSFER', 'OTHER')",
            name="ck_sal_pay_method",
        ),
        CheckConstraint("status IN ('SUCCESS', 'PENDING', 'FAILED')", name="ck_sal_pay_status"),
    )

    tenant_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("centres.id", ondelete="CASCADE"), nullable=False
    )
    payroll_id: Mapped[str] = mapped_column(String(36), nullable=False)
    payment_reference: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    idempotency_key: Mapped[str | None] = mapped_column(String(80), nullable=True)
    amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    payment_date: Mapped[date] = mapped_column(Date, nullable=False)
    method: Mapped[str] = mapped_column(String(24), nullable=False)
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="SUCCESS", server_default="SUCCESS"
    )
    is_manual_payment: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )
    transaction_reference: Mapped[str | None] = mapped_column(String(120), nullable=True)
    recorded_by: Mapped[str] = mapped_column(
        String(36), ForeignKey("auth_users.id", ondelete="RESTRICT"), nullable=False
    )
    notes: Mapped[str] = mapped_column(String(300), nullable=False, default="", server_default="")


class EmployeeAdvance(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    __tablename__ = "employee_advances"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_emp_adv_tenant_id"),
        ForeignKeyConstraint(
            ["tenant_id", "employee_id"],
            ["centre_employees.tenant_id", "centre_employees.id"],
            ondelete="RESTRICT",
            name="fk_emp_adv_emp_same_tenant",
        ),
        CheckConstraint("amount > 0", name="ck_emp_adv_amt_pos"),
        CheckConstraint("recovered_amount >= 0", name="ck_emp_adv_rec_nonneg"),
        CheckConstraint(
            "status IN ('REQUESTED', 'APPROVED', 'REJECTED', 'RECOVERED')",
            name="ck_emp_adv_status",
        ),
    )

    tenant_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("centres.id", ondelete="CASCADE"), nullable=False
    )
    employee_id: Mapped[str] = mapped_column(String(36), nullable=False)
    amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    recovered_amount: Mapped[Decimal] = mapped_column(
        MONEY, nullable=False, default=Decimal("0.00"), server_default="0.00"
    )
    advance_date: Mapped[date] = mapped_column(Date, nullable=False)
    monthly_recovery_amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="REQUESTED", server_default="REQUESTED"
    )
    reason: Mapped[str] = mapped_column(String(400), nullable=False)
    approved_by: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("auth_users.id", ondelete="SET NULL"), nullable=True
    )
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class AdvanceRecovery(Base, UUIDPrimaryKeyMixin):
    """Links salary advance recovery strictly once per (advance, payroll)."""

    __tablename__ = "advance_recoveries"
    __table_args__ = (
        UniqueConstraint("tenant_id", "advance_id", "payroll_id", name="uq_adv_rec_once"),
        ForeignKeyConstraint(
            ["tenant_id", "advance_id"],
            ["employee_advances.tenant_id", "employee_advances.id"],
            ondelete="RESTRICT",
            name="fk_adv_rec_adv_same_tenant",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "payroll_id"],
            ["payroll_records.tenant_id", "payroll_records.id"],
            ondelete="RESTRICT",
            name="fk_adv_rec_payroll_same_tenant",
        ),
        CheckConstraint("amount > 0", name="ck_adv_rec_amt_pos"),
    )

    tenant_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("centres.id", ondelete="CASCADE"), nullable=False
    )
    advance_id: Mapped[str] = mapped_column(String(36), nullable=False)
    payroll_id: Mapped[str] = mapped_column(String(36), nullable=False)
    amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, server_default=func.now()
    )


class EmployeeDocument(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    """Private HR document metadata backed by Phase 5 object storage (no binary in DB)."""

    __tablename__ = "employee_documents"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "employee_id"],
            ["centre_employees.tenant_id", "centre_employees.id"],
            ondelete="CASCADE",
            name="fk_emp_doc_emp_same_tenant",
        ),
        CheckConstraint(
            "scan_status IN ('QUARANTINED', 'PENDING_SCAN', 'CLEAN', 'INFECTED', "
            "'SCAN_FAILED', 'REJECTED', 'DELETED')",
            name="ck_emp_doc_scan",
        ),
    )

    tenant_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("centres.id", ondelete="CASCADE"), nullable=False
    )
    employee_id: Mapped[str] = mapped_column(String(36), nullable=False)
    doc_category: Mapped[str] = mapped_column(String(48), nullable=False)
    original_filename: Mapped[str] = mapped_column(String(200), nullable=False)
    object_key: Mapped[str] = mapped_column(String(512), nullable=False, unique=True)
    detected_mime_type: Mapped[str] = mapped_column(String(80), nullable=False)
    file_size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    checksum_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    scan_status: Mapped[str] = mapped_column(
        String(24), nullable=False, default="PENDING_SCAN", server_default="PENDING_SCAN"
    )
    uploaded_by: Mapped[str] = mapped_column(
        String(36), ForeignKey("auth_users.id", ondelete="RESTRICT"), nullable=False
    )
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class EmployeeAuditLog(Base, UUIDPrimaryKeyMixin):
    """Append-only workforce, attendance, leave, permission & payroll audit trail."""

    __tablename__ = "employee_audit_logs"
    __table_args__ = (
        Index("ix_emp_audit_tenant_ts", "tenant_id", "created_at"),
        Index("ix_emp_audit_event_ts", "event_type", "created_at"),
    )

    tenant_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("centres.id", ondelete="CASCADE"), nullable=False
    )
    actor_user_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("auth_users.id", ondelete="SET NULL"), nullable=True
    )
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    resource_type: Mapped[str] = mapped_column(String(48), nullable=False)
    resource_id: Mapped[str | None] = mapped_column(String(120), nullable=True)
    outcome: Mapped[str] = mapped_column(
        String(24), nullable=False, default="SUCCESS", server_default="SUCCESS"
    )
    ip_masked: Mapped[str | None] = mapped_column(String(64), nullable=True)
    request_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    metadata_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, server_default=func.now()
    )
