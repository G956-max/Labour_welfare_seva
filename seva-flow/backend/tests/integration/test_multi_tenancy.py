"""Phase 3 multi-tenant isolation, RBAC, membership, document, background job & FK tests.

Note: PostgreSQL Row-Level Security (RLS) enforcement tests live separately in
`test_phase3_postgres_rls.py` and run against a real PostgreSQL instance using a
restricted NOSUPERUSER / NOBYPASSRLS role.
"""

from __future__ import annotations

import hashlib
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
from app.core.tenancy import run_in_tenant_context
from app.main import create_app
from app.models.auth import Role, UserMFA, UserRole
from app.models.tenant import (
    Applicant,
    Application,
    CentreAuditLog,
    CentreInvitation,
    CentreSettingHistory,
)
from app.services.email_service import EmailDeliveryResult, EmailService
from app.services.storage_service import (
    StorageSecurityError,
    build_document_storage_key,
    sanitize_filename,
    verify_key_belongs_to_tenant,
)
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

PW = "Sev@Flow#2026!Tenant"


def _db():
    return get_database_manager().session_factory()


def _migrate_head(database_url: str) -> None:
    backend_dir = Path(__file__).resolve().parents[2]
    cfg = Config(str(backend_dir / "alembic.ini"))
    cfg.set_main_option("script_location", str(backend_dir / "migrations"))
    cfg.attributes["database_url"] = database_url
    command.upgrade(cfg, "head")


@pytest.fixture()
def mt_client(
    test_settings: Settings, isolated_db_url: str
) -> Generator[tuple[TestClient, Settings], None, None]:
    _migrate_head(isolated_db_url)
    cfg = test_settings.model_copy(
        update={
            "require_mfa_for_super_admin": True,
            "r2_signing_secret": "test-only-r2-signing-secret-0123456789abcdef",
            "rate_limit_auth_requests": 100,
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
    data = lr.json()["data"]
    return data["user"]["id"], data["access_token"]


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _setup_super_admin_with_mfa(
    tc: TestClient, settings: Settings, *, email: str, phone: str
) -> tuple[str, str]:
    uid, tok = _register_verify_login(tc, name="Platform Admin", email=email, phone=phone)
    with _db() as db:
        role = db.execute(select(Role).where(Role.code == "SUPER_ADMIN")).scalar_one()
        db.add(UserRole(user_id=uid, role_id=role.id))
        db.commit()

    # Before MFA is enrolled, platform admin controls MUST return 403 MFA_REQUIRED.
    blocked = tc.get("/api/v1/admin/centres", headers=_bearer(tok))
    assert blocked.status_code == 403
    assert blocked.json()["error"]["code"] == "MFA_REQUIRED"

    assert tc.post("/api/v1/auth/mfa/enroll", headers=_bearer(tok)).status_code == 200
    with _db() as db:
        mfa_row = db.get(UserMFA, uid)
        assert mfa_row is not None
        secret = decrypt_mfa_secret(mfa_row.encrypted_secret, settings)
    assert (
        tc.post(
            "/api/v1/auth/mfa/verify",
            json={"totp_code": pyotp.TOTP(secret).now()},
            headers=_bearer(tok),
        ).status_code
        == 200
    )
    return uid, tok


def _create_centre(
    tc: TestClient, token: str, *, code: str, name: str, email: str, phone: str
) -> dict:
    resp = tc.post(
        "/api/v1/centres",
        json={
            "centre_code": code,
            "centre_name": name,
            "business_email": email,
            "business_phone": phone,
            "address": "Main Road",
            "district": "Chennai",
            "state": "Tamil Nadu",
            "pincode": "600001",
        },
        headers=_bearer(token),
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["data"]


def _activate_centre(tc: TestClient, admin_tok: str, centre_id: str) -> None:
    r = tc.patch(
        f"/api/v1/admin/centres/{centre_id}/status",
        json={"status": "active", "verification_status": "verified"},
        headers=_bearer(admin_tok),
    )
    assert r.status_code == 200, r.text


def test_cross_tenant_isolation_super_admin_mfa_and_idor(
    mt_client: tuple[TestClient, Settings],
) -> None:
    tc, settings = mt_client
    _adm_id, adm_tok = _setup_super_admin_with_mfa(
        tc, settings, email="sa@sevaflow-test.in", phone="9000000001"
    )
    _owner_a_id, tok_a = _register_verify_login(
        tc, name="Owner A", email="ownera@sevaflow-test.in", phone="9000000002"
    )
    _owner_b_id, tok_b = _register_verify_login(
        tc, name="Owner B", email="ownerb@sevaflow-test.in", phone="9000000003"
    )

    # 1 & 2. Owners create independent pending/unverified centres (never auto-verified).
    centre_a = _create_centre(
        tc, tok_a, code="TN-CHN-001", name="Centre A", email="a@centre.in", phone="9111111111"
    )
    centre_b = _create_centre(
        tc, tok_b, code="TN-MDU-002", name="Centre B", email="b@centre.in", phone="9222222222"
    )
    assert centre_a["status"] == "pending"
    assert centre_a["verification_status"] == "unverified"
    assert centre_b["status"] == "pending"

    # Owner cannot self-activate or verify via PATCH.
    self_act = tc.patch(
        f"/api/v1/centres/{centre_a['id']}",
        json={"status": "active"},
        headers=_bearer(tok_a),
    )
    assert self_act.status_code == 422

    # Duplicate centre code rejected.
    dup = tc.post(
        "/api/v1/centres",
        json={
            "centre_code": "tn-chn-001",
            "centre_name": "Duplicate",
            "business_email": "dup@centre.in",
            "business_phone": "9333333333",
        },
        headers=_bearer(tok_b),
    )
    assert dup.status_code == 409

    # Pending centre blocked from operational endpoints until activated.
    assert (
        tc.get(f"/api/v1/centres/{centre_a['id']}/applications", headers=_bearer(tok_a)).status_code
        == 403
    )

    _activate_centre(tc, adm_tok, centre_a["id"])
    _activate_centre(tc, adm_tok, centre_b["id"])

    # Centre A creates applicant, application, document, payment.
    app_c_a = tc.post(
        f"/api/v1/centres/{centre_a['id']}/applicants",
        json={"reference_code": "CUST-001", "full_name": "Ravi Shankar", "phone": "9876543210"},
        headers=_bearer(tok_a),
    )
    assert app_c_a.status_code == 201
    applicant_a = app_c_a.json()["data"]

    ap_a = tc.post(
        f"/api/v1/centres/{centre_a['id']}/applications",
        json={
            "applicant_id": applicant_a["id"],
            "service_name": "Income Certificate",
            "amount_paise": 6000,
        },
        headers=_bearer(tok_a),
    )
    assert ap_a.status_code == 201
    application_a = ap_a.json()["data"]

    sha = hashlib.sha256(b"dummy-bytes-test").hexdigest()
    doc_a = tc.post(
        f"/api/v1/centres/{centre_a['id']}/applications/{application_a['id']}/documents",
        json={
            "original_filename": "income_proof.pdf",
            "content_type": "application/pdf",
            "size_bytes": 1024,
            "sha256_hex": sha,
        },
        headers=_bearer(tok_a),
    )
    assert doc_a.status_code == 201
    doc_data_a = doc_a.json()["data"]
    assert doc_data_a["storage_key"].startswith(
        f"centres/{centre_a['id']}/applications/{application_a['id']}/documents/"
    )

    # Signed private access works for Centre A.
    signed_a = tc.get(
        f"/api/v1/centres/{centre_a['id']}/documents/{doc_data_a['id']}/access",
        headers=_bearer(tok_a),
    )
    assert signed_a.status_code == 200
    assert signed_a.json()["data"]["signed_url"].startswith("r2-private://local/")

    # Caller cannot inject storage_key or path traversal filename.
    bad_doc_key = tc.post(
        f"/api/v1/centres/{centre_a['id']}/applications/{application_a['id']}/documents",
        json={
            "original_filename": "ok.pdf",
            "content_type": "application/pdf",
            "size_bytes": 100,
            "sha256_hex": sha,
            "storage_key": "centres/other/hack.pdf",
        },
        headers=_bearer(tok_a),
    )
    assert bad_doc_key.status_code == 422
    bad_name = tc.post(
        f"/api/v1/centres/{centre_a['id']}/applications/{application_a['id']}/documents",
        json={
            "original_filename": "../../etc/passwd",
            "content_type": "application/pdf",
            "size_bytes": 100,
            "sha256_hex": sha,
        },
        headers=_bearer(tok_a),
    )
    assert bad_name.status_code == 422

    pay_a = tc.post(
        f"/api/v1/centres/{centre_a['id']}/payments",
        json={
            "application_id": application_a["id"],
            "amount_paise": 6000,
            "method": "UPI",
            "status": "completed",
            "reference_no": "UPI-REF-1",
        },
        headers=_bearer(tok_a),
    )
    assert pay_a.status_code == 201

    # 3 & 4. Each centre sees ONLY itself in GET /api/v1/centres.
    list_a = tc.get("/api/v1/centres", headers=_bearer(tok_a)).json()["data"]["items"]
    list_b = tc.get("/api/v1/centres", headers=_bearer(tok_b)).json()["data"]["items"]
    assert [c["id"] for c in list_a] == [centre_a["id"]]
    assert [c["id"] for c in list_b] == [centre_b["id"]]

    # 5, 6, 7. Centre B CANNOT read, update, delete, or access Centre A resources.
    assert tc.get(f"/api/v1/centres/{centre_a['id']}", headers=_bearer(tok_b)).status_code == 403
    assert (
        tc.get(f"/api/v1/centres/{centre_a['id']}/applications", headers=_bearer(tok_b)).status_code
        == 403
    )
    assert (
        tc.get(
            f"/api/v1/centres/{centre_a['id']}/applications/{application_a['id']}",
            headers=_bearer(tok_b),
        ).status_code
        == 403
    )
    assert (
        tc.patch(
            f"/api/v1/centres/{centre_a['id']}/applications/{application_a['id']}",
            json={"service_name": "Hacked"},
            headers=_bearer(tok_b),
        ).status_code
        == 403
    )
    assert (
        tc.delete(
            f"/api/v1/centres/{centre_a['id']}/applications/{application_a['id']}",
            headers=_bearer(tok_b),
        ).status_code
        == 403
    )
    assert (
        tc.get(
            f"/api/v1/centres/{centre_a['id']}/documents/{doc_data_a['id']}/access",
            headers=_bearer(tok_b),
        ).status_code
        == 403
    )
    assert (
        tc.delete(
            f"/api/v1/centres/{centre_a['id']}/documents/{doc_data_a['id']}",
            headers=_bearer(tok_b),
        ).status_code
        == 403
    )
    assert (
        tc.get(f"/api/v1/centres/{centre_a['id']}/payments", headers=_bearer(tok_b)).status_code
        == 403
    )
    assert (
        tc.get(f"/api/v1/centres/{centre_a['id']}/reports", headers=_bearer(tok_b)).status_code
        == 403
    )
    assert (
        tc.get(f"/api/v1/centres/{centre_a['id']}/settings", headers=_bearer(tok_b)).status_code
        == 403
    )
    assert (
        tc.get(f"/api/v1/centres/{centre_a['id']}/members", headers=_bearer(tok_b)).status_code
        == 403
    )

    # Even querying Centre B's own URL with Centre A's resource IDs yields 404 (IDOR blocked).
    assert (
        tc.get(
            f"/api/v1/centres/{centre_b['id']}/applications/{application_a['id']}",
            headers=_bearer(tok_b),
        ).status_code
        == 404
    )
    assert (
        tc.get(
            f"/api/v1/centres/{centre_b['id']}/documents/{doc_data_a['id']}/access",
            headers=_bearer(tok_b),
        ).status_code
        == 404
    )
    assert (
        tc.delete(
            f"/api/v1/centres/{centre_b['id']}/documents/{doc_data_a['id']}",
            headers=_bearer(tok_b),
        ).status_code
        == 404
    )

    # 11 & 12. Invalid centre ID & header override attempt rejected.
    assert tc.get("/api/v1/centres/not-a-uuid", headers=_bearer(tok_a)).status_code == 400
    mismatch = tc.get(
        f"/api/v1/centres/{centre_a['id']}/applications",
        headers={**_bearer(tok_a), "X-Tenant-ID": centre_b["id"]},
    )
    assert mismatch.status_code == 403
    assert mismatch.json()["error"]["code"] == "TENANT_CONTEXT_MISMATCH"

    # Centre settings update records immutable history.
    upd = tc.patch(
        f"/api/v1/centres/{centre_a['id']}/settings",
        json={"display_name": "Centre A Digital", "receipt_prefix": "CNA"},
        headers=_bearer(tok_a),
    )
    assert upd.status_code == 200
    assert upd.json()["data"]["receipt_prefix"] == "CNA"
    with _db() as db:
        hist = (
            db.execute(
                select(CentreSettingHistory).where(CentreSettingHistory.tenant_id == centre_a["id"])
            )
            .scalars()
            .all()
        )
        assert len(hist) == 1

    # 10. Suspended centre cannot perform operational requests.
    assert (
        tc.patch(
            f"/api/v1/admin/centres/{centre_a['id']}/status",
            json={"status": "suspended", "reason": "Audit hold"},
            headers=_bearer(adm_tok),
        ).status_code
        == 200
    )
    susp_op = tc.get(f"/api/v1/centres/{centre_a['id']}/applications", headers=_bearer(tok_a))
    assert susp_op.status_code == 403
    assert susp_op.json()["error"]["code"] == "CENTRE_INACTIVE"

    # Non-admin cannot access platform admin routes; Super Admin sees aggregate usage + audit.
    assert tc.get("/api/v1/admin/centres", headers=_bearer(tok_a)).status_code == 403
    usage = tc.get("/api/v1/admin/platform/usage", headers=_bearer(adm_tok))
    assert usage.status_code == 200
    assert usage.json()["data"]["total_centres"] == 2
    assert usage.json()["data"]["suspended_centres"] == 1
    events = tc.get("/api/v1/admin/security-events", headers=_bearer(adm_tok)).json()["data"]
    assert any(e["event_type"] == "UNAUTHORIZED_TENANT_OVERRIDE_ATTEMPT" for e in events)
    assert any(e["event_type"] == "CENTRE_STATUS_SUSPENDED" for e in events)


def test_membership_invitations_suspension_and_owner_protection(
    mt_client: tuple[TestClient, Settings],
) -> None:
    tc, settings = mt_client
    _adm_id, adm_tok = _setup_super_admin_with_mfa(
        tc, settings, email="sa2@sevaflow-test.in", phone="9000000011"
    )
    owner_id, tok_owner = _register_verify_login(
        tc, name="Owner One", email="o1@sevaflow-test.in", phone="9000000012"
    )
    emp_id, tok_emp = _register_verify_login(
        tc, name="Emp One", email="e1@sevaflow-test.in", phone="9000000013"
    )
    _other_id, tok_other = _register_verify_login(
        tc, name="Owner Two", email="o2@sevaflow-test.in", phone="9000000014"
    )

    c1 = _create_centre(
        tc, tok_owner, code="TN-CBE-001", name="C1", email="c1@sevaflow.in", phone="9111111121"
    )
    c2 = _create_centre(
        tc, tok_other, code="TN-TRZ-002", name="C2", email="c2@sevaflow.in", phone="9111111122"
    )
    _activate_centre(tc, adm_tok, c1["id"])
    _activate_centre(tc, adm_tok, c2["id"])

    # Owner invites employee (capture token passed to real EmailService).
    captured: list[str] = []

    def _cap(
        self: EmailService,
        *,
        to_email: str,
        centre_name: str,
        role_code: str,
        token: str,
    ) -> EmailDeliveryResult:
        captured.append(token)
        return EmailDeliveryResult(sent=True, reason="captured")

    with patch.object(EmailService, "send_centre_invitation_email", _cap):
        inv = tc.post(
            f"/api/v1/centres/{c1['id']}/invitations",
            json={"email": "e1@sevaflow-test.in", "role_code": "EMPLOYEE"},
            headers=_bearer(tok_owner),
        )
    assert inv.status_code == 201
    inv_tok = captured[-1]

    # Wrong user cannot accept someone else's invitation.
    assert (
        tc.post(
            "/api/v1/invitations/accept", json={"token": inv_tok}, headers=_bearer(tok_other)
        ).status_code
        == 403
    )

    # Employee accepts once; replay fails.
    acc = tc.post("/api/v1/invitations/accept", json={"token": inv_tok}, headers=_bearer(tok_emp))
    assert acc.status_code == 200
    assert (
        tc.post(
            "/api/v1/invitations/accept", json={"token": inv_tok}, headers=_bearer(tok_emp)
        ).status_code
        == 400
    )

    # Employee can access C1, CANNOT access C2.
    assert (
        tc.get(f"/api/v1/centres/{c1['id']}/applications", headers=_bearer(tok_emp)).status_code
        == 200
    )
    assert (
        tc.get(f"/api/v1/centres/{c2['id']}/applications", headers=_bearer(tok_emp)).status_code
        == 403
    )

    # Owner cannot be suspended or removed; role change of owner blocked.
    assert (
        tc.post(
            f"/api/v1/centres/{c1['id']}/members/{owner_id}/suspend",
            json={"reason": "Invalid"},
            headers=_bearer(tok_owner),
        ).status_code
        == 403
    )
    assert (
        tc.delete(
            f"/api/v1/centres/{c1['id']}/members/{owner_id}", headers=_bearer(tok_owner)
        ).status_code
        == 403
    )

    # Suspended employee immediately loses tenant access; reactivation restores it.
    assert (
        tc.post(
            f"/api/v1/centres/{c1['id']}/members/{emp_id}/suspend",
            json={"reason": "Leave"},
            headers=_bearer(tok_owner),
        ).status_code
        == 200
    )
    assert (
        tc.get(f"/api/v1/centres/{c1['id']}/applications", headers=_bearer(tok_emp)).status_code
        == 403
    )
    assert (
        tc.post(
            f"/api/v1/centres/{c1['id']}/members/{emp_id}/reactivate",
            headers=_bearer(tok_owner),
        ).status_code
        == 200
    )
    assert (
        tc.get(f"/api/v1/centres/{c1['id']}/applications", headers=_bearer(tok_emp)).status_code
        == 200
    )

    # Expired invitation rejected.
    with patch.object(EmailService, "send_centre_invitation_email", _cap):
        tc.post(
            f"/api/v1/centres/{c1['id']}/invitations",
            json={"email": "late@sevaflow-test.in", "role_code": "ACCOUNTANT"},
            headers=_bearer(tok_owner),
        )
    exp_tok = captured[-1]
    with _db() as db:
        row = db.execute(
            select(CentreInvitation).where(CentreInvitation.email == "late@sevaflow-test.in")
        ).scalar_one()
        row.expires_at = datetime.now(tz=UTC) - timedelta(hours=1)
        db.commit()
    _late_id, tok_late = _register_verify_login(
        tc, name="Late User", email="late@sevaflow-test.in", phone="9000000019"
    )
    assert (
        tc.post(
            "/api/v1/invitations/accept", json={"token": exp_tok}, headers=_bearer(tok_late)
        ).status_code
        == 400
    )


def test_composite_fk_blocks_cross_tenant_db_reference_and_bg_job_isolation(
    mt_client: tuple[TestClient, Settings],
) -> None:
    tc, settings = mt_client
    _adm_id, adm_tok = _setup_super_admin_with_mfa(
        tc, settings, email="sa3@sevaflow-test.in", phone="9000000021"
    )
    _oa, tok_a = _register_verify_login(
        tc, name="OA", email="oa@sevaflow-test.in", phone="9000000022"
    )
    _ob, tok_b = _register_verify_login(
        tc, name="OB", email="ob@sevaflow-test.in", phone="9000000023"
    )
    c_a = _create_centre(tc, tok_a, code="TN-A1", name="CA", email="ca@x.in", phone="9444444441")
    c_b = _create_centre(tc, tok_b, code="TN-B2", name="CB", email="cb@x.in", phone="9444444442")
    _activate_centre(tc, adm_tok, c_a["id"])
    # Leave c_b suspended to verify background job refuses non-active centres.
    tc.patch(
        f"/api/v1/admin/centres/{c_b['id']}/status",
        json={"status": "suspended"},
        headers=_bearer(adm_tok),
    )

    with _db() as db:
        applicant_a = Applicant(
            tenant_id=c_a["id"], reference_code="R1", full_name="Tenant A Person"
        )
        db.add(applicant_a)
        db.commit()

        # Composite FK (tenant_id, applicant_id) blocks cross-tenant applicant references!
        bad_app = Application(
            tenant_id=c_b["id"],
            applicant_id=applicant_a.id,
            application_number="APP-BAD-1",
            service_name="Cross Tenant Attempt",
            amount_paise=100,
        )
        db.add(bad_app)
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()

    # Background job helper isolates queries strictly to active tenant & rejects suspended centre.
    dm = get_database_manager()
    count_a = run_in_tenant_context(
        dm,
        tenant_id=c_a["id"],
        job=lambda db, tid: len(
            db.execute(select(Applicant).where(Applicant.tenant_id == tid)).scalars().all()
        ),
    )
    assert count_a == 1
    with pytest.raises(PermissionError, match="not active"):
        run_in_tenant_context(dm, tenant_id=c_b["id"], job=lambda _db, _tid: 0)

    # Storage key helpers strictly reject traversal & cross-tenant keys.
    doc_id = str(uuid.uuid4())
    app_id = str(uuid.uuid4())
    key = build_document_storage_key(centre_id=c_a["id"], application_id=app_id, document_id=doc_id)
    assert verify_key_belongs_to_tenant(key, centre_id=c_a["id"]) is True
    assert verify_key_belongs_to_tenant(key, centre_id=c_b["id"]) is False
    assert verify_key_belongs_to_tenant(f"{key}/../../secret", centre_id=c_a["id"]) is False
    with pytest.raises(StorageSecurityError):
        sanitize_filename("../secret.pdf")

    # Audit logs exist and are non-empty.
    with _db() as db:
        logs = db.execute(select(CentreAuditLog)).scalars().all()
        assert len(logs) >= 3
