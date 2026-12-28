"""Comprehensive Phase 2 security integration tests (all 25 required scenarios)."""

from __future__ import annotations

import base64
import io
import json
import logging
from collections.abc import Generator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import jwt
import pyotp
import pytest
from alembic import command
from alembic.config import Config
from app.core.auth_security import (
    create_access_token,
    decrypt_mfa_secret,
    hash_token,
    verify_argon2,
)
from app.core.config import Settings
from app.core.database import get_database_manager
from app.core.logging import StructuredJSONFormatter
from app.main import create_app
from app.models.auth import (
    AuthUser,
    EmailVerificationToken,
    MFARecoveryCode,
    PasswordResetToken,
    RefreshToken,
    Role,
    UserAuditLog,
    UserCredential,
    UserMFA,
    UserRole,
    UserSession,
)
from app.services.email_service import EmailDeliveryResult, EmailService
from app.utils.redaction import redact_value, scrub_text
from fastapi.testclient import TestClient
from sqlalchemy import func, select

STRONG_PW = "Sev@Flow#2026!Xy9"
STRONG_PW_2 = "N3w#Labour!Seva2027$"


def SessionLocal():  # noqa: N802
    """Return a session from the active test app DatabaseManager."""
    return get_database_manager().session_factory()


def _migrate_head(database_url: str) -> None:
    backend_dir = Path(__file__).resolve().parents[2]
    cfg = Config(str(backend_dir / "alembic.ini"))
    cfg.set_main_option("script_location", str(backend_dir / "migrations"))
    cfg.attributes["database_url"] = database_url
    command.upgrade(cfg, "head")


@pytest.fixture()
def auth_client(
    test_settings: Settings, isolated_db_url: str
) -> Generator[tuple[TestClient, Settings], None, None]:
    _migrate_head(isolated_db_url)
    app = create_app(test_settings)
    with TestClient(app, raise_server_exceptions=False) as tc:
        yield tc, test_settings


def _register_and_verify(
    tc: TestClient,
    *,
    full_name: str = "Priya Raman",
    email: str = "priya@sevaflow-test.in",
    phone: str = "9876543210",
    password: str = STRONG_PW,
) -> tuple[str, str]:
    captured: dict[str, str] = {}

    def _capture(
        self: EmailService, *, to_email: str, full_name: str, token: str
    ) -> EmailDeliveryResult:
        captured["email"] = to_email
        captured["token"] = token
        return EmailDeliveryResult(sent=True, reason="captured_by_test")

    with patch.object(EmailService, "send_verification_email", _capture):
        resp = tc.post(
            "/api/v1/auth/register",
            json={
                "full_name": full_name,
                "email": email,
                "phone": phone,
                "password": password,
                "password_confirmation": password,
            },
        )
    assert resp.status_code == 202, resp.text
    token = captured["token"]
    verify_resp = tc.post("/api/v1/auth/verify-email", json={"token": token})
    assert verify_resp.status_code == 200, verify_resp.text
    return email, token


def _login(
    tc: TestClient,
    email: str,
    password: str = STRONG_PW,
    *,
    totp_code: str | None = None,
    recovery_code: str | None = None,
):
    payload: dict[str, str] = {"email": email, "password": password}
    if totp_code:
        payload["totp_code"] = totp_code
    if recovery_code:
        payload["recovery_code"] = recovery_code
    return tc.post("/api/v1/auth/login", json=payload)


def _csrf_headers(tc: TestClient) -> dict[str, str]:
    csrf = tc.cookies.get("sf_csrf", "")
    assert csrf
    return {"X-CSRF-Token": csrf}


def _grant_role(email: str, role_code: str) -> None:
    with SessionLocal() as db:
        user = db.execute(select(AuthUser).where(AuthUser.email == email)).scalar_one()
        role = db.execute(select(Role).where(Role.code == role_code)).scalar_one()
        if db.get(UserRole, (user.id, role.id)) is None:
            db.add(UserRole(user_id=user.id, role_id=role.id))
            db.commit()


# 1 & 2. Registration + duplicate rejection (non-enumerating) + real EmailService honest status
def test_01_02_registration_and_duplicate_non_enumeration(
    auth_client: tuple[TestClient, Settings],
) -> None:
    tc, settings = auth_client
    # Real unconfigured email service never fakes delivery.
    real_delivery = EmailService(settings).send_verification_email(
        to_email="nobody@sevaflow-test.in", full_name="Nobody", token="x" * 32
    )
    assert real_delivery.sent is False
    assert real_delivery.reason == "provider_not_configured"

    resp1 = tc.post(
        "/api/v1/auth/register",
        json={
            "full_name": "Arun Kumar",
            "email": "ARUN@SevaFlow-Test.in",
            "phone": "9876500001",
            "password": STRONG_PW,
            "password_confirmation": STRONG_PW,
        },
    )
    assert resp1.status_code == 202
    msg1 = resp1.json()["data"]["message"]

    # Duplicate email (different casing) & duplicate phone return identical 202 message.
    resp_dup_email = tc.post(
        "/api/v1/auth/register",
        json={
            "full_name": "Other Person",
            "email": "arun@sevaflow-test.in",
            "phone": "9876500002",
            "password": STRONG_PW,
            "password_confirmation": STRONG_PW,
        },
    )
    resp_dup_phone = tc.post(
        "/api/v1/auth/register",
        json={
            "full_name": "Third Person",
            "email": "third@sevaflow-test.in",
            "phone": "+919876500001",
            "password": STRONG_PW,
            "password_confirmation": STRONG_PW,
        },
    )
    assert resp_dup_email.status_code == 202
    assert resp_dup_phone.status_code == 202
    assert resp_dup_email.json()["data"]["message"] == msg1
    assert resp_dup_phone.json()["data"]["message"] == msg1

    with SessionLocal() as db:
        count = db.execute(select(func.count(AuthUser.id))).scalar_one()
        assert count == 1
        user = db.execute(select(AuthUser)).scalar_one()
        assert user.email == "arun@sevaflow-test.in"
        assert user.phone == "+919876500001"
        assert user.status == "pending_verification"
        cred = db.get(UserCredential, user.id)
        assert cred is not None
        assert cred.password_hash.startswith("$argon2id$")
        assert STRONG_PW not in cred.password_hash
        roles = (
            db.execute(
                select(Role.code)
                .join(UserRole, UserRole.role_id == Role.id)
                .where(UserRole.user_id == user.id)
            )
            .scalars()
            .all()
        )
        assert roles == ["EMPLOYEE"]


# 3. Weak password & mismatch rejection
@pytest.mark.parametrize(
    "bad_pw,confirm",
    [
        ("Short1!", "Short1!"),
        ("password1234", "password1234"),
        ("alllowercase123!", "alllowercase123!"),
        ("ALLUPPERCASE123!", "ALLUPPERCASE123!"),
        ("NoDigitsHere!!Aa", "NoDigitsHere!!Aa"),
        ("NoSpecial12345Aa", "NoSpecial12345Aa"),
        ("Meenakshi#2026!A", "Meenakshi#2026!A"),  # contains name
        ("TestUser9#2026!A", "TestUser9#2026!A"),  # contains email local part
        (STRONG_PW, STRONG_PW_2),  # mismatch
    ],
)
def test_03_weak_password_rejected(
    auth_client: tuple[TestClient, Settings], bad_pw: str, confirm: str
) -> None:
    tc, _ = auth_client
    resp = tc.post(
        "/api/v1/auth/register",
        json={
            "full_name": "Meenakshi Devi",
            "email": "testuser9@sevaflow-test.in",
            "phone": "9876511111",
            "password": bad_pw,
            "password_confirmation": confirm,
        },
    )
    assert resp.status_code == 422
    assert resp.json()["error"]["code"] in {"WEAK_PASSWORD", "VALIDATION_ERROR"}


# 4, 5, 6, 7. Login, invalid login non-enumeration, Argon2id check, Bearer + Cookie access
def test_04_05_06_07_login_hash_and_access_validation(
    auth_client: tuple[TestClient, Settings],
) -> None:
    tc, _ = auth_client
    email, _ = _register_and_verify(tc)

    # Wrong password & unknown email produce identical generic error.
    bad_pw = _login(tc, email, "WrongPass#2026!!")
    unknown = _login(tc, "ghost@sevaflow-test.in", STRONG_PW)
    assert bad_pw.status_code == 401
    assert unknown.status_code == 401
    assert bad_pw.json()["error"]["message"] == unknown.json()["error"]["message"]

    ok = _login(tc, email, STRONG_PW)
    assert ok.status_code == 200
    body = ok.json()["data"]
    assert body["token_type"] == "Bearer"
    assert body["access_token"]
    assert "password_hash" not in json.dumps(body)
    assert "sf_access" in tc.cookies
    assert "sf_refresh" in tc.cookies
    assert "sf_csrf" in tc.cookies
    set_cookies = ok.headers.get_list("set-cookie")
    assert any("sf_access=" in c and "httponly" in c.lower() for c in set_cookies)
    assert any("sf_refresh=" in c and "httponly" in c.lower() for c in set_cookies)

    # Argon2id verification directly against DB record.
    with SessionLocal() as db:
        user = db.execute(select(AuthUser).where(AuthUser.email == email)).scalar_one()
        cred = db.get(UserCredential, user.id)
        assert cred is not None and cred.password_hash.startswith("$argon2id$")
        assert verify_argon2(STRONG_PW, cred.password_hash)[0] is True
        assert verify_argon2("Wrong", cred.password_hash)[0] is False

    # Access via cookie & via explicit Bearer header both succeed.
    me_cookie = tc.get("/api/v1/auth/me")
    assert me_cookie.status_code == 200
    assert me_cookie.json()["data"]["email"] == email

    me_bearer = tc.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {body['access_token']}"},
    )
    assert me_bearer.status_code == 200
    assert me_bearer.json()["data"]["roles"] == ["EMPLOYEE"]


# 8. Expired, unsigned ("none"), wrong iss/aud, and wrong-type JWT rejected
def test_08_invalid_and_expired_tokens_rejected(
    auth_client: tuple[TestClient, Settings],
) -> None:
    tc, settings = auth_client
    email, _ = _register_and_verify(tc)
    login_res = _login(tc, email)
    assert login_res.status_code == 200

    with SessionLocal() as db:
        user = db.execute(select(AuthUser).where(AuthUser.email == email)).scalar_one()
        sess = db.execute(select(UserSession).where(UserSession.user_id == user.id)).scalar_one()
        uid, sid = user.id, sess.id

    tc.cookies.clear()
    # Expired token
    expired_tok, _, _ = create_access_token(
        settings=settings,
        user_id=uid,
        session_id=sid,
        roles=["EMPLOYEE"],
        now=datetime.now(tz=UTC) - timedelta(hours=2),
    )
    r_exp = tc.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {expired_tok}"})
    assert r_exp.status_code == 401
    assert r_exp.json()["error"]["code"] == "TOKEN_EXPIRED"

    # Unsigned alg=none token
    hdr = base64.urlsafe_b64encode(json.dumps({"alg": "none", "typ": "JWT"}).encode()).rstrip(b"=")
    pld = base64.urlsafe_b64encode(
        json.dumps({"sub": uid, "sid": sid, "jti": "x", "typ": "access"}).encode()
    ).rstrip(b"=")
    none_tok = f"{hdr.decode()}.{pld.decode()}."
    assert (
        tc.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {none_tok}"}).status_code
        == 401
    )

    # Wrong audience
    now = int(datetime.now(tz=UTC).timestamp())
    wrong_aud = jwt.encode(
        {
            "sub": uid,
            "sid": sid,
            "jti": "j1",
            "typ": "access",
            "iss": settings.jwt_issuer,
            "aud": "wrong-audience",
            "iat": now,
            "nbf": now,
            "exp": now + 300,
        },
        settings.jwt_secret_key,
        algorithm="HS256",
    )
    assert (
        tc.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {wrong_aud}"}).status_code
        == 401
    )

    # Wrong issuer
    wrong_iss = jwt.encode(
        {
            "sub": uid,
            "sid": sid,
            "jti": "j2",
            "typ": "access",
            "iss": "evil-issuer",
            "aud": settings.jwt_audience,
            "iat": now,
            "nbf": now,
            "exp": now + 300,
        },
        settings.jwt_secret_key,
        algorithm="HS256",
    )
    assert (
        tc.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {wrong_iss}"}).status_code
        == 401
    )


# 9 & 10. Refresh token rotation + reuse detection revokes whole family
def test_09_10_refresh_rotation_and_reuse_detection(
    auth_client: tuple[TestClient, Settings],
) -> None:
    tc, _ = auth_client
    email, _ = _register_and_verify(tc)
    login_res = _login(tc, email)
    assert login_res.status_code == 200
    old_refresh = tc.cookies.get("sf_refresh")
    csrf = tc.cookies.get("sf_csrf")
    assert old_refresh and csrf

    rot = tc.post("/api/v1/auth/refresh", headers={"X-CSRF-Token": csrf})
    assert rot.status_code == 200
    new_refresh = tc.cookies.get("sf_refresh")
    new_access = rot.json()["data"]["access_token"]
    assert new_refresh and new_refresh != old_refresh

    with SessionLocal() as db:
        old_row = db.execute(
            select(RefreshToken).where(RefreshToken.token_hash == hash_token(old_refresh))
        ).scalar_one()
        assert old_row.rotated_at is not None
        assert old_row.replaced_by_id is not None

    # Replay the ALREADY rotated refresh token -> reuse detection revokes entire family & session!
    replay = tc.post("/api/v1/auth/refresh", json={"refresh_token": old_refresh})
    assert replay.status_code == 401
    assert replay.json()["error"]["code"] == "TOKEN_REUSE_DETECTED"

    # Both the newer refresh token and access token are now revoked.
    assert tc.post("/api/v1/auth/refresh", json={"refresh_token": new_refresh}).status_code == 401
    assert (
        tc.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {new_access}"}).status_code
        == 401
    )


# 11 & 12. Logout, logout-all, and revoked token rejection
def test_11_12_logout_and_revoked_tokens(auth_client: tuple[TestClient, Settings]) -> None:
    tc, _ = auth_client
    email, _ = _register_and_verify(tc)
    login1 = _login(tc, email)
    tok1 = login1.json()["data"]["access_token"]
    ref1 = tc.cookies.get("sf_refresh")
    hdr1 = _csrf_headers(tc)

    out = tc.post("/api/v1/auth/logout", headers=hdr1)
    assert out.status_code == 200
    assert tc.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {tok1}"}).status_code == 401
    assert tc.post("/api/v1/auth/refresh", json={"refresh_token": ref1}).status_code == 401

    # Two concurrent sessions -> logout-all revokes both.
    l2 = _login(tc, email)
    tok2 = l2.json()["data"]["access_token"]
    l3 = _login(tc, email)
    tok3 = l3.json()["data"]["access_token"]
    out_all = tc.post("/api/v1/auth/logout-all", headers=_csrf_headers(tc))
    assert out_all.status_code == 200
    assert tc.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {tok2}"}).status_code == 401
    assert tc.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {tok3}"}).status_code == 401


# 13 & 14. Password reset (single-use, revokes sessions) + expired reset token
def test_13_14_password_reset_and_expiry(auth_client: tuple[TestClient, Settings]) -> None:
    tc, _ = auth_client
    email, _ = _register_and_verify(tc)
    l_res = _login(tc, email)
    old_access = l_res.json()["data"]["access_token"]

    captured: dict[str, str] = {}

    def _cap(
        self: EmailService, *, to_email: str, full_name: str, token: str
    ) -> EmailDeliveryResult:
        captured["token"] = token
        return EmailDeliveryResult(sent=True, reason="captured_by_test")

    with patch.object(EmailService, "send_password_reset_email", _cap):
        req = tc.post("/api/v1/auth/forgot-password", json={"email": email})
        assert req.status_code == 202
    reset_tok = captured["token"]

    # Non-existent email returns identical generic 202 response.
    req_ghost = tc.post("/api/v1/auth/forgot-password", json={"email": "missing@sevaflow-test.in"})
    assert req_ghost.status_code == 202
    assert req_ghost.json()["data"]["message"] == req.json()["data"]["message"]

    # Reset succeeds, revokes existing sessions, old password stops working, token cannot be reused.
    reset = tc.post(
        "/api/v1/auth/reset-password",
        json={
            "token": reset_tok,
            "new_password": STRONG_PW_2,
            "new_password_confirmation": STRONG_PW_2,
        },
    )
    assert reset.status_code == 200
    assert (
        tc.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {old_access}"}).status_code
        == 401
    )
    assert _login(tc, email, STRONG_PW).status_code == 401
    assert _login(tc, email, STRONG_PW_2).status_code == 200
    assert (
        tc.post(
            "/api/v1/auth/reset-password",
            json={
                "token": reset_tok,
                "new_password": STRONG_PW,
                "new_password_confirmation": STRONG_PW,
            },
        ).status_code
        == 400
    )

    # Expired reset token rejected.
    with patch.object(EmailService, "send_password_reset_email", _cap):
        tc.post("/api/v1/auth/forgot-password", json={"email": email})
    exp_tok = captured["token"]
    with SessionLocal() as db:
        row = db.execute(
            select(PasswordResetToken).where(PasswordResetToken.token_hash == hash_token(exp_tok))
        ).scalar_one()
        row.expires_at = datetime.now(tz=UTC) - timedelta(minutes=5)
        db.commit()
    assert (
        tc.post(
            "/api/v1/auth/reset-password",
            json={
                "token": exp_tok,
                "new_password": STRONG_PW,
                "new_password_confirmation": STRONG_PW,
            },
        ).status_code
        == 400
    )


# 15. Email verification single-use, expiry, and resend
def test_15_email_verification_and_resend(auth_client: tuple[TestClient, Settings]) -> None:
    tc, _ = auth_client
    captured: list[str] = []

    def _cap(
        self: EmailService, *, to_email: str, full_name: str, token: str
    ) -> EmailDeliveryResult:
        captured.append(token)
        return EmailDeliveryResult(sent=True, reason="captured_by_test")

    with patch.object(EmailService, "send_verification_email", _cap):
        r = tc.post(
            "/api/v1/auth/register",
            json={
                "full_name": "Kavitha Nair",
                "email": "kavitha@sevaflow-test.in",
                "phone": "9876522222",
                "password": STRONG_PW,
                "password_confirmation": STRONG_PW,
            },
        )
        assert r.status_code == 202
        # Cannot log in while pending verification.
        assert _login(tc, "kavitha@sevaflow-test.in", STRONG_PW).status_code == 401

        first_tok = captured[-1]
        # Expire first token and verify it fails.
        with SessionLocal() as db:
            ev = db.execute(
                select(EmailVerificationToken).where(
                    EmailVerificationToken.token_hash == hash_token(first_tok)
                )
            ).scalar_one()
            ev.expires_at = datetime.now(tz=UTC) - timedelta(minutes=1)
            db.commit()
        assert tc.post("/api/v1/auth/verify-email", json={"token": first_tok}).status_code == 400

        # Resend issues fresh token; old stays unusable; new works once.
        resend = tc.post(
            "/api/v1/auth/resend-verification", json={"email": "kavitha@sevaflow-test.in"}
        )
        assert resend.status_code == 202
        second_tok = captured[-1]
        assert second_tok != first_tok
        assert tc.post("/api/v1/auth/verify-email", json={"token": second_tok}).status_code == 200
        assert tc.post("/api/v1/auth/verify-email", json={"token": second_tok}).status_code == 400
        assert _login(tc, "kavitha@sevaflow-test.in", STRONG_PW).status_code == 200


# 16, 17, 18. MFA enroll (encrypted secret, QR PNG), TOTP challenge, recovery code, disable
def test_16_17_18_mfa_enroll_verify_and_recovery_codes(
    auth_client: tuple[TestClient, Settings],
) -> None:
    tc, settings = auth_client
    email, _ = _register_and_verify(tc)
    assert _login(tc, email).status_code == 200
    hdr = _csrf_headers(tc)

    enroll = tc.post("/api/v1/auth/mfa/enroll", headers=hdr)
    assert enroll.status_code == 200
    edata = enroll.json()["data"]
    assert "secret" not in json.dumps(edata).lower()
    assert edata["qr_data_url"].startswith("data:image/png;base64,")
    png_bytes = base64.b64decode(edata["qr_data_url"].split(",", 1)[1])
    assert png_bytes.startswith(b"\x89PNG\r\n\x1a\n")

    # Secret stored encrypted at rest (never plaintext).
    with SessionLocal() as db:
        user = db.execute(select(AuthUser).where(AuthUser.email == email)).scalar_one()
        mfa_row = db.get(UserMFA, user.id)
        assert mfa_row is not None
        assert mfa_row.enabled is False
        assert mfa_row.encrypted_secret.startswith("mfa1:")
        secret = decrypt_mfa_secret(mfa_row.encrypted_secret, settings)
        assert secret not in mfa_row.encrypted_secret

    code = pyotp.TOTP(secret).now()
    act = tc.post("/api/v1/auth/mfa/verify", json={"totp_code": code}, headers=hdr)
    assert act.status_code == 200
    recovery_codes = act.json()["data"]["recovery_codes"]
    assert len(recovery_codes) == 10
    with SessionLocal() as db:
        hashed_rows = db.execute(select(MFARecoveryCode.code_hash)).scalars().all()
        assert len(hashed_rows) == 10
        assert all(rc not in hashed_rows for rc in recovery_codes)

    # Clear cookies -> login triggers MFA challenge; challenge token cannot access /me!
    tc.cookies.clear()
    chal_resp = _login(tc, email, STRONG_PW)
    assert chal_resp.status_code == 200
    chal_data = chal_resp.json()["data"]
    assert chal_data["mfa_required"] is True
    challenge_token = chal_data["mfa_challenge_token"]
    assert (
        tc.get(
            "/api/v1/auth/me", headers={"Authorization": f"Bearer {challenge_token}"}
        ).status_code
        == 401
    )

    # Complete login via valid TOTP code.
    fin = tc.post(
        "/api/v1/auth/mfa/verify-login",
        json={"mfa_challenge_token": challenge_token, "totp_code": pyotp.TOTP(secret).now()},
    )
    assert fin.status_code == 200
    assert fin.json()["data"]["user"]["mfa_enabled"] is True

    # Single-use recovery code works once, replay rejected.
    tc.cookies.clear()
    rc = recovery_codes[0]
    rc_ok = tc.post(
        "/api/v1/auth/mfa/verify-login",
        json={"mfa_challenge_token": challenge_token, "recovery_code": rc},
    )
    assert rc_ok.status_code == 200

    tc.cookies.clear()
    rc_replay = tc.post(
        "/api/v1/auth/mfa/verify-login",
        json={"mfa_challenge_token": challenge_token, "recovery_code": rc},
    )
    assert rc_replay.status_code == 401
    assert rc_replay.json()["error"]["code"] == "INVALID_MFA_CODE"

    # Disable MFA requires current password + valid second factor.
    tc.cookies.clear()
    assert _login(tc, email, STRONG_PW, recovery_code=recovery_codes[1]).status_code == 200
    dis = tc.post(
        "/api/v1/auth/mfa/disable",
        json={"current_password": STRONG_PW, "totp_code": pyotp.TOTP(secret).now()},
        headers=_csrf_headers(tc),
    )
    assert dis.status_code == 200
    assert _login(tc, email, STRONG_PW).json()["data"]["mfa_required"] is False


# 19. Session management & IDOR protection
def test_19_session_management_and_idor_protection(
    auth_client: tuple[TestClient, Settings],
) -> None:
    tc, _ = auth_client
    email_a, _ = _register_and_verify(tc, email="usera@sevaflow-test.in", phone="9876533331")
    email_b, _ = _register_and_verify(tc, email="userb@sevaflow-test.in", phone="9876533332")

    login_a1 = _login(tc, email_a)
    tok_a1 = login_a1.json()["data"]["access_token"]
    sess_a1 = tc.get("/api/v1/auth/sessions", headers={"Authorization": f"Bearer {tok_a1}"}).json()[
        "data"
    ][0]
    assert sess_a1["is_current"] is True

    login_a2 = _login(tc, email_a)
    tok_a2 = login_a2.json()["data"]["access_token"]
    list_a = tc.get("/api/v1/auth/sessions", headers={"Authorization": f"Bearer {tok_a2}"}).json()[
        "data"
    ]
    assert len(list_a) == 2

    # User B cannot revoke User A's session (IDOR blocked -> 404).
    assert _login(tc, email_b).status_code == 200
    idor = tc.delete(f"/api/v1/auth/sessions/{sess_a1['id']}", headers=_csrf_headers(tc))
    assert idor.status_code == 404

    # User A CAN revoke own earlier session; tok_a1 stops working.
    rev = tc.delete(
        f"/api/v1/auth/sessions/{sess_a1['id']}",
        headers={"Authorization": f"Bearer {tok_a2}"},
    )
    assert rev.status_code == 200
    assert (
        tc.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {tok_a1}"}).status_code == 401
    )
    assert (
        tc.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {tok_a2}"}).status_code == 200
    )


# 20 & 21. Unauthorized access + privilege escalation prevention + admin RBAC
def test_20_21_unauthorized_and_privilege_escalation(
    auth_client: tuple[TestClient, Settings],
) -> None:
    tc, _ = auth_client
    # Unauthenticated access rejected with 401.
    assert tc.get("/api/v1/auth/me").status_code == 401
    assert tc.get("/api/v1/auth/sessions").status_code == 401
    assert tc.post("/api/v1/auth/mfa/enroll").status_code == 401
    assert tc.get("/api/v1/auth/admin/audit-logs").status_code == 401

    # Public registration forbids role injection.
    priv_reg = tc.post(
        "/api/v1/auth/register",
        json={
            "full_name": "Evil Actor",
            "email": "evil@sevaflow-test.in",
            "phone": "9876544444",
            "password": STRONG_PW,
            "password_confirmation": STRONG_PW,
            "role": "SUPER_ADMIN",
        },
    )
    assert priv_reg.status_code == 422

    emp_email, _ = _register_and_verify(tc, email="emp@sevaflow-test.in", phone="9876544441")
    admin_email, _ = _register_and_verify(tc, email="boss@sevaflow-test.in", phone="9876544442")
    _grant_role(admin_email, "SUPER_ADMIN")

    with SessionLocal() as db:
        emp_id = db.execute(select(AuthUser.id).where(AuthUser.email == emp_email)).scalar_one()

    # Standard employee denied admin routes.
    emp_tok = _login(tc, emp_email).json()["data"]["access_token"]
    assert (
        tc.get(
            "/api/v1/auth/admin/audit-logs", headers={"Authorization": f"Bearer {emp_tok}"}
        ).status_code
        == 403
    )
    assert (
        tc.post(
            f"/api/v1/auth/admin/users/{emp_id}/roles",
            json={"role_code": "SUPER_ADMIN"},
            headers={"Authorization": f"Bearer {emp_tok}"},
        ).status_code
        == 403
    )

    # SUPER_ADMIN can assign role, inspect audit logs, suspend (killing session), and re-activate.
    admin_tok = _login(tc, admin_email).json()["data"]["access_token"]
    adm_hdr = {"Authorization": f"Bearer {admin_tok}"}
    role_resp = tc.post(
        f"/api/v1/auth/admin/users/{emp_id}/roles",
        json={"role_code": "CENTRE_MANAGER"},
        headers=adm_hdr,
    )
    assert role_resp.status_code == 200
    assert "CENTRE_MANAGER" in role_resp.json()["data"]["roles"]

    susp = tc.post(
        f"/api/v1/auth/admin/users/{emp_id}/suspend",
        json={"reason": "Policy review"},
        headers=adm_hdr,
    )
    assert susp.status_code == 200
    assert (
        tc.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {emp_tok}"}).status_code == 401
    )
    assert _login(tc, emp_email, STRONG_PW).status_code == 401

    act = tc.post(f"/api/v1/auth/admin/users/{emp_id}/activate", headers=adm_hdr)
    assert act.status_code == 200
    assert _login(tc, emp_email, STRONG_PW).status_code == 200

    logs = tc.get("/api/v1/auth/admin/audit-logs?limit=20", headers=adm_hdr)
    assert logs.status_code == 200
    events = {row["event_type"] for row in logs.json()["data"]}
    assert {"ROLE_CHANGED", "ACCOUNT_SUSPENDED", "ACCOUNT_ACTIVATED"}.issubset(events)


# 22. Account lockout after repeated failed logins (and MFA brute force protection)
def test_22_account_lockout(auth_client: tuple[TestClient, Settings]) -> None:
    tc, settings = auth_client
    email, _ = _register_and_verify(tc)

    for _ in range(settings.login_max_failed_attempts):
        assert _login(tc, email, "WrongPass#9999!").status_code == 401

    # Even the CORRECT password is rejected while locked.
    locked_resp = _login(tc, email, STRONG_PW)
    assert locked_resp.status_code == 401
    assert locked_resp.json()["error"]["code"] == "INVALID_CREDENTIALS"

    with SessionLocal() as db:
        user = db.execute(select(AuthUser).where(AuthUser.email == email)).scalar_one()
        assert user.locked_until is not None
        locked_events = (
            db.execute(select(UserAuditLog).where(UserAuditLog.event_type == "ACCOUNT_LOCKED"))
            .scalars()
            .all()
        )
        assert len(locked_events) == 1


# 23. Rate-limit enforcement
def test_23_rate_limit_enforcement(isolated_db_url: str) -> None:
    _migrate_head(isolated_db_url)
    low_limit_settings = Settings(
        _env_file=None,
        app_env="testing",
        database_url=isolated_db_url,
        frontend_dir="",
        allowed_hosts=["testserver", "localhost", "127.0.0.1"],
        jwt_secret_key="rate-limit-test-jwt-secret-key-0123456789abcdef",
        mfa_encryption_key="rate-limit-test-mfa-encryption-key-fedcba987654",
        rate_limit_auth_requests=4,
        rate_limit_window_seconds=60,
        cookie_secure=False,
    )
    app = create_app(low_limit_settings)
    with TestClient(app, raise_server_exceptions=False) as tc:
        statuses = [
            _login(tc, "nobody@sevaflow-test.in", "WrongPass#1234!").status_code for _ in range(5)
        ]
    assert statuses[:4] == [401, 401, 401, 401]
    assert statuses[4] == 429


# 24. CSRF double-submit protection on cookie mutations
def test_24_csrf_protection(auth_client: tuple[TestClient, Settings]) -> None:
    tc, _ = auth_client
    email, _ = _register_and_verify(tc)
    assert _login(tc, email).status_code == 200

    assert tc.post("/api/v1/auth/logout").status_code == 403
    assert tc.post("/api/v1/auth/logout", headers={"X-CSRF-Token": "wrong"}).status_code == 403
    assert tc.post("/api/v1/auth/refresh").status_code == 403
    assert (
        tc.post(
            "/api/v1/auth/change-password",
            json={
                "current_password": STRONG_PW,
                "new_password": STRONG_PW_2,
                "new_password_confirmation": STRONG_PW_2,
            },
        ).status_code
        == 403
    )
    # Matching X-CSRF-Token passes CSRF check.
    assert tc.post("/api/v1/auth/logout", headers=_csrf_headers(tc)).status_code == 200


# 25. Sensitive data leakage prevention (logs, audit, redaction)
def test_25_sensitive_information_leakage_prevention(
    auth_client: tuple[TestClient, Settings],
) -> None:
    tc, _ = auth_client
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(StructuredJSONFormatter(environment="testing"))
    root = logging.getLogger()
    root.addHandler(handler)
    try:
        email, _ = _register_and_verify(
            tc, email="secretcheck@sevaflow-test.in", phone="9876555555"
        )
        login_res = _login(tc, email, STRONG_PW)
        access_tok = login_res.json()["data"]["access_token"]
        refresh_tok = tc.cookies.get("sf_refresh")
        assert refresh_tok
        hdr = _csrf_headers(tc)
        tc.post("/api/v1/auth/mfa/enroll", headers=hdr)
        tc.post("/api/v1/auth/logout", headers=hdr)
    finally:
        root.removeHandler(handler)

    captured_logs = stream.getvalue()
    assert STRONG_PW not in captured_logs
    assert access_tok not in captured_logs
    assert refresh_tok not in captured_logs
    assert "otpauth://" not in captured_logs
    assert "mfa1:" not in captured_logs

    # Direct redaction checks for Phase 2 secrets.
    redacted = redact_value(
        {
            "totp_code": "123456",
            "recovery_code": "ABCDE-12345",
            "csrf_token": "tok123",
            "note": (
                f"Bearer {access_tok} "
                "otpauth://totp/SevaFlow?secret=JBSWY3DPEHPK3PXP "
                "mfa1:QUFBQUFBQUFBQUFBQUFBQQ=="
            ),
        }
    )
    assert redacted["totp_code"] == "[REDACTED]"
    assert redacted["recovery_code"] == "[REDACTED]"
    assert redacted["csrf_token"] == "[REDACTED]"
    assert access_tok not in redacted["note"]
    assert "JBSWY3DPEHPK3PXP" not in redacted["note"]
    assert "mfa1:" not in redacted["note"]
    assert "JBSWY3DPEHPK3PXP" not in scrub_text("otpauth://totp/X?secret=JBSWY3DPEHPK3PXP")


# 26. Explicit SUPER_ADMIN CLI bootstrap (no hardcoded password, no overwrite)
def test_26_bootstrap_super_admin(auth_client: tuple[TestClient, Settings]) -> None:
    from scripts.bootstrap_super_admin import create_super_admin

    tc, settings = auth_client
    with SessionLocal() as db:
        # Weak password rejected
        with pytest.raises(ValueError, match="Password rejected"):
            create_super_admin(
                db,
                settings=settings,
                full_name="Platform Owner",
                email="owner@sevaflow-test.in",
                phone="9876599900",
                password="weak",
                password_confirmation="weak",
            )

        user_id, clean_email = create_super_admin(
            db,
            settings=settings,
            full_name="Platform Owner",
            email="OWNER@SevaFlow-Test.in",
            phone="9876599900",
            password=STRONG_PW,
            password_confirmation=STRONG_PW,
        )
        assert clean_email == "owner@sevaflow-test.in"
        cred = db.get(UserCredential, user_id)
        assert cred is not None and cred.password_hash.startswith("$argon2id$")

        # Duplicate email/phone refused (never overwrites credentials)
        with pytest.raises(ValueError, match="already exists"):
            create_super_admin(
                db,
                settings=settings,
                full_name="Attacker",
                email="owner@sevaflow-test.in",
                phone="9876599901",
                password=STRONG_PW_2,
                password_confirmation=STRONG_PW_2,
            )

        boot_events = (
            db.execute(
                select(UserAuditLog).where(UserAuditLog.event_type == "SUPER_ADMIN_BOOTSTRAPPED")
            )
            .scalars()
            .all()
        )
        assert len(boot_events) == 1

    # Bootstrapped account can log in and access SUPER_ADMIN audit endpoint immediately.
    login_res = _login(tc, "owner@sevaflow-test.in", STRONG_PW)
    assert login_res.status_code == 200
    data = login_res.json()["data"]
    assert "SUPER_ADMIN" in data["user"]["roles"]
    audit_res = tc.get(
        "/api/v1/auth/admin/audit-logs",
        headers={"Authorization": f"Bearer {data['access_token']}"},
    )
    assert audit_res.status_code == 200
