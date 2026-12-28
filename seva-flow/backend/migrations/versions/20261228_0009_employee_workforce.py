"""Phase 8 employee workforce, permissions, attendance, leave, shifts, payroll & RLS.

Revision ID: 0009_employee_workforce
Revises: 0008_notifications_comm
Create Date: 2026-12-28 17:30:00+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0009_employee_workforce"
down_revision: str | Sequence[str] | None = "0008_notifications_comm"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TENANT_CRUD_TABLES = (
    "centre_working_schedules",
    "employee_shifts",
    "centre_employees",
    "employee_permissions",
    "employee_attendance",
    "leave_types",
    "employee_leave_balances",
    "employee_leave_requests",
    "payroll_records",
    "payroll_components",
    "salary_payments",
    "employee_advances",
    "advance_recoveries",
    "employee_documents",
)

_APPEND_ONLY_TABLES = (
    "attendance_corrections",
    "payroll_adjustments",
    "employee_audit_logs",
)


def _apply_postgres_rls() -> None:
    expr = "tenant_id = NULLIF(current_setting('app.current_tenant_id', true), '')"
    for table in _TENANT_CRUD_TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(f"CREATE POLICY {table}_select_policy ON {table} FOR SELECT USING ({expr})")
        op.execute(f"CREATE POLICY {table}_insert_policy ON {table} FOR INSERT WITH CHECK ({expr})")
        op.execute(
            f"CREATE POLICY {table}_update_policy ON {table} "
            f"FOR UPDATE USING ({expr}) WITH CHECK ({expr})"
        )
        op.execute(f"CREATE POLICY {table}_delete_policy ON {table} FOR DELETE USING ({expr})")

    for table in _APPEND_ONLY_TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(f"CREATE POLICY {table}_select_policy ON {table} FOR SELECT USING ({expr})")
        op.execute(f"CREATE POLICY {table}_insert_policy ON {table} FOR INSERT WITH CHECK ({expr})")
        op.execute(f"CREATE POLICY {table}_update_policy ON {table} FOR UPDATE USING (false)")
        op.execute(f"CREATE POLICY {table}_delete_policy ON {table} FOR DELETE USING (false)")


def _drop_postgres_rls() -> None:
    for table in (*_TENANT_CRUD_TABLES, *_APPEND_ONLY_TABLES):
        for action in ("select", "insert", "update", "delete"):
            op.execute(f"DROP POLICY IF EXISTS {table}_{action}_policy ON {table}")
        op.execute(f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY")


def upgrade() -> None:
    money = sa.Numeric(precision=12, scale=2)
    days_num = sa.Numeric(precision=5, scale=1)

    op.create_table(
        "centre_working_schedules",
        sa.Column("tenant_id", sa.String(length=36), nullable=False),
        sa.Column("timezone", sa.String(length=64), nullable=False, server_default="Asia/Kolkata"),
        sa.Column(
            "default_start_time", sa.String(length=5), nullable=False, server_default="09:30"
        ),
        sa.Column("default_end_time", sa.String(length=5), nullable=False, server_default="18:30"),
        sa.Column("break_minutes", sa.Integer(), nullable=False, server_default="60"),
        sa.Column("grace_minutes", sa.Integer(), nullable=False, server_default="15"),
        sa.Column("weekly_off_days", sa.String(length=32), nullable=False, server_default="6"),
        sa.Column("holiday_dates_json", sa.Text(), nullable=False, server_default="[]"),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(["tenant_id"], ["centres.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("tenant_id"),
    )

    op.create_table(
        "employee_shifts",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("tenant_id", sa.String(length=36), nullable=False),
        sa.Column("name", sa.String(length=80), nullable=False),
        sa.Column("start_time", sa.String(length=5), nullable=False),
        sa.Column("end_time", sa.String(length=5), nullable=False),
        sa.Column("is_overnight", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("break_minutes", sa.Integer(), nullable=False, server_default="60"),
        sa.Column("grace_minutes", sa.Integer(), nullable=False, server_default="15"),
        sa.Column("overtime_eligible", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint("break_minutes >= 0 AND break_minutes <= 240", name="ck_shift_break"),
        sa.CheckConstraint("grace_minutes >= 0 AND grace_minutes <= 120", name="ck_shift_grace"),
        sa.ForeignKeyConstraint(["tenant_id"], ["centres.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_emp_shifts_tenant_id"),
        sa.UniqueConstraint("tenant_id", "name", name="uq_emp_shifts_tenant_name"),
    )

    op.create_table(
        "centre_employees",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("tenant_id", sa.String(length=36), nullable=False),
        sa.Column("user_id", sa.String(length=36), nullable=True),
        sa.Column("employee_code", sa.String(length=40), nullable=False),
        sa.Column("full_name", sa.String(length=160), nullable=False),
        sa.Column("email", sa.String(length=254), nullable=False, server_default=""),
        sa.Column("phone", sa.String(length=20), nullable=False, server_default=""),
        sa.Column("designation", sa.String(length=80), nullable=False, server_default="Operator"),
        sa.Column("department", sa.String(length=80), nullable=False, server_default="Operations"),
        sa.Column("joining_date", sa.Date(), nullable=False),
        sa.Column(
            "employment_type", sa.String(length=20), nullable=False, server_default="FULL_TIME"
        ),
        sa.Column("status", sa.String(length=20), nullable=False, server_default="ACTIVE"),
        sa.Column("reporting_manager_id", sa.String(length=36), nullable=True),
        sa.Column("shift_id", sa.String(length=36), nullable=True),
        sa.Column("basic_salary", money, nullable=False, server_default="0.00"),
        sa.Column("default_allowances", money, nullable=False, server_default="0.00"),
        sa.Column("terminated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("notes", sa.String(length=400), nullable=False, server_default=""),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint(
            "employment_type IN ('FULL_TIME', 'PART_TIME', 'CONTRACT', 'TEMPORARY')",
            name="ck_centre_emp_type",
        ),
        sa.CheckConstraint(
            "status IN ('ACTIVE', 'INACTIVE', 'ON_LEAVE', 'TERMINATED')",
            name="ck_centre_emp_status",
        ),
        sa.CheckConstraint("basic_salary >= 0", name="ck_centre_emp_basic_nonneg"),
        sa.CheckConstraint("default_allowances >= 0", name="ck_centre_emp_allow_nonneg"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "reporting_manager_id"],
            ["centre_employees.tenant_id", "centre_employees.id"],
            ondelete="SET NULL",
            name="fk_centre_emp_mgr_same_tenant",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "shift_id"],
            ["employee_shifts.tenant_id", "employee_shifts.id"],
            ondelete="SET NULL",
            name="fk_centre_emp_shift_same_tenant",
        ),
        sa.ForeignKeyConstraint(["tenant_id"], ["centres.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["auth_users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "employee_code", name="uq_centre_emp_tenant_code"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_centre_emp_tenant_id"),
    )
    op.create_index("ix_centre_emp_tenant_status", "centre_employees", ["tenant_id", "status"])
    op.create_index("ix_centre_emp_tenant_user", "centre_employees", ["tenant_id", "user_id"])

    op.create_table(
        "employee_permissions",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("tenant_id", sa.String(length=36), nullable=False),
        sa.Column("employee_id", sa.String(length=36), nullable=False),
        sa.Column("permission_code", sa.String(length=64), nullable=False),
        sa.Column("is_granted", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("granted_by", sa.String(length=36), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(["granted_by"], ["auth_users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "employee_id"],
            ["centre_employees.tenant_id", "centre_employees.id"],
            ondelete="CASCADE",
            name="fk_emp_perm_emp_same_tenant",
        ),
        sa.ForeignKeyConstraint(["tenant_id"], ["centres.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "tenant_id", "employee_id", "permission_code", name="uq_emp_perm_tenant_emp_code"
        ),
    )

    op.create_table(
        "employee_attendance",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("tenant_id", sa.String(length=36), nullable=False),
        sa.Column("employee_id", sa.String(length=36), nullable=False),
        sa.Column("attendance_date", sa.Date(), nullable=False),
        sa.Column("check_in_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("check_out_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("working_minutes", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("marked_by", sa.String(length=36), nullable=True),
        sa.Column("is_approved", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("approved_by", sa.String(length=36), nullable=True),
        sa.Column("notes", sa.String(length=300), nullable=False, server_default=""),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint(
            "status IN ('PRESENT', 'ABSENT', 'HALF_DAY', 'LATE', 'ON_LEAVE', "
            "'HOLIDAY', 'WEEKLY_OFF')",
            name="ck_emp_att_status",
        ),
        sa.CheckConstraint("working_minutes >= 0", name="ck_emp_att_work_nonneg"),
        sa.ForeignKeyConstraint(["approved_by"], ["auth_users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["marked_by"], ["auth_users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "employee_id"],
            ["centre_employees.tenant_id", "centre_employees.id"],
            ondelete="CASCADE",
            name="fk_emp_att_emp_same_tenant",
        ),
        sa.ForeignKeyConstraint(["tenant_id"], ["centres.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "employee_id", "attendance_date", name="uq_emp_att_day"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_emp_att_tenant_id"),
    )
    op.create_index(
        "ix_emp_att_tenant_date", "employee_attendance", ["tenant_id", "attendance_date"]
    )

    op.create_table(
        "attendance_corrections",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("tenant_id", sa.String(length=36), nullable=False),
        sa.Column("attendance_id", sa.String(length=36), nullable=False),
        sa.Column("previous_status", sa.String(length=20), nullable=False),
        sa.Column("new_status", sa.String(length=20), nullable=False),
        sa.Column("previous_check_in", sa.DateTime(timezone=True), nullable=True),
        sa.Column("new_check_in", sa.DateTime(timezone=True), nullable=True),
        sa.Column("previous_check_out", sa.DateTime(timezone=True), nullable=True),
        sa.Column("new_check_out", sa.DateTime(timezone=True), nullable=True),
        sa.Column("reason", sa.String(length=400), nullable=False),
        sa.Column("corrected_by", sa.String(length=36), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(["corrected_by"], ["auth_users.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "attendance_id"],
            ["employee_attendance.tenant_id", "employee_attendance.id"],
            ondelete="CASCADE",
            name="fk_att_corr_att_same_tenant",
        ),
        sa.ForeignKeyConstraint(["tenant_id"], ["centres.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_att_corr_tenant_att", "attendance_corrections", ["tenant_id", "attendance_id"]
    )

    op.create_table(
        "leave_types",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("tenant_id", sa.String(length=36), nullable=False),
        sa.Column("code", sa.String(length=32), nullable=False),
        sa.Column("name", sa.String(length=80), nullable=False),
        sa.Column("annual_quota_days", days_num, nullable=False, server_default="0.0"),
        sa.Column("is_paid", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint(
            "code IN ('CASUAL_LEAVE', 'SICK_LEAVE', 'EARNED_LEAVE', 'UNPAID_LEAVE', 'OTHER')",
            name="ck_leave_types_code",
        ),
        sa.ForeignKeyConstraint(["tenant_id"], ["centres.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "code", name="uq_leave_types_tenant_code"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_leave_types_tenant_id"),
    )

    op.create_table(
        "employee_leave_balances",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("tenant_id", sa.String(length=36), nullable=False),
        sa.Column("employee_id", sa.String(length=36), nullable=False),
        sa.Column("leave_type_id", sa.String(length=36), nullable=False),
        sa.Column("year", sa.Integer(), nullable=False),
        sa.Column("allocated_days", days_num, nullable=False, server_default="0.0"),
        sa.Column("used_days", days_num, nullable=False, server_default="0.0"),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "employee_id"],
            ["centre_employees.tenant_id", "centre_employees.id"],
            ondelete="CASCADE",
            name="fk_leave_bal_emp_same_tenant",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "leave_type_id"],
            ["leave_types.tenant_id", "leave_types.id"],
            ondelete="RESTRICT",
            name="fk_leave_bal_type_same_tenant",
        ),
        sa.ForeignKeyConstraint(["tenant_id"], ["centres.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "tenant_id", "employee_id", "leave_type_id", "year", name="uq_emp_leave_bal_key"
        ),
    )

    op.create_table(
        "employee_leave_requests",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("tenant_id", sa.String(length=36), nullable=False),
        sa.Column("employee_id", sa.String(length=36), nullable=False),
        sa.Column("leave_type_id", sa.String(length=36), nullable=False),
        sa.Column("start_date", sa.Date(), nullable=False),
        sa.Column("end_date", sa.Date(), nullable=False),
        sa.Column("total_days", days_num, nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False, server_default="PENDING"),
        sa.Column("reason", sa.String(length=400), nullable=False),
        sa.Column("decision_reason", sa.String(length=400), nullable=True),
        sa.Column("decided_by", sa.String(length=36), nullable=True),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint(
            "status IN ('PENDING', 'APPROVED', 'REJECTED', 'CANCELLED')",
            name="ck_leave_req_status",
        ),
        sa.CheckConstraint("end_date >= start_date", name="ck_leave_req_dates"),
        sa.CheckConstraint("total_days > 0", name="ck_leave_req_days_pos"),
        sa.ForeignKeyConstraint(["decided_by"], ["auth_users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "employee_id"],
            ["centre_employees.tenant_id", "centre_employees.id"],
            ondelete="CASCADE",
            name="fk_leave_req_emp_same_tenant",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "leave_type_id"],
            ["leave_types.tenant_id", "leave_types.id"],
            ondelete="RESTRICT",
            name="fk_leave_req_type_same_tenant",
        ),
        sa.ForeignKeyConstraint(["tenant_id"], ["centres.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_leave_req_tenant_emp_dates",
        "employee_leave_requests",
        ["tenant_id", "employee_id", "start_date"],
    )

    op.create_table(
        "payroll_records",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("tenant_id", sa.String(length=36), nullable=False),
        sa.Column("employee_id", sa.String(length=36), nullable=False),
        sa.Column("payroll_month", sa.String(length=7), nullable=False),
        sa.Column("basic_salary", money, nullable=False),
        sa.Column("allowances", money, nullable=False, server_default="0.00"),
        sa.Column("incentives", money, nullable=False, server_default="0.00"),
        sa.Column("overtime_pay", money, nullable=False, server_default="0.00"),
        sa.Column("other_earnings", money, nullable=False, server_default="0.00"),
        sa.Column("gross_salary", money, nullable=False),
        sa.Column("leave_deductions", money, nullable=False, server_default="0.00"),
        sa.Column("advance_recovery", money, nullable=False, server_default="0.00"),
        sa.Column("other_deductions", money, nullable=False, server_default="0.00"),
        sa.Column("total_deductions", money, nullable=False),
        sa.Column("net_salary", money, nullable=False),
        sa.Column("paid_amount", money, nullable=False, server_default="0.00"),
        sa.Column("status", sa.String(length=20), nullable=False, server_default="DRAFT"),
        sa.Column("is_locked", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("approved_by", sa.String(length=36), nullable=True),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_by", sa.String(length=36), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint(
            "status IN ('DRAFT', 'APPROVED', 'PARTIALLY_PAID', 'PAID', 'CANCELLED')",
            name="ck_payroll_status",
        ),
        sa.CheckConstraint("gross_salary >= 0", name="ck_payroll_gross_nonneg"),
        sa.CheckConstraint("total_deductions >= 0", name="ck_payroll_ded_nonneg"),
        sa.CheckConstraint("net_salary >= 0", name="ck_payroll_net_nonneg"),
        sa.CheckConstraint("paid_amount >= 0", name="ck_payroll_paid_nonneg"),
        sa.ForeignKeyConstraint(["approved_by"], ["auth_users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["created_by"], ["auth_users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "employee_id"],
            ["centre_employees.tenant_id", "centre_employees.id"],
            ondelete="RESTRICT",
            name="fk_payroll_emp_same_tenant",
        ),
        sa.ForeignKeyConstraint(["tenant_id"], ["centres.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "tenant_id", "employee_id", "payroll_month", name="uq_payroll_emp_month"
        ),
        sa.UniqueConstraint("tenant_id", "id", name="uq_payroll_tenant_id"),
    )
    op.create_index("ix_payroll_tenant_month", "payroll_records", ["tenant_id", "payroll_month"])

    op.create_table(
        "payroll_components",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("tenant_id", sa.String(length=36), nullable=False),
        sa.Column("payroll_id", sa.String(length=36), nullable=False),
        sa.Column("component_type", sa.String(length=16), nullable=False),
        sa.Column("name", sa.String(length=80), nullable=False),
        sa.Column("amount", money, nullable=False),
        sa.CheckConstraint("component_type IN ('EARNING', 'DEDUCTION')", name="ck_pay_comp_type"),
        sa.CheckConstraint("amount >= 0", name="ck_pay_comp_amt_nonneg"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "payroll_id"],
            ["payroll_records.tenant_id", "payroll_records.id"],
            ondelete="CASCADE",
            name="fk_pay_comp_payroll_same_tenant",
        ),
        sa.ForeignKeyConstraint(["tenant_id"], ["centres.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )

    op.create_table(
        "payroll_adjustments",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("tenant_id", sa.String(length=36), nullable=False),
        sa.Column("payroll_id", sa.String(length=36), nullable=False),
        sa.Column("adjustment_type", sa.String(length=16), nullable=False),
        sa.Column("amount", money, nullable=False),
        sa.Column("reason", sa.String(length=400), nullable=False),
        sa.Column("created_by", sa.String(length=36), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint("adjustment_type IN ('ADDITION', 'DEDUCTION')", name="ck_pay_adj_type"),
        sa.CheckConstraint("amount > 0", name="ck_pay_adj_amt_pos"),
        sa.ForeignKeyConstraint(["created_by"], ["auth_users.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "payroll_id"],
            ["payroll_records.tenant_id", "payroll_records.id"],
            ondelete="RESTRICT",
            name="fk_pay_adj_payroll_same_tenant",
        ),
        sa.ForeignKeyConstraint(["tenant_id"], ["centres.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )

    op.create_table(
        "salary_payments",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("tenant_id", sa.String(length=36), nullable=False),
        sa.Column("payroll_id", sa.String(length=36), nullable=False),
        sa.Column("payment_reference", sa.String(length=64), nullable=False),
        sa.Column("idempotency_key", sa.String(length=80), nullable=True),
        sa.Column("amount", money, nullable=False),
        sa.Column("payment_date", sa.Date(), nullable=False),
        sa.Column("method", sa.String(length=24), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="SUCCESS"),
        sa.Column("is_manual_payment", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("transaction_reference", sa.String(length=120), nullable=True),
        sa.Column("recorded_by", sa.String(length=36), nullable=False),
        sa.Column("notes", sa.String(length=300), nullable=False, server_default=""),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint("amount > 0", name="ck_sal_pay_amt_pos"),
        sa.CheckConstraint(
            "method IN ('CASH', 'UPI', 'CARD', 'BANK_TRANSFER', 'OTHER')",
            name="ck_sal_pay_method",
        ),
        sa.CheckConstraint("status IN ('SUCCESS', 'PENDING', 'FAILED')", name="ck_sal_pay_status"),
        sa.ForeignKeyConstraint(["recorded_by"], ["auth_users.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "payroll_id"],
            ["payroll_records.tenant_id", "payroll_records.id"],
            ondelete="RESTRICT",
            name="fk_sal_pay_payroll_same_tenant",
        ),
        sa.ForeignKeyConstraint(["tenant_id"], ["centres.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("payment_reference"),
    )
    op.create_index(
        "uq_sal_pay_tenant_idem",
        "salary_payments",
        ["tenant_id", "idempotency_key"],
        unique=True,
    )

    op.create_table(
        "employee_advances",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("tenant_id", sa.String(length=36), nullable=False),
        sa.Column("employee_id", sa.String(length=36), nullable=False),
        sa.Column("amount", money, nullable=False),
        sa.Column("recovered_amount", money, nullable=False, server_default="0.00"),
        sa.Column("advance_date", sa.Date(), nullable=False),
        sa.Column("monthly_recovery_amount", money, nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False, server_default="REQUESTED"),
        sa.Column("reason", sa.String(length=400), nullable=False),
        sa.Column("approved_by", sa.String(length=36), nullable=True),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint("amount > 0", name="ck_emp_adv_amt_pos"),
        sa.CheckConstraint("recovered_amount >= 0", name="ck_emp_adv_rec_nonneg"),
        sa.CheckConstraint(
            "status IN ('REQUESTED', 'APPROVED', 'REJECTED', 'RECOVERED')",
            name="ck_emp_adv_status",
        ),
        sa.ForeignKeyConstraint(["approved_by"], ["auth_users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "employee_id"],
            ["centre_employees.tenant_id", "centre_employees.id"],
            ondelete="RESTRICT",
            name="fk_emp_adv_emp_same_tenant",
        ),
        sa.ForeignKeyConstraint(["tenant_id"], ["centres.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_emp_adv_tenant_id"),
    )

    op.create_table(
        "advance_recoveries",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("tenant_id", sa.String(length=36), nullable=False),
        sa.Column("advance_id", sa.String(length=36), nullable=False),
        sa.Column("payroll_id", sa.String(length=36), nullable=False),
        sa.Column("amount", money, nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint("amount > 0", name="ck_adv_rec_amt_pos"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "advance_id"],
            ["employee_advances.tenant_id", "employee_advances.id"],
            ondelete="RESTRICT",
            name="fk_adv_rec_adv_same_tenant",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "payroll_id"],
            ["payroll_records.tenant_id", "payroll_records.id"],
            ondelete="RESTRICT",
            name="fk_adv_rec_payroll_same_tenant",
        ),
        sa.ForeignKeyConstraint(["tenant_id"], ["centres.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "advance_id", "payroll_id", name="uq_adv_rec_once"),
    )

    op.create_table(
        "employee_documents",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("tenant_id", sa.String(length=36), nullable=False),
        sa.Column("employee_id", sa.String(length=36), nullable=False),
        sa.Column("doc_category", sa.String(length=48), nullable=False),
        sa.Column("original_filename", sa.String(length=200), nullable=False),
        sa.Column("object_key", sa.String(length=512), nullable=False),
        sa.Column("detected_mime_type", sa.String(length=80), nullable=False),
        sa.Column("file_size_bytes", sa.Integer(), nullable=False),
        sa.Column("checksum_sha256", sa.String(length=64), nullable=False),
        sa.Column(
            "scan_status", sa.String(length=24), nullable=False, server_default="PENDING_SCAN"
        ),
        sa.Column("uploaded_by", sa.String(length=36), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint(
            "scan_status IN ('QUARANTINED', 'PENDING_SCAN', 'CLEAN', 'INFECTED', "
            "'SCAN_FAILED', 'REJECTED', 'DELETED')",
            name="ck_emp_doc_scan",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "employee_id"],
            ["centre_employees.tenant_id", "centre_employees.id"],
            ondelete="CASCADE",
            name="fk_emp_doc_emp_same_tenant",
        ),
        sa.ForeignKeyConstraint(["tenant_id"], ["centres.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["uploaded_by"], ["auth_users.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("object_key"),
    )

    op.create_table(
        "employee_audit_logs",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("tenant_id", sa.String(length=36), nullable=False),
        sa.Column("actor_user_id", sa.String(length=36), nullable=True),
        sa.Column("event_type", sa.String(length=64), nullable=False),
        sa.Column("resource_type", sa.String(length=48), nullable=False),
        sa.Column("resource_id", sa.String(length=120), nullable=True),
        sa.Column("outcome", sa.String(length=24), nullable=False, server_default="SUCCESS"),
        sa.Column("ip_masked", sa.String(length=64), nullable=True),
        sa.Column("request_id", sa.String(length=64), nullable=True),
        sa.Column("metadata_json", sa.Text(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(["actor_user_id"], ["auth_users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["tenant_id"], ["centres.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_emp_audit_tenant_ts", "employee_audit_logs", ["tenant_id", "created_at"])
    op.create_index("ix_emp_audit_event_ts", "employee_audit_logs", ["event_type", "created_at"])

    if op.get_bind().dialect.name == "postgresql":
        _apply_postgres_rls()


def downgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        _drop_postgres_rls()

    op.drop_index("ix_emp_audit_event_ts", table_name="employee_audit_logs")
    op.drop_index("ix_emp_audit_tenant_ts", table_name="employee_audit_logs")
    op.drop_table("employee_audit_logs")
    op.drop_table("employee_documents")
    op.drop_table("advance_recoveries")
    op.drop_table("employee_advances")
    op.drop_index("uq_sal_pay_tenant_idem", table_name="salary_payments")
    op.drop_table("salary_payments")
    op.drop_table("payroll_adjustments")
    op.drop_table("payroll_components")
    op.drop_index("ix_payroll_tenant_month", table_name="payroll_records")
    op.drop_table("payroll_records")
    op.drop_index("ix_leave_req_tenant_emp_dates", table_name="employee_leave_requests")
    op.drop_table("employee_leave_requests")
    op.drop_table("employee_leave_balances")
    op.drop_table("leave_types")
    op.drop_index("ix_att_corr_tenant_att", table_name="attendance_corrections")
    op.drop_table("attendance_corrections")
    op.drop_index("ix_emp_att_tenant_date", table_name="employee_attendance")
    op.drop_table("employee_attendance")
    op.drop_table("employee_permissions")
    op.drop_index("ix_centre_emp_tenant_user", table_name="centre_employees")
    op.drop_index("ix_centre_emp_tenant_status", table_name="centre_employees")
    op.drop_table("centre_employees")
    op.drop_table("employee_shifts")
    op.drop_table("centre_working_schedules")
