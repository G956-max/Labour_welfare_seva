"""Phase 7 integration tests: in-app inbox, consents, Tamil templates, retries & webhooks."""

from __future__ import annotations

import hashlib
import hmac
import json
import time
import uuid
from collections.abc import Generator
from datetime import UTC, datetime, timedelta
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
from app.models.notifications import (
    CentreNotificationQuota,
    Notification,
    NotificationDelivery,
    NotificationTemplate,
)
from app.services.email_service import EmailDeliveryResult, EmailService
from app.services.notification_providers import ProviderResult
from app.services.notification_service import (
    NotificationDispatcher,
    NotificationQueue,
    NotificationService,
)
from app.utils.redaction import redact_value
from fastapi.testclient import TestClient
from sqlalchemy import select

PW = "Sev@Flow#2026!Notify"


def _db():
    return get_database_manager().session_factory()


def _migrate_head(database_url: str) -> None:
    backend_dir = Path(__file__).resolve().parents[2]
    cfg = Config(str(backend_dir / "alembic.ini"))
    cfg.set_main_option("script_location", str(backend_dir / "migrations"))
    cfg.attributes["database_url"] = database_url
    command.upgrade(cfg, "head")


@pytest.fixture()
def notif_client(
    test_settings: Settings, isolated_db_url: str
) -> Generator[tuple[TestClient, Settings], None, None]:
    _migrate_head(isolated_db_url)
    cfg = test_settings.model_copy(
        update={
            "require_mfa_for_super_admin": True,
            "email_provider": "disabled",
            "sms_provider": "disabled",
            "whatsapp_provider": "disabled",
            "sms_webhook_secret": "sms-wh-secret-test",
            "email_webhook_secret": "email-wh-secret-test",
            "whatsapp_app_secret": "wa-app-secret-test",
            "whatsapp_webhook_verify_token": "wa-verify-tok-test",
            "sms_unit_cost_inr": "0.2500",
            "notification_max_retries": 2,
            "notification_retry_base_seconds": 1,
            "centre_default_monthly_notification_quota": 100,
            "notification_rate_limit_per_minute": 100,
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
        r = tc.post(
            "/api/v1/auth/register",
            json={
                "full_name": name,
                "email": email,
                "phone": phone,
                "password": PW,
                "password_confirmation": PW,
            },
        )
        assert r.status_code == 202, r.text
    vr = tc.post("/api/v1/auth/verify-email", json={"token": cap["t"]})
    assert vr.status_code == 200, vr.text
    lr = tc.post("/api/v1/auth/login", json={"email": email, "password": PW})
    assert lr.status_code == 200, lr.text
    d = lr.json()["data"]
    return d["user"]["id"], d["access_token"]


def _hdr(tok: str, cid: str | None = None, **extra: str) -> dict[str, str]:
    h = {"Authorization": f"Bearer {tok}", **extra}
    if cid:
        h["X-Centre-ID"] = cid
    return h


def _setup_centres(tc: TestClient, settings: Settings) -> dict[str, str]:
    sa_id, sa_tok = _reg_login(tc, name="SA", email="sa7@t.in", phone="9700000001")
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

    oa_id, tok_a = _reg_login(tc, name="Owner A", email="oa7@t.in", phone="9700000002")
    ob_id, tok_b = _reg_login(tc, name="Owner B", email="ob7@t.in", phone="9700000003")

    c_a = tc.post(
        "/api/v1/centres",
        json={
            "centre_code": "NOTIF-A",
            "centre_name": "Alpha Seva Centre",
            "business_email": "notifa@t.in",
            "business_phone": "9800000001",
            "address": "12 Anna Salai, Chennai",
        },
        headers=_hdr(tok_a),
    ).json()["data"]["id"]
    c_b = tc.post(
        "/api/v1/centres",
        json={
            "centre_code": "NOTIF-B",
            "centre_name": "Beta Seva Centre",
            "business_email": "notifb@t.in",
            "business_phone": "9800000002",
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
    return {"oa_id": oa_id, "tok_a": tok_a, "ob_id": ob_id, "tok_b": tok_b, "c_a": c_a, "c_b": c_b}


def _setup_app_and_applicant(
    tc: TestClient, tok: str, cid: str, phone: str = "9123456789"
) -> tuple[str, str]:
    ar = tc.post(
        "/api/v1/applicants",
        json={"full_name": "Arun Kumar", "mobile": phone, "email": "arun@customer.example"},
        headers=_hdr(tok, cid),
    )
    assert ar.status_code == 201, ar.text
    applicant_id = ar.json()["data"]["id"]

    cat = tc.post(
        "/api/v1/service-categories",
        json={"code": f"REV_{uuid.uuid4().hex[:4]}", "name": "Revenue"},
        headers=_hdr(tok, cid),
    )
    assert cat.status_code == 201, cat.text
    svc = tc.post(
        "/api/v1/services",
        json={
            "category_id": cat.json()["data"]["id"],
            "code": f"INC_{uuid.uuid4().hex[:4]}",
            "name": "Income Certificate",
            "default_fee_paise": 50000,
        },
        headers=_hdr(tok, cid),
    )
    assert svc.status_code == 201, svc.text
    apr = tc.post(
        "/api/v1/applications",
        json={"applicant_id": applicant_id, "service_id": svc.json()["data"]["id"]},
        headers=_hdr(tok, cid),
    )
    assert apr.status_code == 201, apr.text
    return applicant_id, apr.json()["data"]["id"]


def _sign(secret: str, body: bytes) -> str:
    return hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()


def test_in_app_events_isolation_privacy_payments_and_templates(
    notif_client: tuple[TestClient, Settings],
) -> None:
    tc, settings = notif_client
    env = _setup_centres(tc, settings)
    tok_a, c_a = env["tok_a"], env["c_a"]
    tok_b, c_b = env["tok_b"], env["c_b"]
    applicant_a, app_a = _setup_app_and_applicant(tc, tok_a, c_a)

    # 1. Internal staff note must NEVER leak into notification text.
    note_r = tc.post(
        f"/api/v1/applications/{app_a}/notes",
        json={"visibility": "INTERNAL", "content": "SECRET_INTERNAL_REVIEW_COMMENT_991"},
        headers=_hdr(tok_a, c_a),
    )
    assert note_r.status_code == 201, note_r.text

    # Submit triggers APPLICATION_SUBMITTED + APPLICATION_RECEIVED in-app notices.
    sub_r = tc.post(f"/api/v1/applications/{app_a}/submit", headers=_hdr(tok_a, c_a))
    assert sub_r.status_code == 200, sub_r.text

    inbox = tc.get("/api/v1/notifications", headers=_hdr(tok_a, c_a))
    assert inbox.status_code == 200, inbox.text
    items = inbox.json()["data"]["items"]
    assert len(items) >= 2
    assert all("SECRET_INTERNAL_REVIEW_COMMENT_991" not in i["body"] for i in items)

    unread = tc.get("/api/v1/notifications/unread-count", headers=_hdr(tok_a, c_a))
    assert unread.json()["data"]["unread_count"] >= 2

    # Mark one read, then mark all read.
    nid = items[0]["id"]
    mr = tc.patch(f"/api/v1/notifications/{nid}/read", headers=_hdr(tok_a, c_a))
    assert mr.status_code == 200 and mr.json()["data"]["is_read"] is True
    ma = tc.post("/api/v1/notifications/mark-all-read", headers=_hdr(tok_a, c_a))
    assert ma.status_code == 200
    assert (
        tc.get("/api/v1/notifications/unread-count", headers=_hdr(tok_a, c_a)).json()["data"][
            "unread_count"
        ]
        == 0
    )

    # 2. Preferences: security category cannot be disabled.
    pr = tc.put(
        "/api/v1/notification-preferences",
        json={"language": "ta", "sms_enabled": True},
        headers=_hdr(tok_a, c_a),
    )
    assert pr.status_code == 200
    assert pr.json()["data"]["language"] == "ta"
    assert pr.json()["data"]["category_security"] is True

    # 3. Payment & refund triggers verify committed DB state.
    pay1 = tc.post(
        f"/api/v1/applications/{app_a}/payments",
        json={"amount": "200.00", "method": "CASH"},
        headers=_hdr(tok_a, c_a),
    )
    assert pay1.status_code == 201, pay1.text
    rem = tc.post(
        f"/api/v1/centres/{c_a}/applications/{app_a}/remind-balance",
        headers=_hdr(tok_a),
    )
    assert rem.status_code == 200, rem.text
    assert rem.json()["data"]["remaining_balance_inr"] == "300.00"

    pay2 = tc.post(
        f"/api/v1/applications/{app_a}/payments",
        json={"amount": "300.00", "method": "UPI", "transaction_reference": "UTR123"},
        headers=_hdr(tok_a, c_a),
    )
    assert pay2.status_code == 201, pay2.text
    rem_zero = tc.post(
        f"/api/v1/centres/{c_a}/applications/{app_a}/remind-balance",
        headers=_hdr(tok_a),
    )
    assert rem_zero.status_code == 409

    # Confirm PAYMENT_RECEIVED and RECEIPT_GENERATED appeared in Tamil after pref switch.
    inbox_after = tc.get("/api/v1/notifications?category=PAYMENT", headers=_hdr(tok_a, c_a))
    evts = {i["event_type"] for i in inbox_after.json()["data"]["items"]}
    assert "PARTIAL_PAYMENT_RECEIVED" in evts
    assert "PAYMENT_RECEIVED" in evts
    assert "RECEIPT_GENERATED" in evts
    assert any("ரசீது" in i["body"] for i in inbox_after.json()["data"]["items"])

    # Unpaid PENDING transaction in DB must NOT emit PAYMENT_RECEIVED.
    with _db() as db:
        fake_tx = PaymentTransaction(
            tenant_id=c_a,
            application_id=app_a,
            applicant_id=applicant_a,
            payment_ref="PAY-PEND-1",
            amount=100,
            method="UPI",
            status="PENDING",
            payment_date=datetime.now(tz=UTC).date(),
            received_by=db.execute(select(Notification.user_id)).scalars().first(),
        )
        db.add(fake_tx)
        db.commit()
        emitted = NotificationService().emit_payment_event(
            db,
            settings=settings,
            tenant_id=c_a,
            payment_id=fake_tx.id,
            event_type="PAYMENT_RECEIVED",
        )
        assert emitted == []

    # 4. Template safety, Tamil Unicode, locked template & platform default isolation.
    bad_xss = tc.post(
        f"/api/v1/centres/{c_a}/notification-templates",
        json={
            "template_name": "XSS",
            "event_type": "APPLICATION_APPROVED",
            "channel": "EMAIL",
            "language": "en",
            "body": "Hello <script>alert(1)</script> {applicant_name}",
        },
        headers=_hdr(tok_a),
    )
    assert bad_xss.status_code == 422

    bad_var = tc.post(
        f"/api/v1/centres/{c_a}/notification-templates",
        json={
            "template_name": "BadVar",
            "event_type": "APPLICATION_APPROVED",
            "channel": "EMAIL",
            "language": "en",
            "body": "Hello {aadhaar_number}",
        },
        headers=_hdr(tok_a),
    )
    assert bad_var.status_code == 422

    locked_tpl = tc.post(
        f"/api/v1/centres/{c_a}/notification-templates",
        json={
            "template_name": "WA Tamil Approved",
            "event_type": "APPLICATION_APPROVED",
            "channel": "WHATSAPP",
            "language": "ta",
            "body": "வணக்கம் {applicant_name}, விண்ணப்பம் {application_number} அங்கீகரிக்கப்பட்டது.",
            "provider_template_id": "app_approved_ta",
            "provider_template_locked": True,
        },
        headers=_hdr(tok_a),
    )
    assert locked_tpl.status_code == 201, locked_tpl.text
    tid = locked_tpl.json()["data"]["id"]
    lock_edit = tc.patch(
        f"/api/v1/centres/{c_a}/notification-templates/{tid}",
        json={"body": "Tampered text"},
        headers=_hdr(tok_a),
    )
    assert lock_edit.status_code == 409

    with _db() as db:
        plat_tpl = NotificationTemplate(
            tenant_id=None,
            template_name="Global Default",
            event_type="WELCOME",
            channel="EMAIL",
            language="en",
            subject="Welcome",
            body="Welcome {recipient_name}",
        )
        db.add(plat_tpl)
        db.commit()
        plat_id = plat_tpl.id
    assert (
        tc.patch(
            f"/api/v1/centres/{c_a}/notification-templates/{plat_id}",
            json={"body": "Override"},
            headers=_hdr(tok_a),
        ).status_code
        == 404
    )

    # 5. Cross-tenant isolation: Owner B cannot access Centre A inbox, templates, or usage.
    assert (
        tc.get(f"/api/v1/centres/{c_a}/notification-deliveries", headers=_hdr(tok_b)).status_code
        == 403
    )
    assert (
        tc.get(f"/api/v1/centres/{c_a}/notification-usage", headers=_hdr(tok_b)).status_code == 403
    )
    assert (
        tc.patch(f"/api/v1/notifications/{nid}/read", headers=_hdr(tok_b, c_b)).status_code == 404
    )
    assert (
        tc.patch(
            f"/api/v1/centres/{c_b}/notification-templates/{tid}",
            json={"is_active": False},
            headers=_hdr(tok_b),
        ).status_code
        == 404
    )

    # 6. Redaction check.
    scrubbed = redact_value(
        {
            "whatsapp_access_token": "EAAG123",
            "sms_api_key": "KEY123",
            "webhook_secret": "WHSEC",
            "message_body": "private text",
        }
    )
    assert all(v == "[REDACTED]" for v in scrubbed.values())


def test_consent_retries_dead_letter_webhooks_quota_and_rate_limit(
    notif_client: tuple[TestClient, Settings],
) -> None:
    tc, settings = notif_client
    env = _setup_centres(tc, settings)
    tok_c, c_c = env["tok_a"], env["c_a"]
    applicant_c, _ = _setup_app_and_applicant(tc, tok_c, c_c, phone="9888877777")

    dbm = get_database_manager()
    queue = NotificationQueue()
    disp = NotificationDispatcher()

    # 1. WhatsApp without opt-in consent MUST be suppressed.
    with dbm.session_factory() as db:
        job, reason = queue.enqueue(
            db,
            settings=settings,
            tenant_id=c_c,
            event_type="APPLICATION_APPROVED",
            channel="WHATSAPP",
            recipient_type="APPLICANT",
            recipient_id=applicant_c,
            destination_masked="***7777",
            language="ta",
            variables={"applicant_name": "Arun", "application_number": "SF-1", "centre_name": "G"},
            idempotency_key="wa-no-consent",
        )
        assert job is None and reason == "MISSING_OPT_IN"
        db.commit()

    # 2. Record opt-in consent with timestamps.
    cr = tc.post(
        f"/api/v1/centres/{c_c}/notification-consents",
        json={
            "subject_type": "APPLICANT",
            "subject_id": applicant_c,
            "channel": "WHATSAPP",
            "status": "OPTED_IN",
            "consent_source": "IN_CENTRE_FORM",
        },
        headers=_hdr(tok_c),
    )
    assert cr.status_code == 200 and cr.json()["data"]["consent_timestamp"] is not None

    sr = tc.post(
        f"/api/v1/centres/{c_c}/notification-consents",
        json={
            "subject_type": "APPLICANT",
            "subject_id": applicant_c,
            "channel": "SMS",
            "status": "OPTED_IN",
            "consent_source": "IN_CENTRE_FORM",
        },
        headers=_hdr(tok_c),
    )
    assert sr.status_code == 200

    # 3. Disabled SMS provider fails cleanly (NEVER fakes SENT/DELIVERED) + duplicate suppression.
    with dbm.session_factory() as db:
        sms_job, reason = queue.enqueue(
            db,
            settings=settings,
            tenant_id=c_c,
            event_type="APPLICATION_APPROVED",
            channel="SMS",
            recipient_type="APPLICANT",
            recipient_id=applicant_c,
            destination_masked="***7777",
            language="en",
            variables={"applicant_name": "Arun", "application_number": "SF-1", "centre_name": "G"},
            idempotency_key="sms-disabled-test",
        )
        assert sms_job is not None and reason == "queued"
        dup_job, dup_reason = queue.enqueue(
            db,
            settings=settings,
            tenant_id=c_c,
            event_type="APPLICATION_APPROVED",
            channel="SMS",
            recipient_type="APPLICANT",
            recipient_id=applicant_c,
            destination_masked="***7777",
            language="en",
            variables={"applicant_name": "Arun", "application_number": "SF-1", "centre_name": "G"},
            idempotency_key="sms-disabled-test",
        )
        assert dup_job.id == sms_job.id and dup_reason == "duplicate_suppressed"
        db.commit()

    done_sms = disp.process_job(dbm, settings=settings, tenant_id=c_c, job_id=sms_job.id)
    assert done_sms.status == "FAILED"
    assert done_sms.last_error_code == "PROVIDER_NOT_CONFIGURED"

    # 4. Isolated unit mock: retryable transient failure -> RETRY_PENDING -> DEAD_LETTER.
    class _AlwaysRetryProvider:
        def send(self, **_kw):
            return ProviderResult(
                accepted=False,
                provider_name="MOCK_SMS_SANDBOX",
                retryable=True,
                error_code="TEMP_503",
                error_detail="Transient outage",
            )

    with dbm.session_factory() as db:
        rj, _ = queue.enqueue(
            db,
            settings=settings,
            tenant_id=c_c,
            event_type="APPLICATION_APPROVED",
            channel="SMS",
            recipient_type="APPLICANT",
            recipient_id=applicant_c,
            destination_masked="***7777",
            language="en",
            variables={"applicant_name": "Arun", "application_number": "SF-2", "centre_name": "G"},
            idempotency_key="sms-retry-dl",
        )
        db.commit()
        rj_id = rj.id

    j1 = disp.process_job(
        dbm,
        settings=settings,
        tenant_id=c_c,
        job_id=rj_id,
        provider_override=_AlwaysRetryProvider(),
    )
    assert j1.status == "RETRY_PENDING" and j1.attempts == 1
    j2 = disp.process_job(
        dbm,
        settings=settings,
        tenant_id=c_c,
        job_id=rj_id,
        provider_override=_AlwaysRetryProvider(),
    )
    assert j2.status == "DEAD_LETTER" and j2.attempts == 2

    # 5. Isolated unit mock: acceptance = SENT (NOT DELIVERED!), webhook confirms DELIVERED.
    class _AcceptProvider:
        def send(self, **_kw):
            return ProviderResult(
                accepted=True,
                provider_name="MOCK_SMS_SANDBOX",
                provider_message_id="msg-sms-999",
                http_status=202,
                latency_ms=12,
            )

    with dbm.session_factory() as db:
        aj, _ = queue.enqueue(
            db,
            settings=settings,
            tenant_id=c_c,
            event_type="APPLICATION_COMPLETED",
            channel="SMS",
            recipient_type="APPLICANT",
            recipient_id=applicant_c,
            destination_masked="***7777",
            language="en",
            variables={"applicant_name": "Arun", "application_number": "SF-3", "centre_name": "G"},
            idempotency_key="sms-sent-wh",
        )
        db.commit()
        aj_id = aj.id

    sent_job = disp.process_job(
        dbm, settings=settings, tenant_id=c_c, job_id=aj_id, provider_override=_AcceptProvider()
    )
    assert sent_job.status == "SENT"

    # Meta WhatsApp GET challenge verification.
    bad_ch = tc.get(
        "/api/v1/notifications/webhooks/whatsapp",
        params={"hub.mode": "subscribe", "hub.verify_token": "wrong", "hub.challenge": "12345"},
    )
    assert bad_ch.status_code == 403
    ok_ch = tc.get(
        "/api/v1/notifications/webhooks/whatsapp",
        params={
            "hub.mode": "subscribe",
            "hub.verify_token": "wa-verify-tok-test",
            "hub.challenge": "12345",
        },
    )
    assert ok_ch.status_code == 200 and ok_ch.text == "12345"

    wh_payload = json.dumps(
        {
            "event_id": "evt-dlv-1",
            "provider_message_id": "msg-sms-999",
            "status": "DELIVERED",
            "tenant_id": "spoofed-other-tenant",
        }
    ).encode("utf-8")
    assert (
        tc.post(
            "/api/v1/notifications/webhooks/sms",
            content=wh_payload,
            headers={"X-Webhook-Signature": "bad"},
        ).status_code
        == 401
    )
    sig = _sign("sms-wh-secret-test", wh_payload)
    old_ts = str(int((datetime.now(tz=UTC) - timedelta(hours=1)).timestamp()))
    assert (
        tc.post(
            "/api/v1/notifications/webhooks/sms",
            content=wh_payload,
            headers={"X-Webhook-Signature": sig, "X-Webhook-Timestamp": old_ts},
        ).status_code
        == 401
    )
    now_ts = str(int(time.time()))
    ok_wh = tc.post(
        "/api/v1/notifications/webhooks/sms",
        content=wh_payload,
        headers={"X-Webhook-Signature": sig, "X-Webhook-Timestamp": now_ts},
    )
    assert ok_wh.status_code == 200 and ok_wh.json()["data"]["updated_deliveries"] == 1
    dup_wh = tc.post(
        "/api/v1/notifications/webhooks/sms",
        content=wh_payload,
        headers={"X-Webhook-Signature": sig, "X-Webhook-Timestamp": now_ts},
    )
    assert dup_wh.status_code == 200 and dup_wh.json()["data"]["duplicate"] is True

    with dbm.session_factory() as db:
        dlv = db.execute(
            select(NotificationDelivery).where(
                NotificationDelivery.provider_message_id == "msg-sms-999"
            )
        ).scalar_one()
        assert dlv.status == "DELIVERED" and dlv.delivered_at is not None

    # 6. Opt-out blocks future WhatsApp.
    tc.post(
        f"/api/v1/centres/{c_c}/notification-consents",
        json={
            "subject_type": "APPLICANT",
            "subject_id": applicant_c,
            "channel": "WHATSAPP",
            "status": "OPTED_OUT",
            "consent_source": "USER_REQUEST",
        },
        headers=_hdr(tok_c),
    )
    with dbm.session_factory() as db:
        j_out, r_out = queue.enqueue(
            db,
            settings=settings,
            tenant_id=c_c,
            event_type="APPLICATION_COMPLETED",
            channel="WHATSAPP",
            recipient_type="APPLICANT",
            recipient_id=applicant_c,
            destination_masked="***7777",
            language="en",
            variables={"applicant_name": "Arun", "application_number": "SF-4", "centre_name": "G"},
            idempotency_key="wa-opted-out",
        )
        assert j_out is None and r_out == "OPTED_OUT"
        db.commit()

    # 7. Quota enforcement & usage alert.
    with dbm.session_factory() as db:
        qrow = db.get(CentreNotificationQuota, c_c)
        qrow.monthly_limit = qrow.used_count
        db.commit()
        j_q, r_q = queue.enqueue(
            db,
            settings=settings,
            tenant_id=c_c,
            event_type="APPLICATION_APPROVED",
            channel="SMS",
            recipient_type="APPLICANT",
            recipient_id=applicant_c,
            destination_masked="***7777",
            language="en",
            variables={"applicant_name": "Arun", "application_number": "SF-5", "centre_name": "G"},
            idempotency_key="sms-over-quota",
        )
        assert j_q is None and r_q == "quota_exceeded"
        db.commit()

    usage = tc.get(f"/api/v1/centres/{c_c}/notification-usage", headers=_hdr(tok_c))
    assert usage.status_code == 200 and usage.json()["data"]["alert_active"] is True

    # 8. Rate limit check.
    tight_settings = settings.model_copy(update={"notification_rate_limit_per_minute": 1})
    with dbm.session_factory() as db:
        qrow = db.get(CentreNotificationQuota, c_c)
        qrow.monthly_limit = 100
        db.commit()
        j_rl, r_rl = queue.enqueue(
            db,
            settings=tight_settings,
            tenant_id=c_c,
            event_type="APPLICATION_APPROVED",
            channel="SMS",
            recipient_type="APPLICANT",
            recipient_id=applicant_c,
            destination_masked="***7777",
            language="en",
            variables={"applicant_name": "Arun", "application_number": "SF-6", "centre_name": "G"},
            idempotency_key="sms-rate-limit",
        )
        assert j_rl is None and r_rl == "rate_limited"
        db.commit()

    delivs = tc.get(f"/api/v1/centres/{c_c}/notification-deliveries", headers=_hdr(tok_c))
    assert delivs.status_code == 200 and delivs.json()["data"]["total"] >= 4
