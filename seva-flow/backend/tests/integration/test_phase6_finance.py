"""Phase 6 integration tests: Decimal payments, PDF receipts, refunds, expenses, cash & webhooks."""

from __future__ import annotations

import hashlib
import hmac
from collections.abc import Generator
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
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
from app.core.exceptions import AppError
from app.main import create_app
from app.models.auth import Role, UserMFA, UserRole
from app.models.finance import FinancialAuditLog
from app.services import finance_service as fin_svc
from app.services.email_service import EmailDeliveryResult, EmailService
from fastapi.testclient import TestClient
from sqlalchemy import select

PW = "Sev@Flow#2026!Finance"


def _db():
    return get_database_manager().session_factory()


def _migrate_head(database_url: str) -> None:
    backend_dir = Path(__file__).resolve().parents[2]
    cfg = Config(str(backend_dir / "alembic.ini"))
    cfg.set_main_option("script_location", str(backend_dir / "migrations"))
    cfg.attributes["database_url"] = database_url
    command.upgrade(cfg, "head")


@pytest.fixture()
def p6_client(
    test_settings: Settings, isolated_db_url: str
) -> Generator[tuple[TestClient, Settings], None, None]:
    _migrate_head(isolated_db_url)
    cfg = test_settings.model_copy(
        update={
            "require_mfa_for_super_admin": True,
            "employee_can_record_payments": False,
            "razorpay_webhook_secret": "test-only-webhook-secret-key-0123456789",
            "rate_limit_auth_requests": 200,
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
        tc.post(
            "/api/v1/auth/register",
            json={
                "full_name": name,
                "email": email,
                "phone": phone,
                "password": PW,
                "password_confirmation": PW,
            },
        )
    tc.post("/api/v1/auth/verify-email", json={"token": cap["t"]})
    d = tc.post("/api/v1/auth/login", json={"email": email, "password": PW}).json()["data"]
    return d["user"]["id"], d["access_token"]


def _hdr(tok: str, cid: str | None = None, **extra: str) -> dict[str, str]:
    h = {"Authorization": f"Bearer {tok}", **extra}
    if cid:
        h["X-Centre-ID"] = cid
    return h


def _setup_env(tc: TestClient, settings: Settings) -> dict[str, str]:
    sa_id, sa_tok = _reg_login(tc, name="SA", email="sa6@t.in", phone="9500000001")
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

    _, tok_a = _reg_login(tc, name="Owner A", email="oa6@t.in", phone="9500000002")
    _, tok_b = _reg_login(tc, name="Owner B", email="ob6@t.in", phone="9500000003")
    _, emp_tok = _reg_login(tc, name="Emp A", email="ea6@t.in", phone="9500000004")
    _, acc_tok = _reg_login(tc, name="Acc A", email="aa6@t.in", phone="9500000005")

    c_a = tc.post(
        "/api/v1/centres",
        json={
            "centre_code": "FIN-A",
            "centre_name": "Alpha Financial Centre",
            "business_email": "fina@t.in",
            "business_phone": "9600000001",
            "address": "12 Anna Salai, Chennai",
        },
        headers=_hdr(tok_a),
    ).json()["data"]["id"]
    c_b = tc.post(
        "/api/v1/centres",
        json={
            "centre_code": "FIN-B",
            "centre_name": "Beta Financial Centre",
            "business_email": "finb@t.in",
            "business_phone": "9600000002",
        },
        headers=_hdr(tok_b),
    ).json()["data"]["id"]
    for cid in (c_a, c_b):
        tc.patch(
            f"/api/v1/admin/centres/{cid}/status",
            json={"status": "active", "verification_status": "verified"},
            headers=_hdr(sa_tok),
        )

    inv_tokens: list[str] = []

    def _cap(
        self: EmailService, *, to_email: str, centre_name: str, role_code: str, token: str
    ) -> EmailDeliveryResult:
        inv_tokens.append(token)
        return EmailDeliveryResult(sent=True, reason="captured")

    with patch.object(EmailService, "send_centre_invitation_email", _cap):
        tc.post(
            f"/api/v1/centres/{c_a}/invitations",
            json={"email": "ea6@t.in", "role_code": "EMPLOYEE"},
            headers=_hdr(tok_a),
        )
        tc.post("/api/v1/invitations/accept", json={"token": inv_tokens[-1]}, headers=_hdr(emp_tok))
        tc.post(
            f"/api/v1/centres/{c_a}/invitations",
            json={"email": "aa6@t.in", "role_code": "ACCOUNTANT"},
            headers=_hdr(tok_a),
        )
        tc.post("/api/v1/invitations/accept", json={"token": inv_tokens[-1]}, headers=_hdr(acc_tok))

    cat = tc.post(
        "/api/v1/service-categories",
        json={"code": "CERT", "name": "Certificates"},
        headers=_hdr(tok_a, c_a),
    ).json()["data"]["id"]
    svc = tc.post(
        "/api/v1/services",
        json={
            "category_id": cat,
            "code": "NAT",
            "name": "Nativity Cert",
            "default_fee_paise": 50000,
        },
        headers=_hdr(tok_a, c_a),
    ).json()["data"]["id"]
    apl = tc.post(
        "/api/v1/applicants",
        json={"full_name": "Karthik Subramanian", "mobile": "9876543299"},
        headers=_hdr(tok_a, c_a),
    ).json()["data"]["id"]
    app_a = tc.post(
        "/api/v1/applications",
        json={"applicant_id": apl, "service_id": svc},
        headers=_hdr(tok_a, c_a),
    ).json()["data"]["id"]
    return {
        "c_a": c_a,
        "c_b": c_b,
        "tok_a": tok_a,
        "tok_b": tok_b,
        "emp_tok": emp_tok,
        "acc_tok": acc_tok,
        "app_a": app_a,
    }


def test_payments_receipts_refunds_expenses_cash_reports_and_isolation(
    p6_client: tuple[TestClient, Settings],
) -> None:
    tc, settings = p6_client
    env = _setup_env(tc, settings)
    c_a, c_b = env["c_a"], env["c_b"]
    tok_a, tok_b = env["tok_a"], env["tok_b"]
    emp_tok, acc_tok, app_a = env["emp_tok"], env["acc_tok"], env["app_a"]
    from datetime import timedelta, timezone

    today = datetime.now(tz=timezone(timedelta(hours=5, minutes=30))).date().isoformat()

    # 14. Open daily cash session with Rs. 1000.00 opening balance.
    cs_open = tc.post(
        f"/api/v1/centres/{c_a}/cash-sessions/open",
        json={"session_date": today, "opening_cash": "1000.00"},
        headers=_hdr(acc_tok),
    )
    assert cs_open.status_code == 201, cs_open.text

    # 2. Invalid payment amounts (zero, negative, float, bad currency, bad split).
    for bad_body in (
        {"amount": "0.00", "method": "CASH"},
        {"amount": "-50.00", "method": "CASH"},
        {"amount": 100.5, "method": "CASH"},
        {"amount": "100.00", "currency": "USD", "method": "CASH"},
        {
            "amount": "100.00",
            "service_charge_amount": "40.00",
            "govt_fee_amount": "50.00",
            "method": "CASH",
        },
        {"amount": "100.00", "method": "CASH", "status": "SUCCESS"},
    ):
        assert (
            tc.post(
                f"/api/v1/applications/{app_a}/payments",
                json=bad_body,
                headers=_hdr(tok_a, c_a),
            ).status_code
            == 422
        )

    # 18. Employee denied payment recording when disabled.
    assert (
        tc.post(
            f"/api/v1/applications/{app_a}/payments",
            json={"amount": "100.00", "method": "CASH"},
            headers=_hdr(emp_tok, c_a),
        ).status_code
        == 403
    )

    # 1, 3, 7, 20. Partial CASH payment Rs. 200.00 (140 svc + 60 govt) + idempotency replay!
    p1 = tc.post(
        f"/api/v1/applications/{app_a}/payments",
        json={
            "amount": "200.00",
            "service_charge_amount": "140.00",
            "govt_fee_amount": "60.00",
            "method": "CASH",
            "payment_date": today,
        },
        headers=_hdr(acc_tok, c_a, **{"Idempotency-Key": "pay-idem-1"}),
    )
    assert p1.status_code == 201, p1.text
    d1 = p1.json()["data"]
    assert d1["status"] == "PARTIALLY_PAID"
    assert d1["remaining_balance"] == "300.00"
    assert d1["receipt_number"].startswith("RCP-")

    replay = tc.post(
        f"/api/v1/applications/{app_a}/payments",
        json={"amount": "200.00", "method": "CASH", "payment_date": today},
        headers=_hdr(acc_tok, c_a, **{"Idempotency-Key": "pay-idem-1"}),
    )
    assert replay.status_code == 200
    assert replay.json()["data"]["id"] == d1["id"]

    # 4 & 5. Multiple payment: UPI Rs. 300.00 clears balance; extra Rs. 1.00 rejected (overpayment).
    p2 = tc.post(
        f"/api/v1/applications/{app_a}/payments",
        json={
            "amount": "300.00",
            "method": "UPI",
            "transaction_reference": "UTR-998877",
            "payment_date": today,
        },
        headers=_hdr(acc_tok, c_a),
    )
    assert p2.status_code == 201
    d2 = p2.json()["data"]
    assert d2["status"] == "SUCCESS"
    assert d2["remaining_balance"] == "0.00"
    assert d2["receipt_number"] != d1["receipt_number"]

    over = tc.post(
        f"/api/v1/applications/{app_a}/payments",
        json={"amount": "1.00", "method": "CASH", "payment_date": today},
        headers=_hdr(acc_tok, c_a),
    )
    assert over.status_code == 409
    assert over.json()["error"]["code"] == "OVERPAYMENT_REJECTED"

    # 9. Downloadable real PDF receipt!
    rcpt_pdf = tc.get(f"/api/v1/payments/{d1['id']}/receipt", headers=_hdr(acc_tok, c_a))
    assert rcpt_pdf.status_code == 200
    assert rcpt_pdf.headers["content-type"] == "application/pdf"
    assert rcpt_pdf.content.startswith(b"%PDF-")

    # 10 & 11. Refunds: employee/accountant denied; exceed rejected; partial refund succeeds + idem!
    assert (
        tc.post(
            f"/api/v1/payments/{d1['id']}/refunds",
            json={"amount": "50.00", "reason": "No perm"},
            headers=_hdr(acc_tok, c_a),
        ).status_code
        == 403
    )
    assert (
        tc.post(
            f"/api/v1/payments/{d1['id']}/refunds",
            json={"amount": "250.00", "reason": "Too much"},
            headers=_hdr(tok_a, c_a),
        ).status_code
        == 409
    )
    rf1 = tc.post(
        f"/api/v1/payments/{d1['id']}/refunds",
        json={"amount": "50.00", "reason": "Manual adjustment"},
        headers=_hdr(tok_a, c_a, **{"Idempotency-Key": "rf-idem-1"}),
    )
    assert rf1.status_code == 201
    assert rf1.json()["data"]["refund_type"] == "PARTIAL"
    assert rf1.json()["data"]["is_manual_refund"] is True
    rf_dup = tc.post(
        f"/api/v1/payments/{d1['id']}/refunds",
        json={"amount": "50.00", "reason": "Manual adjustment"},
        headers=_hdr(tok_a, c_a, **{"Idempotency-Key": "rf-idem-1"}),
    )
    assert rf_dup.status_code == 200

    # 12 & 13. Expense creation + approval permissions (accountant cannot approve; owner approves).
    exp = tc.post(
        f"/api/v1/centres/{c_a}/expenses",
        json={
            "category": "PAPER",
            "description": "A4 ream pack",
            "amount": "120.00",
            "expense_date": today,
            "payment_method": "CASH",
        },
        headers=_hdr(acc_tok),
    )
    assert exp.status_code == 201
    exp_id = exp.json()["data"]["id"]
    assert (
        tc.post(
            f"/api/v1/centres/{c_a}/expenses/{exp_id}/decision",
            json={"decision": "APPROVED"},
            headers=_hdr(acc_tok),
        ).status_code
        == 403
    )
    assert (
        tc.post(
            f"/api/v1/centres/{c_a}/expenses/{exp_id}/decision",
            json={"decision": "APPROVED"},
            headers=_hdr(tok_a),
        ).status_code
        == 200
    )

    # 14 & 15. Cash withdrawal & closing math:
    # Expected = 1000 (open) + 200 (CASH only) - 120 (exp) - 50 (refund) - 30 (wd) = 1000.00
    wd = tc.post(
        f"/api/v1/centres/{c_a}/cash-sessions/withdraw",
        json={"session_date": today, "amount": "30.00", "note": "Bank deposit"},
        headers=_hdr(tok_a),
    )
    assert wd.status_code == 200
    assert wd.json()["data"]["expected_closing_cash"] == "1000.00"

    closed = tc.post(
        f"/api/v1/centres/{c_a}/cash-sessions/close",
        json={
            "session_date": today,
            "actual_closing_cash": "995.00",
            "closing_notes": "Rs 5 short",
        },
        headers=_hdr(acc_tok),
    )
    assert closed.status_code == 200
    assert closed.json()["data"]["expected_closing_cash"] == "1000.00"
    assert closed.json()["data"]["cash_difference"] == "-5.00"
    assert closed.json()["data"]["status"] == "CLOSED"
    # Closed day cannot accept new cash withdrawals or re-close.
    assert (
        tc.post(
            f"/api/v1/centres/{c_a}/cash-sessions/withdraw",
            json={"session_date": today, "amount": "10.00"},
            headers=_hdr(tok_a),
        ).status_code
        == 409
    )

    # 16. Financial summary & CSV/PDF reports accuracy.
    summary = tc.get(f"/api/v1/centres/{c_a}/financial-summary", headers=_hdr(acc_tok)).json()[
        "data"
    ]
    assert summary["gross_collection"] == "500.00"
    assert summary["total_refunds"] == "50.00"
    assert summary["net_collection"] == "450.00"
    assert summary["cash_collection"] == "200.00"
    assert summary["upi_collection"] == "300.00"
    assert summary["total_approved_expenses"] == "120.00"
    assert summary["net_surplus"] == "330.00"

    rep_csv = tc.get(
        f"/api/v1/centres/{c_a}/financial-reports?report_type=daily_collection&export_format=csv",
        headers=_hdr(acc_tok),
    )
    assert rep_csv.status_code == 200
    assert b"Gross Collection,500.00" in rep_csv.content
    rep_pdf = tc.get(
        f"/api/v1/centres/{c_a}/financial-reports?report_type=cash_closing&export_format=pdf",
        headers=_hdr(acc_tok),
    )
    assert rep_pdf.status_code == 200
    assert rep_pdf.content.startswith(b"%PDF-")

    # 17. Cross-tenant financial isolation.
    assert tc.get(f"/api/v1/payments/{d1['id']}", headers=_hdr(tok_b, c_b)).status_code == 404
    assert (
        tc.get(f"/api/v1/payments/{d1['id']}/receipt", headers=_hdr(tok_b, c_b)).status_code == 404
    )
    assert (
        tc.get(f"/api/v1/centres/{c_a}/financial-summary", headers=_hdr(tok_b)).status_code == 403
    )

    # 21 & 22. Webhook HMAC signature validation + duplicate deduplication.
    body = b'{"event":"payment.captured","amount":10000}'
    sig = hmac.new(
        settings.razorpay_webhook_secret.encode("utf-8"), body, hashlib.sha256
    ).hexdigest()
    assert (
        tc.post(
            "/api/v1/payments/webhooks/razorpay",
            content=body,
            headers={"X-Webhook-Signature": "bad", "X-Webhook-Event-Id": "evt_1"},
        ).status_code
        == 401
    )
    wh1 = tc.post(
        "/api/v1/payments/webhooks/razorpay",
        content=body,
        headers={"X-Webhook-Signature": sig, "X-Webhook-Event-Id": "evt_1"},
    )
    assert wh1.status_code == 200 and wh1.json()["data"]["duplicate"] is False
    wh2 = tc.post(
        "/api/v1/payments/webhooks/razorpay",
        content=body,
        headers={"X-Webhook-Signature": sig, "X-Webhook-Event-Id": "evt_1"},
    )
    assert wh2.status_code == 200 and wh2.json()["data"]["duplicate"] is True

    with _db() as db:
        events = {r.event_type for r in db.execute(select(FinancialAuditLog)).scalars().all()}
        assert {
            "PAYMENT_RECORDED",
            "RECEIPT_GENERATED",
            "REFUND_COMPLETED",
            "EXPENSE_CREATED",
            "EXPENSE_APPROVED",
            "CASH_SESSION_OPENED",
            "CASH_SESSION_CLOSED",
            "FINANCIAL_REPORT_GENERATED",
        }.issubset(events)


def test_concurrent_receipt_numbering_and_overpayment_guard(
    p6_client: tuple[TestClient, Settings],
) -> None:
    tc, settings = p6_client
    env = _setup_env(tc, settings)
    c_a, app_a = env["c_a"], env["app_a"]
    dm = get_database_manager()

    # 8. Concurrent receipt allocations are strictly unique.
    def _alloc(_i: int) -> str:
        with dm.transaction() as db:
            return fin_svc.next_receipt_number(db, tenant_id=c_a, year=2026)

    with ThreadPoolExecutor(max_workers=6) as pool:
        rcpts = list(pool.map(_alloc, range(8)))
    assert len(set(rcpts)) == 8

    # 6. Concurrent payments on Rs. 500.00 application: 4 x Rs. 200.00 -> exactly 2 succeed!
    with _db() as db:
        from app.models.auth import AuthUser

        actor = db.execute(select(AuthUser).where(AuthUser.email == "oa6@t.in")).scalar_one()

    def _pay(_i: int) -> bool:
        try:
            with dm.session_factory() as db:
                fin_svc.record_application_payment(
                    db,
                    tenant_id=c_a,
                    application_id=app_a,
                    actor=actor,
                    amount=Decimal("200.00"),
                    service_charge_amount=None,
                    govt_fee_amount=None,
                    method="UPI",
                    payment_date=None,
                    transaction_reference=None,
                    notes="concurrent test",
                    idempotency_key=None,
                    ip_address="127.0.0.1",
                    request_id="req-conc",
                )
            return True
        except (AppError, Exception):
            return False

    with ThreadPoolExecutor(max_workers=4) as pool:
        outcomes = list(pool.map(_pay, range(4)))
    assert sum(outcomes) == 2
