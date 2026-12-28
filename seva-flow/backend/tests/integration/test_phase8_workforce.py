"""Phase 8 integration tests: employees, RBAC, invites, shifts, attendance, leave & payroll."""

from __future__ import annotations

from collections.abc import Generator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

import pyotp
import pytest
from alembic import command
from alembic.config import Config
from app.core.auth_security import decrypt_mfa_secret
from app.core.config import Settings
from app.core.database import get_database_manager
from app.main import create_app
from app.models.auth import Role, UserMFA, UserRole
from app.models.finance import CashMovement, DailyCashSession
from app.models.tenant import CentreInvitation
from app.models.workforce import (
    AttendanceCorrection,
    EmployeeAdvance,
    EmployeeLeaveBalance,
    PayrollAdjustment,
)
from app.services.email_service import EmailDeliveryResult, EmailService
from fastapi.testclient import TestClient
from sqlalchemy import select

PW = "Sev@Flow#2026!Workforce"


def _db():
    return get_database_manager().session_factory()


def _migrate_head(database_url: str) -> None:
    backend_dir = Path(__file__).resolve().parents[2]
    cfg = Config(str(backend_dir / "alembic.ini"))
    cfg.set_main_option("script_location", str(backend_dir / "migrations"))
    cfg.attributes["database_url"] = database_url
    command.upgrade(cfg, "head")


@pytest.fixture()
def p8_client(
    test_settings: Settings, isolated_db_url: str
) -> Generator[tuple[TestClient, Settings], None, None]:
    _migrate_head(isolated_db_url)
    cfg = test_settings.model_copy(
        update={
            "require_mfa_for_super_admin": True,
            "rate_limit_auth_requests": 300,
            "payroll_days_per_month": 30,
        }
    )
    app = create_app(cfg)
    with TestClient(app, raise_server_exceptions=False) as tc:
        yield tc, cfg


def _reg_login(tc: TestClient, *, name: str, email: str, phone: str) -> tuple[str, str]:
    cap: dict[str, str] = {}

    def _c(self: EmailService, *, to_email: str, full_name: str, token: str) -> EmailDeliveryResult:
        cap["t"] = token
        return EmailDeliveryResult(sent=True, reason="captured")

    with patch.object(EmailService, "send_verification_email", _c):
        assert (
            tc.post(
                "/api/v1/auth/register",
                json={
                    "full_name": name,
                    "email": email,
                    "phone": phone,
                    "password": PW,
                    "password_confirmation": PW,
                },
            ).status_code
            == 202
        )
    assert tc.post("/api/v1/auth/verify-email", json={"token": cap["t"]}).status_code == 200
    d = tc.post("/api/v1/auth/login", json={"email": email, "password": PW}).json()["data"]
    return d["user"]["id"], d["access_token"]


def _hdr(tok: str, cid: str | None = None, **extra: str) -> dict[str, str]:
    h = {"Authorization": f"Bearer {tok}", **extra}
    if cid:
        h["X-Centre-ID"] = cid
    return h


def _setup_env(tc: TestClient, settings: Settings) -> dict[str, str]:
    sa_id, sa_tok = _reg_login(tc, name="SA", email="sa8@t.in", phone="9100000001")
    with _db() as db:
        role = db.execute(select(Role).where(Role.code == "SUPER_ADMIN")).scalar_one()
        db.add(UserRole(user_id=sa_id, role_id=role.id))
        db.commit()
    tc.post("/api/v1/auth/mfa/enroll", headers=_hdr(sa_tok))
    with _db() as db:
        sec = decrypt_mfa_secret(db.get(UserMFA, sa_id).encrypted_secret, settings)
    tc.post(
        "/api/v1/auth/mfa/verify",
        json={"totp_code": pyotp.TOTP(sec).now()},
        headers=_hdr(sa_tok),
    )

    _, tok_a = _reg_login(tc, name="Owner A", email="oa8@t.in", phone="9100000002")
    _, tok_b = _reg_login(tc, name="Owner B", email="ob8@t.in", phone="9100000003")
    _, tok_mgr = _reg_login(tc, name="Mgr A", email="mgr8@t.in", phone="9100000004")
    e1_uid, tok_e1 = _reg_login(tc, name="Emp One", email="emp1@t.in", phone="9100000005")
    e2_uid, tok_e2 = _reg_login(tc, name="Emp Two", email="emp2@t.in", phone="9100000006")

    c_a = tc.post(
        "/api/v1/centres",
        json={
            "centre_code": "HR-A",
            "centre_name": "Alpha Workforce Centre",
            "business_email": "hra@t.in",
            "business_phone": "9200000001",
        },
        headers=_hdr(tok_a),
    ).json()["data"]["id"]
    c_b = tc.post(
        "/api/v1/centres",
        json={
            "centre_code": "HR-B",
            "centre_name": "Beta Workforce Centre",
            "business_email": "hrb@t.in",
            "business_phone": "9200000002",
        },
        headers=_hdr(tok_b),
    ).json()["data"]["id"]
    for cid in (c_a, c_b):
        tc.patch(
            f"/api/v1/admin/centres/{cid}/status",
            json={"status": "active", "verification_status": "verified"},
            headers=_hdr(sa_tok),
        )
    return {
        "tok_a": tok_a,
        "tok_b": tok_b,
        "tok_mgr": tok_mgr,
        "tok_e1": tok_e1,
        "tok_e2": tok_e2,
        "e1_uid": e1_uid,
        "e2_uid": e2_uid,
        "c_a": c_a,
        "c_b": c_b,
    }


def test_employees_invites_rbac_shifts_attendance_leave_and_isolation(
    p8_client: tuple[TestClient, Settings],
) -> None:
    tc, settings = p8_client
    env = _setup_env(tc, settings)
    tok_a, tok_b = env["tok_a"], env["tok_b"]
    tok_mgr, tok_e1, tok_e2 = env["tok_mgr"], env["tok_e1"], env["tok_e2"]
    c_a, c_b = env["c_a"], env["c_b"]

    # 1. Invite employee/manager via reused hashed centre_invitations token.
    inv_tokens: list[str] = []

    def _cap(
        self: EmailService, *, to_email: str, centre_name: str, role_code: str, token: str
    ) -> EmailDeliveryResult:
        inv_tokens.append(token)
        return EmailDeliveryResult(sent=True, reason="captured")

    with patch.object(EmailService, "send_centre_invitation_email", _cap):
        ir1 = tc.post(
            f"/api/v1/centres/{c_a}/employees/invitations",
            json={"email": "emp1@t.in", "role_code": "EMPLOYEE"},
            headers=_hdr(tok_a),
        )
        assert ir1.status_code == 201, ir1.text
        t_emp1 = inv_tokens[-1]

        ir_mgr = tc.post(
            f"/api/v1/centres/{c_a}/employees/invitations",
            json={"email": "mgr8@t.in", "role_code": "CENTRE_MANAGER"},
            headers=_hdr(tok_a),
        )
        assert ir_mgr.status_code == 201
        t_mgr = inv_tokens[-1]

        ir2 = tc.post(
            f"/api/v1/centres/{c_a}/employees/invitations",
            json={"email": "emp2@t.in", "role_code": "EMPLOYEE"},
            headers=_hdr(tok_a),
        )
        assert ir2.status_code == 201
        t_emp2 = inv_tokens[-1]

    # Unauthorized accept (wrong email) MUST return 403.
    bad_acc = tc.post(
        "/api/v1/employees/invitations/accept", json={"token": t_emp1}, headers=_hdr(tok_e2)
    )
    assert bad_acc.status_code == 403

    acc1 = tc.post(
        "/api/v1/employees/invitations/accept",
        json={"token": t_emp1, "employee_code": "EMP-001"},
        headers=_hdr(tok_e1),
    )
    assert acc1.status_code == 200, acc1.text
    emp1_id = acc1.json()["data"]["employee_id"]

    # Reuse of one-time invitation token rejected.
    assert (
        tc.post(
            "/api/v1/employees/invitations/accept", json={"token": t_emp1}, headers=_hdr(tok_e1)
        ).status_code
        == 409
    )

    acc_mgr = tc.post(
        "/api/v1/employees/invitations/accept", json={"token": t_mgr}, headers=_hdr(tok_mgr)
    )
    assert acc_mgr.status_code == 200

    acc2 = tc.post(
        "/api/v1/employees/invitations/accept",
        json={"token": t_emp2, "employee_code": "EMP-002"},
        headers=_hdr(tok_e2),
    )
    assert acc2.status_code == 200
    emp2_id = acc2.json()["data"]["employee_id"]

    # Expired invitation rejected (410).
    with patch.object(EmailService, "send_centre_invitation_email", _cap):
        exp_r = tc.post(
            f"/api/v1/centres/{c_a}/employees/invitations",
            json={"email": "ob8@t.in", "role_code": "EMPLOYEE"},
            headers=_hdr(tok_a),
        )
        assert exp_r.status_code == 201
        t_exp = inv_tokens[-1]
    with _db() as db:
        inv_row = db.get(CentreInvitation, exp_r.json()["data"]["invitation_id"])
        inv_row.expires_at = datetime.now(tz=UTC) - timedelta(hours=1)
        db.commit()
    assert (
        tc.post(
            "/api/v1/employees/invitations/accept", json={"token": t_exp}, headers=_hdr(tok_b)
        ).status_code
        == 410
    )

    # 2. Protected permission escalation guard: Manager cannot grant payroll.approve.
    esc = tc.put(
        f"/api/v1/employees/{emp1_id}/permissions",
        json={"permission_code": "payroll.approve", "is_granted": True},
        headers=_hdr(tok_mgr, c_a),
    )
    assert esc.status_code == 403

    # 3. Shifts & working schedule validation.
    bad_shift = tc.post(
        f"/api/v1/centres/{c_a}/shifts",
        json={"name": "Bad", "start_time": "18:00", "end_time": "09:00", "is_overnight": False},
        headers=_hdr(tok_a),
    )
    assert bad_shift.status_code == 422

    ok_shift = tc.post(
        f"/api/v1/centres/{c_a}/shifts",
        json={"name": "Night", "start_time": "22:00", "end_time": "06:00", "is_overnight": True},
        headers=_hdr(tok_a),
    )
    assert ok_shift.status_code == 201, ok_shift.text

    sched = tc.put(
        f"/api/v1/centres/{c_a}/working-schedule",
        json={
            "timezone": "Asia/Kolkata",
            "default_start_time": "09:30",
            "default_end_time": "18:30",
            "break_minutes": 60,
            "grace_minutes": 15,
            "weekly_off_days": "6",
        },
        headers=_hdr(tok_a),
    )
    assert sched.status_code == 200

    # Assign shift + salary structure to emp1.
    upd = tc.patch(
        f"/api/v1/employees/{emp1_id}",
        json={
            "shift_id": ok_shift.json()["data"]["id"],
            "basic_salary": "15000.00",
            "default_allowances": "2000.00",
        },
        headers=_hdr(tok_a, c_a),
    )
    assert upd.status_code == 200 and upd.json()["data"]["basic_salary"] == "15000.00"

    # 4. Attendance check-in, duplicate rejection, check-out, correction audit.
    d_today = date(2026, 12, 10)
    ci = tc.post(
        "/api/v1/attendance/check-in",
        json={"attendance_date": str(d_today)},
        headers=_hdr(tok_e1, c_a),
    )
    assert ci.status_code == 201, ci.text
    att_id = ci.json()["data"]["id"]

    # Duplicate check-in same day rejected (409).
    assert (
        tc.post(
            "/api/v1/attendance/check-in",
            json={"attendance_date": str(d_today)},
            headers=_hdr(tok_e1, c_a),
        ).status_code
        == 409
    )

    # Employee cannot correct attendance (403); manager can, leaving audit history.
    assert (
        tc.patch(
            f"/api/v1/attendance/{att_id}/correct",
            json={"new_status": "PRESENT", "reason": "Self edit"},
            headers=_hdr(tok_e1, c_a),
        ).status_code
        == 403
    )
    corr = tc.patch(
        f"/api/v1/attendance/{att_id}/correct",
        json={"new_status": "HALF_DAY", "reason": "Approved half day"},
        headers=_hdr(tok_mgr, c_a),
    )
    assert corr.status_code == 200 and corr.json()["data"]["status"] == "HALF_DAY"
    with _db() as db:
        assert (
            db.execute(
                select(AttendanceCorrection).where(AttendanceCorrection.attendance_id == att_id)
            ).scalar_one_or_none()
            is not None
        )

    # 5. Leave type, conflict detection, approval updates balance & attendance.
    lt = tc.post(
        f"/api/v1/centres/{c_a}/leave-types",
        json={"code": "CASUAL_LEAVE", "name": "Casual Leave", "annual_quota_days": "12.0"},
        headers=_hdr(tok_a),
    )
    assert lt.status_code == 201
    lt_id = lt.json()["data"]["id"]

    lr = tc.post(
        "/api/v1/leave-requests",
        json={
            "employee_id": emp1_id,
            "leave_type_id": lt_id,
            "start_date": "2026-12-15",
            "end_date": "2026-12-16",
            "reason": "Family event",
        },
        headers=_hdr(tok_e1, c_a),
    )
    assert lr.status_code == 201
    leave_id = lr.json()["data"]["id"]

    # Overlapping leave rejected.
    assert (
        tc.post(
            "/api/v1/leave-requests",
            json={
                "employee_id": emp1_id,
                "leave_type_id": lt_id,
                "start_date": "2026-12-16",
                "end_date": "2026-12-17",
                "reason": "Overlap",
            },
            headers=_hdr(tok_e1, c_a),
        ).status_code
        == 409
    )

    assert (
        tc.post(
            f"/api/v1/leave-requests/{leave_id}/approve", headers=_hdr(tok_mgr, c_a)
        ).status_code
        == 200
    )
    with _db() as db:
        bal = db.execute(
            select(EmployeeLeaveBalance).where(EmployeeLeaveBalance.employee_id == emp1_id)
        ).scalar_one()
        assert Decimal(str(bal.used_days)) == Decimal("2.0")

    # 6. Cross-centre isolation: Owner B cannot access Centre A employees or payroll.
    assert tc.get(f"/api/v1/centres/{c_a}/employees", headers=_hdr(tok_b)).status_code == 403
    assert tc.get(f"/api/v1/employees/{emp1_id}", headers=_hdr(tok_b, c_b)).status_code == 404
    assert tc.get(f"/api/v1/centres/{c_a}/attendance", headers=_hdr(tok_b)).status_code == 403
    assert tc.get(f"/api/v1/centres/{c_a}/payroll", headers=_hdr(tok_b)).status_code == 403

    # Employee privacy: emp2 cannot read emp1's salary or workload.
    assert (
        tc.get(
            f"/api/v1/employees/{emp1_id}/payroll-history", headers=_hdr(tok_e2, c_a)
        ).status_code
        == 403
    )
    assert (
        tc.get(
            f"/api/v1/employees/{emp1_id}/payroll-history", headers=_hdr(tok_e1, c_a)
        ).status_code
        == 200
    )
    assert emp2_id != emp1_id

    # Operational workload endpoint returns real counts labeled non-evaluation.
    wl = tc.get(f"/api/v1/employees/{emp1_id}/workload", headers=_hdr(tok_e1, c_a))
    assert wl.status_code == 200 and wl.json()["data"]["applications_assigned"] == 0


def test_payroll_decimal_math_concurrency_advances_payments_and_cash(
    p8_client: tuple[TestClient, Settings],
) -> None:
    tc, settings = p8_client
    env = _setup_env(tc, settings)
    tok_a, tok_e1, c_a = env["tok_a"], env["tok_e1"], env["c_a"]

    emp_r = tc.post(
        f"/api/v1/centres/{c_a}/employees",
        json={
            "user_id": env["e1_uid"],
            "employee_code": "PAY-001",
            "full_name": "Karthik",
            "email": "emp1@t.in",
            "joining_date": "2026-01-01",
            "basic_salary": "15000.00",
            "default_allowances": "2000.00",
        },
        headers=_hdr(tok_a),
    )
    assert emp_r.status_code == 201, emp_r.text
    emp_id = emp_r.json()["data"]["id"]

    # Unpaid leave (2 days in Dec 2026 -> 15000 / 30 * 2 = 1000.00 deduction).
    ult = tc.post(
        f"/api/v1/centres/{c_a}/leave-types",
        json={
            "code": "UNPAID_LEAVE",
            "name": "Loss of Pay",
            "annual_quota_days": "0.0",
            "is_paid": False,
        },
        headers=_hdr(tok_a),
    ).json()["data"]["id"]
    lr = tc.post(
        "/api/v1/leave-requests",
        json={
            "employee_id": emp_id,
            "leave_type_id": ult,
            "start_date": "2026-12-03",
            "end_date": "2026-12-04",
            "reason": "Personal",
        },
        headers=_hdr(tok_a, c_a),
    ).json()["data"]["id"]
    tc.post(f"/api/v1/leave-requests/{lr}/approve", headers=_hdr(tok_a, c_a))

    # Advance 5000 with monthly recovery 2000.
    adv = tc.post(
        f"/api/v1/centres/{c_a}/advances",
        json={
            "employee_id": emp_id,
            "amount": "5000.00",
            "monthly_recovery_amount": "2000.00",
            "reason": "Emergency",
        },
        headers=_hdr(tok_a),
    ).json()["data"]["id"]
    assert tc.post(f"/api/v1/advances/{adv}/approve", headers=_hdr(tok_a, c_a)).status_code == 200

    # Preview returns exact Decimal math without persisting.
    prev = tc.post(
        f"/api/v1/centres/{c_a}/payroll/generate",
        json={
            "payroll_month": "2026-12",
            "employee_id": emp_id,
            "incentives": "1000.00",
            "overtime_pay": "500.00",
            "other_deductions": "500.00",
            "preview_only": True,
        },
        headers=_hdr(tok_a),
    )
    assert prev.status_code == 201
    pd = prev.json()["data"]
    assert pd["gross_salary"] == "18500.00"
    assert pd["leave_deductions"] == "1000.00"
    assert pd["advance_recovery"] == "2000.00"
    assert pd["total_deductions"] == "3500.00"
    assert pd["net_salary"] == "15000.00"

    # Concurrent payroll generation: 4 threads -> exactly 1 succeeds, 3 return 409.
    def _gen(_i: int) -> int:
        return tc.post(
            f"/api/v1/centres/{c_a}/payroll/generate",
            json={
                "payroll_month": "2026-12",
                "employee_id": emp_id,
                "incentives": "1000.00",
                "overtime_pay": "500.00",
                "other_deductions": "500.00",
            },
            headers=_hdr(tok_a),
        ).status_code

    with ThreadPoolExecutor(max_workers=4) as pool:
        codes = list(pool.map(_gen, range(4)))
    assert codes.count(201) == 1 and codes.count(409) == 3

    pr_list = tc.get(f"/api/v1/centres/{c_a}/payroll?payroll_month=2026-12", headers=_hdr(tok_a))
    pr_id = pr_list.json()["data"][0]["id"]

    # Advance recovered once (2000.00).
    with _db() as db:
        adv_row = db.get(EmployeeAdvance, adv)
        assert Decimal(str(adv_row.recovered_amount)) == Decimal("2000.00")

    # Salary payment blocked before approval (409).
    assert (
        tc.post(
            f"/api/v1/payroll/{pr_id}/payments",
            json={"amount": "15000.00", "method": "BANK_TRANSFER"},
            headers=_hdr(tok_a, c_a),
        ).status_code
        == 409
    )

    # Employee cannot approve payroll (403); Owner approves & locks it.
    assert tc.post(f"/api/v1/payroll/{pr_id}/approve", headers=_hdr(tok_e1, c_a)).status_code == 403
    app_r = tc.post(f"/api/v1/payroll/{pr_id}/approve", headers=_hdr(tok_a, c_a))
    assert app_r.status_code == 200 and app_r.json()["data"]["is_locked"] is True

    # Post-approval audited adjustment (+500 -> net 15500.00).
    adj = tc.post(
        f"/api/v1/payroll/{pr_id}/adjust",
        json={"adjustment_type": "ADDITION", "amount": "500.00", "reason": "Arrears"},
        headers=_hdr(tok_a, c_a),
    )
    assert adj.status_code == 200 and adj.json()["data"]["net_salary"] == "15500.00"
    with _db() as db:
        assert (
            db.execute(
                select(PayrollAdjustment).where(PayrollAdjustment.payroll_id == pr_id)
            ).scalar_one_or_none()
            is not None
        )

    # Open Phase 6 daily cash session to confirm CASH salary payment posts EXPENSE movement.
    open_cs = tc.post(
        f"/api/v1/centres/{c_a}/cash-sessions/open",
        json={"session_date": "2026-12-28", "opening_cash": "20000.00"},
        headers=_hdr(tok_a),
    )
    assert open_cs.status_code == 201, open_cs.text

    # Partial salary payment (10000 CASH) with idempotency key.
    sp1 = tc.post(
        f"/api/v1/payroll/{pr_id}/payments",
        json={"amount": "10000.00", "method": "CASH", "payment_date": "2026-12-28"},
        headers=_hdr(tok_a, c_a, **{"Idempotency-Key": "sal-dec-1"}),
    )
    assert sp1.status_code == 201 and sp1.json()["data"]["is_manual_payment"] is True
    # Duplicate idempotency key returns 200 replayed.
    sp1_dup = tc.post(
        f"/api/v1/payroll/{pr_id}/payments",
        json={"amount": "10000.00", "method": "CASH", "payment_date": "2026-12-28"},
        headers=_hdr(tok_a, c_a, **{"Idempotency-Key": "sal-dec-1"}),
    )
    assert sp1_dup.status_code == 200 and sp1_dup.json()["data"]["id"] == sp1.json()["data"]["id"]

    # Overpayment rejected (6000 > 5500 remaining).
    assert (
        tc.post(
            f"/api/v1/payroll/{pr_id}/payments",
            json={"amount": "6000.00", "method": "BANK_TRANSFER"},
            headers=_hdr(tok_a, c_a),
        ).status_code
        == 409
    )

    # Final payment (5500 BANK_TRANSFER) marks payroll PAID.
    sp2 = tc.post(
        f"/api/v1/payroll/{pr_id}/payments",
        json={"amount": "5500.00", "method": "BANK_TRANSFER", "transaction_reference": "NEFT99"},
        headers=_hdr(tok_a, c_a),
    )
    assert sp2.status_code == 201
    # Uninvited user without centre_members row is denied (403); Owner sees PAID.
    assert (
        tc.get(f"/api/v1/employees/{emp_id}/payroll-history", headers=_hdr(tok_e1, c_a)).status_code
        == 403
    )
    final_pr = tc.get(f"/api/v1/employees/{emp_id}/payroll-history", headers=_hdr(tok_a, c_a))
    assert final_pr.status_code == 200 and final_pr.json()["data"][0]["status"] == "PAID"

    # Cash session recorded exactly 10000.00 EXPENSE movement (NOT the 5500 bank transfer).
    with _db() as db:
        cs = db.execute(
            select(DailyCashSession).where(DailyCashSession.tenant_id == c_a)
        ).scalar_one()
        movs = (
            db.execute(select(CashMovement).where(CashMovement.session_id == cs.id)).scalars().all()
        )
        assert len(movs) == 1 and Decimal(str(movs[0].amount)) == Decimal("10000.00")

    # Verify Phase 7 notifications did NOT expose salary figures.
    inbox = tc.get("/api/v1/notifications", headers=_hdr(tok_a, c_a))
    assert inbox.status_code == 200
    for item in inbox.json()["data"]["items"]:
        assert "15000" not in item["body"] and "15500" not in item["body"]
