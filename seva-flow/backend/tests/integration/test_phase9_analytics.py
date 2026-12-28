"""Phase 9 integration tests: SQL analytics, exact Decimal math, PDF/CSV/XLSX, safety & BI."""

from __future__ import annotations

import io
import zipfile
from collections.abc import Generator
from datetime import UTC, date, datetime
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
from app.models.analytics import ReportAccessAuditLog
from app.models.auth import Role, UserMFA, UserRole
from app.models.finance import PaymentTransaction
from app.services.email_service import EmailDeliveryResult, EmailService
from fastapi.testclient import TestClient
from sqlalchemy import select

PW = "Sev@Flow#2026!Analytics"


def _db():
    return get_database_manager().session_factory()


def _migrate_head(database_url: str) -> None:
    backend_dir = Path(__file__).resolve().parents[2]
    cfg = Config(str(backend_dir / "alembic.ini"))
    cfg.set_main_option("script_location", str(backend_dir / "migrations"))
    cfg.attributes["database_url"] = database_url
    command.upgrade(cfg, "head")


@pytest.fixture()
def p9_client(
    test_settings: Settings, isolated_db_url: str
) -> Generator[tuple[TestClient, Settings], None, None]:
    _migrate_head(isolated_db_url)
    cfg = test_settings.model_copy(
        update={
            "require_mfa_for_super_admin": True,
            "rate_limit_auth_requests": 300,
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


def _hdr(tok: str, cid: str | None = None) -> dict[str, str]:
    h = {"Authorization": f"Bearer {tok}"}
    if cid:
        h["X-Centre-ID"] = cid
    return h


def test_analytics_math_exports_formula_safety_schedules_insights_and_isolation(
    p9_client: tuple[TestClient, Settings],
) -> None:
    tc, settings = p9_client
    sa_id, sa_tok = _reg_login(tc, name="SA", email="sa9@t.in", phone="9300000001")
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

    oa_id, tok_a = _reg_login(tc, name="Owner A", email="oa9@t.in", phone="9300000002")
    _, tok_b = _reg_login(tc, name="Owner B", email="ob9@t.in", phone="9300000003")
    _, tok_emp = _reg_login(tc, name="Emp A", email="ea9@t.in", phone="9300000004")

    c_a = tc.post(
        "/api/v1/centres",
        json={
            "centre_code": "BI-A",
            "centre_name": "Alpha BI Centre",
            "business_email": "bia@t.in",
            "business_phone": "9400000001",
        },
        headers=_hdr(tok_a),
    ).json()["data"]["id"]
    c_b = tc.post(
        "/api/v1/centres",
        json={
            "centre_code": "BI-B",
            "centre_name": "Beta BI Centre",
            "business_email": "bib@t.in",
            "business_phone": "9400000002",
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
            json={"email": "ea9@t.in", "role_code": "EMPLOYEE"},
            headers=_hdr(tok_a),
        )
        tc.post("/api/v1/invitations/accept", json={"token": inv_tokens[-1]}, headers=_hdr(tok_emp))

    # Controlled records: 1 applicant, 2 applications (1 with formula-injection service name!).
    applicant_id = tc.post(
        "/api/v1/applicants",
        json={"full_name": "Meena Devi", "mobile": "9888811111"},
        headers=_hdr(tok_a, c_a),
    ).json()["data"]["id"]
    cat_id = tc.post(
        "/api/v1/service-categories",
        json={"code": "REV", "name": "Revenue"},
        headers=_hdr(tok_a, c_a),
    ).json()["data"]["id"]
    svc_norm = tc.post(
        "/api/v1/services",
        json={
            "category_id": cat_id,
            "code": "INC",
            "name": "Income Certificate",
            "default_fee_paise": 50000,
        },
        headers=_hdr(tok_a, c_a),
    ).json()["data"]["id"]
    svc_evil = tc.post(
        "/api/v1/services",
        json={
            "category_id": cat_id,
            "code": "EVL",
            "name": "=CMD|' /C calc'!A0",
            "default_fee_paise": 30000,
        },
        headers=_hdr(tok_a, c_a),
    ).json()["data"]["id"]

    app1 = tc.post(
        "/api/v1/applications",
        json={"applicant_id": applicant_id, "service_id": svc_norm},
        headers=_hdr(tok_a, c_a),
    ).json()["data"]["id"]
    app2 = tc.post(
        "/api/v1/applications",
        json={"applicant_id": applicant_id, "service_id": svc_evil},
        headers=_hdr(tok_a, c_a),
    ).json()["data"]["id"]

    # Complete app1 (DRAFT -> SUBMITTED -> UNDER_REVIEW -> APPROVED -> COMPLETED).
    tc.post(f"/api/v1/applications/{app1}/submit", headers=_hdr(tok_a, c_a))
    tc.post(f"/api/v1/applications/{app1}/approve", headers=_hdr(tok_a, c_a))
    # Transition manually? Use service endpoint sequence with valid transitions.
    with _db() as db:
        from app.models.tenant import Application

        a1 = db.get(Application, app1)
        a1.status = "COMPLETED"
        a1.completed_at = datetime.now(tz=UTC)
        db.commit()

    # Controlled payments: 500 CASH + 300 UPI = 800 gross, 100 refund => 700 net.
    # Plus 1 FAILED tx that must be excluded!
    p1 = tc.post(
        f"/api/v1/applications/{app1}/payments",
        json={"amount": "500.00", "method": "CASH"},
        headers=_hdr(tok_a, c_a),
    ).json()["data"]["id"]
    tc.post(
        f"/api/v1/applications/{app2}/payments",
        json={"amount": "300.00", "method": "UPI", "transaction_reference": "UTR99"},
        headers=_hdr(tok_a, c_a),
    )
    tc.post(
        f"/api/v1/payments/{p1}/refunds",
        json={"amount": "100.00", "reason": "Partial adjustment"},
        headers=_hdr(tok_a, c_a),
    )
    with _db() as db:
        db.add(
            PaymentTransaction(
                tenant_id=c_a,
                application_id=app1,
                applicant_id=applicant_id,
                payment_ref="PAY-FAIL-9",
                amount=999,
                method="CARD",
                status="FAILED",
                payment_date=date.today(),
                received_by=oa_id,
            )
        )
        db.commit()

    # Approved expense 120.00.
    exp = tc.post(
        f"/api/v1/centres/{c_a}/expenses",
        json={
            "category": "PRINTING",
            "description": "Paper",
            "amount": "120.00",
            "expense_date": str(date.today()),
            "payment_method": "CASH",
        },
        headers=_hdr(tok_a),
    ).json()["data"]["id"]
    dec_r = tc.post(
        f"/api/v1/centres/{c_a}/expenses/{exp}/decision",
        json={"decision": "APPROVED"},
        headers=_hdr(tok_a),
    )
    assert dec_r.status_code == 200, dec_r.text

    # 1. Overview dashboard matches exact manual math & omits profit!
    ov = tc.get(f"/api/v1/centres/{c_a}/analytics/overview?preset=this_month", headers=_hdr(tok_a))
    assert ov.status_code == 200, ov.text
    ovd = ov.json()["data"]
    assert ovd["applications"]["total"] == 2
    assert ovd["applications"]["completed"] == 1
    assert ovd["applications"]["pending"] == 1
    assert ovd["financial"]["period_gross_collection"] == "800.00"
    assert ovd["financial"]["period_refunds"] == "100.00"
    assert ovd["financial"]["period_net_collection"] == "700.00"
    assert ovd["financial"]["period_approved_expenses"] == "120.00"
    assert "profit" not in ovd["financial"]

    # EMPLOYEE overview hides financial block & cannot access /analytics/financial.
    ov_emp = tc.get(f"/api/v1/centres/{c_a}/analytics/overview", headers=_hdr(tok_emp))
    assert ov_emp.status_code == 200 and "financial" not in ov_emp.json()["data"]
    assert (
        tc.get(f"/api/v1/centres/{c_a}/analytics/financial", headers=_hdr(tok_emp)).status_code
        == 403
    )

    # 2. Application analytics math.
    aa = tc.get(f"/api/v1/centres/{c_a}/analytics/applications?preset=today", headers=_hdr(tok_a))
    assert aa.status_code == 200
    assert aa.json()["data"]["total_applications"] == 2
    assert aa.json()["data"]["completion_rate_pct"] == 50.0
    assert aa.json()["data"]["avg_processing_hours"] is not None

    # 3. Financial analytics excludes FAILED (999) and separates methods.
    fa = tc.get(f"/api/v1/centres/{c_a}/analytics/financial?preset=today", headers=_hdr(tok_a))
    assert fa.status_code == 200
    fad = fa.json()["data"]
    assert fad["gross_collection"] == "800.00"
    assert fad["net_collection"] == "700.00"
    assert fad["by_payment_method"]["CASH"] == "500.00"
    assert fad["by_payment_method"]["UPI"] == "300.00"
    assert "CARD" not in fad["by_payment_method"]

    # 4. Service analytics is privacy-safe & detects repeat applicant count = 1.
    sa = tc.get(f"/api/v1/centres/{c_a}/analytics/services?preset=today", headers=_hdr(tok_a))
    assert sa.status_code == 200
    assert sa.json()["data"]["repeat_applicants_count"] == 1
    assert "Meena Devi" not in sa.text

    # 5. Date-range validation.
    assert (
        tc.get(
            f"/api/v1/centres/{c_a}/analytics/overview?date_from=2026-12-20&date_to=2026-12-10",
            headers=_hdr(tok_a),
        ).status_code
        == 422
    )
    assert (
        tc.get(
            f"/api/v1/centres/{c_a}/analytics/overview?date_from=2024-01-01&date_to=2026-12-01",
            headers=_hdr(tok_a),
        ).status_code
        == 422
    )

    # 6. PDF, CSV, and XLSX generation + formula injection neutralization + audit trail.
    rep_pdf = tc.post(
        f"/api/v1/centres/{c_a}/reports/generate",
        json={"report_type": "SERVICE_WISE", "export_format": "PDF", "preset": "today"},
        headers=_hdr(tok_a),
    )
    assert rep_pdf.status_code == 201, rep_pdf.text
    pdf_dl = tc.get(
        f"/api/v1/reports/{rep_pdf.json()['data']['id']}/download", headers=_hdr(tok_a, c_a)
    )
    assert pdf_dl.status_code == 200 and pdf_dl.content.startswith(b"%PDF-")

    rep_csv = tc.post(
        f"/api/v1/centres/{c_a}/reports/generate",
        json={"report_type": "SERVICE_WISE", "export_format": "CSV", "preset": "today"},
        headers=_hdr(tok_a),
    )
    csv_dl = tc.get(
        f"/api/v1/reports/{rep_csv.json()['data']['id']}/download", headers=_hdr(tok_a, c_a)
    )
    assert csv_dl.status_code == 200
    assert "'=CMD|' /C calc'!A0" in csv_dl.text

    rep_xlsx = tc.post(
        f"/api/v1/centres/{c_a}/reports/generate",
        json={"report_type": "SERVICE_WISE", "export_format": "XLSX", "preset": "today"},
        headers=_hdr(tok_a),
    )
    xlsx_dl = tc.get(
        f"/api/v1/reports/{rep_xlsx.json()['data']['id']}/download", headers=_hdr(tok_a, c_a)
    )
    assert xlsx_dl.status_code == 200
    with zipfile.ZipFile(io.BytesIO(xlsx_dl.content)) as zf:
        assert "xl/worksheets/sheet1.xml" in zf.namelist()
        sheet_txt = zf.read("xl/worksheets/sheet1.xml").decode("utf-8")
        assert "'=CMD|" in sheet_txt

    with _db() as db:
        audits = (
            db.execute(select(ReportAccessAuditLog).where(ReportAccessAuditLog.tenant_id == c_a))
            .scalars()
            .all()
        )
        assert len(audits) >= 6

    # 7. Scheduled report deduplication.
    sc1 = tc.post(
        f"/api/v1/centres/{c_a}/reports/schedules",
        json={
            "report_type": "DAILY_COLLECTION",
            "export_format": "CSV",
            "cadence": "DAILY",
            "recipients": ["owner@t.in"],
        },
        headers=_hdr(tok_a),
    )
    assert sc1.status_code == 201
    sc_dup = tc.post(
        f"/api/v1/centres/{c_a}/reports/schedules",
        json={
            "report_type": "DAILY_COLLECTION",
            "export_format": "CSV",
            "cadence": "DAILY",
            "recipients": ["owner@t.in"],
        },
        headers=_hdr(tok_a),
    )
    assert sc_dup.status_code == 409

    # 8. Rule-based business insights reflect real data.
    ins = tc.get(f"/api/v1/centres/{c_a}/business-insights", headers=_hdr(tok_a))
    assert ins.status_code == 200
    codes = {i["insight_code"] for i in ins.json()["data"]}
    assert "PENDING_APPS_INCREASED" in codes
    assert "UPI_COLLECTION_INCREASED" in codes

    # 9. Cross-tenant isolation (Owner B cannot access Centre A analytics/reports/schedules).
    assert (
        tc.get(f"/api/v1/centres/{c_a}/analytics/overview", headers=_hdr(tok_b)).status_code == 403
    )
    assert (
        tc.get(f"/api/v1/centres/{c_a}/analytics/financial", headers=_hdr(tok_b)).status_code == 403
    )
    assert (
        tc.get(f"/api/v1/centres/{c_a}/business-insights", headers=_hdr(tok_b)).status_code == 403
    )
    assert (
        tc.get(
            f"/api/v1/reports/{rep_pdf.json()['data']['id']}/download",
            headers=_hdr(tok_b, c_b),
        ).status_code
        == 404
    )
