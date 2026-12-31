"""Regression tests for SevaFlow production-readiness fixes."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
from collections.abc import Generator
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from app.api.v1.deps import client_ip
from app.core.config import Settings
from app.core.database import get_database_manager
from app.core.exceptions import AppError
from app.main import create_app
from app.models.applications import CentreStorageQuota
from app.models.auth import AuthUser
from app.models.core import SyncRecord, User
from app.models.finance import DailyCashSession
from app.models.saas_billing import CentreSubscription, SubscriptionPlan
from app.models.tenant import Applicant, Application, Centre
from app.models.workforce import (
    CentreEmployee,
    EmployeeAdvance,
    EmployeeAttendance,
    LeaveType,
    PayrollRecord,
)
from app.services import compat_service, finance_service, saas_billing_service, workforce_service
from app.services.pdf_fonts import get_pdf_fonts
from app.services.pdf_service import render_receipt_pdf, render_report_csv, render_report_pdf
from fastapi.testclient import TestClient
from sqlalchemy import case, update
from sqlalchemy.dialects import postgresql
from starlette.requests import Request


def _db():
    return get_database_manager().session_factory()


def _migrate_head(database_url: str) -> None:
    backend_dir = Path(__file__).resolve().parents[2]
    cfg = Config(str(backend_dir / "alembic.ini"))
    cfg.set_main_option("script_location", str(backend_dir / "migrations"))
    cfg.attributes["database_url"] = database_url
    command.upgrade(cfg, "head")


@pytest.fixture()
def pr_env(
    test_settings: Settings, isolated_db_url: str
) -> Generator[tuple[TestClient, Settings], None, None]:
    _migrate_head(isolated_db_url)
    cfg = test_settings.model_copy(
        update={
            "subscription_gateway_provider": "cashfree",
            "subscription_cashfree_webhook_secret": "cf-secret-1234567890",
            "subscription_razorpay_webhook_secret": "rzp-secret-1234567890",
            "trust_proxy_headers": False,
        }
    )
    app = create_app(cfg)
    with TestClient(app, raise_server_exceptions=False) as tc:
        yield tc, cfg


def test_pg_dialect_quota_update_has_no_two_arg_max() -> None:
    stmt = (
        update(CentreStorageQuota)
        .where(CentreStorageQuota.tenant_id == "t1")
        .values(
            used_storage_bytes=case(
                (
                    CentreStorageQuota.used_storage_bytes >= 50,
                    CentreStorageQuota.used_storage_bytes - 50,
                ),
                else_=0,
            ),
            document_count=case(
                (CentreStorageQuota.document_count >= 1, CentreStorageQuota.document_count - 1),
                else_=0,
            ),
        )
    )
    sql = str(stmt.compile(dialect=postgresql.dialect()))
    assert "CASE WHEN" in sql
    assert "max(" not in sql.lower()


def test_tamil_pdf_and_csv_formula_protection() -> None:
    _, _, _, tamil_ok = get_pdf_fonts()
    pdf_rcpt = render_receipt_pdf(
        {
            "receipt_number": "RCP-2026-000001",
            "issued_at": "2026-12-31",
            "status": "ISSUED",
            "centre_name": "தொழிலாளர் நல சேவை",
            "centre_code": "LWS-01",
            "centre_address": "பாலக்கோடு, தர்மபுரி",
            "centre_phone": "9000000000",
            "centre_email": "test@sevaflow.in",
            "applicant_name": "முருகன்",
            "application_number": "SF-2026-000001",
            "service_name": "நலவாரிய பதிவு",
            "payment_ref": "PAY-1",
            "payment_method": "UPI",
            "received_by_name": "Admin",
            "service_charge_amount": "200.00",
            "govt_fee_amount": "100.00",
            "amount_received": "300.00",
            "previous_paid_amount": "200.00",
            "remaining_balance": "0.00",
        }
    )
    assert pdf_rcpt.startswith(b"%PDF-")
    if tamil_ok:
        # ReportLab embeds TTFont subsets under /F2+0 / /F3+0 (> 10 KB vs ~2 KB Helvetica).
        assert b"/F2+0" in pdf_rcpt and len(pdf_rcpt) > 10000

    pdf_rep = render_report_pdf("அறிக்கை", "மையம்", ["பெயர்", "தொகை"], [["கார்த்திக்", "500.00"]])
    assert pdf_rep.startswith(b"%PDF-")

    csv_bytes = render_report_csv(["Name", "Formula"], [["=CMD()", "+SUM(A1:A2)"], ["-1", "@x"]])
    csv_txt = csv_bytes.decode("utf-8")
    assert "'=CMD()" in csv_txt
    assert "'+SUM(A1:A2)" in csv_txt
    assert "'-1" in csv_txt
    assert "'@x" in csv_txt


def test_proxy_header_ignored_unless_trusted(pr_env: tuple[TestClient, Settings]) -> None:
    tc, cfg = pr_env
    scope = {
        "type": "http",
        "method": "GET",
        "path": "/",
        "headers": [
            (b"x-forwarded-for", b"203.0.113.9"),
            (b"x-vercel-forwarded-for", b"198.51.100.5"),
        ],
        "client": ("10.0.0.1", 12345),
        "app": tc.app,
    }
    req = Request(scope)
    assert client_ip(req) == "10.0.0.1"
    tc.app.state.settings = cfg.model_copy(update={"trust_proxy_headers": True})
    assert client_ip(req) == "198.51.100.5"
    tc.app.state.settings = cfg


def test_workforce_leave_overnight_advance_cap_and_bonus_after_paid(
    pr_env: tuple[TestClient, Settings],
) -> None:
    _, cfg = pr_env
    with _db() as db:
        owner = AuthUser(
            full_name="Owner",
            email="ow@pr.in",
            phone="9990000001",
            status="active",
        )
        u1 = AuthUser(
            full_name="E1",
            email="e1@pr.in",
            phone="9990000002",
            status="active",
        )
        u2 = AuthUser(
            full_name="E2",
            email="e2@pr.in",
            phone="9990000003",
            status="active",
        )
        db.add_all([owner, u1, u2])
        db.flush()
        c = Centre(
            centre_code="PR-01",
            centre_name="PR Centre",
            owner_user_id=owner.id,
            business_email="c@pr.in",
            business_phone="9990000009",
            status="active",
            verification_status="verified",
        )
        db.add(c)
        db.flush()
        e1 = CentreEmployee(
            tenant_id=c.id,
            user_id=u1.id,
            employee_code="EMP-01",
            full_name="Emp One",
            joining_date=date(2026, 1, 1),
            basic_salary=Decimal("1000.00"),
        )
        e2 = CentreEmployee(
            tenant_id=c.id,
            user_id=u2.id,
            employee_code="EMP-02",
            full_name="Emp Two",
            joining_date=date(2026, 1, 1),
            basic_salary=Decimal("5000.00"),
        )
        lt = LeaveType(
            tenant_id=c.id,
            code="CASUAL_LEAVE",
            name="Casual",
            annual_quota_days=Decimal("2.0"),
            is_paid=True,
        )
        db.add_all([e1, e2, lt])
        db.commit()

        # 1. Employee cannot apply leave for another employee (403).
        with pytest.raises(AppError) as exc:
            workforce_service.apply_leave_request(
                db,
                tenant_id=c.id,
                actor_user_id=u1.id,
                actor_role="EMPLOYEE",
                employee_id=e2.id,
                leave_type_id=lt.id,
                start_date=date(2026, 12, 10),
                end_date=date(2026, 12, 10),
                reason="Impersonate",
            )
        assert exc.value.status_code == 403

        # 2. Leave quota enforced (3 days > 2 days quota -> 409).
        with pytest.raises(AppError) as exc:
            workforce_service.apply_leave_request(
                db,
                tenant_id=c.id,
                actor_user_id=u1.id,
                actor_role="EMPLOYEE",
                employee_id=e1.id,
                leave_type_id=lt.id,
                start_date=date(2026, 12, 10),
                end_date=date(2026, 12, 12),
                reason="Too many days",
            )
        assert exc.value.status_code == 409

        # 3. Valid leave request, self-approval blocked for non-owner (403).
        lr = workforce_service.apply_leave_request(
            db,
            tenant_id=c.id,
            actor_user_id=u1.id,
            actor_role="EMPLOYEE",
            employee_id=e1.id,
            leave_type_id=lt.id,
            start_date=date(2026, 12, 10),
            end_date=date(2026, 12, 10),
            reason="Valid",
        )
        with pytest.raises(AppError) as exc:
            workforce_service.decide_leave_request(
                db,
                tenant_id=c.id,
                leave_id=lr.id,
                actor_user_id=u1.id,
                actor_role="CENTRE_MANAGER",
                approve=True,
                decision_reason="self",
            )
        assert exc.value.status_code == 403

        # 4. Future check-in date rejected (422).
        tomorrow = date.today() + timedelta(days=5)
        with pytest.raises(AppError) as exc:
            workforce_service.check_in(
                db,
                tenant_id=c.id,
                actor_user_id=u1.id,
                actor_role="EMPLOYEE",
                employee_id=e1.id,
                attendance_date=tomorrow,
                notes="",
            )
        assert exc.value.status_code == 422

        # 5. Overnight shift checkout finds yesterday's open check-in!
        yday = workforce_service._centre_local_date("Asia/Kolkata") - timedelta(days=1)
        open_ci = EmployeeAttendance(
            tenant_id=c.id,
            employee_id=e1.id,
            attendance_date=yday,
            check_in_at=datetime.now(tz=UTC) - timedelta(hours=8),
            status="PRESENT",
            marked_by=u1.id,
        )
        db.add(open_ci)
        db.commit()
        out_att = workforce_service.check_out(
            db,
            tenant_id=c.id,
            actor_user_id=u1.id,
            actor_role="EMPLOYEE",
            employee_id=e1.id,
            attendance_date=None,
        )
        assert out_att.id == open_ci.id and out_att.check_out_at is not None

        # 6. Advance recovery capped at available salary (basic=1000, advance monthly=1500 -> 1000).
        adv = EmployeeAdvance(
            tenant_id=c.id,
            employee_id=e1.id,
            amount=Decimal("2000.00"),
            recovered_amount=Decimal("0.00"),
            advance_date=date(2026, 11, 1),
            monthly_recovery_amount=Decimal("1500.00"),
            status="APPROVED",
            reason="Emergency",
        )
        db.add(adv)
        db.commit()
        pay = workforce_service.generate_payroll(
            db,
            settings=cfg,
            tenant_id=c.id,
            actor_user_id=owner.id,
            payroll_month="2026-12",
            employee_id=e1.id,
        )
        assert pay["advance_recovery"] == "1000.00"
        assert pay["net_salary"] == "0.00"
        db.refresh(adv)
        assert adv.recovered_amount == Decimal("1000.00")
        assert adv.status == "APPROVED"

        # 7. Bonus added after PAID payroll re-opens status to PARTIALLY_PAID;
        # deduction below paid amount is blocked.
        pr2 = PayrollRecord(
            tenant_id=c.id,
            employee_id=e2.id,
            payroll_month="2026-12",
            basic_salary=Decimal("5000.00"),
            gross_salary=Decimal("5000.00"),
            total_deductions=Decimal("0.00"),
            net_salary=Decimal("5000.00"),
            paid_amount=Decimal("5000.00"),
            status="PAID",
            is_locked=True,
            created_by=owner.id,
        )
        db.add(pr2)
        db.commit()
        with pytest.raises(AppError) as exc:
            workforce_service.adjust_payroll(
                db,
                tenant_id=c.id,
                payroll_id=pr2.id,
                actor_user_id=owner.id,
                adjustment_type="DEDUCTION",
                amount=Decimal("100.00"),
                reason="Too low",
            )
        assert exc.value.status_code == 409
        adj_pr = workforce_service.adjust_payroll(
            db,
            tenant_id=c.id,
            payroll_id=pr2.id,
            actor_user_id=owner.id,
            adjustment_type="ADDITION",
            amount=Decimal("500.00"),
            reason="Festival bonus",
        )
        assert adj_pr.status == "PARTIALLY_PAID" and adj_pr.net_salary == Decimal("5500.00")


def test_finance_refund_filter_and_expense_reversal(pr_env: tuple[TestClient, Settings]) -> None:
    with _db() as db:
        owner = AuthUser(
            full_name="FO",
            email="fo@pr.in",
            phone="9980000001",
            status="active",
        )
        db.add(owner)
        db.flush()
        c = Centre(
            centre_code="FN-01",
            centre_name="FN Centre",
            owner_user_id=owner.id,
            business_email="fn@pr.in",
            business_phone="9980000002",
            status="active",
            verification_status="verified",
        )
        db.add(c)
        db.flush()
        today = finance_service._ist_today()
        finance_service.open_cash_session(
            db,
            tenant_id=c.id,
            actor=owner,
            session_date=today,
            opening_cash=Decimal("1000.00"),
            ip_address="127.0.0.1",
            request_id="r1",
        )
        exp = finance_service.create_expense(
            db,
            tenant_id=c.id,
            actor=owner,
            payload={
                "category": "PRINTING",
                "description": "Paper",
                "amount": Decimal("200.00"),
                "expense_date": today,
                "payment_method": "CASH",
            },
            ip_address="127.0.0.1",
            request_id="r2",
        )
        finance_service.decide_expense(
            db,
            tenant_id=c.id,
            expense_id=exp.id,
            actor=owner,
            decision="APPROVED",
            reason="",
            ip_address="127.0.0.1",
            request_id="r3",
        )
        sess = db.query(DailyCashSession).filter_by(tenant_id=c.id, session_date=today).one()
        assert sess.expected_closing_cash == Decimal("800.00")
        finance_service.decide_expense(
            db,
            tenant_id=c.id,
            expense_id=exp.id,
            actor=owner,
            decision="REVERSED",
            reason="Entered twice",
            ip_address="127.0.0.1",
            request_id="r4",
        )
        db.refresh(sess)
        assert sess.expected_closing_cash == Decimal("1000.00")

        # Refund method filter excludes UPI refund when querying CASH!
        appl = Applicant(tenant_id=c.id, reference_code="FA1", full_name="Cust")
        db.add(appl)
        db.flush()
        app_row = Application(
            tenant_id=c.id,
            applicant_id=appl.id,
            application_number="SF-FN-1",
            service_name="Svc",
            amount_paise=50000,
        )
        db.add(app_row)
        db.commit()
        pay, _ = finance_service.record_application_payment(
            db,
            tenant_id=c.id,
            application_id=app_row.id,
            actor=owner,
            amount=Decimal("500.00"),
            service_charge_amount=None,
            govt_fee_amount=None,
            method="UPI",
            payment_date=today,
            transaction_reference="UTR1",
            notes="",
            idempotency_key="fn-p1",
            ip_address="127.0.0.1",
            request_id="r5",
        )
        finance_service.create_and_complete_manual_refund(
            db,
            tenant_id=c.id,
            payment_id=pay["id"],
            actor=owner,
            amount=Decimal("100.00"),
            reason="Part refund",
            idempotency_key="fn-r1",
            ip_address="127.0.0.1",
            request_id="r6",
        )
        cash_sum = finance_service.compute_financial_summary(
            db, tenant_id=c.id, date_from=today, date_to=today, method_filter="CASH"
        )
        upi_sum = finance_service.compute_financial_summary(
            db, tenant_id=c.id, date_from=today, date_to=today, method_filter="UPI"
        )
        old_sum = finance_service.compute_financial_summary(
            db,
            tenant_id=c.id,
            date_from=today - timedelta(days=30),
            date_to=today - timedelta(days=10),
        )
        assert cash_sum["total_refunds"] == "0.00"
        assert upi_sum["total_refunds"] == "100.00"
        assert old_sum["total_refunds"] == "0.00"


def test_duplicate_employee_names_in_leaderboard_and_cashfree_webhook(
    pr_env: tuple[TestClient, Settings],
) -> None:
    _, cfg = pr_env
    with _db() as db:
        u1 = User(
            id="u-dup-1",
            username="kumar1",
            name="Kumar",
            role="employee",
            pass_hash="x",
            active=1,
            created_at="2026-12-30T00:00:00Z",
        )
        u2 = User(
            id="u-dup-2",
            username="kumar2",
            name="Kumar",
            role="employee",
            pass_hash="x",
            active=1,
            created_at="2026-12-30T00:00:00Z",
        )
        today_iso = datetime.now(tz=UTC).isoformat().replace("+00:00", "Z")
        db.add_all(
            [
                u1,
                u2,
                SyncRecord(
                    coll="applications",
                    id="a-k1",
                    version=1,
                    deleted=0,
                    data=json.dumps(
                        {"id": "a-k1", "createdById": "u-dup-1", "createdAt": today_iso}
                    ),
                ),
                SyncRecord(
                    coll="applications",
                    id="a-k2",
                    version=2,
                    deleted=0,
                    data=json.dumps(
                        {"id": "a-k2", "createdById": "u-dup-1", "createdAt": today_iso}
                    ),
                ),
                SyncRecord(
                    coll="applications",
                    id="a-k3",
                    version=3,
                    deleted=0,
                    data=json.dumps(
                        {"id": "a-k3", "createdById": "u-dup-2", "createdAt": today_iso}
                    ),
                ),
            ]
        )
        db.commit()
        lb = compat_service.compute_leaderboard(db)
        kumars = [e for e in lb["employees"] if e["name"] == "Kumar"]
        assert len(kumars) == 2
        assert sorted(e["forms"] for e in kumars) == [1, 2]

        # Cashfree timestamped base64 webhook signature accepted & Razorpay entity supported.
        plan = SubscriptionPlan(
            code="CF_TEST",
            name="CF",
            monthly_price_inr=Decimal("100.00"),
            annual_price_inr=Decimal("1000.00"),
            tax_rate_pct=Decimal("0.00"),
            is_active=True,
        )
        owner = AuthUser(
            full_name="CO",
            email="co@pr.in",
            phone="9970000001",
            status="active",
        )
        db.add_all([plan, owner])
        db.flush()
        c = Centre(
            centre_code="CF-01",
            centre_name="CF Centre",
            owner_user_id=owner.id,
            business_email="cf@pr.in",
            business_phone="9970000002",
            status="active",
            verification_status="verified",
        )
        db.add(c)
        db.commit()
        co = saas_billing_service.create_checkout(
            db,
            settings=cfg,
            tenant_id=c.id,
            actor_user_id=owner.id,
            plan_code="CF_TEST",
            billing_cycle="MONTHLY",
        )
        raw = json.dumps(
            {
                "event_id": "cf-evt-1",
                "provider_order_id": co["provider_order_id"],
                "provider_payment_id": "cf_pay_1",
                "amount_inr": "100.00",
                "status": "PAID",
            }
        ).encode("utf-8")
        ts = "1735600000"
        cf_sig = base64.b64encode(
            hmac.new(
                cfg.subscription_cashfree_webhook_secret.encode("utf-8"),
                ts.encode("utf-8") + raw,
                hashlib.sha256,
            ).digest()
        ).decode("ascii")
        res = saas_billing_service.process_subscription_webhook(
            db, settings=cfg, provider="cashfree", raw_body=raw, signature=cf_sig, timestamp=ts
        )
        assert res["outcome"] == "ACTIVATED"
        sub = db.query(CentreSubscription).filter_by(tenant_id=c.id).one()
        assert sub.status == "ACTIVE"


def test_worker_tick_and_consolidation_script(
    pr_env: tuple[TestClient, Settings], tmp_path: Path
) -> None:
    import sqlite3
    import sys

    from app.core.database import DatabaseManager
    from app.models.analytics import ReportGenerationJob, ScheduledReport
    from app.models.applications import DocumentJob
    from app.models.core import MetaEntry, SyncRecord, User
    from app.models.notifications import NotificationJob
    from app.models.saas_billing import CentreSubscription, SubscriptionHistory, SubscriptionPlan
    from app.worker import run_worker_tick
    from sqlalchemy import select

    backend_dir = Path(__file__).resolve().parents[2]
    if str(backend_dir) not in sys.path:
        sys.path.insert(0, str(backend_dir))
    from scripts.consolidate_web_to_pg import run_consolidation

    _, cfg = pr_env
    dm = DatabaseManager(cfg)
    dm.init()
    now = datetime.now(tz=UTC)
    try:
        with dm.transaction() as db:
            owner = AuthUser(
                full_name="Worker Owner",
                email="worker@pr.in",
                phone="9970000001",
                status="active",
            )
            db.add(owner)
            db.flush()
            c = Centre(
                centre_code="WK-01",
                centre_name="Worker Centre",
                owner_user_id=owner.id,
                business_email="wk@pr.in",
                business_phone="9970000002",
                status="active",
                verification_status="verified",
            )
            db.add(c)
            db.flush()
            plan = SubscriptionPlan(
                code="WK_STARTER",
                name="Worker Starter",
                monthly_price_inr=Decimal("500.00"),
                annual_price_inr=Decimal("5000.00"),
                is_active=True,
            )
            db.add(plan)
            db.flush()
            sub = CentreSubscription(
                tenant_id=c.id,
                plan_id=plan.id,
                billing_cycle="MONTHLY",
                status="TRIAL",
                is_current=True,
                trial_start_at=now - timedelta(days=15),
                trial_end_at=now - timedelta(minutes=5),
                current_period_start=now - timedelta(days=15),
                current_period_end=now - timedelta(minutes=5),
            )
            db.add(
                DocumentJob(
                    tenant_id=c.id,
                    document_id=None,
                    job_type="SCAN_DOCUMENT",
                    status="PENDING",
                    idempotency_key="wk-doc-1",
                )
            )
            db.add(
                NotificationJob(
                    tenant_id=c.id,
                    event_type="APP_CREATED",
                    channel="IN_APP",
                    recipient_type="USER",
                    recipient_user_id=owner.id,
                    language="en",
                    rendered_subject="Test",
                    rendered_body="Hello",
                    idempotency_key="wk-notif-1",
                    status="QUEUED",
                    next_run_at=now - timedelta(seconds=10),
                )
            )
            sched = ScheduledReport(
                tenant_id=c.id,
                report_type="SERVICE_WISE",
                export_format="CSV",
                cadence="WEEKLY",
                recipients_json="[]",
                is_active=True,
                next_run_at=now - timedelta(seconds=10),
                created_by=owner.id,
            )
            db.add_all([sub, sched])
            db.flush()
            c_id = c.id
            sub_id = sub.id
            sched_id = sched.id

        summary = run_worker_tick(dm, cfg)
        assert summary["errors"] == []
        assert summary["documents"]["processed"] == 1
        assert summary["notifications"]["processed"] == 1
        assert summary["notifications"]["sent"] == 1
        assert summary["scheduled_reports"]["completed"] == 1
        assert summary["expired_trials"] == 1

        with dm.session_factory() as db:
            refreshed_sub = db.get(CentreSubscription, sub_id)
            assert refreshed_sub is not None and refreshed_sub.status == "EXPIRED"
            hist = (
                db.execute(
                    select(SubscriptionHistory).where(SubscriptionHistory.subscription_id == sub_id)
                )
                .scalars()
                .all()
            )
            assert len(hist) == 1 and hist[0].event_type == "TRIAL_EXPIRED"
            rj = (
                db.execute(
                    select(ReportGenerationJob).where(ReportGenerationJob.schedule_id == sched_id)
                )
                .scalars()
                .first()
            )
            assert rj is not None and rj.status == "COMPLETED" and rj.report_id is not None
            assert db.get(ScheduledReport, sched_id).next_run_at.replace(tzinfo=UTC) > now
            assert (
                db.execute(select(DocumentJob).where(DocumentJob.tenant_id == c_id))
                .scalar_one()
                .status
                == "COMPLETED"
            )
    finally:
        dm.dispose()

    # Consolidation script dry-run vs apply parity
    src_db = tmp_path / "express_src.db"
    conn = sqlite3.connect(src_db)
    conn.execute(
        "CREATE TABLE users (id TEXT PRIMARY KEY, username TEXT, name TEXT, role TEXT, "
        "pass_hash TEXT, aadhaar TEXT, mobile TEXT, dob TEXT, gender TEXT, address TEXT, "
        "photo TEXT, signature TEXT, details TEXT, active INTEGER, created_by TEXT, "
        "created_at TEXT, last_login TEXT)"
    )
    conn.execute(
        "CREATE TABLE records (coll TEXT, id TEXT, data TEXT, version INTEGER, deleted INTEGER, "
        "updated_by TEXT, updated_at TEXT, PRIMARY KEY (coll, id))"
    )
    conn.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)")
    conn.execute(
        "INSERT INTO users VALUES ('u-cons-1','consuser','Cons User','employee','scrypt$x$y',"
        "NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,1,NULL,'2026-12-30T00:00:00Z',NULL)"
    )
    conn.execute(
        "INSERT INTO records VALUES ('customers','c-cons-1','{\"id\":\"c-cons-1\"}',"
        "7,0,'Cons','2026-12-30T00:00:00Z')"
    )
    conn.execute("INSERT INTO meta VALUES ('version','7')")
    conn.commit()
    conn.close()

    dry = run_consolidation(
        source_url=f"sqlite:///{src_db.as_posix()}",
        target_url=cfg.sqlalchemy_database_url,
        apply=False,
    )
    assert dry["mode"] == "DRY_RUN" and dry["users"]["to_insert"] == 1
    with _db() as db:
        assert db.get(User, "u-cons-1") is None

    applied = run_consolidation(
        source_url=f"sqlite:///{src_db.as_posix()}",
        target_url=cfg.sqlalchemy_database_url,
        apply=True,
    )
    assert applied["mode"] == "APPLY" and applied["records"]["to_insert"] == 1
    with _db() as db:
        assert db.get(User, "u-cons-1") is not None
        assert db.get(SyncRecord, ("customers", "c-cons-1")) is not None
        assert db.get(MetaEntry, "version") is not None


def test_dockerfile_hardening_and_env_example() -> None:
    backend_dir = Path(__file__).resolve().parents[2]
    dockerfile = (backend_dir / "Dockerfile").read_text(encoding="utf-8")
    assert "fonts-noto-core" in dockerfile
    assert "--forwarded-allow-ips" in dockerfile
    assert "FORWARDED_ALLOW_IPS" in dockerfile

    env_ex = (backend_dir / ".env.example").read_text(encoding="utf-8")
    assert "TRUST_PROXY_HEADERS=" in env_ex
    assert "FORWARDED_ALLOW_IPS=" in env_ex
    assert "PDF_TAMIL_FONT_PATH=" in env_ex
    assert "WORKER_POLL_INTERVAL_SECONDS=" in env_ex

    # Ensure FastAPI _mount_frontend locates moved server/pages/index.html
    from app.main import _mount_frontend
    from fastapi import FastAPI

    frontend_pub = backend_dir.parents[1] / "sevaflow" / "web" / "public"
    assert not (frontend_pub / "index.html").exists()
    shell = frontend_pub.parent / "server" / "pages" / "index.html"
    assert shell.is_file()
    assert "unsafe-inline" not in shell.read_text(encoding="utf-8")
    tmp_app = FastAPI()
    _mount_frontend(tmp_app, frontend_pub)
