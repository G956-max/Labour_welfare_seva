"""Phase 4 integration tests covering applicants, services, numbering, workflow, notes & RBAC.

PostgreSQL Row-Level Security enforcement tests run in `test_phase3_postgres_rls.py`
when TEST_POSTGRES_ADMIN_URL and TEST_POSTGRES_APP_URL are provided.
"""

from __future__ import annotations

from collections.abc import Generator
from concurrent.futures import ThreadPoolExecutor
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
from app.models.applications import ApplicationAssignment, ApplicationStatusHistory
from app.models.auth import Role, UserMFA, UserRole
from app.models.tenant import Application
from app.services import application_service as app_svc
from app.services.email_service import EmailDeliveryResult, EmailService
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

PW = "Sev@Flow#2026!AppMgmt"


def _db():
    return get_database_manager().session_factory()


def _migrate_head(database_url: str) -> None:
    backend_dir = Path(__file__).resolve().parents[2]
    cfg = Config(str(backend_dir / "alembic.ini"))
    cfg.set_main_option("script_location", str(backend_dir / "migrations"))
    cfg.attributes["database_url"] = database_url
    command.upgrade(cfg, "head")


@pytest.fixture()
def p4_client(
    test_settings: Settings, isolated_db_url: str
) -> Generator[tuple[TestClient, Settings], None, None]:
    _migrate_head(isolated_db_url)
    cfg = test_settings.model_copy(
        update={
            "require_mfa_for_super_admin": True,
            "rate_limit_auth_requests": 200,
        }
    )
    app = create_app(cfg)
    with TestClient(app, raise_server_exceptions=False) as tc:
        yield tc, cfg


def _register_verify_login(tc: TestClient, *, name: str, email: str, phone: str) -> tuple[str, str]:
    captured: dict[str, str] = {}

    def _cap(
        self: EmailService, *, to_email: str, full_name: str, token: str
    ) -> EmailDeliveryResult:
        captured["token"] = token
        return EmailDeliveryResult(sent=True, reason="captured")

    with patch.object(EmailService, "send_verification_email", _cap):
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
    assert r.status_code == 202
    assert (
        tc.post("/api/v1/auth/verify-email", json={"token": captured["token"]}).status_code == 200
    )
    lr = tc.post("/api/v1/auth/login", json={"email": email, "password": PW})
    assert lr.status_code == 200
    d = lr.json()["data"]
    return d["user"]["id"], d["access_token"]


def _hdr(token: str, centre_id: str | None = None, **extra: str) -> dict[str, str]:
    h = {"Authorization": f"Bearer {token}", **extra}
    if centre_id:
        h["X-Centre-ID"] = centre_id
    return h


def _setup_active_centre_env(tc: TestClient, settings: Settings) -> dict[str, str]:
    sa_id, sa_tok = _register_verify_login(
        tc, name="SA", email="sa-p4@sevaflow-test.in", phone="9100000001"
    )
    with _db() as db:
        role = db.execute(select(Role).where(Role.code == "SUPER_ADMIN")).scalar_one()
        db.add(UserRole(user_id=sa_id, role_id=role.id))
        db.commit()
    tc.post("/api/v1/auth/mfa/enroll", headers=_hdr(sa_tok))
    with _db() as db:
        secret = decrypt_mfa_secret(db.get(UserMFA, sa_id).encrypted_secret, settings)
    tc.post(
        "/api/v1/auth/mfa/verify",
        json={"totp_code": pyotp.TOTP(secret).now()},
        headers=_hdr(sa_tok),
    )

    owner_a_id, tok_a = _register_verify_login(
        tc, name="Owner A", email="oa-p4@sevaflow-test.in", phone="9100000002"
    )
    owner_b_id, tok_b = _register_verify_login(
        tc, name="Owner B", email="ob-p4@sevaflow-test.in", phone="9100000003"
    )
    emp_id, emp_tok = _register_verify_login(
        tc, name="Emp A", email="ea-p4@sevaflow-test.in", phone="9100000004"
    )
    acc_id, acc_tok = _register_verify_login(
        tc, name="Acc A", email="aa-p4@sevaflow-test.in", phone="9100000005"
    )

    c_a = tc.post(
        "/api/v1/centres",
        json={
            "centre_code": "SF-A-01",
            "centre_name": "Alpha Seva",
            "business_email": "alpha@sevaflow.in",
            "business_phone": "9200000001",
        },
        headers=_hdr(tok_a),
    ).json()["data"]
    c_b = tc.post(
        "/api/v1/centres",
        json={
            "centre_code": "SF-B-02",
            "centre_name": "Beta Seva",
            "business_email": "beta@sevaflow.in",
            "business_phone": "9200000002",
        },
        headers=_hdr(tok_b),
    ).json()["data"]
    for cid in (c_a["id"], c_b["id"]):
        tc.patch(
            f"/api/v1/admin/centres/{cid}/status",
            json={"status": "active", "verification_status": "verified"},
            headers=_hdr(sa_tok),
        )

    # Invite employee & accountant into Centre A
    tokens: list[str] = []

    def _cap(
        self: EmailService,
        *,
        to_email: str,
        centre_name: str,
        role_code: str,
        token: str,
    ) -> EmailDeliveryResult:
        tokens.append(token)
        return EmailDeliveryResult(sent=True, reason="captured")

    with patch.object(EmailService, "send_centre_invitation_email", _cap):
        tc.post(
            f"/api/v1/centres/{c_a['id']}/invitations",
            json={"email": "ea-p4@sevaflow-test.in", "role_code": "EMPLOYEE"},
            headers=_hdr(tok_a),
        )
        tc.post("/api/v1/invitations/accept", json={"token": tokens[-1]}, headers=_hdr(emp_tok))
        tc.post(
            f"/api/v1/centres/{c_a['id']}/invitations",
            json={"email": "aa-p4@sevaflow-test.in", "role_code": "ACCOUNTANT"},
            headers=_hdr(tok_a),
        )
        tc.post("/api/v1/invitations/accept", json={"token": tokens[-1]}, headers=_hdr(acc_tok))

    return {
        "c_a": c_a["id"],
        "c_b": c_b["id"],
        "owner_a_id": owner_a_id,
        "tok_a": tok_a,
        "owner_b_id": owner_b_id,
        "tok_b": tok_b,
        "emp_id": emp_id,
        "emp_tok": emp_tok,
        "acc_id": acc_id,
        "acc_tok": acc_tok,
    }


def _create_cat_and_service(
    tc: TestClient, tok: str, cid: str, *, distinct_approver: bool = False
) -> tuple[str, str]:
    cat = tc.post(
        "/api/v1/service-categories",
        json={"code": "REVENUE", "name": "Revenue Certificates"},
        headers=_hdr(tok, cid),
    )
    assert cat.status_code == 201, cat.text
    cat_id = cat.json()["data"]["id"]
    svc = tc.post(
        "/api/v1/services",
        json={
            "category_id": cat_id,
            "code": "INCOME_CERT",
            "name": "Income Certificate",
            "default_fee_paise": 6000,
            "require_distinct_approver": distinct_approver,
            "document_requirements": [
                {"document_type": "ID_PROOF", "label": "Identity Proof", "is_mandatory": True},
                {"document_type": "ADDR_PROOF", "label": "Address Proof", "is_mandatory": True},
            ],
        },
        headers=_hdr(tok, cid),
    )
    assert svc.status_code == 201, svc.text
    return cat_id, svc.json()["data"]["id"]


def test_full_application_lifecycle_notes_search_and_isolation(
    p4_client: tuple[TestClient, Settings],
) -> None:
    tc, _ = p4_client
    env = _setup_active_centre_env(tc, p4_client[1])
    c_a, c_b = env["c_a"], env["c_b"]
    tok_a, tok_b = env["tok_a"], env["tok_b"]
    emp_tok, acc_tok = env["emp_tok"], env["acc_tok"]

    _cat_id, svc_id = _create_cat_and_service(tc, tok_a, c_a, distinct_approver=True)
    _cat_b, svc_b = _create_cat_and_service(tc, tok_b, c_b)

    # 1. Applicant registration forbids plaintext Aadhaar field.
    bad_aadhaar = tc.post(
        "/api/v1/applicants",
        json={"full_name": "Lakshmi", "mobile": "9876543210", "aadhaar": "234567890123"},
        headers=_hdr(tok_a, c_a),
    )
    assert bad_aadhaar.status_code == 422

    ap1 = tc.post(
        "/api/v1/applicants",
        json={
            "full_name": "Lakshmi Narayanan",
            "mobile": "9876543210",
            "district": "Chennai",
            "state": "Tamil Nadu",
            "pincode": "600001",
        },
        headers=_hdr(emp_tok, c_a),
    )
    assert ap1.status_code == 201
    applicant_id = ap1.json()["data"]["id"]

    # 2. Duplicate mobile in same centre rejected; allowed in Centre B.
    dup = tc.post(
        "/api/v1/applicants",
        json={"full_name": "Duplicate Lakshmi", "mobile": "+919876543210"},
        headers=_hdr(tok_a, c_a),
    )
    assert dup.status_code == 409
    assert (
        tc.post(
            "/api/v1/applicants",
            json={"full_name": "Lakshmi B", "mobile": "9876543210"},
            headers=_hdr(tok_b, c_b),
        ).status_code
        == 201
    )

    # 3 & 23. Application creation by EMPLOYEE + idempotency key prevents duplicates.
    created = tc.post(
        "/api/v1/applications",
        json={"applicant_id": applicant_id, "service_id": svc_id, "priority": "HIGH"},
        headers=_hdr(emp_tok, c_a, **{"Idempotency-Key": "idem-001"}),
    )
    assert created.status_code == 201, created.text
    app_data = created.json()["data"]
    assert app_data["status"] == "DRAFT"
    assert app_data["application_number"].startswith("APP-")
    assert len(app_data["documents"]) == 2
    app_id = app_data["id"]

    replay = tc.post(
        "/api/v1/applications",
        json={"applicant_id": applicant_id, "service_id": svc_id, "priority": "HIGH"},
        headers=_hdr(emp_tok, c_a, **{"Idempotency-Key": "idem-001"}),
    )
    assert replay.status_code == 200
    assert replay.json()["data"]["id"] == app_id

    # Arbitrary status update via PATCH rejected.
    assert (
        tc.patch(
            f"/api/v1/applications/{app_id}",
            json={"status": "APPROVED"},
            headers=_hdr(tok_a, c_a),
        ).status_code
        == 422
    )

    # 8. Invalid transition DRAFT -> APPROVED rejected.
    assert (
        tc.post(f"/api/v1/applications/{app_id}/approve", headers=_hdr(tok_a, c_a)).status_code
        == 409
    )

    # 6. Submit DRAFT -> SUBMITTED.
    sub = tc.post(f"/api/v1/applications/{app_id}/submit", headers=_hdr(emp_tok, c_a))
    assert sub.status_code == 200
    assert sub.json()["data"]["status"] == "SUBMITTED"

    # 9 & 10. Employee cannot assign; owner assigns active employee; cannot assign Centre B owner.
    assert (
        tc.post(
            f"/api/v1/applications/{app_id}/assign",
            json={"assigned_to_user_id": env["emp_id"]},
            headers=_hdr(emp_tok, c_a),
        ).status_code
        == 403
    )
    assert (
        tc.post(
            f"/api/v1/applications/{app_id}/assign",
            json={"assigned_to_user_id": env["owner_b_id"]},
            headers=_hdr(tok_a, c_a),
        ).status_code
        == 400
    )
    assigned = tc.post(
        f"/api/v1/applications/{app_id}/assign",
        json={"assigned_to_user_id": env["emp_id"], "reason": "Queue allocation"},
        headers=_hdr(tok_a, c_a),
    )
    assert assigned.status_code == 200
    assert assigned.json()["data"]["assigned_to_user_id"] == env["emp_id"]

    # 7 & 24. Request docs requires reason; failed verify-documents rolls back cleanly.
    assert (
        tc.post(
            f"/api/v1/applications/{app_id}/request-documents",
            json={"reason": "x"},
            headers=_hdr(emp_tok, c_a),
        ).status_code
        == 422
    )
    req_d = tc.post(
        f"/api/v1/applications/{app_id}/request-documents",
        json={"reason": "Upload clear income proof"},
        headers=_hdr(emp_tok, c_a),
    )
    assert req_d.status_code == 200
    assert req_d.json()["data"]["status"] == "DOCUMENT_REQUIRED"

    doc_ids = [d["id"] for d in app_data["documents"]]
    bad_ver = tc.post(
        f"/api/v1/applications/{app_id}/verify-documents",
        json={"items": [{"document_id": doc_ids[0], "status": "REJECTED"}]},
        headers=_hdr(emp_tok, c_a),
    )
    assert bad_ver.status_code == 422
    # Status stayed DOCUMENT_REQUIRED after rollback.
    assert (
        tc.get(f"/api/v1/applications/{app_id}", headers=_hdr(emp_tok, c_a)).json()["data"][
            "status"
        ]
        == "DOCUMENT_REQUIRED"
    )

    ver = tc.post(
        f"/api/v1/applications/{app_id}/verify-documents",
        json={
            "items": [
                {"document_id": doc_ids[0], "status": "VERIFIED"},
                {"document_id": doc_ids[1], "status": "VERIFIED"},
            ]
        },
        headers=_hdr(emp_tok, c_a),
    )
    assert ver.status_code == 200
    assert ver.json()["data"]["status"] == "DOCUMENT_VERIFICATION"

    # 22. Employee CANNOT approve!
    assert (
        tc.post(f"/api/v1/applications/{app_id}/approve", headers=_hdr(emp_tok, c_a)).status_code
        == 403
    )

    # 11. Owner approves (distinct from employee creator).
    appr = tc.post(f"/api/v1/applications/{app_id}/approve", headers=_hdr(tok_a, c_a))
    assert appr.status_code == 200
    assert appr.json()["data"]["status"] == "APPROVED"

    # 14. Complete application; terminal status blocks further rejection.
    comp = tc.post(f"/api/v1/applications/{app_id}/complete", headers=_hdr(tok_a, c_a))
    assert comp.status_code == 200
    assert comp.json()["data"]["status"] == "COMPLETED"
    assert (
        tc.post(
            f"/api/v1/applications/{app_id}/reject",
            json={"reason": "Too late"},
            headers=_hdr(tok_a, c_a),
        ).status_code
        == 409
    )

    # 12 & 13. Maker-checker blocks self-approval; rejection requires a reason.
    own_app = tc.post(
        "/api/v1/applications",
        json={"applicant_id": applicant_id, "service_id": svc_id},
        headers=_hdr(tok_a, c_a),
    ).json()["data"]
    tc.post(f"/api/v1/applications/{own_app['id']}/submit", headers=_hdr(tok_a, c_a))
    tc.post(
        f"/api/v1/applications/{own_app['id']}/request-documents",
        json={"reason": "Need doc"},
        headers=_hdr(tok_a, c_a),
    )
    tc.post(
        f"/api/v1/applications/{own_app['id']}/verify-documents",
        json={"items": [{"document_id": own_app["documents"][0]["id"], "status": "VERIFIED"}]},
        headers=_hdr(tok_a, c_a),
    )
    self_appr = tc.post(f"/api/v1/applications/{own_app['id']}/approve", headers=_hdr(tok_a, c_a))
    assert self_appr.status_code == 403
    assert self_appr.json()["error"]["code"] == "SELF_APPROVAL_FORBIDDEN"

    assert (
        tc.post(
            f"/api/v1/applications/{own_app['id']}/reject",
            json={"reason": "x"},
            headers=_hdr(tok_a, c_a),
        ).status_code
        == 422
    )
    rej = tc.post(
        f"/api/v1/applications/{own_app['id']}/reject",
        json={"reason": "Incomplete supporting income proof"},
        headers=_hdr(tok_a, c_a),
    )
    assert rej.status_code == 200
    assert rej.json()["data"]["status"] == "REJECTED"

    # 15. Complete immutable history exists.
    hist = tc.get(f"/api/v1/applications/{app_id}/history", headers=_hdr(tok_a, c_a)).json()["data"]
    ev_types = {h["event_type"] for h in hist}
    assert {
        "APPLICATION_CREATED",
        "STATUS_SUBMITTED",
        "APPLICATION_ASSIGNED",
        "STATUS_DOCUMENT_REQUIRED",
        "DOCUMENT_STATUS_UPDATED",
        "STATUS_APPROVED",
        "STATUS_COMPLETED",
    }.issubset(ev_types)
    with _db() as db:
        assert len(db.execute(select(ApplicationAssignment)).scalars().all()) == 1
        assert len(db.execute(select(ApplicationStatusHistory)).scalars().all()) >= 6

    # 16 & 17. Internal note hidden from ACCOUNTANT and applicant filter.
    tc.post(
        f"/api/v1/applications/{app_id}/notes",
        json={"visibility": "INTERNAL", "content": "Staff-only verification comment"},
        headers=_hdr(tok_a, c_a),
    )
    tc.post(
        f"/api/v1/applications/{app_id}/notes",
        json={"visibility": "APPLICANT", "content": "Your certificate is ready"},
        headers=_hdr(tok_a, c_a),
    )
    staff_notes = tc.get(f"/api/v1/applications/{app_id}/notes", headers=_hdr(tok_a, c_a)).json()[
        "data"
    ]
    assert len(staff_notes) == 2
    acc_notes = tc.get(f"/api/v1/applications/{app_id}/notes", headers=_hdr(acc_tok, c_a)).json()[
        "data"
    ]
    assert len(acc_notes) == 1
    assert acc_notes[0]["visibility"] == "APPLICANT"
    pub_notes = tc.get(
        f"/api/v1/applications/{app_id}/notes?visibility=APPLICANT", headers=_hdr(tok_a, c_a)
    ).json()["data"]
    assert len(pub_notes) == 1

    # 18 & 19. Search, filter & pagination.
    srch = tc.get(
        "/api/v1/applications?q=Lakshmi&status=COMPLETED&limit=1&offset=0",
        headers=_hdr(tok_a, c_a),
    ).json()["data"]
    assert srch["total"] == 1
    assert srch["items"][0]["id"] == app_id
    assert len(srch["items"]) == 1

    # 20 & 21. Cross-centre isolation & composite FK protection.
    assert tc.get(f"/api/v1/applications/{app_id}", headers=_hdr(tok_b, c_b)).status_code == 404
    assert (
        tc.post(
            "/api/v1/applications",
            json={"applicant_id": applicant_id, "service_id": svc_b},
            headers=_hdr(tok_b, c_b),
        ).status_code
        == 404
    )
    with _db() as db:
        db.add(
            Application(
                tenant_id=c_b,
                applicant_id=applicant_id,
                application_number="APP-CROSS-1",
                service_name="Bad",
                amount_paise=0,
                status="DRAFT",
            )
        )
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()


def test_concurrent_application_numbering_uniqueness(
    p4_client: tuple[TestClient, Settings],
) -> None:
    tc, settings = p4_client
    env = _setup_active_centre_env(tc, settings)
    c_a, tok_a = env["c_a"], env["tok_a"]
    _cat_id, _svc_id = _create_cat_and_service(tc, tok_a, c_a)

    # 4 & 5. Real concurrent threads allocate unique sequential application numbers.
    dm = get_database_manager()

    def _alloc(_i: int) -> str:
        with dm.transaction() as db:
            return app_svc.next_application_number(db, tenant_id=c_a, year=2026)

    with ThreadPoolExecutor(max_workers=6) as pool:
        numbers = list(pool.map(_alloc, range(8)))

    assert len(numbers) == 8
    assert len(set(numbers)) == 8
    assert all(n.startswith("APP-2026-") for n in numbers)
