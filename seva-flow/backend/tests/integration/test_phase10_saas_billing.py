"""Phase 10 integration tests: SaaS plans, trials, billing, webhooks, quotas & revenue."""

from __future__ import annotations

import hashlib
import hmac
import json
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
from app.models.finance import PaymentTransaction
from app.models.saas_billing import (
    CentreSubscription,
    SubscriptionPayment,
    SubscriptionRefund,
    SupportTicketMessage,
)
from app.services.email_service import EmailDeliveryResult, EmailService
from app.services.saas_billing_service import record_usage_and_enforce
from fastapi.testclient import TestClient
from sqlalchemy import select

PW = "Sev@Flow#2026!SaaS"
WH_SECRET = "sub-wh-test-secret-0123456789"


def _db():
    return get_database_manager().session_factory()


def _migrate_head(database_url: str) -> None:
    backend_dir = Path(__file__).resolve().parents[2]
    cfg = Config(str(backend_dir / "alembic.ini"))
    cfg.set_main_option("script_location", str(backend_dir / "migrations"))
    cfg.attributes["database_url"] = database_url
    command.upgrade(cfg, "head")


@pytest.fixture()
def p10_client(
    test_settings: Settings, isolated_db_url: str
) -> Generator[tuple[TestClient, Settings], None, None]:
    _migrate_head(isolated_db_url)
    cfg = test_settings.model_copy(
        update={
            "require_mfa_for_super_admin": True,
            "rate_limit_auth_requests": 300,
            "subscription_gateway_provider": "razorpay",
            "subscription_razorpay_webhook_secret": WH_SECRET,
            "subscription_gst_verified_billing": False,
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
    tc.post("/api/v1/auth/verify-email", json={"token": cap["t"]})
    d = tc.post("/api/v1/auth/login", json={"email": email, "password": PW}).json()["data"]
    return d["user"]["id"], d["access_token"]


def _hdr(tok: str, cid: str | None = None, **extra: str) -> dict[str, str]:
    h = {"Authorization": f"Bearer {tok}", **extra}
    if cid:
        h["X-Centre-ID"] = cid
    return h


def _sign(body: bytes) -> str:
    return hmac.new(WH_SECRET.encode("utf-8"), body, hashlib.sha256).hexdigest()


def test_plans_trials_checkout_webhooks_quotas_revenue_isolation_and_support(
    p10_client: tuple[TestClient, Settings],
) -> None:
    tc, settings = p10_client
    sa_id, sa_tok = _reg_login(tc, name="SA", email="sa10@t.in", phone="9600000001")
    with _db() as db:
        role = db.execute(select(Role).where(Role.code == "SUPER_ADMIN")).scalar_one()
        db.add(UserRole(user_id=sa_id, role_id=role.id))
        db.commit()

    # MFA-less Super Admin MUST be denied (403).
    assert tc.get("/api/v1/platform/revenue", headers=_hdr(sa_tok)).status_code == 403
    tc.post("/api/v1/auth/mfa/enroll", headers=_hdr(sa_tok))
    with _db() as db:
        sec = decrypt_mfa_secret(db.get(UserMFA, sa_id).encrypted_secret, settings)
    tc.post(
        "/api/v1/auth/mfa/verify",
        json={"totp_code": pyotp.TOTP(sec).now()},
        headers=_hdr(sa_tok),
    )

    oa_id, tok_a = _reg_login(tc, name="Owner A", email="oa10@t.in", phone="9600000002")
    _, tok_b = _reg_login(tc, name="Owner B", email="ob10@t.in", phone="9600000003")
    _, tok_emp = _reg_login(tc, name="Emp A", email="ea10@t.in", phone="9600000004")

    # Non-admin blocked from platform APIs.
    assert tc.get("/api/v1/platform/revenue", headers=_hdr(tok_a)).status_code == 403

    # 1. Create & update configurable SaaS plans.
    starter = tc.post(
        "/api/v1/platform/plans",
        json={
            "code": "STARTER",
            "name": "Starter Plan",
            "monthly_price_inr": "1000.00",
            "annual_price_inr": "10000.00",
            "tax_rate_pct": "18.00",
            "trial_days": 14,
            "entitlements": [
                {"entitlement_key": "monthly_applications_limit", "limit_value_int": 2}
            ],
        },
        headers=_hdr(sa_tok),
    )
    assert starter.status_code == 201, starter.text
    starter_id = starter.json()["data"]["id"]
    assert (
        tc.patch(
            f"/api/v1/platform/plans/{starter_id}",
            json={"description": "Small E-Sevai centres"},
            headers=_hdr(sa_tok),
        ).status_code
        == 200
    )

    growth = tc.post(
        "/api/v1/platform/plans",
        json={
            "code": "GROWTH",
            "name": "Growth Plan",
            "monthly_price_inr": "2000.00",
            "annual_price_inr": "20000.00",
            "tax_rate_pct": "18.00",
        },
        headers=_hdr(sa_tok),
    )
    assert growth.status_code == 201

    c_a = tc.post(
        "/api/v1/centres",
        json={
            "centre_code": "SAAS-A",
            "centre_name": "Alpha SaaS Centre",
            "business_email": "saasa@t.in",
            "business_phone": "9700000001",
        },
        headers=_hdr(tok_a),
    ).json()["data"]["id"]
    c_b = tc.post(
        "/api/v1/centres",
        json={
            "centre_code": "SAAS-B",
            "centre_name": "Beta SaaS Centre",
            "business_email": "saasb@t.in",
            "business_phone": "9700000002",
        },
        headers=_hdr(tok_b),
    ).json()["data"]["id"]
    for cid in (c_a, c_b):
        ar = tc.patch(
            f"/api/v1/admin/centres/{cid}/status",
            json={"status": "active", "verification_status": "verified"},
            headers=_hdr(sa_tok),
        )
        assert ar.status_code == 200, ar.text

    inv_tokens: list[str] = []

    def _cap(
        self: EmailService, *, to_email: str, centre_name: str, role_code: str, token: str
    ) -> EmailDeliveryResult:
        inv_tokens.append(token)
        return EmailDeliveryResult(sent=True, reason="captured")

    with patch.object(EmailService, "send_centre_invitation_email", _cap):
        tc.post(
            f"/api/v1/centres/{c_a}/invitations",
            json={"email": "ea10@t.in", "role_code": "EMPLOYEE"},
            headers=_hdr(tok_a),
        )
        tc.post("/api/v1/invitations/accept", json={"token": inv_tokens[-1]}, headers=_hdr(tok_emp))

    # Employee cannot access billing endpoints (403).
    assert tc.get("/api/v1/subscriptions/current", headers=_hdr(tok_emp, c_a)).status_code == 403

    # 2. Free trial activation & repeat trial block.
    tr = tc.post(
        "/api/v1/subscriptions/trial",
        json={"plan_code": "STARTER"},
        headers=_hdr(tok_a, c_a),
    )
    assert tr.status_code == 201 and tr.json()["data"]["status"] == "TRIAL"
    assert (
        tc.post(
            "/api/v1/subscriptions/trial", json={"plan_code": "STARTER"}, headers=_hdr(tok_a, c_a)
        ).status_code
        == 409
    )

    # Trial expiration view degrades safely without deleting data.
    with _db() as db:
        sub_row = db.execute(
            select(CentreSubscription).where(CentreSubscription.tenant_id == c_a)
        ).scalar_one()
        sub_row.trial_end_at = datetime.now(tz=UTC) - timedelta(days=1)
        db.commit()
    assert (
        tc.get("/api/v1/subscriptions/current", headers=_hdr(tok_a, c_a)).json()["data"]["status"]
        == "EXPIRED"
    )

    # 3. Checkout math (1000 + 18% tax = 1180.00), idempotency, non-GST-verified PDF invoice.
    co = tc.post(
        "/api/v1/subscriptions/checkout",
        json={"plan_code": "STARTER", "billing_cycle": "MONTHLY"},
        headers=_hdr(tok_a, c_a, **{"Idempotency-Key": "co-a-1"}),
    )
    assert co.status_code == 201, co.text
    cod = co.json()["data"]
    assert cod["total_amount_inr"] == "1180.00"
    assert cod["tax_amount_inr"] == "180.00"
    assert cod["is_gst_verified_tax_invoice"] is False
    assert cod["invoice_number"].startswith("SFINV-")
    # Replay returns 200 with same invoice.
    co_dup = tc.post(
        "/api/v1/subscriptions/checkout",
        json={"plan_code": "STARTER", "billing_cycle": "MONTHLY"},
        headers=_hdr(tok_a, c_a, **{"Idempotency-Key": "co-a-1"}),
    )
    assert co_dup.status_code == 200 and co_dup.json()["data"]["invoice_id"] == cod["invoice_id"]

    pdf = tc.get(
        f"/api/v1/subscriptions/invoices/{cod['invoice_id']}/pdf", headers=_hdr(tok_a, c_a)
    )
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF-")

    # 4. Webhook signature check, amount mismatch, valid activation, duplicate ignored.
    wh_body = json.dumps(
        {
            "event_id": "wh-pay-1",
            "provider_order_id": cod["provider_order_id"],
            "provider_payment_id": "pay_rzp_1",
            "amount_inr": "1180.00",
            "status": "PAID",
        }
    ).encode("utf-8")
    assert (
        tc.post(
            "/api/v1/subscriptions/webhooks/razorpay",
            content=wh_body,
            headers={"X-Razorpay-Signature": "bad"},
        ).status_code
        == 401
    )
    ok_wh = tc.post(
        "/api/v1/subscriptions/webhooks/razorpay",
        content=wh_body,
        headers={"X-Razorpay-Signature": _sign(wh_body)},
    )
    assert ok_wh.status_code == 200 and ok_wh.json()["data"]["outcome"] == "ACTIVATED"
    dup_wh = tc.post(
        "/api/v1/subscriptions/webhooks/razorpay",
        content=wh_body,
        headers={"X-Razorpay-Signature": _sign(wh_body)},
    )
    assert dup_wh.status_code == 200 and dup_wh.json()["data"]["duplicate"] is True
    assert (
        tc.get("/api/v1/subscriptions/current", headers=_hdr(tok_a, c_a)).json()["data"]["status"]
        == "ACTIVE"
    )

    # 5. Concurrent quota enforcement (limit=2; 4 threads -> exactly 2 allowed, 2 denied).
    def _meter(i: int) -> bool:
        with _db() as db:
            ok, _, _ = record_usage_and_enforce(
                db,
                tenant_id=c_a,
                metric_key="monthly_applications_limit",
                quantity=1,
                idempotency_key=f"app-meter-{i}",
            )
            return ok

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(_meter, range(4)))
    assert results.count(True) == 2 and results.count(False) == 2

    # Idempotent replay of an already recorded usage key does NOT consume extra quota.
    with _db() as db:
        ok_rep, _, _ = record_usage_and_enforce(
            db,
            tenant_id=c_a,
            metric_key="monthly_applications_limit",
            quantity=1,
            idempotency_key="app-meter-0",
        )
        assert ok_rep is True

    # 6. Client discount blocked (403), unpaid upgrade blocked (402), paid upgrade succeeds.
    assert (
        tc.post(
            "/api/v1/subscriptions/checkout",
            json={"plan_code": "GROWTH", "billing_cycle": "MONTHLY", "discount_inr": "500.00"},
            headers=_hdr(tok_a, c_a, **{"Idempotency-Key": "co-disc-bad"}),
        ).status_code
        == 403
    )
    assert (
        tc.post(
            "/api/v1/subscriptions/upgrade",
            json={"target_plan_code": "GROWTH", "confirmed": False},
            headers=_hdr(tok_a, c_a),
        ).status_code
        == 422
    )
    assert (
        tc.post(
            "/api/v1/subscriptions/upgrade",
            json={"target_plan_code": "GROWTH", "confirmed": True},
            headers=_hdr(tok_a, c_a),
        ).status_code
        == 402
    )
    co_g = tc.post(
        "/api/v1/subscriptions/checkout",
        json={"plan_code": "GROWTH", "billing_cycle": "MONTHLY"},
        headers=_hdr(tok_a, c_a, **{"Idempotency-Key": "co-a-growth"}),
    ).json()["data"]
    wh_g = json.dumps(
        {
            "event_id": "wh-pay-growth",
            "provider_order_id": co_g["provider_order_id"],
            "provider_payment_id": "pay_rzp_g",
            "amount_inr": co_g["total_amount_inr"],
            "status": "PAID",
        }
    ).encode("utf-8")
    assert (
        tc.post(
            "/api/v1/subscriptions/webhooks/razorpay",
            content=wh_g,
            headers={"X-Razorpay-Signature": _sign(wh_g)},
        ).status_code
        == 200
    )
    upg = tc.post(
        "/api/v1/subscriptions/upgrade",
        json={
            "target_plan_code": "GROWTH",
            "confirmed": True,
            "paid_invoice_id": co_g["invoice_id"],
        },
        headers=_hdr(tok_a, c_a),
    )
    assert upg.status_code == 200 and upg.json()["data"]["effective_mode"] == "IMMEDIATE"
    dwn = tc.post(
        "/api/v1/subscriptions/downgrade",
        json={"target_plan_code": "STARTER", "confirmed": True},
        headers=_hdr(tok_a, c_a),
    )
    assert dwn.status_code == 200 and dwn.json()["data"]["data_deleted"] is False

    # 7. Revenue strict separation from Phase 6 customer payments + refund deduction.
    with _db() as db:
        from app.models.tenant import Applicant, Application

        appl = Applicant(tenant_id=c_a, reference_code="AP1", full_name="Cust")
        db.add(appl)
        db.flush()
        appr = Application(
            tenant_id=c_a,
            applicant_id=appl.id,
            application_number="SF-1",
            service_name="Cert",
            amount_paise=999900,
        )
        db.add(appr)
        db.flush()
        db.add(
            PaymentTransaction(
                tenant_id=c_a,
                application_id=appr.id,
                applicant_id=appl.id,
                payment_ref="CUST-9999",
                amount=Decimal("9999.00"),
                method="CASH",
                status="SUCCESS",
                payment_date=date.today(),
                received_by=oa_id,
            )
        )
        sub_pay = (
            db.execute(
                select(SubscriptionPayment)
                .where(SubscriptionPayment.tenant_id == c_a)
                .order_by(SubscriptionPayment.created_at.asc())
            )
            .scalars()
            .first()
        )
        assert sub_pay is not None
        db.add(
            SubscriptionRefund(
                tenant_id=c_a,
                payment_id=sub_pay.id,
                refund_reference="SREF-1",
                amount_inr=Decimal("180.00"),
                reason="Test refund",
                status="COMPLETED",
                processed_by=sa_id,
            )
        )
        db.commit()

    rev = tc.get("/api/v1/platform/revenue", headers=_hdr(sa_tok))
    assert rev.status_code == 200
    rd = rev.json()["data"]
    assert rd["mrr_inr"] == "2000.00"
    assert rd["arr_inr"] == "24000.00"
    # STARTER (1180.00) + GROWTH (2360.00) = 3540.00; MUST NOT include 9999.00 customer pay!
    assert rd["verified_collected_cash_inr"] == "3540.00"
    assert rd["refunds_inr"] == "180.00"
    assert rd["net_collected_cash_inr"] == "3360.00"
    assert rd["trial_conversion_rate_pct"] == 100.0

    # 8. Cross-centre isolation + support ticket internal note privacy.
    assert (
        tc.get(
            f"/api/v1/subscriptions/invoices/{cod['invoice_id']}/pdf", headers=_hdr(tok_b, c_b)
        ).status_code
        == 404
    )
    tk = tc.post(
        "/api/v1/support/tickets",
        json={
            "category": "BILLING",
            "subject": "Need GST help",
            "message": "Please advise",
        },
        headers=_hdr(tok_a, c_a),
    )
    assert tk.status_code == 201
    tid = tk.json()["data"]["id"]
    with _db() as db:
        db.add(
            SupportTicketMessage(
                tenant_id=c_a,
                ticket_id=tid,
                author_user_id=sa_id,
                visibility="INTERNAL",
                body="INTERNAL_OPS_SECRET_NOTE",
            )
        )
        db.commit()
    view = tc.get(f"/api/v1/support/tickets/{tid}", headers=_hdr(tok_a, c_a))
    assert view.status_code == 200 and "INTERNAL_OPS_SECRET_NOTE" not in view.text
    assert tc.get(f"/api/v1/support/tickets/{tid}", headers=_hdr(tok_b, c_b)).status_code == 404

    # Cancellation recorded explicitly.
    canc = tc.post(
        "/api/v1/subscriptions/cancel",
        json={"reason": "Closing branch", "immediate": False},
        headers=_hdr(tok_a, c_a),
    )
    assert canc.status_code == 200 and canc.json()["data"]["cancel_at_period_end"] is True
