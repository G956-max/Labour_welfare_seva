"""Phase 2 PostgreSQL-backed authentication, session, MFA, RBAC, and audit service."""

from __future__ import annotations

import base64
import io
import json
import logging
import time
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import jwt
import pyotp
import qrcode
from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.auth_security import (
    DUMMY_ARGON2_HASH,
    constant_time_equal,
    create_access_token,
    create_mfa_challenge_token,
    decode_jwt_token,
    decrypt_mfa_secret,
    encrypt_mfa_secret,
    generate_opaque_token,
    generate_recovery_codes,
    hash_argon2,
    hash_token,
    mask_ip,
    normalize_email,
    normalize_phone,
    normalize_recovery_code,
    validate_email_address,
    validate_password_policy,
    validate_phone_number,
    verify_argon2,
)
from app.core.config import Settings
from app.core.exceptions import AppError, NotFoundError
from app.models.auth import (
    AuthUser,
    EmailVerificationToken,
    LoginAttempt,
    MFARecoveryCode,
    PasswordResetToken,
    Permission,
    RateLimitBucket,
    RefreshToken,
    Role,
    RolePermission,
    UserAuditLog,
    UserCredential,
    UserMFA,
    UserRole,
    UserSession,
)
from app.services.email_service import EmailService
from app.utils.redaction import redact_value

logger = logging.getLogger(__name__)


def _utcnow() -> datetime:
    return datetime.now(tz=UTC)


def _as_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


# ---------- DB-backed rate limiter ----------
def enforce_rate_limit(
    db: Session,
    *,
    bucket_key: str,
    limit: int,
    window_seconds: int,
) -> None:
    now_sec = int(time.time())
    bucket = db.get(RateLimitBucket, bucket_key)
    if bucket is None:
        try:
            db.add(RateLimitBucket(bucket_key=bucket_key, window_start=now_sec, count=1))
            db.commit()
            return
        except IntegrityError:
            db.rollback()
            bucket = db.get(RateLimitBucket, bucket_key)
            if bucket is None:
                return
    if now_sec - bucket.window_start >= window_seconds:
        bucket.window_start = now_sec
        bucket.count = 1
        db.commit()
        return
    if bucket.count >= limit:
        raise AppError(
            "Too many requests. Please try again later.",
            status_code=429,
            code="RATE_LIMITED",
        )
    bucket.count += 1
    db.commit()


# ---------- Append-only security audit log ----------
def record_audit(
    db: Session,
    *,
    event_type: str,
    user_id: str | None = None,
    actor_user_id: str | None = None,
    ip_address: str | None = None,
    user_agent: str | None = None,
    request_id: str | None = None,
    metadata: dict[str, Any] | None = None,
) -> None:
    safe_meta = json.dumps(redact_value(metadata or {})) if metadata else None
    db.add(
        UserAuditLog(
            user_id=user_id,
            actor_user_id=actor_user_id,
            event_type=event_type,
            ip_masked=mask_ip(ip_address),
            user_agent=(user_agent or "")[:300] or None,
            request_id=request_id,
            metadata_json=safe_meta,
        )
    )


# ---------- RBAC loaders ----------
def get_user_roles_and_permissions(db: Session, user_id: str) -> tuple[list[str], list[str]]:
    role_rows = (
        db.execute(
            select(Role.code)
            .join(UserRole, UserRole.role_id == Role.id)
            .where(UserRole.user_id == user_id)
        )
        .scalars()
        .all()
    )
    perm_rows = (
        db.execute(
            select(Permission.code)
            .join(RolePermission, RolePermission.permission_id == Permission.id)
            .join(UserRole, UserRole.role_id == RolePermission.role_id)
            .where(UserRole.user_id == user_id)
        )
        .scalars()
        .all()
    )
    return sorted(set(role_rows)), sorted(set(perm_rows))


def is_mfa_enabled(db: Session, user_id: str) -> bool:
    mfa = db.get(UserMFA, user_id)
    return bool(mfa and mfa.enabled)


def serialize_user_profile(db: Session, user: AuthUser) -> dict[str, Any]:
    roles, perms = get_user_roles_and_permissions(db, user.id)
    return {
        "id": user.id,
        "full_name": user.full_name,
        "email": user.email,
        "phone": user.phone,
        "status": user.status,
        "email_verified": user.email_verified_at is not None,
        "mfa_enabled": is_mfa_enabled(db, user.id),
        "roles": roles,
        "permissions": perms,
        "last_login_at": _as_utc(user.last_login_at),
        "created_at": _as_utc(user.created_at),
    }


def _issue_session_and_tokens(
    db: Session,
    *,
    user: AuthUser,
    settings: Settings,
    ip_address: str | None,
    user_agent: str | None,
) -> tuple[UserSession, str, str, int]:
    now = _utcnow()
    refresh_exp = now + timedelta(days=settings.refresh_token_expire_days)
    session = UserSession(
        user_id=user.id,
        created_at=now,
        last_activity_at=now,
        expires_at=refresh_exp,
        user_agent=(user_agent or "")[:300] or None,
        ip_masked=mask_ip(ip_address),
    )
    db.add(session)
    db.flush()

    raw_refresh = generate_opaque_token(32)
    family_id = str(uuid.uuid4())
    db.add(
        RefreshToken(
            user_id=user.id,
            session_id=session.id,
            family_id=family_id,
            token_hash=hash_token(raw_refresh),
            created_at=now,
            expires_at=refresh_exp,
        )
    )

    roles, _ = get_user_roles_and_permissions(db, user.id)
    access_token, _jti, _exp = create_access_token(
        settings=settings,
        user_id=user.id,
        session_id=session.id,
        roles=roles,
        now=now,
    )
    return session, access_token, raw_refresh, settings.access_token_expire_minutes * 60


def revoke_session_and_tokens(
    db: Session,
    *,
    session_id: str,
    reason: str,
) -> None:
    now = _utcnow()
    db.execute(
        update(UserSession)
        .where(UserSession.id == session_id, UserSession.revoked_at.is_(None))
        .values(revoked_at=now, revoke_reason=reason)
    )
    db.execute(
        update(RefreshToken)
        .where(RefreshToken.session_id == session_id, RefreshToken.revoked_at.is_(None))
        .values(revoked_at=now)
    )


def revoke_all_user_sessions(
    db: Session, *, user_id: str, reason: str, exclude_session_id: str | None = None
) -> int:
    now = _utcnow()
    sess_stmt = update(UserSession).where(
        UserSession.user_id == user_id,
        UserSession.revoked_at.is_(None),
    )
    tok_stmt = update(RefreshToken).where(
        RefreshToken.user_id == user_id,
        RefreshToken.revoked_at.is_(None),
    )
    if exclude_session_id:
        sess_stmt = sess_stmt.where(UserSession.id != exclude_session_id)
        tok_stmt = tok_stmt.where(RefreshToken.session_id != exclude_session_id)
    res = db.execute(sess_stmt.values(revoked_at=now, revoke_reason=reason))
    db.execute(tok_stmt.values(revoked_at=now))
    return int(res.rowcount or 0)


def _revoke_token_family(db: Session, *, family_id: str, session_id: str, reason: str) -> None:
    now = _utcnow()
    db.execute(
        update(RefreshToken)
        .where(RefreshToken.family_id == family_id, RefreshToken.revoked_at.is_(None))
        .values(revoked_at=now)
    )
    revoke_session_and_tokens(db, session_id=session_id, reason=reason)


# ---------- Registration & Email Verification ----------
def register_user(
    db: Session,
    *,
    settings: Settings,
    full_name: str,
    email: str,
    phone: str,
    password: str,
    password_confirmation: str,
    ip_address: str | None,
    user_agent: str | None,
    request_id: str | None,
) -> tuple[str, bool]:
    """Register lowest-privilege EMPLOYEE account without enumerating duplicates."""
    clean_name = full_name.strip()
    clean_email = normalize_email(email)
    clean_phone = normalize_phone(phone)

    if validate_email_address(clean_email):
        raise AppError("Enter a valid email address.", status_code=422, code="VALIDATION_ERROR")
    if validate_phone_number(clean_phone):
        raise AppError("Enter a valid phone number.", status_code=422, code="VALIDATION_ERROR")
    if not constant_time_equal(password, password_confirmation):
        raise AppError("Passwords do not match.", status_code=422, code="VALIDATION_ERROR")

    pw_errors = validate_password_policy(
        password,
        min_length=settings.password_min_length,
        email=clean_email,
        full_name=clean_name,
    )
    if pw_errors:
        raise AppError(
            "Password does not meet security requirements.",
            status_code=422,
            code="WEAK_PASSWORD",
            details=[{"field": "password", "message": msg, "type": "policy"} for msg in pw_errors],
        )

    existing = db.execute(
        select(AuthUser).where(
            (func.lower(AuthUser.email) == clean_email) | (AuthUser.phone == clean_phone)
        )
    ).scalar_one_or_none()
    if existing is not None:
        # Generic non-enumerating response: never disclose whether email/phone exists.
        record_audit(
            db,
            event_type="REGISTER_DUPLICATE_IGNORED",
            user_id=existing.id,
            ip_address=ip_address,
            user_agent=user_agent,
            request_id=request_id,
        )
        db.commit()
        return (
            "If the details are eligible, a verification email will be sent shortly.",
            False,
        )

    default_role = db.execute(select(Role).where(Role.code == "EMPLOYEE")).scalar_one()
    raw_token = generate_opaque_token(32)
    now = _utcnow()

    user = AuthUser(
        full_name=clean_name,
        email=clean_email,
        phone=clean_phone,
        status="pending_verification",
    )
    try:
        db.add(user)
        db.flush()
        db.add(
            UserCredential(
                user_id=user.id,
                password_hash=hash_argon2(password),
                algorithm="argon2id",
                password_changed_at=now,
            )
        )
        db.add(UserRole(user_id=user.id, role_id=default_role.id))
        db.add(
            EmailVerificationToken(
                user_id=user.id,
                token_hash=hash_token(raw_token),
                expires_at=now + timedelta(hours=settings.email_verification_expire_hours),
            )
        )
        record_audit(
            db,
            event_type="USER_REGISTERED",
            user_id=user.id,
            actor_user_id=user.id,
            ip_address=ip_address,
            user_agent=user_agent,
            request_id=request_id,
            metadata={"default_role": "EMPLOYEE"},
        )
        db.commit()
    except IntegrityError:
        db.rollback()
        return (
            "If the details are eligible, a verification email will be sent shortly.",
            False,
        )

    delivery = EmailService(settings).send_verification_email(
        to_email=user.email, full_name=user.full_name, token=raw_token
    )
    return (
        "If the details are eligible, a verification email will be sent shortly.",
        delivery.sent,
    )


def verify_email_token(
    db: Session,
    *,
    token: str,
    ip_address: str | None,
    user_agent: str | None,
    request_id: str | None,
) -> None:
    now = _utcnow()
    entry = db.execute(
        select(EmailVerificationToken).where(EmailVerificationToken.token_hash == hash_token(token))
    ).scalar_one_or_none()
    if entry is None or entry.used_at is not None or _as_utc(entry.expires_at) < now:
        raise AppError(
            "Verification token is invalid or expired.", status_code=400, code="INVALID_TOKEN"
        )

    user = db.get(AuthUser, entry.user_id)
    if user is None:
        raise AppError(
            "Verification token is invalid or expired.", status_code=400, code="INVALID_TOKEN"
        )

    entry.used_at = now
    user.email_verified_at = now
    if user.status == "pending_verification":
        user.status = "active"
    record_audit(
        db,
        event_type="EMAIL_VERIFIED",
        user_id=user.id,
        actor_user_id=user.id,
        ip_address=ip_address,
        user_agent=user_agent,
        request_id=request_id,
    )
    db.commit()


def resend_verification(
    db: Session,
    *,
    settings: Settings,
    email: str,
    ip_address: str | None,
    user_agent: str | None,
    request_id: str | None,
) -> str:
    clean_email = normalize_email(email)
    user = db.execute(
        select(AuthUser).where(func.lower(AuthUser.email) == clean_email)
    ).scalar_one_or_none()
    if (
        user is not None
        and user.email_verified_at is None
        and user.status == "pending_verification"
    ):
        now = _utcnow()
        db.execute(
            update(EmailVerificationToken)
            .where(
                EmailVerificationToken.user_id == user.id, EmailVerificationToken.used_at.is_(None)
            )
            .values(used_at=now)
        )
        raw_token = generate_opaque_token(32)
        db.add(
            EmailVerificationToken(
                user_id=user.id,
                token_hash=hash_token(raw_token),
                expires_at=now + timedelta(hours=settings.email_verification_expire_hours),
            )
        )
        record_audit(
            db,
            event_type="EMAIL_VERIFICATION_RESENT",
            user_id=user.id,
            ip_address=ip_address,
            user_agent=user_agent,
            request_id=request_id,
        )
        db.commit()
        EmailService(settings).send_verification_email(
            to_email=user.email, full_name=user.full_name, token=raw_token
        )
    return "If the account requires verification, a new verification email will be sent."


# ---------- MFA verification helper ----------
def _verify_mfa_code(
    db: Session,
    *,
    user_id: str,
    settings: Settings,
    totp_code: str | None,
    recovery_code: str | None,
) -> bool:
    mfa = db.get(UserMFA, user_id)
    if mfa is None or not mfa.enabled:
        return False

    if totp_code:
        secret = decrypt_mfa_secret(mfa.encrypted_secret, settings)
        totp = pyotp.TOTP(secret)
        if totp.verify(totp_code.strip().replace(" ", ""), valid_window=1):
            return True

    if recovery_code:
        norm = normalize_recovery_code(recovery_code)
        if norm:
            code_hash = hash_token(norm)
            row = db.execute(
                select(MFARecoveryCode).where(
                    MFARecoveryCode.user_id == user_id,
                    MFARecoveryCode.code_hash == code_hash,
                    MFARecoveryCode.used_at.is_(None),
                )
            ).scalar_one_or_none()
            if row is not None:
                row.used_at = _utcnow()
                return True
    return False


# ---------- Login & Lockout ----------
def authenticate_login(
    db: Session,
    *,
    settings: Settings,
    email: str,
    password: str,
    totp_code: str | None,
    recovery_code: str | None,
    ip_address: str | None,
    user_agent: str | None,
    request_id: str | None,
) -> dict[str, Any]:
    now = _utcnow()
    clean_email = normalize_email(email)
    masked_ip = mask_ip(ip_address)
    ua = (user_agent or "")[:300] or None

    user = db.execute(
        select(AuthUser).where(func.lower(AuthUser.email) == clean_email)
    ).scalar_one_or_none()

    if user is not None and user.locked_until is not None and _as_utc(user.locked_until) > now:
        db.add(
            LoginAttempt(
                user_id=user.id,
                email_lower=clean_email,
                ip_masked=masked_ip,
                user_agent=ua,
                succeeded=False,
                failure_reason="account_locked",
            )
        )
        record_audit(
            db,
            event_type="LOGIN_BLOCKED_LOCKED",
            user_id=user.id,
            ip_address=ip_address,
            user_agent=user_agent,
            request_id=request_id,
        )
        db.commit()
        raise AppError("Invalid email or password.", status_code=401, code="INVALID_CREDENTIALS")

    cred = db.get(UserCredential, user.id) if user is not None else None
    stored_hash = cred.password_hash if cred is not None else DUMMY_ARGON2_HASH
    valid_pw, needs_rehash = verify_argon2(password, stored_hash)

    if user is None or cred is None or not valid_pw:
        if user is not None:
            user.failed_login_count += 1
            if user.failed_login_count >= settings.login_max_failed_attempts:
                user.locked_until = now + timedelta(minutes=settings.login_lockout_minutes)
                record_audit(
                    db,
                    event_type="ACCOUNT_LOCKED",
                    user_id=user.id,
                    ip_address=ip_address,
                    user_agent=user_agent,
                    request_id=request_id,
                )
        db.add(
            LoginAttempt(
                user_id=user.id if user is not None else None,
                email_lower=clean_email,
                ip_masked=masked_ip,
                user_agent=ua,
                succeeded=False,
                failure_reason="invalid_credentials",
            )
        )
        record_audit(
            db,
            event_type="LOGIN_FAILED",
            user_id=user.id if user is not None else None,
            ip_address=ip_address,
            user_agent=user_agent,
            request_id=request_id,
        )
        db.commit()
        raise AppError("Invalid email or password.", status_code=401, code="INVALID_CREDENTIALS")

    if user.status != "active":
        db.add(
            LoginAttempt(
                user_id=user.id,
                email_lower=clean_email,
                ip_masked=masked_ip,
                user_agent=ua,
                succeeded=False,
                failure_reason=f"status_{user.status}",
            )
        )
        record_audit(
            db,
            event_type="LOGIN_FAILED_INACTIVE",
            user_id=user.id,
            ip_address=ip_address,
            user_agent=user_agent,
            request_id=request_id,
            metadata={"status": user.status},
        )
        db.commit()
        raise AppError("Invalid email or password.", status_code=401, code="INVALID_CREDENTIALS")

    if needs_rehash:
        cred.password_hash = hash_argon2(password)

    # Check MFA challenge if enabled.
    if is_mfa_enabled(db, user.id):
        if not totp_code and not recovery_code:
            challenge_token, _jti, _exp = create_mfa_challenge_token(
                settings=settings, user_id=user.id, now=now
            )
            record_audit(
                db,
                event_type="MFA_CHALLENGE_ISSUED",
                user_id=user.id,
                ip_address=ip_address,
                user_agent=user_agent,
                request_id=request_id,
            )
            db.commit()
            return {"mfa_required": True, "mfa_challenge_token": challenge_token}
        if not _verify_mfa_code(
            db,
            user_id=user.id,
            settings=settings,
            totp_code=totp_code,
            recovery_code=recovery_code,
        ):
            user.failed_login_count += 1
            if user.failed_login_count >= settings.login_max_failed_attempts:
                user.locked_until = now + timedelta(minutes=settings.login_lockout_minutes)
            record_audit(
                db,
                event_type="LOGIN_FAILED_MFA",
                user_id=user.id,
                ip_address=ip_address,
                user_agent=user_agent,
                request_id=request_id,
            )
            db.commit()
            raise AppError("Invalid verification code.", status_code=401, code="INVALID_MFA_CODE")

    # Successful authentication: reset lockout & detect suspicious new IP prefix.
    prior_ips = set(
        db.execute(select(UserSession.ip_masked).where(UserSession.user_id == user.id).limit(20))
        .scalars()
        .all()
    )
    suspicious_ip = bool(prior_ips and masked_ip and masked_ip not in prior_ips)

    user.failed_login_count = 0
    user.locked_until = None
    user.last_login_at = now

    session, access_token, raw_refresh, expires_in = _issue_session_and_tokens(
        db, user=user, settings=settings, ip_address=ip_address, user_agent=user_agent
    )
    db.add(
        LoginAttempt(
            user_id=user.id,
            email_lower=clean_email,
            ip_masked=masked_ip,
            user_agent=ua,
            succeeded=True,
        )
    )
    record_audit(
        db,
        event_type="LOGIN_SUCCEEDED",
        user_id=user.id,
        actor_user_id=user.id,
        ip_address=ip_address,
        user_agent=user_agent,
        request_id=request_id,
        metadata={"session_id": session.id, "new_ip_prefix": suspicious_ip},
    )
    db.commit()

    return {
        "mfa_required": False,
        "access_token": access_token,
        "refresh_token": raw_refresh,
        "expires_in": expires_in,
        "user": serialize_user_profile(db, user),
    }


def complete_mfa_login(
    db: Session,
    *,
    settings: Settings,
    challenge_token: str,
    totp_code: str | None,
    recovery_code: str | None,
    ip_address: str | None,
    user_agent: str | None,
    request_id: str | None,
) -> dict[str, Any]:
    try:
        claims = decode_jwt_token(challenge_token, settings=settings, expected_type="mfa_challenge")
    except jwt.PyJWTError as exc:
        raise AppError(
            "Invalid or expired MFA challenge.", status_code=401, code="INVALID_MFA_CHALLENGE"
        ) from exc

    now = _utcnow()
    user = db.get(AuthUser, str(claims["sub"]))
    if user is None or user.status != "active":
        raise AppError(
            "Invalid or expired MFA challenge.", status_code=401, code="INVALID_MFA_CHALLENGE"
        )

    if user.locked_until is not None and _as_utc(user.locked_until) > now:
        record_audit(
            db,
            event_type="LOGIN_BLOCKED_LOCKED",
            user_id=user.id,
            ip_address=ip_address,
            user_agent=user_agent,
            request_id=request_id,
        )
        db.commit()
        raise AppError(
            "Invalid or expired MFA challenge.", status_code=401, code="INVALID_MFA_CHALLENGE"
        )

    if not _verify_mfa_code(
        db,
        user_id=user.id,
        settings=settings,
        totp_code=totp_code,
        recovery_code=recovery_code,
    ):
        user.failed_login_count += 1
        if user.failed_login_count >= settings.login_max_failed_attempts:
            user.locked_until = now + timedelta(minutes=settings.login_lockout_minutes)
            record_audit(
                db,
                event_type="ACCOUNT_LOCKED",
                user_id=user.id,
                ip_address=ip_address,
                user_agent=user_agent,
                request_id=request_id,
            )
        db.add(
            LoginAttempt(
                user_id=user.id,
                email_lower=user.email.lower(),
                ip_masked=mask_ip(ip_address),
                user_agent=(user_agent or "")[:300] or None,
                succeeded=False,
                failure_reason="invalid_mfa_code",
            )
        )
        record_audit(
            db,
            event_type="MFA_CHALLENGE_FAILED",
            user_id=user.id,
            ip_address=ip_address,
            user_agent=user_agent,
            request_id=request_id,
        )
        db.commit()
        raise AppError("Invalid verification code.", status_code=401, code="INVALID_MFA_CODE")

    user.failed_login_count = 0
    user.locked_until = None
    user.last_login_at = now
    session, access_token, raw_refresh, expires_in = _issue_session_and_tokens(
        db, user=user, settings=settings, ip_address=ip_address, user_agent=user_agent
    )
    db.add(
        LoginAttempt(
            user_id=user.id,
            email_lower=user.email.lower(),
            ip_masked=mask_ip(ip_address),
            user_agent=(user_agent or "")[:300] or None,
            succeeded=True,
        )
    )
    record_audit(
        db,
        event_type="LOGIN_SUCCEEDED_MFA",
        user_id=user.id,
        actor_user_id=user.id,
        ip_address=ip_address,
        user_agent=user_agent,
        request_id=request_id,
        metadata={"session_id": session.id},
    )
    db.commit()
    return {
        "mfa_required": False,
        "access_token": access_token,
        "refresh_token": raw_refresh,
        "expires_in": expires_in,
        "user": serialize_user_profile(db, user),
    }


# ---------- Refresh Rotation & Reuse Detection ----------
def rotate_refresh_token(
    db: Session,
    *,
    settings: Settings,
    raw_refresh_token: str,
    ip_address: str | None,
    user_agent: str | None,
    request_id: str | None,
) -> tuple[str, str, int]:
    now = _utcnow()
    token_row = db.execute(
        select(RefreshToken).where(RefreshToken.token_hash == hash_token(raw_refresh_token))
    ).scalar_one_or_none()
    if token_row is None:
        raise AppError("Invalid refresh token.", status_code=401, code="INVALID_TOKEN")

    # Reuse detection: if an already rotated or revoked token is presented, nuke the whole family!
    if token_row.rotated_at is not None or token_row.revoked_at is not None:
        _revoke_token_family(
            db,
            family_id=token_row.family_id,
            session_id=token_row.session_id,
            reason="refresh_token_reuse_detected",
        )
        record_audit(
            db,
            event_type="REFRESH_TOKEN_REUSE_DETECTED",
            user_id=token_row.user_id,
            ip_address=ip_address,
            user_agent=user_agent,
            request_id=request_id,
            metadata={"family_id": token_row.family_id, "session_id": token_row.session_id},
        )
        db.commit()
        raise AppError(
            "Session revoked for security.", status_code=401, code="TOKEN_REUSE_DETECTED"
        )

    if _as_utc(token_row.expires_at) < now:
        token_row.revoked_at = now
        db.commit()
        raise AppError("Refresh token expired.", status_code=401, code="TOKEN_EXPIRED")

    session = db.get(UserSession, token_row.session_id)
    user = db.get(AuthUser, token_row.user_id)
    if (
        session is None
        or session.revoked_at is not None
        or _as_utc(session.expires_at) < now
        or user is None
        or user.status != "active"
    ):
        raise AppError("Session is no longer active.", status_code=401, code="SESSION_REVOKED")

    new_raw_refresh = generate_opaque_token(32)
    new_exp = now + timedelta(days=settings.refresh_token_expire_days)
    replacement = RefreshToken(
        user_id=user.id,
        session_id=session.id,
        family_id=token_row.family_id,
        token_hash=hash_token(new_raw_refresh),
        created_at=now,
        expires_at=new_exp,
    )
    db.add(replacement)
    db.flush()

    token_row.rotated_at = now
    token_row.replaced_by_id = replacement.id
    session.last_activity_at = now
    session.expires_at = new_exp

    roles, _ = get_user_roles_and_permissions(db, user.id)
    access_token, _jti, _exp = create_access_token(
        settings=settings, user_id=user.id, session_id=session.id, roles=roles, now=now
    )
    db.commit()
    return access_token, new_raw_refresh, settings.access_token_expire_minutes * 60


# ---------- Password Change / Forgot / Reset ----------
def change_password(
    db: Session,
    *,
    settings: Settings,
    user: AuthUser,
    current_session_id: str,
    current_password: str,
    new_password: str,
    new_password_confirmation: str,
    ip_address: str | None,
    user_agent: str | None,
    request_id: str | None,
) -> None:
    cred = db.get(UserCredential, user.id)
    valid, _ = verify_argon2(current_password, cred.password_hash if cred else DUMMY_ARGON2_HASH)
    if cred is None or not valid:
        record_audit(
            db,
            event_type="PASSWORD_CHANGE_FAILED",
            user_id=user.id,
            actor_user_id=user.id,
            ip_address=ip_address,
            user_agent=user_agent,
            request_id=request_id,
        )
        db.commit()
        raise AppError("Current password is incorrect.", status_code=400, code="INVALID_PASSWORD")

    if not constant_time_equal(new_password, new_password_confirmation):
        raise AppError("Passwords do not match.", status_code=422, code="VALIDATION_ERROR")

    pw_errors = validate_password_policy(
        new_password,
        min_length=settings.password_min_length,
        email=user.email,
        full_name=user.full_name,
    )
    if pw_errors:
        raise AppError(
            "Password does not meet security requirements.",
            status_code=422,
            code="WEAK_PASSWORD",
            details=[
                {"field": "new_password", "message": msg, "type": "policy"} for msg in pw_errors
            ],
        )

    cred.password_hash = hash_argon2(new_password)
    cred.password_changed_at = _utcnow()
    revoke_all_user_sessions(
        db, user_id=user.id, reason="password_changed", exclude_session_id=current_session_id
    )
    record_audit(
        db,
        event_type="PASSWORD_CHANGED",
        user_id=user.id,
        actor_user_id=user.id,
        ip_address=ip_address,
        user_agent=user_agent,
        request_id=request_id,
    )
    db.commit()


def request_password_reset(
    db: Session,
    *,
    settings: Settings,
    email: str,
    ip_address: str | None,
    user_agent: str | None,
    request_id: str | None,
) -> str:
    clean_email = normalize_email(email)
    user = db.execute(
        select(AuthUser).where(func.lower(AuthUser.email) == clean_email)
    ).scalar_one_or_none()
    if user is not None and user.status in {"active", "pending_verification"}:
        now = _utcnow()
        db.execute(
            update(PasswordResetToken)
            .where(PasswordResetToken.user_id == user.id, PasswordResetToken.used_at.is_(None))
            .values(used_at=now)
        )
        raw_token = generate_opaque_token(32)
        db.add(
            PasswordResetToken(
                user_id=user.id,
                token_hash=hash_token(raw_token),
                expires_at=now + timedelta(minutes=settings.password_reset_expire_minutes),
            )
        )
        record_audit(
            db,
            event_type="PASSWORD_RESET_REQUESTED",
            user_id=user.id,
            ip_address=ip_address,
            user_agent=user_agent,
            request_id=request_id,
        )
        db.commit()
        EmailService(settings).send_password_reset_email(
            to_email=user.email, full_name=user.full_name, token=raw_token
        )
    return "If an account exists for that email, a password reset link will be sent."


def reset_password_with_token(
    db: Session,
    *,
    settings: Settings,
    token: str,
    new_password: str,
    new_password_confirmation: str,
    ip_address: str | None,
    user_agent: str | None,
    request_id: str | None,
) -> None:
    if not constant_time_equal(new_password, new_password_confirmation):
        raise AppError("Passwords do not match.", status_code=422, code="VALIDATION_ERROR")

    now = _utcnow()
    entry = db.execute(
        select(PasswordResetToken).where(PasswordResetToken.token_hash == hash_token(token))
    ).scalar_one_or_none()
    if entry is None or entry.used_at is not None or _as_utc(entry.expires_at) < now:
        raise AppError("Reset token is invalid or expired.", status_code=400, code="INVALID_TOKEN")

    user = db.get(AuthUser, entry.user_id)
    cred = db.get(UserCredential, entry.user_id)
    if user is None or cred is None:
        raise AppError("Reset token is invalid or expired.", status_code=400, code="INVALID_TOKEN")

    pw_errors = validate_password_policy(
        new_password,
        min_length=settings.password_min_length,
        email=user.email,
        full_name=user.full_name,
    )
    if pw_errors:
        raise AppError(
            "Password does not meet security requirements.",
            status_code=422,
            code="WEAK_PASSWORD",
            details=[
                {"field": "new_password", "message": msg, "type": "policy"} for msg in pw_errors
            ],
        )

    entry.used_at = now
    cred.password_hash = hash_argon2(new_password)
    cred.password_changed_at = now
    user.failed_login_count = 0
    user.locked_until = None
    revoke_all_user_sessions(db, user_id=user.id, reason="password_reset")
    record_audit(
        db,
        event_type="PASSWORD_RESET_COMPLETED",
        user_id=user.id,
        actor_user_id=user.id,
        ip_address=ip_address,
        user_agent=user_agent,
        request_id=request_id,
    )
    db.commit()


# ---------- MFA Enrollment / Activation / Disable ----------
def enroll_mfa(
    db: Session,
    *,
    settings: Settings,
    user: AuthUser,
    ip_address: str | None,
    user_agent: str | None,
    request_id: str | None,
) -> dict[str, Any]:
    existing = db.get(UserMFA, user.id)
    if existing is not None and existing.enabled:
        raise AppError("MFA is already enabled.", status_code=409, code="MFA_ALREADY_ENABLED")

    secret = pyotp.random_base32()
    enc = encrypt_mfa_secret(secret, settings)
    if existing is None:
        db.add(UserMFA(user_id=user.id, encrypted_secret=enc, enabled=False))
    else:
        existing.encrypted_secret = enc
        existing.enabled = False
        existing.verified_at = None

    uri = pyotp.TOTP(secret).provisioning_uri(name=user.email, issuer_name=settings.mfa_issuer_name)
    qr = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_M, box_size=6, border=2)
    qr.add_data(uri)
    qr.make(fit=True)
    img = qr.make_image(fill_color="black", back_color="white")
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    qr_data_url = "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")

    record_audit(
        db,
        event_type="MFA_ENROLL_STARTED",
        user_id=user.id,
        actor_user_id=user.id,
        ip_address=ip_address,
        user_agent=user_agent,
        request_id=request_id,
    )
    db.commit()

    # Plaintext secret is intentionally NOT echoed as a JSON field or logged.
    return {
        "issuer": settings.mfa_issuer_name,
        "account": user.email,
        "qr_data_url": qr_data_url,
        "message": "Scan the QR code with your authenticator app and verify a 6-digit code.",
    }


def activate_mfa(
    db: Session,
    *,
    settings: Settings,
    user: AuthUser,
    totp_code: str,
    ip_address: str | None,
    user_agent: str | None,
    request_id: str | None,
) -> list[str]:
    mfa = db.get(UserMFA, user.id)
    if mfa is None:
        raise AppError("Start MFA enrollment first.", status_code=400, code="MFA_NOT_ENROLLED")
    if mfa.enabled:
        raise AppError("MFA is already enabled.", status_code=409, code="MFA_ALREADY_ENABLED")

    secret = decrypt_mfa_secret(mfa.encrypted_secret, settings)
    if not pyotp.TOTP(secret).verify(totp_code.strip().replace(" ", ""), valid_window=1):
        raise AppError("Invalid authenticator code.", status_code=400, code="INVALID_MFA_CODE")

    mfa.enabled = True
    mfa.verified_at = _utcnow()
    db.execute(delete(MFARecoveryCode).where(MFARecoveryCode.user_id == user.id))
    codes = generate_recovery_codes(10)
    for code in codes:
        db.add(
            MFARecoveryCode(user_id=user.id, code_hash=hash_token(normalize_recovery_code(code)))
        )

    record_audit(
        db,
        event_type="MFA_ACTIVATED",
        user_id=user.id,
        actor_user_id=user.id,
        ip_address=ip_address,
        user_agent=user_agent,
        request_id=request_id,
    )
    db.commit()
    return codes


def disable_mfa(
    db: Session,
    *,
    settings: Settings,
    user: AuthUser,
    current_password: str,
    totp_code: str | None,
    recovery_code: str | None,
    ip_address: str | None,
    user_agent: str | None,
    request_id: str | None,
) -> None:
    cred = db.get(UserCredential, user.id)
    valid_pw, _ = verify_argon2(current_password, cred.password_hash if cred else DUMMY_ARGON2_HASH)
    if cred is None or not valid_pw:
        raise AppError("Current password is incorrect.", status_code=400, code="INVALID_PASSWORD")

    mfa = db.get(UserMFA, user.id)
    if mfa is None or not mfa.enabled:
        raise AppError("MFA is not enabled.", status_code=400, code="MFA_NOT_ENABLED")

    if not _verify_mfa_code(
        db,
        user_id=user.id,
        settings=settings,
        totp_code=totp_code,
        recovery_code=recovery_code,
    ):
        raise AppError("Invalid verification code.", status_code=400, code="INVALID_MFA_CODE")

    db.delete(mfa)
    db.execute(delete(MFARecoveryCode).where(MFARecoveryCode.user_id == user.id))
    record_audit(
        db,
        event_type="MFA_DEACTIVATED",
        user_id=user.id,
        actor_user_id=user.id,
        ip_address=ip_address,
        user_agent=user_agent,
        request_id=request_id,
    )
    db.commit()


# ---------- Session Management ----------
def list_active_sessions(
    db: Session, *, user_id: str, current_session_id: str
) -> list[dict[str, Any]]:
    now = _utcnow()
    rows = (
        db.execute(
            select(UserSession)
            .where(
                UserSession.user_id == user_id,
                UserSession.revoked_at.is_(None),
                UserSession.expires_at > now,
            )
            .order_by(UserSession.last_activity_at.desc())
        )
        .scalars()
        .all()
    )
    return [
        {
            "id": s.id,
            "created_at": _as_utc(s.created_at),
            "last_activity_at": _as_utc(s.last_activity_at),
            "expires_at": _as_utc(s.expires_at),
            "user_agent": s.user_agent,
            "ip_masked": s.ip_masked,
            "is_current": s.id == current_session_id,
        }
        for s in rows
    ]


def revoke_own_session(
    db: Session,
    *,
    user_id: str,
    target_session_id: str,
    ip_address: str | None,
    user_agent: str | None,
    request_id: str | None,
) -> None:
    session = db.execute(
        select(UserSession).where(
            UserSession.id == target_session_id,
            UserSession.user_id == user_id,
            UserSession.revoked_at.is_(None),
        )
    ).scalar_one_or_none()
    if session is None:
        raise NotFoundError("Session not found.")
    revoke_session_and_tokens(db, session_id=session.id, reason="user_revoked")
    record_audit(
        db,
        event_type="SESSION_REVOKED",
        user_id=user_id,
        actor_user_id=user_id,
        ip_address=ip_address,
        user_agent=user_agent,
        request_id=request_id,
        metadata={"session_id": session.id},
    )
    db.commit()


# ---------- Admin Account Security ----------
def suspend_user_account(
    db: Session,
    *,
    actor: AuthUser,
    target_user_id: str,
    reason: str,
    ip_address: str | None,
    user_agent: str | None,
    request_id: str | None,
) -> None:
    target = db.get(AuthUser, target_user_id)
    if target is None:
        raise NotFoundError("User not found.")
    target.status = "suspended"
    target.suspended_at = _utcnow()
    target.suspension_reason = reason.strip()[:300]
    revoke_all_user_sessions(db, user_id=target.id, reason="account_suspended")
    record_audit(
        db,
        event_type="ACCOUNT_SUSPENDED",
        user_id=target.id,
        actor_user_id=actor.id,
        ip_address=ip_address,
        user_agent=user_agent,
        request_id=request_id,
        metadata={"reason": target.suspension_reason},
    )
    db.commit()


def activate_user_account(
    db: Session,
    *,
    actor: AuthUser,
    target_user_id: str,
    ip_address: str | None,
    user_agent: str | None,
    request_id: str | None,
) -> None:
    target = db.get(AuthUser, target_user_id)
    if target is None:
        raise NotFoundError("User not found.")
    target.status = "active"
    target.suspended_at = None
    target.suspension_reason = None
    target.locked_until = None
    target.failed_login_count = 0
    record_audit(
        db,
        event_type="ACCOUNT_ACTIVATED",
        user_id=target.id,
        actor_user_id=actor.id,
        ip_address=ip_address,
        user_agent=user_agent,
        request_id=request_id,
    )
    db.commit()


def assign_role(
    db: Session,
    *,
    actor: AuthUser,
    target_user_id: str,
    role_code: str,
    ip_address: str | None,
    user_agent: str | None,
    request_id: str | None,
) -> list[str]:
    target = db.get(AuthUser, target_user_id)
    if target is None:
        raise NotFoundError("User not found.")
    role = db.execute(select(Role).where(Role.code == role_code)).scalar_one_or_none()
    if role is None:
        raise AppError("Unknown role.", status_code=400, code="INVALID_ROLE")

    existing = db.get(UserRole, (target.id, role.id))
    if existing is None:
        db.add(UserRole(user_id=target.id, role_id=role.id, assigned_by=actor.id))
        record_audit(
            db,
            event_type="ROLE_CHANGED",
            user_id=target.id,
            actor_user_id=actor.id,
            ip_address=ip_address,
            user_agent=user_agent,
            request_id=request_id,
            metadata={"role_added": role_code},
        )
        db.commit()
    roles, _ = get_user_roles_and_permissions(db, target.id)
    return roles
