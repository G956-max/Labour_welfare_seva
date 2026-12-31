"""Phase 8 services: employees, RBAC permissions, shifts, attendance, leave, payroll & advances."""

from __future__ import annotations

import json
import threading
import uuid
from datetime import UTC, date, datetime, time, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.auth_security import (
    generate_opaque_token,
    hash_token,
    mask_ip,
    normalize_email,
    validate_email_address,
)
from app.core.config import Settings, get_settings
from app.core.exceptions import AppError, NotFoundError
from app.models.auth import AuthUser
from app.models.notifications import NotificationJob
from app.models.tenant import Application, Centre, CentreInvitation, CentreMember
from app.models.workforce import (
    AdvanceRecovery,
    AttendanceCorrection,
    CentreEmployee,
    CentreWorkingSchedule,
    EmployeeAdvance,
    EmployeeAttendance,
    EmployeeAuditLog,
    EmployeeLeaveBalance,
    EmployeeLeaveRequest,
    EmployeePermission,
    EmployeeShift,
    LeaveType,
    PayrollAdjustment,
    PayrollComponent,
    PayrollRecord,
    SalaryPayment,
)
from app.services.email_service import EmailService
from app.services.finance_service import _apply_cash_movement_if_open
from app.services.notification_service import NotificationDispatcher, NotificationQueue
from app.utils.redaction import redact_value

ZERO = Decimal("0.00")
_SQLITE_PAYROLL_LOCK = threading.Lock()
_IST = timezone(timedelta(hours=5, minutes=30))

ALL_PERMISSIONS: frozenset[str] = frozenset(
    {
        "employee.view",
        "employee.create",
        "employee.update",
        "employee.deactivate",
        "attendance.view",
        "attendance.mark",
        "attendance.correct",
        "attendance.approve",
        "payroll.view",
        "payroll.create",
        "payroll.approve",
        "payroll.process",
        "application.view",
        "application.assign",
        "application.process",
        "finance.view",
        "finance.payment.record",
        "finance.expense.manage",
    }
)

OWNER_PROTECTED_PERMISSIONS: frozenset[str] = frozenset(
    {"payroll.approve", "payroll.process", "employee.deactivate"}
)

ROLE_DEFAULT_PERMISSIONS: dict[str, frozenset[str]] = {
    "CENTRE_OWNER": ALL_PERMISSIONS,
    "CENTRE_MANAGER": frozenset(
        {
            "employee.view",
            "employee.create",
            "employee.update",
            "attendance.view",
            "attendance.mark",
            "attendance.correct",
            "attendance.approve",
            "payroll.view",
            "payroll.create",
            "application.view",
            "application.assign",
            "application.process",
            "finance.view",
            "finance.expense.manage",
        }
    ),
    "ACCOUNTANT": frozenset(
        {
            "employee.view",
            "attendance.view",
            "payroll.view",
            "payroll.create",
            "payroll.process",
            "application.view",
            "finance.view",
            "finance.payment.record",
            "finance.expense.manage",
        }
    ),
    "EMPLOYEE": frozenset(
        {
            "attendance.mark",
            "application.view",
            "application.process",
        }
    ),
}


def _utcnow() -> datetime:
    return datetime.now(tz=UTC)


def _money(val: Decimal | int | str | None) -> Decimal:
    if val is None:
        return ZERO
    if isinstance(val, bool | float):
        raise ValueError("Float/bool forbidden for monetary arithmetic.")
    return Decimal(str(val)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _fmt(val: Decimal | None) -> str:
    return f"{_money(val):.2f}"


def _parse_hhmm(raw: str) -> time:
    hh_s, mm_s = raw.split(":", 1)
    hh, mm = int(hh_s), int(mm_s)
    if not (0 <= hh <= 23 and 0 <= mm <= 59):
        raise AppError(
            "Shift time must be valid HH:MM.", status_code=422, code="INVALID_SHIFT_TIME"
        )
    return time(hour=hh, minute=mm)


def _shift_duration_minutes(start: str, end: str, *, is_overnight: bool, break_minutes: int) -> int:
    s = _parse_hhmm(start)
    e = _parse_hhmm(end)
    s_min = s.hour * 60 + s.minute
    e_min = e.hour * 60 + e.minute
    if is_overnight:
        total = (24 * 60 - s_min) + e_min
    else:
        if e_min <= s_min:
            raise AppError(
                "End time must be after start time unless is_overnight is true.",
                status_code=422,
                code="INVALID_SHIFT_TIME",
            )
        total = e_min - s_min
    net = total - break_minutes
    if net <= 0:
        raise AppError(
            "Break duration must be shorter than shift duration.",
            status_code=422,
            code="INVALID_SHIFT_TIME",
        )
    return net


def _centre_local_now(tz_name: str, dt: datetime | None = None) -> datetime:
    now = dt or _utcnow()
    if tz_name == "Asia/Kolkata":
        return now.astimezone(_IST)
    try:
        from zoneinfo import ZoneInfo

        return now.astimezone(ZoneInfo(tz_name))
    except Exception:
        return now.astimezone(_IST)


def _centre_local_date(tz_name: str, dt: datetime | None = None) -> date:
    return _centre_local_now(tz_name, dt).date()


def record_employee_audit(
    db: Session,
    *,
    tenant_id: str,
    actor_user_id: str | None,
    event_type: str,
    resource_type: str,
    resource_id: str | None = None,
    outcome: str = "SUCCESS",
    ip_address: str | None = None,
    request_id: str | None = None,
    metadata: dict[str, Any] | None = None,
) -> None:
    safe_meta = json.dumps(redact_value(metadata or {})) if metadata else None
    db.add(
        EmployeeAuditLog(
            tenant_id=tenant_id,
            actor_user_id=actor_user_id,
            event_type=event_type,
            resource_type=resource_type,
            resource_id=resource_id,
            outcome=outcome,
            ip_masked=mask_ip(ip_address),
            request_id=request_id,
            metadata_json=safe_meta,
        )
    )


def has_permission(
    db: Session, *, tenant_id: str, user_id: str, role_code: str, permission_code: str
) -> bool:
    """Deny-by-default granular permission check combining role defaults & overrides."""
    if permission_code not in ALL_PERMISSIONS:
        return False
    if role_code == "CENTRE_OWNER":
        return True
    allowed = permission_code in ROLE_DEFAULT_PERMISSIONS.get(role_code, frozenset())
    emp = db.execute(
        select(CentreEmployee.id).where(
            CentreEmployee.tenant_id == tenant_id,
            CentreEmployee.user_id == user_id,
        )
    ).scalar_one_or_none()
    if emp is not None:
        override = db.execute(
            select(EmployeePermission.is_granted).where(
                EmployeePermission.tenant_id == tenant_id,
                EmployeePermission.employee_id == emp,
                EmployeePermission.permission_code == permission_code,
            )
        ).scalar_one_or_none()
        if override is not None:
            return bool(override)
    return allowed


def _emit_staff_notice(
    db: Session,
    *,
    tenant_id: str,
    event_type: str,
    target_user_id: str | None,
    variables: dict[str, Any],
    idem_key: str,
    ref_type: str,
    ref_id: str,
) -> None:
    """Safe post-commit Phase 7 in-app notification (never leaks salary amounts)."""
    if not target_user_id:
        return
    try:
        settings = get_settings()
        centre = db.get(Centre, tenant_id)
        vars_clean = {"centre_name": centre.centre_name if centre else "Centre", **variables}
        q = NotificationQueue()
        job, _ = q.enqueue(
            db,
            settings=settings,
            tenant_id=tenant_id,
            event_type=event_type,
            channel="IN_APP",
            recipient_type="USER",
            recipient_id=target_user_id,
            destination_masked="in-app",
            language=settings.notification_default_language,
            variables=vars_clean,
            idempotency_key=idem_key[:140],
            reference_type=ref_type,
            reference_id=ref_id,
        )
        if job is not None:
            db.commit()
            NotificationDispatcher().dispatch_job_in_session(
                db, settings=settings, job_id=job.id, tenant_id=tenant_id
            )
        else:
            db.commit()
    except Exception:
        db.rollback()
    _ = NotificationJob


def serialize_employee(e: CentreEmployee, *, include_salary: bool = True) -> dict[str, Any]:
    data: dict[str, Any] = {
        "id": e.id,
        "tenant_id": e.tenant_id,
        "user_id": e.user_id,
        "employee_code": e.employee_code,
        "full_name": e.full_name,
        "email": e.email,
        "phone": e.phone,
        "designation": e.designation,
        "department": e.department,
        "joining_date": str(e.joining_date),
        "employment_type": e.employment_type,
        "status": e.status,
        "reporting_manager_id": e.reporting_manager_id,
        "shift_id": e.shift_id,
        "notes": e.notes,
        "created_at": e.created_at.isoformat() if e.created_at else None,
        "updated_at": e.updated_at.isoformat() if e.updated_at else None,
    }
    if include_salary:
        data["basic_salary"] = _fmt(e.basic_salary)
        data["default_allowances"] = _fmt(e.default_allowances)
    return data


def serialize_payroll(p: PayrollRecord) -> dict[str, Any]:
    return {
        "id": p.id,
        "tenant_id": p.tenant_id,
        "employee_id": p.employee_id,
        "payroll_month": p.payroll_month,
        "basic_salary": _fmt(p.basic_salary),
        "allowances": _fmt(p.allowances),
        "incentives": _fmt(p.incentives),
        "overtime_pay": _fmt(p.overtime_pay),
        "other_earnings": _fmt(p.other_earnings),
        "gross_salary": _fmt(p.gross_salary),
        "leave_deductions": _fmt(p.leave_deductions),
        "advance_recovery": _fmt(p.advance_recovery),
        "other_deductions": _fmt(p.other_deductions),
        "total_deductions": _fmt(p.total_deductions),
        "net_salary": _fmt(p.net_salary),
        "paid_amount": _fmt(p.paid_amount),
        "status": p.status,
        "is_locked": p.is_locked,
        "approved_by": p.approved_by,
        "approved_at": p.approved_at.isoformat() if p.approved_at else None,
        "created_at": p.created_at.isoformat() if p.created_at else None,
    }


# ==================== Employee Management ====================
def create_employee(
    db: Session,
    *,
    tenant_id: str,
    actor_user_id: str,
    payload: dict[str, Any],
    ip_address: str | None = None,
    request_id: str | None = None,
) -> CentreEmployee:
    code = payload["employee_code"].strip().upper()
    dup = db.execute(
        select(CentreEmployee.id).where(
            CentreEmployee.tenant_id == tenant_id,
            CentreEmployee.employee_code == code,
        )
    ).scalar_one_or_none()
    if dup is not None:
        raise AppError("Employee code already exists in this centre.", status_code=409)

    email = ""
    if payload.get("email"):
        email = normalize_email(payload["email"])
        validate_email_address(email)

    emp = CentreEmployee(
        tenant_id=tenant_id,
        user_id=payload.get("user_id") or None,
        employee_code=code,
        full_name=payload["full_name"].strip(),
        email=email,
        phone=(payload.get("phone") or "").strip(),
        designation=payload.get("designation", "Operator").strip(),
        department=payload.get("department", "Operations").strip(),
        joining_date=payload["joining_date"],
        employment_type=payload.get("employment_type", "FULL_TIME"),
        reporting_manager_id=payload.get("reporting_manager_id") or None,
        shift_id=payload.get("shift_id") or None,
        basic_salary=_money(payload.get("basic_salary", ZERO)),
        default_allowances=_money(payload.get("default_allowances", ZERO)),
        notes=(payload.get("notes") or "").strip(),
    )
    db.add(emp)
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise AppError(
            "Invalid employee reference (shift, manager, or duplicate code).", status_code=409
        ) from exc

    record_employee_audit(
        db,
        tenant_id=tenant_id,
        actor_user_id=actor_user_id,
        event_type="EMPLOYEE_CREATED",
        resource_type="centre_employee",
        resource_id=emp.id,
        ip_address=ip_address,
        request_id=request_id,
        metadata={"employee_code": code, "employment_type": emp.employment_type},
    )
    db.commit()
    return emp


def update_employee(
    db: Session,
    *,
    tenant_id: str,
    employee_id: str,
    actor_user_id: str,
    updates: dict[str, Any],
    ip_address: str | None = None,
    request_id: str | None = None,
) -> CentreEmployee:
    emp = db.execute(
        select(CentreEmployee).where(
            CentreEmployee.tenant_id == tenant_id,
            CentreEmployee.id == employee_id,
        )
    ).scalar_one_or_none()
    if emp is None:
        raise NotFoundError("Employee not found.")

    shift_changed = False
    for k, v in updates.items():
        if v is None:
            continue
        if k in {"basic_salary", "default_allowances"}:
            setattr(emp, k, _money(v))
        elif k == "email":
            em = normalize_email(v)
            validate_email_address(em)
            emp.email = em
        elif k == "shift_id":
            if v != emp.shift_id:
                emp.shift_id = v
                shift_changed = True
        elif k == "status":
            emp.status = v
            if v == "TERMINATED":
                emp.terminated_at = _utcnow()
        else:
            setattr(emp, k, v.strip() if isinstance(v, str) else v)

    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise AppError("Invalid shift or manager reference.", status_code=409) from exc

    record_employee_audit(
        db,
        tenant_id=tenant_id,
        actor_user_id=actor_user_id,
        event_type="EMPLOYEE_UPDATED",
        resource_type="centre_employee",
        resource_id=emp.id,
        ip_address=ip_address,
        request_id=request_id,
        metadata={"fields": sorted(updates.keys())},
    )
    db.commit()

    if shift_changed and emp.user_id and emp.shift_id:
        sh = db.get(EmployeeShift, emp.shift_id)
        if sh:
            _emit_staff_notice(
                db,
                tenant_id=tenant_id,
                event_type="SHIFT_CHANGED",
                target_user_id=emp.user_id,
                variables={"recipient_name": emp.full_name, "shift_name": sh.name},
                idem_key=f"shift:{emp.id}:{sh.id}",
                ref_type="employee_shift",
                ref_id=sh.id,
            )
    return emp


def list_employees(
    db: Session,
    *,
    tenant_id: str,
    q: str = "",
    status: str | None = None,
    department: str | None = None,
    limit: int = 25,
    offset: int = 0,
) -> tuple[list[CentreEmployee], int]:
    limit = max(1, min(limit, 100))
    offset = max(0, offset)
    conds = [CentreEmployee.tenant_id == tenant_id]
    if q.strip():
        pat = f"%{q.strip()}%"
        conds.append(
            or_(
                CentreEmployee.full_name.ilike(pat),
                CentreEmployee.employee_code.ilike(pat),
                CentreEmployee.designation.ilike(pat),
            )
        )
    if status:
        conds.append(CentreEmployee.status == status.upper())
    if department:
        conds.append(CentreEmployee.department == department)
    total = db.execute(select(func.count(CentreEmployee.id)).where(*conds)).scalar_one()
    rows = (
        db.execute(
            select(CentreEmployee)
            .where(*conds)
            .order_by(CentreEmployee.created_at.desc())
            .limit(limit)
            .offset(offset)
        )
        .scalars()
        .all()
    )
    return list(rows), int(total)


def assign_employee_permission(
    db: Session,
    *,
    tenant_id: str,
    employee_id: str,
    permission_code: str,
    is_granted: bool,
    actor_user_id: str,
    actor_role: str,
    ip_address: str | None = None,
    request_id: str | None = None,
) -> EmployeePermission:
    if permission_code not in ALL_PERMISSIONS:
        raise AppError("Unknown permission code.", status_code=422, code="INVALID_PERMISSION")
    if permission_code in OWNER_PROTECTED_PERMISSIONS and actor_role != "CENTRE_OWNER":
        raise AppError(
            "Only CENTRE_OWNER can grant or revoke protected permissions.",
            status_code=403,
            code="FORBIDDEN",
        )
    emp = db.execute(
        select(CentreEmployee).where(
            CentreEmployee.tenant_id == tenant_id, CentreEmployee.id == employee_id
        )
    ).scalar_one_or_none()
    if emp is None:
        raise NotFoundError("Employee not found.")
    row = db.execute(
        select(EmployeePermission).where(
            EmployeePermission.tenant_id == tenant_id,
            EmployeePermission.employee_id == employee_id,
            EmployeePermission.permission_code == permission_code,
        )
    ).scalar_one_or_none()
    if row is None:
        row = EmployeePermission(
            tenant_id=tenant_id,
            employee_id=employee_id,
            permission_code=permission_code,
            is_granted=is_granted,
            granted_by=actor_user_id,
        )
        db.add(row)
    else:
        row.is_granted = is_granted
        row.granted_by = actor_user_id
    db.flush()
    record_employee_audit(
        db,
        tenant_id=tenant_id,
        actor_user_id=actor_user_id,
        event_type="PERMISSION_UPDATED",
        resource_type="employee_permission",
        resource_id=row.id,
        ip_address=ip_address,
        request_id=request_id,
        metadata={"permission": permission_code, "granted": is_granted},
    )
    db.commit()
    return row


# ==================== Employee Invitation (Reuses Phase 3 centre_invitations) ====================
def invite_employee(
    db: Session,
    *,
    settings: Settings,
    tenant_id: str,
    inviter: AuthUser,
    email: str,
    role_code: str,
    ip_address: str | None = None,
    request_id: str | None = None,
) -> dict[str, Any]:
    clean_email = normalize_email(email)
    validate_email_address(clean_email)
    centre = db.get(Centre, tenant_id)
    if centre is None:
        raise NotFoundError("Centre not found.")

    # Block duplicate active membership.
    existing_user = db.execute(
        select(AuthUser.id).where(func.lower(AuthUser.email) == clean_email)
    ).scalar_one_or_none()
    if existing_user:
        mem = db.execute(
            select(CentreMember.id).where(
                CentreMember.tenant_id == tenant_id,
                CentreMember.user_id == existing_user,
                CentreMember.status == "active",
            )
        ).scalar_one_or_none()
        if mem:
            raise AppError(
                "User is already an active member of this centre.",
                status_code=409,
                code="DUPLICATE_MEMBERSHIP",
            )

    raw_token = generate_opaque_token()
    inv = CentreInvitation(
        tenant_id=tenant_id,
        email=clean_email,
        role_code=role_code,
        token_hash=hash_token(raw_token),
        status="pending",
        invited_by=inviter.id,
        expires_at=_utcnow() + timedelta(hours=settings.centre_invitation_expire_hours),
    )
    db.add(inv)
    db.flush()
    record_employee_audit(
        db,
        tenant_id=tenant_id,
        actor_user_id=inviter.id,
        event_type="EMPLOYEE_INVITED",
        resource_type="centre_invitation",
        resource_id=inv.id,
        ip_address=ip_address,
        request_id=request_id,
        metadata={"role_code": role_code},
    )
    db.commit()

    delivery = EmailService(settings).send_centre_invitation_email(
        to_email=clean_email,
        centre_name=centre.centre_name,
        role_code=role_code,
        token=raw_token,
    )
    _emit_staff_notice(
        db,
        tenant_id=tenant_id,
        event_type="EMPLOYEE_INVITED",
        target_user_id=inviter.id,
        variables={},
        idem_key=f"empinv:{inv.id}",
        ref_type="centre_invitation",
        ref_id=inv.id,
    )
    return {
        "invitation_id": inv.id,
        "role_code": inv.role_code,
        "expires_at": inv.expires_at.isoformat(),
        "email_sent": delivery.sent,
        "email_status": delivery.reason,
    }


def accept_employee_invitation(
    db: Session,
    *,
    user: AuthUser,
    token: str,
    employee_code: str | None = None,
    ip_address: str | None = None,
    request_id: str | None = None,
) -> dict[str, Any]:
    tok_hash = hash_token(token.strip())
    inv = db.execute(
        select(CentreInvitation).where(CentreInvitation.token_hash == tok_hash)
    ).scalar_one_or_none()
    if inv is None:
        raise AppError("Invalid invitation token.", status_code=404, code="INVALID_INVITATION")
    if inv.status != "pending":
        raise AppError(f"Invitation is already {inv.status}.", status_code=409)
    exp = inv.expires_at if inv.expires_at.tzinfo else inv.expires_at.replace(tzinfo=UTC)
    if exp < _utcnow():
        inv.status = "expired"
        db.commit()
        raise AppError("Invitation has expired.", status_code=410, code="INVITATION_EXPIRED")
    if normalize_email(user.email) != normalize_email(inv.email):
        raise AppError(
            "This invitation was issued to a different email address.",
            status_code=403,
            code="INVITATION_EMAIL_MISMATCH",
        )

    dup_mem = db.execute(
        select(CentreMember.id).where(
            CentreMember.tenant_id == inv.tenant_id,
            CentreMember.user_id == user.id,
            CentreMember.status == "active",
        )
    ).scalar_one_or_none()
    if dup_mem is not None:
        raise AppError("Already an active member of this centre.", status_code=409)

    now = _utcnow()
    inv.status = "accepted"
    inv.accepted_by = user.id
    inv.responded_at = now
    db.add(
        CentreMember(
            tenant_id=inv.tenant_id,
            user_id=user.id,
            role_code=inv.role_code,
            status="active",
            invited_by=inv.invited_by,
        )
    )
    emp_code = (employee_code or f"EMP-{uuid.uuid4().hex[:6].upper()}").strip().upper()
    emp = CentreEmployee(
        tenant_id=inv.tenant_id,
        user_id=user.id,
        employee_code=emp_code,
        full_name=user.full_name,
        email=user.email,
        phone=user.phone or "",
        designation="Operator" if inv.role_code == "EMPLOYEE" else inv.role_code.title(),
        joining_date=now.date(),
    )
    db.add(emp)
    db.flush()
    record_employee_audit(
        db,
        tenant_id=inv.tenant_id,
        actor_user_id=user.id,
        event_type="EMPLOYEE_INVITATION_ACCEPTED",
        resource_type="centre_employee",
        resource_id=emp.id,
        ip_address=ip_address,
        request_id=request_id,
        metadata={"role_code": inv.role_code},
    )
    db.commit()
    _emit_staff_notice(
        db,
        tenant_id=inv.tenant_id,
        event_type="EMPLOYEE_INVITATION_ACCEPTED",
        target_user_id=inv.invited_by,
        variables={"recipient_name": user.full_name},
        idem_key=f"empinvacc:{inv.id}",
        ref_type="centre_employee",
        ref_id=emp.id,
    )
    return {
        "tenant_id": inv.tenant_id,
        "employee_id": emp.id,
        "role_code": inv.role_code,
        "employee_code": emp.employee_code,
    }


# ==================== Shifts & Working Schedules ====================
def upsert_working_schedule(
    db: Session, *, tenant_id: str, payload: dict[str, Any]
) -> CentreWorkingSchedule:
    _shift_duration_minutes(
        payload["default_start_time"],
        payload["default_end_time"],
        is_overnight=False,
        break_minutes=payload["break_minutes"],
    )
    row = db.get(CentreWorkingSchedule, tenant_id)
    if row is None:
        row = CentreWorkingSchedule(tenant_id=tenant_id)
        db.add(row)
    row.timezone = payload["timezone"]
    row.default_start_time = payload["default_start_time"]
    row.default_end_time = payload["default_end_time"]
    row.break_minutes = payload["break_minutes"]
    row.grace_minutes = payload["grace_minutes"]
    row.weekly_off_days = payload["weekly_off_days"]
    row.holiday_dates_json = json.dumps(payload.get("holiday_dates", []))
    db.commit()
    return row


def create_shift(db: Session, *, tenant_id: str, payload: dict[str, Any]) -> EmployeeShift:
    _shift_duration_minutes(
        payload["start_time"],
        payload["end_time"],
        is_overnight=payload.get("is_overnight", False),
        break_minutes=payload.get("break_minutes", 60),
    )
    shift = EmployeeShift(
        tenant_id=tenant_id,
        name=payload["name"].strip(),
        start_time=payload["start_time"],
        end_time=payload["end_time"],
        is_overnight=bool(payload.get("is_overnight", False)),
        break_minutes=int(payload.get("break_minutes", 60)),
        grace_minutes=int(payload.get("grace_minutes", 15)),
        overtime_eligible=bool(payload.get("overtime_eligible", False)),
    )
    db.add(shift)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise AppError("Shift name already exists in this centre.", status_code=409) from exc
    return shift


# ==================== Attendance & Corrections ====================
def _resolve_self_or_target_employee(
    db: Session, *, tenant_id: str, actor_user_id: str, employee_id: str | None
) -> CentreEmployee:
    if employee_id:
        emp = db.execute(
            select(CentreEmployee).where(
                CentreEmployee.tenant_id == tenant_id, CentreEmployee.id == employee_id
            )
        ).scalar_one_or_none()
    else:
        emp = db.execute(
            select(CentreEmployee).where(
                CentreEmployee.tenant_id == tenant_id, CentreEmployee.user_id == actor_user_id
            )
        ).scalar_one_or_none()
    if emp is None:
        raise NotFoundError("Employee record not found.")
    return emp


def check_in(
    db: Session,
    *,
    tenant_id: str,
    actor_user_id: str,
    actor_role: str,
    employee_id: str | None,
    attendance_date: date | None,
    notes: str,
    ip_address: str | None = None,
    request_id: str | None = None,
) -> EmployeeAttendance:
    emp = _resolve_self_or_target_employee(
        db, tenant_id=tenant_id, actor_user_id=actor_user_id, employee_id=employee_id
    )
    if emp.user_id != actor_user_id and not has_permission(
        db,
        tenant_id=tenant_id,
        user_id=actor_user_id,
        role_code=actor_role,
        permission_code="attendance.correct",
    ):
        raise AppError("Cannot check in another employee.", status_code=403)

    sched = db.get(CentreWorkingSchedule, tenant_id)
    tz = sched.timezone if sched else "Asia/Kolkata"
    now = _utcnow()
    local_now = _centre_local_now(tz, now)
    today_local = local_now.date()
    target_date = attendance_date or today_local
    if target_date > today_local:
        raise AppError(
            "Cannot check in for a future date.",
            status_code=422,
            code="FUTURE_ATTENDANCE_DATE",
        )

    status = "PRESENT"
    start_str = sched.default_start_time if sched else "09:30"
    grace = sched.grace_minutes if sched else 15
    if emp.shift_id:
        sh = db.get(EmployeeShift, emp.shift_id)
        if sh:
            start_str = sh.start_time
            grace = sh.grace_minutes
    s_t = _parse_hhmm(start_str)
    grace_cutoff = (local_now.hour * 60 + local_now.minute) - (s_t.hour * 60 + s_t.minute)
    if target_date == today_local and grace_cutoff > grace:
        status = "LATE"

    att = EmployeeAttendance(
        tenant_id=tenant_id,
        employee_id=emp.id,
        attendance_date=target_date,
        check_in_at=now,
        status=status,
        marked_by=actor_user_id,
        notes=notes.strip()[:300],
    )
    db.add(att)
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise AppError(
            "Attendance already recorded for this employee on that date.",
            status_code=409,
            code="DUPLICATE_ATTENDANCE",
        ) from exc

    record_employee_audit(
        db,
        tenant_id=tenant_id,
        actor_user_id=actor_user_id,
        event_type="ATTENDANCE_CHECK_IN",
        resource_type="employee_attendance",
        resource_id=att.id,
        ip_address=ip_address,
        request_id=request_id,
        metadata={"date": str(target_date), "status": status},
    )
    db.commit()
    return att


def check_out(
    db: Session,
    *,
    tenant_id: str,
    actor_user_id: str,
    actor_role: str,
    employee_id: str | None,
    attendance_date: date | None,
    ip_address: str | None = None,
    request_id: str | None = None,
) -> EmployeeAttendance:
    emp = _resolve_self_or_target_employee(
        db, tenant_id=tenant_id, actor_user_id=actor_user_id, employee_id=employee_id
    )
    if emp.user_id != actor_user_id and not has_permission(
        db,
        tenant_id=tenant_id,
        user_id=actor_user_id,
        role_code=actor_role,
        permission_code="attendance.correct",
    ):
        raise AppError("Cannot check out another employee.", status_code=403)

    sched = db.get(CentreWorkingSchedule, tenant_id)
    now = _utcnow()
    tz = sched.timezone if sched else "Asia/Kolkata"
    target_date = attendance_date or _centre_local_date(tz, now)
    att = db.execute(
        select(EmployeeAttendance).where(
            EmployeeAttendance.tenant_id == tenant_id,
            EmployeeAttendance.employee_id == emp.id,
            EmployeeAttendance.attendance_date == target_date,
        )
    ).scalar_one_or_none()
    if att is None and attendance_date is None:
        # Overnight shift checkout: check previous day's open check-in.
        prev_att = db.execute(
            select(EmployeeAttendance).where(
                EmployeeAttendance.tenant_id == tenant_id,
                EmployeeAttendance.employee_id == emp.id,
                EmployeeAttendance.attendance_date == target_date - timedelta(days=1),
                EmployeeAttendance.check_in_at.is_not(None),
                EmployeeAttendance.check_out_at.is_(None),
            )
        ).scalar_one_or_none()
        if prev_att is not None:
            att = prev_att
    if att is None or att.check_in_at is None:
        raise AppError("Check-in record not found for that date.", status_code=404)
    if att.check_out_at is not None:
        raise AppError("Already checked out for that date.", status_code=409)

    ci = att.check_in_at if att.check_in_at.tzinfo else att.check_in_at.replace(tzinfo=UTC)
    if now < ci:
        raise AppError("Check-out time cannot precede check-in time.", status_code=422)
    att.check_out_at = now
    att.working_minutes = max(0, int((now - ci).total_seconds() // 60))
    record_employee_audit(
        db,
        tenant_id=tenant_id,
        actor_user_id=actor_user_id,
        event_type="ATTENDANCE_CHECK_OUT",
        resource_type="employee_attendance",
        resource_id=att.id,
        ip_address=ip_address,
        request_id=request_id,
        metadata={"working_minutes": att.working_minutes},
    )
    db.commit()
    return att


def correct_attendance(
    db: Session,
    *,
    tenant_id: str,
    attendance_id: str,
    actor_user_id: str,
    new_status: str,
    check_in_at: datetime | None,
    check_out_at: datetime | None,
    reason: str,
    ip_address: str | None = None,
    request_id: str | None = None,
) -> EmployeeAttendance:
    att = db.execute(
        select(EmployeeAttendance).where(
            EmployeeAttendance.tenant_id == tenant_id,
            EmployeeAttendance.id == attendance_id,
        )
    ).scalar_one_or_none()
    if att is None:
        raise NotFoundError("Attendance record not found.")

    if check_in_at and check_out_at and check_out_at < check_in_at:
        raise AppError("Check-out time cannot precede check-in time.", status_code=422)

    db.add(
        AttendanceCorrection(
            tenant_id=tenant_id,
            attendance_id=att.id,
            previous_status=att.status,
            new_status=new_status,
            previous_check_in=att.check_in_at,
            new_check_in=check_in_at if check_in_at is not None else att.check_in_at,
            previous_check_out=att.check_out_at,
            new_check_out=check_out_at if check_out_at is not None else att.check_out_at,
            reason=reason.strip(),
            corrected_by=actor_user_id,
        )
    )
    att.status = new_status
    if check_in_at is not None:
        att.check_in_at = check_in_at
    if check_out_at is not None:
        att.check_out_at = check_out_at
    if att.check_in_at and att.check_out_at:
        ci = att.check_in_at if att.check_in_at.tzinfo else att.check_in_at.replace(tzinfo=UTC)
        co = att.check_out_at if att.check_out_at.tzinfo else att.check_out_at.replace(tzinfo=UTC)
        att.working_minutes = max(0, int((co - ci).total_seconds() // 60))
    att.is_approved = True
    att.approved_by = actor_user_id
    record_employee_audit(
        db,
        tenant_id=tenant_id,
        actor_user_id=actor_user_id,
        event_type="ATTENDANCE_CORRECTED",
        resource_type="employee_attendance",
        resource_id=att.id,
        ip_address=ip_address,
        request_id=request_id,
        metadata={"new_status": new_status},
    )
    db.commit()

    emp = db.get(CentreEmployee, att.employee_id)
    if emp and emp.user_id:
        _emit_staff_notice(
            db,
            tenant_id=tenant_id,
            event_type="ATTENDANCE_CORRECTED",
            target_user_id=emp.user_id,
            variables={"recipient_name": emp.full_name, "reason": reason.strip()[:120]},
            idem_key=f"attcorr:{att.id}:{new_status}",
            ref_type="employee_attendance",
            ref_id=att.id,
        )
    return att


# ==================== Leave Management ====================
def create_leave_type(db: Session, *, tenant_id: str, payload: dict[str, Any]) -> LeaveType:
    lt = LeaveType(
        tenant_id=tenant_id,
        code=payload["code"],
        name=payload["name"].strip(),
        annual_quota_days=Decimal(str(payload.get("annual_quota_days", "0.0"))),
        is_paid=bool(payload.get("is_paid", True)),
    )
    db.add(lt)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise AppError("Leave type code already exists in this centre.", status_code=409) from exc
    return lt


def apply_leave_request(
    db: Session,
    *,
    tenant_id: str,
    actor_user_id: str,
    actor_role: str = "EMPLOYEE",
    employee_id: str,
    leave_type_id: str,
    start_date: date,
    end_date: date,
    reason: str,
    ip_address: str | None = None,
    request_id: str | None = None,
) -> EmployeeLeaveRequest:
    if end_date < start_date:
        raise AppError("end_date cannot precede start_date.", status_code=422)
    emp = db.execute(
        select(CentreEmployee).where(
            CentreEmployee.tenant_id == tenant_id, CentreEmployee.id == employee_id
        )
    ).scalar_one_or_none()
    if emp is None:
        raise NotFoundError("Employee not found.")
    # Prevent an employee from applying leave using another employee's identity.
    if emp.user_id != actor_user_id and not has_permission(
        db,
        tenant_id=tenant_id,
        user_id=actor_user_id,
        role_code=actor_role,
        permission_code="attendance.correct",
    ):
        raise AppError(
            "You can only apply for leave for your own employee profile.",
            status_code=403,
            code="LEAVE_OWNERSHIP_REQUIRED",
        )
    lt = db.execute(
        select(LeaveType).where(LeaveType.tenant_id == tenant_id, LeaveType.id == leave_type_id)
    ).scalar_one_or_none()
    if lt is None or not lt.is_active:
        raise NotFoundError("Leave type not found or inactive.")

    overlap = db.execute(
        select(EmployeeLeaveRequest.id).where(
            EmployeeLeaveRequest.tenant_id == tenant_id,
            EmployeeLeaveRequest.employee_id == employee_id,
            EmployeeLeaveRequest.status.in_(("PENDING", "APPROVED")),
            EmployeeLeaveRequest.start_date <= end_date,
            EmployeeLeaveRequest.end_date >= start_date,
        )
    ).scalar_one_or_none()
    if overlap is not None:
        raise AppError(
            "Overlapping leave request already exists for these dates.",
            status_code=409,
            code="LEAVE_CONFLICT",
        )

    total_days = Decimal(str((end_date - start_date).days + 1))
    quota = Decimal(str(lt.annual_quota_days or "0"))
    if lt.is_paid and quota > ZERO:
        yr = start_date.year
        bal = db.execute(
            select(EmployeeLeaveBalance).where(
                EmployeeLeaveBalance.tenant_id == tenant_id,
                EmployeeLeaveBalance.employee_id == employee_id,
                EmployeeLeaveBalance.leave_type_id == lt.id,
                EmployeeLeaveBalance.year == yr,
            )
        ).scalar_one_or_none()
        used = Decimal(str(bal.used_days)) if bal else ZERO
        pending = Decimal(
            str(
                db.execute(
                    select(func.coalesce(func.sum(EmployeeLeaveRequest.total_days), 0)).where(
                        EmployeeLeaveRequest.tenant_id == tenant_id,
                        EmployeeLeaveRequest.employee_id == employee_id,
                        EmployeeLeaveRequest.leave_type_id == lt.id,
                        EmployeeLeaveRequest.status == "PENDING",
                    )
                ).scalar_one()
            )
        )
        allocated = Decimal(str(bal.allocated_days)) if bal else quota
        if used + pending + total_days > allocated:
            raise AppError(
                f"Leave exceeds annual quota ({allocated - used - pending} days remaining).",
                status_code=409,
                code="LEAVE_QUOTA_EXCEEDED",
            )
    req = EmployeeLeaveRequest(
        tenant_id=tenant_id,
        employee_id=employee_id,
        leave_type_id=leave_type_id,
        start_date=start_date,
        end_date=end_date,
        total_days=total_days,
        status="PENDING",
        reason=reason.strip(),
    )
    db.add(req)
    db.flush()
    record_employee_audit(
        db,
        tenant_id=tenant_id,
        actor_user_id=actor_user_id,
        event_type="LEAVE_REQUEST_SUBMITTED",
        resource_type="employee_leave_request",
        resource_id=req.id,
        ip_address=ip_address,
        request_id=request_id,
        metadata={"days": str(total_days)},
    )
    db.commit()
    return req


def decide_leave_request(
    db: Session,
    *,
    tenant_id: str,
    leave_id: str,
    actor_user_id: str,
    actor_role: str = "CENTRE_MANAGER",
    approve: bool,
    decision_reason: str,
    ip_address: str | None = None,
    request_id: str | None = None,
) -> EmployeeLeaveRequest:
    req = db.execute(
        select(EmployeeLeaveRequest).where(
            EmployeeLeaveRequest.tenant_id == tenant_id,
            EmployeeLeaveRequest.id == leave_id,
        )
    ).scalar_one_or_none()
    if req is None:
        raise NotFoundError("Leave request not found.")
    if req.status != "PENDING":
        raise AppError(f"Leave request is already {req.status}.", status_code=409)

    emp_target = db.get(CentreEmployee, req.employee_id)
    if (
        approve
        and emp_target is not None
        and emp_target.user_id == actor_user_id
        and actor_role != "CENTRE_OWNER"
    ):
        raise AppError(
            "You cannot approve your own leave request.",
            status_code=403,
            code="SELF_APPROVAL_FORBIDDEN",
        )

    lt = db.get(LeaveType, req.leave_type_id)
    now = _utcnow()

    if approve and lt is not None:
        yr = req.start_date.year
        bal = db.execute(
            select(EmployeeLeaveBalance).where(
                EmployeeLeaveBalance.tenant_id == tenant_id,
                EmployeeLeaveBalance.employee_id == req.employee_id,
                EmployeeLeaveBalance.leave_type_id == lt.id,
                EmployeeLeaveBalance.year == yr,
            )
        ).scalar_one_or_none()
        if bal is None:
            bal = EmployeeLeaveBalance(
                tenant_id=tenant_id,
                employee_id=req.employee_id,
                leave_type_id=lt.id,
                year=yr,
                allocated_days=lt.annual_quota_days,
                used_days=Decimal("0.0"),
            )
            db.add(bal)
            db.flush()
        allocated = Decimal(str(bal.allocated_days))
        used_now = Decimal(str(bal.used_days))
        if lt.is_paid and allocated > ZERO and used_now + Decimal(str(req.total_days)) > allocated:
            raise AppError(
                "Leave approval exceeds annual leave quota.",
                status_code=409,
                code="LEAVE_QUOTA_EXCEEDED",
            )
        bal.used_days = used_now + Decimal(str(req.total_days))

    req.status = "APPROVED" if approve else "REJECTED"
    req.decision_reason = decision_reason.strip()[:400] or None
    req.decided_by = actor_user_id
    req.decided_at = now

    if approve and lt is not None:
        cur_day = req.start_date
        while cur_day <= req.end_date:
            att = db.execute(
                select(EmployeeAttendance).where(
                    EmployeeAttendance.tenant_id == tenant_id,
                    EmployeeAttendance.employee_id == req.employee_id,
                    EmployeeAttendance.attendance_date == cur_day,
                )
            ).scalar_one_or_none()
            if att is None:
                db.add(
                    EmployeeAttendance(
                        tenant_id=tenant_id,
                        employee_id=req.employee_id,
                        attendance_date=cur_day,
                        status="ON_LEAVE",
                        marked_by=actor_user_id,
                        is_approved=True,
                        approved_by=actor_user_id,
                        notes=f"Approved leave {req.id[:8]}",
                    )
                )
            else:
                att.status = "ON_LEAVE"
                att.is_approved = True
                att.approved_by = actor_user_id
            cur_day += timedelta(days=1)

    record_employee_audit(
        db,
        tenant_id=tenant_id,
        actor_user_id=actor_user_id,
        event_type=f"LEAVE_{req.status}",
        resource_type="employee_leave_request",
        resource_id=req.id,
        ip_address=ip_address,
        request_id=request_id,
    )
    db.commit()

    emp = db.get(CentreEmployee, req.employee_id)
    if emp and emp.user_id:
        _emit_staff_notice(
            db,
            tenant_id=tenant_id,
            event_type="LEAVE_APPROVED" if approve else "LEAVE_REJECTED",
            target_user_id=emp.user_id,
            variables={
                "recipient_name": emp.full_name,
                "leave_dates": f"{req.start_date} to {req.end_date}",
                "reason": decision_reason.strip()[:120],
            },
            idem_key=f"leave:{req.id}:{req.status}",
            ref_type="employee_leave_request",
            ref_id=req.id,
        )
    return req


# ==================== Advances ====================
def create_advance(
    db: Session,
    *,
    tenant_id: str,
    actor_user_id: str,
    employee_id: str,
    amount: Decimal,
    monthly_recovery_amount: Decimal,
    advance_date: date | None,
    reason: str,
    ip_address: str | None = None,
    request_id: str | None = None,
) -> EmployeeAdvance:
    amt = _money(amount)
    rec = _money(monthly_recovery_amount)
    if amt <= ZERO or rec <= ZERO or rec > amt:
        raise AppError("Invalid advance or monthly recovery amount.", status_code=422)
    emp = db.execute(
        select(CentreEmployee).where(
            CentreEmployee.tenant_id == tenant_id, CentreEmployee.id == employee_id
        )
    ).scalar_one_or_none()
    if emp is None:
        raise NotFoundError("Employee not found.")
    adv = EmployeeAdvance(
        tenant_id=tenant_id,
        employee_id=employee_id,
        amount=amt,
        recovered_amount=ZERO,
        advance_date=advance_date or _utcnow().date(),
        monthly_recovery_amount=rec,
        status="REQUESTED",
        reason=reason.strip(),
    )
    db.add(adv)
    db.flush()
    record_employee_audit(
        db,
        tenant_id=tenant_id,
        actor_user_id=actor_user_id,
        event_type="ADVANCE_REQUESTED",
        resource_type="employee_advance",
        resource_id=adv.id,
        ip_address=ip_address,
        request_id=request_id,
        metadata={"amount": _fmt(amt)},
    )
    db.commit()
    return adv


def approve_advance(
    db: Session,
    *,
    tenant_id: str,
    advance_id: str,
    actor_user_id: str,
    ip_address: str | None = None,
    request_id: str | None = None,
) -> EmployeeAdvance:
    adv = db.execute(
        select(EmployeeAdvance).where(
            EmployeeAdvance.tenant_id == tenant_id, EmployeeAdvance.id == advance_id
        )
    ).scalar_one_or_none()
    if adv is None:
        raise NotFoundError("Advance not found.")
    if adv.status != "REQUESTED":
        raise AppError(f"Advance is already {adv.status}.", status_code=409)
    adv.status = "APPROVED"
    adv.approved_by = actor_user_id
    adv.approved_at = _utcnow()
    record_employee_audit(
        db,
        tenant_id=tenant_id,
        actor_user_id=actor_user_id,
        event_type="ADVANCE_APPROVED",
        resource_type="employee_advance",
        resource_id=adv.id,
        ip_address=ip_address,
        request_id=request_id,
    )
    db.commit()
    return adv


# ==================== Payroll & Salary Payments (DECIMAL-SAFE) ====================
def _unpaid_leave_days_in_month(
    db: Session, *, tenant_id: str, employee_id: str, payroll_month: str
) -> Decimal:
    yr, mo = int(payroll_month[:4]), int(payroll_month[5:7])
    m_start = date(yr, mo, 1)
    m_end = (date(yr + 1, 1, 1) if mo == 12 else date(yr, mo + 1, 1)) - timedelta(days=1)
    rows = db.execute(
        select(EmployeeLeaveRequest.start_date, EmployeeLeaveRequest.end_date)
        .join(
            LeaveType,
            (LeaveType.tenant_id == EmployeeLeaveRequest.tenant_id)
            & (LeaveType.id == EmployeeLeaveRequest.leave_type_id),
        )
        .where(
            EmployeeLeaveRequest.tenant_id == tenant_id,
            EmployeeLeaveRequest.employee_id == employee_id,
            EmployeeLeaveRequest.status == "APPROVED",
            LeaveType.is_paid.is_(False),
            EmployeeLeaveRequest.start_date <= m_end,
            EmployeeLeaveRequest.end_date >= m_start,
        )
    ).all()
    total = Decimal("0")
    for s, e in rows:
        lo = max(s, m_start)
        hi = min(e, m_end)
        total += Decimal(str((hi - lo).days + 1))
    return total


def generate_payroll(
    db: Session,
    *,
    settings: Settings,
    tenant_id: str,
    actor_user_id: str,
    payroll_month: str,
    employee_id: str,
    incentives: Decimal = ZERO,
    overtime_pay: Decimal = ZERO,
    other_earnings: Decimal = ZERO,
    other_deductions: Decimal = ZERO,
    apply_unpaid_leave_deduction: bool = True,
    apply_advance_recovery: bool = True,
    preview_only: bool = False,
    ip_address: str | None = None,
    request_id: str | None = None,
) -> dict[str, Any]:
    use_sqlite_lock = db.get_bind().dialect.name == "sqlite" and not preview_only
    if use_sqlite_lock:
        _SQLITE_PAYROLL_LOCK.acquire()
    try:
        emp = db.execute(
            select(CentreEmployee).where(
                CentreEmployee.tenant_id == tenant_id, CentreEmployee.id == employee_id
            )
        ).scalar_one_or_none()
        if emp is None:
            raise NotFoundError("Employee not found.")

        if not preview_only:
            dup = db.execute(
                select(PayrollRecord.id).where(
                    PayrollRecord.tenant_id == tenant_id,
                    PayrollRecord.employee_id == employee_id,
                    PayrollRecord.payroll_month == payroll_month,
                )
            ).scalar_one_or_none()
            if dup is not None:
                raise AppError(
                    "Payroll already generated for this employee and month.",
                    status_code=409,
                    code="DUPLICATE_PAYROLL",
                )

        basic = _money(emp.basic_salary)
        allow = _money(emp.default_allowances)
        inc = _money(incentives)
        ot = _money(overtime_pay)
        oe = _money(other_earnings)
        od = _money(other_deductions)
        gross = basic + allow + inc + ot + oe

        leave_ded = ZERO
        if apply_unpaid_leave_deduction:
            unpaid_days = _unpaid_leave_days_in_month(
                db, tenant_id=tenant_id, employee_id=employee_id, payroll_month=payroll_month
            )
            if unpaid_days > ZERO:
                per_day = basic / Decimal(str(settings.payroll_days_per_month))
                leave_ded = _money(per_day * unpaid_days)

        adv_plans: list[tuple[EmployeeAdvance, Decimal]] = []
        adv_total = ZERO
        if apply_advance_recovery:
            # Never recover more than available salary after leave & other deductions.
            available_for_advance = max(ZERO, gross - leave_ded - od)
            open_advs = (
                db.execute(
                    select(EmployeeAdvance).where(
                        EmployeeAdvance.tenant_id == tenant_id,
                        EmployeeAdvance.employee_id == employee_id,
                        EmployeeAdvance.status == "APPROVED",
                    )
                )
                .scalars()
                .all()
            )
            for adv in open_advs:
                if available_for_advance <= ZERO:
                    break
                rem = _money(adv.amount) - _money(adv.recovered_amount)
                if rem > ZERO:
                    take = min(rem, _money(adv.monthly_recovery_amount), available_for_advance)
                    if take > ZERO:
                        adv_plans.append((adv, take))
                        adv_total += take
                        available_for_advance -= take

        total_ded = leave_ded + adv_total + od
        net = max(ZERO, gross - total_ded)

        if preview_only:
            return {
                "preview": True,
                "employee_id": employee_id,
                "payroll_month": payroll_month,
                "basic_salary": _fmt(basic),
                "allowances": _fmt(allow),
                "incentives": _fmt(inc),
                "overtime_pay": _fmt(ot),
                "other_earnings": _fmt(oe),
                "gross_salary": _fmt(gross),
                "leave_deductions": _fmt(leave_ded),
                "advance_recovery": _fmt(adv_total),
                "other_deductions": _fmt(od),
                "total_deductions": _fmt(total_ded),
                "net_salary": _fmt(net),
            }

        pr = PayrollRecord(
            tenant_id=tenant_id,
            employee_id=employee_id,
            payroll_month=payroll_month,
            basic_salary=basic,
            allowances=allow,
            incentives=inc,
            overtime_pay=ot,
            other_earnings=oe,
            gross_salary=gross,
            leave_deductions=leave_ded,
            advance_recovery=adv_total,
            other_deductions=od,
            total_deductions=total_ded,
            net_salary=net,
            paid_amount=ZERO,
            status="DRAFT",
            is_locked=False,
            created_by=actor_user_id,
        )
        db.add(pr)
        try:
            db.flush()
        except IntegrityError as exc:
            db.rollback()
            raise AppError(
                "Payroll already generated for this employee and month.",
                status_code=409,
                code="DUPLICATE_PAYROLL",
            ) from exc

        for label, amt in (
            ("Basic Salary", basic),
            ("Allowances", allow),
            ("Incentives", inc),
            ("Overtime Pay", ot),
            ("Other Earnings", oe),
        ):
            if amt > ZERO:
                db.add(
                    PayrollComponent(
                        tenant_id=tenant_id,
                        payroll_id=pr.id,
                        component_type="EARNING",
                        name=label,
                        amount=amt,
                    )
                )
        for label, amt in (
            ("Unpaid Leave Deduction", leave_ded),
            ("Advance Recovery", adv_total),
            ("Other Deductions", od),
        ):
            if amt > ZERO:
                db.add(
                    PayrollComponent(
                        tenant_id=tenant_id,
                        payroll_id=pr.id,
                        component_type="DEDUCTION",
                        name=label,
                        amount=amt,
                    )
                )

        for adv, take in adv_plans:
            db.add(
                AdvanceRecovery(
                    tenant_id=tenant_id,
                    advance_id=adv.id,
                    payroll_id=pr.id,
                    amount=take,
                )
            )
            adv.recovered_amount = _money(adv.recovered_amount) + take
            if adv.recovered_amount >= _money(adv.amount):
                adv.status = "RECOVERED"

        record_employee_audit(
            db,
            tenant_id=tenant_id,
            actor_user_id=actor_user_id,
            event_type="PAYROLL_GENERATED",
            resource_type="payroll_record",
            resource_id=pr.id,
            ip_address=ip_address,
            request_id=request_id,
            metadata={"month": payroll_month, "gross": _fmt(gross), "net": _fmt(net)},
        )
        db.commit()
    finally:
        if use_sqlite_lock:
            _SQLITE_PAYROLL_LOCK.release()

    _emit_staff_notice(
        db,
        tenant_id=tenant_id,
        event_type="PAYROLL_GENERATED",
        target_user_id=actor_user_id,
        variables={"payroll_month": payroll_month},
        idem_key=f"paygen:{pr.id}",
        ref_type="payroll_record",
        ref_id=pr.id,
    )
    return serialize_payroll(pr)


def approve_payroll(
    db: Session,
    *,
    tenant_id: str,
    payroll_id: str,
    actor_user_id: str,
    ip_address: str | None = None,
    request_id: str | None = None,
) -> PayrollRecord:
    pr = db.execute(
        select(PayrollRecord).where(
            PayrollRecord.tenant_id == tenant_id, PayrollRecord.id == payroll_id
        )
    ).scalar_one_or_none()
    if pr is None:
        raise NotFoundError("Payroll record not found.")
    if pr.status != "DRAFT":
        raise AppError(f"Payroll is already {pr.status}.", status_code=409)
    pr.status = "APPROVED"
    pr.is_locked = True
    pr.approved_by = actor_user_id
    pr.approved_at = _utcnow()
    record_employee_audit(
        db,
        tenant_id=tenant_id,
        actor_user_id=actor_user_id,
        event_type="PAYROLL_APPROVED",
        resource_type="payroll_record",
        resource_id=pr.id,
        ip_address=ip_address,
        request_id=request_id,
        metadata={"month": pr.payroll_month},
    )
    db.commit()

    emp = db.get(CentreEmployee, pr.employee_id)
    if emp and emp.user_id:
        _emit_staff_notice(
            db,
            tenant_id=tenant_id,
            event_type="PAYROLL_APPROVED",
            target_user_id=emp.user_id,
            variables={"recipient_name": emp.full_name, "payroll_month": pr.payroll_month},
            idem_key=f"payapp:{pr.id}",
            ref_type="payroll_record",
            ref_id=pr.id,
        )
    return pr


def adjust_payroll(
    db: Session,
    *,
    tenant_id: str,
    payroll_id: str,
    actor_user_id: str,
    adjustment_type: str,
    amount: Decimal,
    reason: str,
    ip_address: str | None = None,
    request_id: str | None = None,
) -> PayrollRecord:
    amt = _money(amount)
    pr = db.execute(
        select(PayrollRecord).where(
            PayrollRecord.tenant_id == tenant_id, PayrollRecord.id == payroll_id
        )
    ).scalar_one_or_none()
    if pr is None:
        raise NotFoundError("Payroll record not found.")
    db.add(
        PayrollAdjustment(
            tenant_id=tenant_id,
            payroll_id=pr.id,
            adjustment_type=adjustment_type,
            amount=amt,
            reason=reason.strip(),
            created_by=actor_user_id,
        )
    )
    if adjustment_type == "ADDITION":
        pr.other_earnings = _money(pr.other_earnings) + amt
        pr.gross_salary = _money(pr.gross_salary) + amt
    else:
        proposed_net = max(ZERO, _money(pr.gross_salary) - (_money(pr.total_deductions) + amt))
        if proposed_net < _money(pr.paid_amount):
            raise AppError(
                "Deduction cannot reduce net salary below the already paid amount.",
                status_code=409,
                code="ADJUSTMENT_BELOW_PAID",
            )
        pr.other_deductions = _money(pr.other_deductions) + amt
        pr.total_deductions = _money(pr.total_deductions) + amt
    pr.net_salary = max(ZERO, _money(pr.gross_salary) - _money(pr.total_deductions))
    if pr.status == "PAID" and _money(pr.paid_amount) < _money(pr.net_salary):
        # Bonus added after salary payment re-opens balance as PARTIALLY_PAID for disbursement.
        pr.status = "PARTIALLY_PAID"
    record_employee_audit(
        db,
        tenant_id=tenant_id,
        actor_user_id=actor_user_id,
        event_type="PAYROLL_ADJUSTED",
        resource_type="payroll_record",
        resource_id=pr.id,
        ip_address=ip_address,
        request_id=request_id,
        metadata={"type": adjustment_type, "amount": _fmt(amt)},
    )
    db.commit()
    return pr


def record_salary_payment(
    db: Session,
    *,
    tenant_id: str,
    payroll_id: str,
    actor_user_id: str,
    amount: Decimal,
    payment_date: date | None,
    method: str,
    transaction_reference: str | None,
    notes: str,
    idempotency_key: str | None,
    ip_address: str | None = None,
    request_id: str | None = None,
) -> tuple[SalaryPayment, bool]:
    amt = _money(amount)
    if amt <= ZERO:
        raise AppError("Salary payment amount must be positive.", status_code=422)
    clean_idem = (idempotency_key or "").strip()[:80] or None

    use_sqlite_lock = db.get_bind().dialect.name == "sqlite"
    if use_sqlite_lock:
        _SQLITE_PAYROLL_LOCK.acquire()
    try:
        if clean_idem:
            dup = db.execute(
                select(SalaryPayment).where(
                    SalaryPayment.tenant_id == tenant_id,
                    SalaryPayment.idempotency_key == clean_idem,
                )
            ).scalar_one_or_none()
            if dup is not None:
                return dup, True

        stmt = select(PayrollRecord).where(
            PayrollRecord.tenant_id == tenant_id, PayrollRecord.id == payroll_id
        )
        if db.get_bind().dialect.name == "postgresql":
            stmt = stmt.with_for_update()
        pr = db.execute(stmt).scalar_one_or_none()
        if pr is None:
            raise NotFoundError("Payroll record not found.")
        if pr.status not in {"APPROVED", "PARTIALLY_PAID"}:
            raise AppError(
                "Salary payment requires an APPROVED payroll record.",
                status_code=409,
                code="PAYROLL_NOT_APPROVED",
            )

        already = _money(
            db.execute(
                select(func.coalesce(func.sum(SalaryPayment.amount), 0)).where(
                    SalaryPayment.tenant_id == tenant_id,
                    SalaryPayment.payroll_id == pr.id,
                    SalaryPayment.status == "SUCCESS",
                )
            ).scalar_one()
        )
        if already + amt > _money(pr.net_salary):
            raise AppError(
                "Salary payment exceeds remaining approved net salary.",
                status_code=409,
                code="OVERPAYMENT_REJECTED",
            )

        pdate = payment_date or _utcnow().date()
        sp = SalaryPayment(
            tenant_id=tenant_id,
            payroll_id=pr.id,
            payment_reference=f"SAL-{uuid.uuid4().hex[:10].upper()}",
            idempotency_key=clean_idem,
            amount=amt,
            payment_date=pdate,
            method=method,
            status="SUCCESS",
            is_manual_payment=True,
            transaction_reference=(transaction_reference or "").strip()[:120] or None,
            recorded_by=actor_user_id,
            notes=notes.strip()[:300],
        )
        db.add(sp)
        db.flush()

        new_paid = already + amt
        pr.paid_amount = new_paid
        pr.status = "PAID" if new_paid == _money(pr.net_salary) else "PARTIALLY_PAID"

        if method == "CASH":
            _apply_cash_movement_if_open(
                db,
                tenant_id=tenant_id,
                target_date=pdate,
                movement_type="EXPENSE",
                amount=amt,
                reference_type="salary_payment",
                reference_id=sp.payment_reference,
                actor_user_id=actor_user_id,
                note=f"Manual salary cash payment {sp.payment_reference}",
            )

        record_employee_audit(
            db,
            tenant_id=tenant_id,
            actor_user_id=actor_user_id,
            event_type="SALARY_PAYMENT_RECORDED",
            resource_type="salary_payment",
            resource_id=sp.id,
            ip_address=ip_address,
            request_id=request_id,
            metadata={"method": method, "manual": True},
        )
        db.commit()
    finally:
        if use_sqlite_lock:
            _SQLITE_PAYROLL_LOCK.release()

    emp = db.get(CentreEmployee, pr.employee_id)
    if emp and emp.user_id:
        _emit_staff_notice(
            db,
            tenant_id=tenant_id,
            event_type="SALARY_PAYMENT_RECORDED",
            target_user_id=emp.user_id,
            variables={"recipient_name": emp.full_name, "payroll_month": pr.payroll_month},
            idem_key=f"salpay:{sp.id}",
            ref_type="salary_payment",
            ref_id=sp.id,
        )
    return sp, False


# ==================== Operational Workload Summary ====================
def get_employee_workload(db: Session, *, tenant_id: str, employee_id: str) -> dict[str, Any]:
    emp = db.execute(
        select(CentreEmployee).where(
            CentreEmployee.tenant_id == tenant_id, CentreEmployee.id == employee_id
        )
    ).scalar_one_or_none()
    if emp is None:
        raise NotFoundError("Employee not found.")
    if not emp.user_id:
        return {
            "employee_id": emp.id,
            "applications_assigned": 0,
            "applications_completed": 0,
            "applications_pending": 0,
            "avg_processing_hours": None,
            "note": "Operational workload metric only (not a performance evaluation).",
        }
    rows = db.execute(
        select(Application.status, Application.created_at, Application.completed_at).where(
            Application.tenant_id == tenant_id,
            Application.assigned_to_user_id == emp.user_id,
        )
    ).all()
    assigned = len(rows)
    completed = sum(1 for st, _, _ in rows if st == "COMPLETED")
    pending = sum(1 for st, _, _ in rows if st not in {"COMPLETED", "REJECTED", "CANCELLED"})
    durations: list[float] = []
    for st, created_at, completed_at in rows:
        if st == "COMPLETED" and created_at and completed_at:
            c1 = created_at if created_at.tzinfo else created_at.replace(tzinfo=UTC)
            c2 = completed_at if completed_at.tzinfo else completed_at.replace(tzinfo=UTC)
            durations.append(max(0.0, (c2 - c1).total_seconds() / 3600.0))
    avg_h = round(sum(durations) / len(durations), 2) if durations else None
    return {
        "employee_id": emp.id,
        "applications_assigned": assigned,
        "applications_completed": completed,
        "applications_pending": pending,
        "avg_processing_hours": avg_h,
        "note": "Operational workload metric only (not a performance evaluation).",
    }
