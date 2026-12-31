"""Phase 8 endpoints: employees, invites, permissions, attendance, leave, shifts & payroll."""

from __future__ import annotations

from datetime import date
from typing import Any

from fastapi import APIRouter, Depends, Header, Query, Request, Response, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.v1.deps import AuthContext, client_ip, require_csrf
from app.api.v1.deps_tenant import TenantContext, require_header_tenant, require_tenant
from app.core.config import Settings
from app.core.database import get_db
from app.core.exceptions import AppError, NotFoundError
from app.core.logging import request_id_ctx
from app.models.workforce import (
    CentreEmployee,
    EmployeeAdvance,
    EmployeeAttendance,
    EmployeeLeaveRequest,
    PayrollRecord,
)
from app.schemas.common import ApiResponse, ResponseMeta
from app.schemas.tenant import PaginatedData
from app.schemas.workforce import (
    AdvanceCreateRequest,
    AttendanceCorrectionRequest,
    AttendancePunchRequest,
    EmployeeCreateRequest,
    EmployeeInviteAcceptRequest,
    EmployeeInviteRequest,
    EmployeeUpdateRequest,
    LeaveDecisionRequest,
    LeaveRequestCreate,
    LeaveTypeCreateRequest,
    PayrollAdjustmentRequest,
    PayrollGenerateRequest,
    PermissionAssignRequest,
    SalaryPaymentCreateRequest,
    ScheduleUpdateRequest,
    ShiftCreateRequest,
)
from app.services import workforce_service as svc

router = APIRouter(tags=["Workforce & Payroll"])


def _meta(request: Request) -> ResponseMeta:
    rid = getattr(request.state, "request_id", None) or request_id_ctx.get()
    return ResponseMeta(request_id=rid)


def _req_id(request: Request) -> str:
    return getattr(request.state, "request_id", None) or request_id_ctx.get()


def _require_perm(db: Session, tctx: TenantContext, perm: str) -> None:
    if not svc.has_permission(
        db,
        tenant_id=tctx.tenant_id,
        user_id=tctx.auth.user.id,
        role_code=tctx.role_code,
        permission_code=perm,
    ):
        raise AppError(f"Permission '{perm}' required.", status_code=403, code="FORBIDDEN")


def _att_dict(a: EmployeeAttendance) -> dict[str, Any]:
    return {
        "id": a.id,
        "tenant_id": a.tenant_id,
        "employee_id": a.employee_id,
        "attendance_date": str(a.attendance_date),
        "check_in_at": a.check_in_at.isoformat() if a.check_in_at else None,
        "check_out_at": a.check_out_at.isoformat() if a.check_out_at else None,
        "status": a.status,
        "working_minutes": a.working_minutes,
        "is_approved": a.is_approved,
        "notes": a.notes,
    }


# ==================== Employees & Permissions ====================
@router.post(
    "/centres/{centre_id}/employees",
    status_code=status.HTTP_201_CREATED,
    response_model=ApiResponse[dict[str, Any]],
)
def create_employee(
    centre_id: str,
    payload: EmployeeCreateRequest,
    request: Request,
    tctx: TenantContext = Depends(require_tenant(require_active_centre=True, enforce_csrf=True)),
    db: Session = Depends(get_db),
) -> ApiResponse[dict[str, Any]]:
    _ = centre_id
    _require_perm(db, tctx, "employee.create")
    emp = svc.create_employee(
        db,
        tenant_id=tctx.tenant_id,
        actor_user_id=tctx.auth.user.id,
        payload=payload.model_dump(),
        ip_address=client_ip(request),
        request_id=_req_id(request),
    )
    return ApiResponse(success=True, data=svc.serialize_employee(emp), meta=_meta(request))


@router.get("/centres/{centre_id}/employees", response_model=ApiResponse[PaginatedData])
def list_employees(
    centre_id: str,
    request: Request,
    q: str = "",
    status_filter: str | None = Query(default=None, alias="status"),
    department: str | None = None,
    limit: int = 25,
    offset: int = 0,
    tctx: TenantContext = Depends(require_tenant(require_active_centre=True)),
    db: Session = Depends(get_db),
) -> ApiResponse[PaginatedData]:
    _ = centre_id
    _require_perm(db, tctx, "employee.view")
    can_salary = svc.has_permission(
        db,
        tenant_id=tctx.tenant_id,
        user_id=tctx.auth.user.id,
        role_code=tctx.role_code,
        permission_code="payroll.view",
    )
    rows, total = svc.list_employees(
        db,
        tenant_id=tctx.tenant_id,
        q=q,
        status=status_filter,
        department=department,
        limit=limit,
        offset=offset,
    )
    items = [svc.serialize_employee(e, include_salary=can_salary) for e in rows]
    return ApiResponse(
        success=True,
        data=PaginatedData(
            items=items, total=total, limit=max(1, min(limit, 100)), offset=max(0, offset)
        ),
        meta=_meta(request),
    )


@router.get("/employees/{employee_id}", response_model=ApiResponse[dict[str, Any]])
def get_employee(
    employee_id: str,
    request: Request,
    tctx: TenantContext = Depends(require_header_tenant(require_active_centre=True)),
    db: Session = Depends(get_db),
) -> ApiResponse[dict[str, Any]]:
    emp = db.execute(
        select(CentreEmployee).where(
            CentreEmployee.tenant_id == tctx.tenant_id,
            CentreEmployee.id == employee_id,
        )
    ).scalar_one_or_none()
    if emp is None:
        raise NotFoundError("Employee not found.")
    is_self = emp.user_id == tctx.auth.user.id
    if not is_self:
        _require_perm(db, tctx, "employee.view")
    can_salary = is_self or svc.has_permission(
        db,
        tenant_id=tctx.tenant_id,
        user_id=tctx.auth.user.id,
        role_code=tctx.role_code,
        permission_code="payroll.view",
    )
    return ApiResponse(
        success=True,
        data=svc.serialize_employee(emp, include_salary=can_salary),
        meta=_meta(request),
    )


@router.patch("/employees/{employee_id}", response_model=ApiResponse[dict[str, Any]])
def update_employee(
    employee_id: str,
    payload: EmployeeUpdateRequest,
    request: Request,
    tctx: TenantContext = Depends(
        require_header_tenant(require_active_centre=True, enforce_csrf=True)
    ),
    db: Session = Depends(get_db),
) -> ApiResponse[dict[str, Any]]:
    updates = payload.model_dump(exclude_unset=True)
    if updates.get("status") in {"INACTIVE", "TERMINATED"}:
        _require_perm(db, tctx, "employee.deactivate")
    else:
        _require_perm(db, tctx, "employee.update")
    emp = svc.update_employee(
        db,
        tenant_id=tctx.tenant_id,
        employee_id=employee_id,
        actor_user_id=tctx.auth.user.id,
        updates=updates,
        ip_address=client_ip(request),
        request_id=_req_id(request),
    )
    return ApiResponse(success=True, data=svc.serialize_employee(emp), meta=_meta(request))


@router.put("/employees/{employee_id}/permissions", response_model=ApiResponse[dict[str, Any]])
def set_permission(
    employee_id: str,
    payload: PermissionAssignRequest,
    request: Request,
    tctx: TenantContext = Depends(
        require_header_tenant(
            allowed_roles=("CENTRE_OWNER", "CENTRE_MANAGER"),
            require_active_centre=True,
            enforce_csrf=True,
        )
    ),
    db: Session = Depends(get_db),
) -> ApiResponse[dict[str, Any]]:
    row = svc.assign_employee_permission(
        db,
        tenant_id=tctx.tenant_id,
        employee_id=employee_id,
        permission_code=payload.permission_code,
        is_granted=payload.is_granted,
        actor_user_id=tctx.auth.user.id,
        actor_role=tctx.role_code,
        ip_address=client_ip(request),
        request_id=_req_id(request),
    )
    return ApiResponse(
        success=True,
        data={
            "employee_id": row.employee_id,
            "permission_code": row.permission_code,
            "is_granted": row.is_granted,
        },
        meta=_meta(request),
    )


# ==================== Invitations ====================
@router.post(
    "/centres/{centre_id}/employees/invitations",
    status_code=status.HTTP_201_CREATED,
    response_model=ApiResponse[dict[str, Any]],
)
def invite_employee(
    centre_id: str,
    payload: EmployeeInviteRequest,
    request: Request,
    tctx: TenantContext = Depends(
        require_tenant(
            allowed_roles=("CENTRE_OWNER", "CENTRE_MANAGER"),
            require_active_centre=True,
            enforce_csrf=True,
        )
    ),
    db: Session = Depends(get_db),
) -> ApiResponse[dict[str, Any]]:
    _ = centre_id
    settings: Settings = request.app.state.settings
    data = svc.invite_employee(
        db,
        settings=settings,
        tenant_id=tctx.tenant_id,
        inviter=tctx.auth.user,
        email=payload.email,
        role_code=payload.role_code,
        ip_address=client_ip(request),
        request_id=_req_id(request),
    )
    return ApiResponse(success=True, data=data, meta=_meta(request))


@router.post("/employees/invitations/accept", response_model=ApiResponse[dict[str, Any]])
def accept_employee_invitation(
    payload: EmployeeInviteAcceptRequest,
    request: Request,
    ctx: AuthContext = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> ApiResponse[dict[str, Any]]:
    data = svc.accept_employee_invitation(
        db,
        user=ctx.user,
        token=payload.token,
        employee_code=payload.employee_code,
        ip_address=client_ip(request),
        request_id=_req_id(request),
    )
    return ApiResponse(success=True, data=data, meta=_meta(request))


# ==================== Shifts & Working Schedules ====================
@router.put("/centres/{centre_id}/working-schedule", response_model=ApiResponse[dict[str, Any]])
def update_schedule(
    centre_id: str,
    payload: ScheduleUpdateRequest,
    request: Request,
    tctx: TenantContext = Depends(
        require_tenant(
            allowed_roles=("CENTRE_OWNER", "CENTRE_MANAGER"),
            require_active_centre=True,
            enforce_csrf=True,
        )
    ),
    db: Session = Depends(get_db),
) -> ApiResponse[dict[str, Any]]:
    _ = centre_id
    row = svc.upsert_working_schedule(db, tenant_id=tctx.tenant_id, payload=payload.model_dump())
    return ApiResponse(
        success=True,
        data={
            "tenant_id": row.tenant_id,
            "timezone": row.timezone,
            "default_start_time": row.default_start_time,
            "default_end_time": row.default_end_time,
            "break_minutes": row.break_minutes,
            "grace_minutes": row.grace_minutes,
            "weekly_off_days": row.weekly_off_days,
        },
        meta=_meta(request),
    )


@router.post(
    "/centres/{centre_id}/shifts",
    status_code=status.HTTP_201_CREATED,
    response_model=ApiResponse[dict[str, Any]],
)
def create_shift(
    centre_id: str,
    payload: ShiftCreateRequest,
    request: Request,
    tctx: TenantContext = Depends(
        require_tenant(
            allowed_roles=("CENTRE_OWNER", "CENTRE_MANAGER"),
            require_active_centre=True,
            enforce_csrf=True,
        )
    ),
    db: Session = Depends(get_db),
) -> ApiResponse[dict[str, Any]]:
    _ = centre_id
    sh = svc.create_shift(db, tenant_id=tctx.tenant_id, payload=payload.model_dump())
    return ApiResponse(
        success=True,
        data={
            "id": sh.id,
            "name": sh.name,
            "start_time": sh.start_time,
            "end_time": sh.end_time,
            "is_overnight": sh.is_overnight,
            "break_minutes": sh.break_minutes,
            "grace_minutes": sh.grace_minutes,
            "overtime_eligible": sh.overtime_eligible,
        },
        meta=_meta(request),
    )


# ==================== Attendance ====================
@router.post(
    "/attendance/check-in",
    status_code=status.HTTP_201_CREATED,
    response_model=ApiResponse[dict[str, Any]],
)
def attendance_check_in(
    payload: AttendancePunchRequest,
    request: Request,
    tctx: TenantContext = Depends(
        require_header_tenant(require_active_centre=True, enforce_csrf=True)
    ),
    db: Session = Depends(get_db),
) -> ApiResponse[dict[str, Any]]:
    _require_perm(db, tctx, "attendance.mark")
    att = svc.check_in(
        db,
        tenant_id=tctx.tenant_id,
        actor_user_id=tctx.auth.user.id,
        actor_role=tctx.role_code,
        employee_id=payload.employee_id,
        attendance_date=payload.attendance_date,
        notes=payload.notes,
        ip_address=client_ip(request),
        request_id=_req_id(request),
    )
    return ApiResponse(success=True, data=_att_dict(att), meta=_meta(request))


@router.post("/attendance/check-out", response_model=ApiResponse[dict[str, Any]])
def attendance_check_out(
    payload: AttendancePunchRequest,
    request: Request,
    tctx: TenantContext = Depends(
        require_header_tenant(require_active_centre=True, enforce_csrf=True)
    ),
    db: Session = Depends(get_db),
) -> ApiResponse[dict[str, Any]]:
    _require_perm(db, tctx, "attendance.mark")
    att = svc.check_out(
        db,
        tenant_id=tctx.tenant_id,
        actor_user_id=tctx.auth.user.id,
        actor_role=tctx.role_code,
        employee_id=payload.employee_id,
        attendance_date=payload.attendance_date,
        ip_address=client_ip(request),
        request_id=_req_id(request),
    )
    return ApiResponse(success=True, data=_att_dict(att), meta=_meta(request))


@router.patch("/attendance/{attendance_id}/correct", response_model=ApiResponse[dict[str, Any]])
def attendance_correct(
    attendance_id: str,
    payload: AttendanceCorrectionRequest,
    request: Request,
    tctx: TenantContext = Depends(
        require_header_tenant(require_active_centre=True, enforce_csrf=True)
    ),
    db: Session = Depends(get_db),
) -> ApiResponse[dict[str, Any]]:
    _require_perm(db, tctx, "attendance.correct")
    att = svc.correct_attendance(
        db,
        tenant_id=tctx.tenant_id,
        attendance_id=attendance_id,
        actor_user_id=tctx.auth.user.id,
        new_status=payload.new_status,
        check_in_at=payload.check_in_at,
        check_out_at=payload.check_out_at,
        reason=payload.reason,
        ip_address=client_ip(request),
        request_id=_req_id(request),
    )
    return ApiResponse(success=True, data=_att_dict(att), meta=_meta(request))


@router.get("/centres/{centre_id}/attendance", response_model=ApiResponse[list[dict[str, Any]]])
def list_attendance(
    centre_id: str,
    request: Request,
    employee_id: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    tctx: TenantContext = Depends(require_tenant(require_active_centre=True)),
    db: Session = Depends(get_db),
) -> ApiResponse[list[dict[str, Any]]]:
    _ = centre_id
    _require_perm(db, tctx, "attendance.view")
    conds = [EmployeeAttendance.tenant_id == tctx.tenant_id]
    if employee_id:
        conds.append(EmployeeAttendance.employee_id == employee_id)
    if date_from:
        conds.append(EmployeeAttendance.attendance_date >= date_from)
    if date_to:
        conds.append(EmployeeAttendance.attendance_date <= date_to)
    rows = (
        db.execute(
            select(EmployeeAttendance)
            .where(*conds)
            .order_by(EmployeeAttendance.attendance_date.desc())
            .limit(200)
        )
        .scalars()
        .all()
    )
    return ApiResponse(success=True, data=[_att_dict(r) for r in rows], meta=_meta(request))


# ==================== Leave Management ====================
@router.post(
    "/centres/{centre_id}/leave-types",
    status_code=status.HTTP_201_CREATED,
    response_model=ApiResponse[dict[str, Any]],
)
def create_leave_type(
    centre_id: str,
    payload: LeaveTypeCreateRequest,
    request: Request,
    tctx: TenantContext = Depends(
        require_tenant(
            allowed_roles=("CENTRE_OWNER", "CENTRE_MANAGER"),
            require_active_centre=True,
            enforce_csrf=True,
        )
    ),
    db: Session = Depends(get_db),
) -> ApiResponse[dict[str, Any]]:
    _ = centre_id
    lt = svc.create_leave_type(db, tenant_id=tctx.tenant_id, payload=payload.model_dump())
    return ApiResponse(
        success=True,
        data={
            "id": lt.id,
            "code": lt.code,
            "name": lt.name,
            "annual_quota_days": str(lt.annual_quota_days),
            "is_paid": lt.is_paid,
        },
        meta=_meta(request),
    )


@router.post(
    "/leave-requests",
    status_code=status.HTTP_201_CREATED,
    response_model=ApiResponse[dict[str, Any]],
)
def apply_leave(
    payload: LeaveRequestCreate,
    request: Request,
    tctx: TenantContext = Depends(
        require_header_tenant(require_active_centre=True, enforce_csrf=True)
    ),
    db: Session = Depends(get_db),
) -> ApiResponse[dict[str, Any]]:
    req = svc.apply_leave_request(
        db,
        tenant_id=tctx.tenant_id,
        actor_user_id=tctx.auth.user.id,
        actor_role=tctx.role_code,
        employee_id=payload.employee_id,
        leave_type_id=payload.leave_type_id,
        start_date=payload.start_date,
        end_date=payload.end_date,
        reason=payload.reason,
        ip_address=client_ip(request),
        request_id=_req_id(request),
    )
    return ApiResponse(
        success=True,
        data={
            "id": req.id,
            "employee_id": req.employee_id,
            "start_date": str(req.start_date),
            "end_date": str(req.end_date),
            "total_days": str(req.total_days),
            "status": req.status,
        },
        meta=_meta(request),
    )


@router.post("/leave-requests/{leave_id}/approve", response_model=ApiResponse[dict[str, Any]])
def approve_leave(
    leave_id: str,
    request: Request,
    payload: LeaveDecisionRequest | None = None,
    tctx: TenantContext = Depends(
        require_header_tenant(require_active_centre=True, enforce_csrf=True)
    ),
    db: Session = Depends(get_db),
) -> ApiResponse[dict[str, Any]]:
    _require_perm(db, tctx, "attendance.approve")
    req = svc.decide_leave_request(
        db,
        tenant_id=tctx.tenant_id,
        leave_id=leave_id,
        actor_user_id=tctx.auth.user.id,
        actor_role=tctx.role_code,
        approve=True,
        decision_reason=payload.reason if payload else "",
        ip_address=client_ip(request),
        request_id=_req_id(request),
    )
    return ApiResponse(success=True, data={"id": req.id, "status": req.status}, meta=_meta(request))


@router.post("/leave-requests/{leave_id}/reject", response_model=ApiResponse[dict[str, Any]])
def reject_leave(
    leave_id: str,
    payload: LeaveDecisionRequest,
    request: Request,
    tctx: TenantContext = Depends(
        require_header_tenant(require_active_centre=True, enforce_csrf=True)
    ),
    db: Session = Depends(get_db),
) -> ApiResponse[dict[str, Any]]:
    _require_perm(db, tctx, "attendance.approve")
    req = svc.decide_leave_request(
        db,
        tenant_id=tctx.tenant_id,
        leave_id=leave_id,
        actor_user_id=tctx.auth.user.id,
        actor_role=tctx.role_code,
        approve=False,
        decision_reason=payload.reason,
        ip_address=client_ip(request),
        request_id=_req_id(request),
    )
    return ApiResponse(success=True, data={"id": req.id, "status": req.status}, meta=_meta(request))


@router.get("/centres/{centre_id}/leave-requests", response_model=ApiResponse[list[dict[str, Any]]])
def list_leaves(
    centre_id: str,
    request: Request,
    tctx: TenantContext = Depends(require_tenant(require_active_centre=True)),
    db: Session = Depends(get_db),
) -> ApiResponse[list[dict[str, Any]]]:
    _ = centre_id
    _require_perm(db, tctx, "attendance.view")
    rows = (
        db.execute(
            select(EmployeeLeaveRequest)
            .where(EmployeeLeaveRequest.tenant_id == tctx.tenant_id)
            .order_by(EmployeeLeaveRequest.created_at.desc())
            .limit(100)
        )
        .scalars()
        .all()
    )
    return ApiResponse(
        success=True,
        data=[
            {
                "id": r.id,
                "employee_id": r.employee_id,
                "start_date": str(r.start_date),
                "end_date": str(r.end_date),
                "total_days": str(r.total_days),
                "status": r.status,
            }
            for r in rows
        ],
        meta=_meta(request),
    )


# ==================== Advances, Payroll, Salary Payments & Workload ====================
@router.post(
    "/centres/{centre_id}/advances",
    status_code=status.HTTP_201_CREATED,
    response_model=ApiResponse[dict[str, Any]],
)
def create_advance(
    centre_id: str,
    payload: AdvanceCreateRequest,
    request: Request,
    tctx: TenantContext = Depends(require_tenant(require_active_centre=True, enforce_csrf=True)),
    db: Session = Depends(get_db),
) -> ApiResponse[dict[str, Any]]:
    _ = centre_id
    _require_perm(db, tctx, "payroll.create")
    adv = svc.create_advance(
        db,
        tenant_id=tctx.tenant_id,
        actor_user_id=tctx.auth.user.id,
        employee_id=payload.employee_id,
        amount=payload.amount,
        monthly_recovery_amount=payload.monthly_recovery_amount,
        advance_date=payload.advance_date,
        reason=payload.reason,
        ip_address=client_ip(request),
        request_id=_req_id(request),
    )
    return ApiResponse(
        success=True,
        data={
            "id": adv.id,
            "employee_id": adv.employee_id,
            "amount": svc._fmt(adv.amount),
            "monthly_recovery_amount": svc._fmt(adv.monthly_recovery_amount),
            "status": adv.status,
        },
        meta=_meta(request),
    )


@router.post("/advances/{advance_id}/approve", response_model=ApiResponse[dict[str, Any]])
def approve_advance(
    advance_id: str,
    request: Request,
    tctx: TenantContext = Depends(
        require_header_tenant(require_active_centre=True, enforce_csrf=True)
    ),
    db: Session = Depends(get_db),
) -> ApiResponse[dict[str, Any]]:
    _require_perm(db, tctx, "payroll.approve")
    adv = svc.approve_advance(
        db,
        tenant_id=tctx.tenant_id,
        advance_id=advance_id,
        actor_user_id=tctx.auth.user.id,
        ip_address=client_ip(request),
        request_id=_req_id(request),
    )
    return ApiResponse(success=True, data={"id": adv.id, "status": adv.status}, meta=_meta(request))


@router.post(
    "/centres/{centre_id}/payroll/generate",
    status_code=status.HTTP_201_CREATED,
    response_model=ApiResponse[dict[str, Any]],
)
def generate_payroll(
    centre_id: str,
    payload: PayrollGenerateRequest,
    request: Request,
    tctx: TenantContext = Depends(require_tenant(require_active_centre=True, enforce_csrf=True)),
    db: Session = Depends(get_db),
) -> ApiResponse[dict[str, Any]]:
    _ = centre_id
    _require_perm(db, tctx, "payroll.create")
    if not payload.employee_id:
        raise AppError("employee_id is required.", status_code=422)
    settings: Settings = request.app.state.settings
    data = svc.generate_payroll(
        db,
        settings=settings,
        tenant_id=tctx.tenant_id,
        actor_user_id=tctx.auth.user.id,
        payroll_month=payload.payroll_month,
        employee_id=payload.employee_id,
        incentives=payload.incentives,
        overtime_pay=payload.overtime_pay,
        other_earnings=payload.other_earnings,
        other_deductions=payload.other_deductions,
        apply_unpaid_leave_deduction=payload.apply_unpaid_leave_deduction,
        apply_advance_recovery=payload.apply_advance_recovery,
        preview_only=payload.preview_only,
        ip_address=client_ip(request),
        request_id=_req_id(request),
    )
    return ApiResponse(success=True, data=data, meta=_meta(request))


@router.get("/centres/{centre_id}/payroll", response_model=ApiResponse[list[dict[str, Any]]])
def list_payroll(
    centre_id: str,
    request: Request,
    payroll_month: str | None = None,
    tctx: TenantContext = Depends(require_tenant(require_active_centre=True)),
    db: Session = Depends(get_db),
) -> ApiResponse[list[dict[str, Any]]]:
    _ = centre_id
    _require_perm(db, tctx, "payroll.view")
    conds = [PayrollRecord.tenant_id == tctx.tenant_id]
    if payroll_month:
        conds.append(PayrollRecord.payroll_month == payroll_month)
    rows = (
        db.execute(
            select(PayrollRecord)
            .where(*conds)
            .order_by(PayrollRecord.payroll_month.desc(), PayrollRecord.created_at.desc())
            .limit(200)
        )
        .scalars()
        .all()
    )
    return ApiResponse(
        success=True, data=[svc.serialize_payroll(p) for p in rows], meta=_meta(request)
    )


@router.post("/payroll/{payroll_id}/approve", response_model=ApiResponse[dict[str, Any]])
def approve_payroll(
    payroll_id: str,
    request: Request,
    tctx: TenantContext = Depends(
        require_header_tenant(require_active_centre=True, enforce_csrf=True)
    ),
    db: Session = Depends(get_db),
) -> ApiResponse[dict[str, Any]]:
    _require_perm(db, tctx, "payroll.approve")
    pr = svc.approve_payroll(
        db,
        tenant_id=tctx.tenant_id,
        payroll_id=payroll_id,
        actor_user_id=tctx.auth.user.id,
        ip_address=client_ip(request),
        request_id=_req_id(request),
    )
    return ApiResponse(success=True, data=svc.serialize_payroll(pr), meta=_meta(request))


@router.post("/payroll/{payroll_id}/adjust", response_model=ApiResponse[dict[str, Any]])
def adjust_payroll(
    payroll_id: str,
    payload: PayrollAdjustmentRequest,
    request: Request,
    tctx: TenantContext = Depends(
        require_header_tenant(require_active_centre=True, enforce_csrf=True)
    ),
    db: Session = Depends(get_db),
) -> ApiResponse[dict[str, Any]]:
    _require_perm(db, tctx, "payroll.approve")
    pr = svc.adjust_payroll(
        db,
        tenant_id=tctx.tenant_id,
        payroll_id=payroll_id,
        actor_user_id=tctx.auth.user.id,
        adjustment_type=payload.adjustment_type,
        amount=payload.amount,
        reason=payload.reason,
        ip_address=client_ip(request),
        request_id=_req_id(request),
    )
    return ApiResponse(success=True, data=svc.serialize_payroll(pr), meta=_meta(request))


@router.post(
    "/payroll/{payroll_id}/payments",
    status_code=status.HTTP_201_CREATED,
    response_model=ApiResponse[dict[str, Any]],
)
def pay_salary(
    payroll_id: str,
    payload: SalaryPaymentCreateRequest,
    request: Request,
    response: Response,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    tctx: TenantContext = Depends(
        require_header_tenant(require_active_centre=True, enforce_csrf=True)
    ),
    db: Session = Depends(get_db),
) -> ApiResponse[dict[str, Any]]:
    _require_perm(db, tctx, "payroll.process")
    sp, replayed = svc.record_salary_payment(
        db,
        tenant_id=tctx.tenant_id,
        payroll_id=payroll_id,
        actor_user_id=tctx.auth.user.id,
        amount=payload.amount,
        payment_date=payload.payment_date,
        method=payload.method,
        transaction_reference=payload.transaction_reference,
        notes=payload.notes,
        idempotency_key=idempotency_key or payload.idempotency_key,
        ip_address=client_ip(request),
        request_id=_req_id(request),
    )
    if replayed:
        response.status_code = status.HTTP_200_OK
    return ApiResponse(
        success=True,
        data={
            "id": sp.id,
            "payroll_id": sp.payroll_id,
            "payment_reference": sp.payment_reference,
            "amount": svc._fmt(sp.amount),
            "method": sp.method,
            "status": sp.status,
            "is_manual_payment": sp.is_manual_payment,
        },
        meta=_meta(request),
    )


@router.get(
    "/employees/{employee_id}/payroll-history", response_model=ApiResponse[list[dict[str, Any]]]
)
def employee_payroll_history(
    employee_id: str,
    request: Request,
    tctx: TenantContext = Depends(require_header_tenant(require_active_centre=True)),
    db: Session = Depends(get_db),
) -> ApiResponse[list[dict[str, Any]]]:
    emp = db.execute(
        select(CentreEmployee).where(
            CentreEmployee.tenant_id == tctx.tenant_id,
            CentreEmployee.id == employee_id,
        )
    ).scalar_one_or_none()
    if emp is None:
        raise NotFoundError("Employee not found.")
    # Employees may only view their OWN salary history unless granted payroll.view.
    if emp.user_id != tctx.auth.user.id:
        _require_perm(db, tctx, "payroll.view")
    rows = (
        db.execute(
            select(PayrollRecord)
            .where(
                PayrollRecord.tenant_id == tctx.tenant_id,
                PayrollRecord.employee_id == employee_id,
            )
            .order_by(PayrollRecord.payroll_month.desc())
        )
        .scalars()
        .all()
    )
    return ApiResponse(
        success=True, data=[svc.serialize_payroll(p) for p in rows], meta=_meta(request)
    )


@router.get("/employees/{employee_id}/workload", response_model=ApiResponse[dict[str, Any]])
def employee_workload(
    employee_id: str,
    request: Request,
    tctx: TenantContext = Depends(require_header_tenant(require_active_centre=True)),
    db: Session = Depends(get_db),
) -> ApiResponse[dict[str, Any]]:
    emp = db.execute(
        select(CentreEmployee).where(
            CentreEmployee.tenant_id == tctx.tenant_id,
            CentreEmployee.id == employee_id,
        )
    ).scalar_one_or_none()
    if emp is None:
        raise NotFoundError("Employee not found.")
    if emp.user_id != tctx.auth.user.id:
        _require_perm(db, tctx, "employee.view")
    data = svc.get_employee_workload(db, tenant_id=tctx.tenant_id, employee_id=employee_id)
    return ApiResponse(success=True, data=data, meta=_meta(request))


@router.get("/centres/{centre_id}/advances", response_model=ApiResponse[list[dict[str, Any]]])
def list_advances(
    centre_id: str,
    request: Request,
    tctx: TenantContext = Depends(require_tenant(require_active_centre=True)),
    db: Session = Depends(get_db),
) -> ApiResponse[list[dict[str, Any]]]:
    _ = centre_id
    _require_perm(db, tctx, "payroll.view")
    rows = (
        db.execute(
            select(EmployeeAdvance)
            .where(EmployeeAdvance.tenant_id == tctx.tenant_id)
            .order_by(EmployeeAdvance.created_at.desc())
            .limit(100)
        )
        .scalars()
        .all()
    )
    return ApiResponse(
        success=True,
        data=[
            {
                "id": a.id,
                "employee_id": a.employee_id,
                "amount": svc._fmt(a.amount),
                "recovered_amount": svc._fmt(a.recovered_amount),
                "monthly_recovery_amount": svc._fmt(a.monthly_recovery_amount),
                "status": a.status,
            }
            for a in rows
        ],
        meta=_meta(request),
    )
