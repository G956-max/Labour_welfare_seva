"""Phase 2 cryptographic security primitives: Argon2id, JWT, MFA encryption, policies."""

from __future__ import annotations

import base64
import hashlib
import hmac
import ipaddress
import re
import secrets
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from app.core.config import Settings

# OWASP-aligned Argon2id parameters (memory=64 MiB, time_cost=3, parallelism=1)
_ARGON2 = PasswordHasher(time_cost=3, memory_cost=65536, parallelism=1, hash_len=32, salt_len=16)

# Explicit allowlist prevents algorithm confusion and unsigned ("none") JWT acceptance.
_ALLOWED_JWT_ALGS = ("HS256",)

_EMAIL_RE = re.compile(r"^[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}$")
_PHONE_RE = re.compile(r"^\+?[1-9]\d{9,14}$")

_COMMON_WEAK_PASSWORDS = frozenset(
    {
        "password",
        "password123",
        "password1234",
        "123456789012",
        "qwerty123456",
        "admin1234567",
        "letmein12345",
        "welcome12345",
        "sevaflow1234",
        "india1234567",
        "iloveyou1234",
        "changeme1234",
        "aaaaaaaaaaaa",
        "abc123456789",
    }
)


def hash_argon2(password: str) -> str:
    return _ARGON2.hash(password)


def verify_argon2(password: str, stored_hash: str) -> tuple[bool, bool]:
    """Verify an Argon2id password hash. Returns (valid, needs_rehash)."""
    try:
        valid = _ARGON2.verify(stored_hash, password)
        return valid, _ARGON2.check_needs_rehash(stored_hash)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False, False


DUMMY_ARGON2_HASH = hash_argon2(secrets.token_urlsafe(24))


def validate_password_policy(
    password: str,
    *,
    min_length: int = 12,
    email: str = "",
    full_name: str = "",
) -> list[str]:
    """Enforce strong password rules aligned with OWASP / NIST ASVS."""
    errors: list[str] = []
    if len(password) < min_length:
        errors.append(f"Password must be at least {min_length} characters long.")
    if len(password) > 128:
        errors.append("Password must not exceed 128 characters.")
    if password.lower() in _COMMON_WEAK_PASSWORDS:
        errors.append("Password is too common; choose a stronger password.")
    if not re.search(r"[a-z]", password):
        errors.append("Password must contain at least one lowercase letter.")
    if not re.search(r"[A-Z]", password):
        errors.append("Password must contain at least one uppercase letter.")
    if not re.search(r"\d", password):
        errors.append("Password must contain at least one digit.")
    if not re.search(r"[^A-Za-z0-9]", password):
        errors.append("Password must contain at least one special character.")

    local_part = email.split("@", 1)[0].lower() if "@" in email else ""
    if len(local_part) >= 4 and local_part in password.lower():
        errors.append("Password must not contain your email username.")
    name_parts = [p.lower() for p in full_name.split() if len(p) >= 4]
    if any(part in password.lower() for part in name_parts):
        errors.append("Password must not contain your name.")
    return errors


def normalize_email(email: str) -> str:
    return email.strip().lower()


def validate_email_address(email: str) -> str | None:
    normalized = normalize_email(email)
    if not normalized or len(normalized) > 254 or not _EMAIL_RE.match(normalized):
        return "Enter a valid email address."
    return None


def normalize_phone(phone: str) -> str:
    cleaned = re.sub(r"[\s\-()]", "", phone.strip())
    if re.fullmatch(r"[6-9]\d{9}", cleaned):
        return f"+91{cleaned}"
    return cleaned


def validate_phone_number(phone: str) -> str | None:
    normalized = normalize_phone(phone)
    if not _PHONE_RE.match(normalized):
        return "Enter a valid phone number (e.g., +919876543210 or 10-digit mobile)."
    return None


def generate_opaque_token(nbytes: int = 32) -> str:
    return secrets.token_urlsafe(nbytes)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def generate_recovery_codes(count: int = 10) -> list[str]:
    """Generate single-use human-readable backup recovery codes (only hashes are persisted)."""
    codes: list[str] = []
    for _ in range(count):
        raw = secrets.token_hex(5).upper()
        codes.append(f"{raw[:5]}-{raw[5:]}")
    return codes


def normalize_recovery_code(code: str) -> str:
    return re.sub(r"[^A-Za-z0-9]", "", code or "").upper()


def constant_time_equal(left: str, right: str) -> bool:
    return hmac.compare_digest(left.encode("utf-8"), right.encode("utf-8"))


def mask_ip(ip: str | None) -> str | None:
    """Privacy-preserving IP masking (keeps /24 for IPv4, /48 for IPv6)."""
    if not ip:
        return None
    try:
        addr = ipaddress.ip_address(ip.strip())
    except ValueError:
        return None
    if isinstance(addr, ipaddress.IPv4Address):
        parts = str(addr).split(".")
        return f"{parts[0]}.{parts[1]}.{parts[2]}.0"
    parts = addr.exploded.split(":")
    return f"{parts[0]}:{parts[1]}:{parts[2]}::"


def _require_jwt_secret(settings: Settings) -> str:
    key = settings.jwt_secret_key.strip()
    if len(key) < 16:
        raise RuntimeError("JWT_SECRET_KEY is not configured securely on the server.")
    return key


def create_access_token(
    *,
    settings: Settings,
    user_id: str,
    session_id: str,
    roles: list[str],
    now: datetime | None = None,
) -> tuple[str, str, datetime]:
    """Create a short-lived signed JWT access token. Returns (token, jti, expires_at)."""
    issued_at = now or datetime.now(tz=UTC)
    expires_at = issued_at + timedelta(minutes=settings.access_token_expire_minutes)
    jti = str(uuid.uuid4())
    payload: dict[str, Any] = {
        "sub": user_id,
        "sid": session_id,
        "jti": jti,
        "typ": "access",
        "roles": roles,
        "iss": settings.jwt_issuer,
        "aud": settings.jwt_audience,
        "iat": int(issued_at.timestamp()),
        "nbf": int(issued_at.timestamp()),
        "exp": int(expires_at.timestamp()),
    }
    token = jwt.encode(payload, _require_jwt_secret(settings), algorithm=settings.jwt_algorithm)
    return token, jti, expires_at


def create_mfa_challenge_token(
    *,
    settings: Settings,
    user_id: str,
    now: datetime | None = None,
) -> tuple[str, str, datetime]:
    """Create a short-lived single-purpose MFA challenge JWT (cannot be used as an access token)."""
    issued_at = now or datetime.now(tz=UTC)
    expires_at = issued_at + timedelta(minutes=settings.mfa_challenge_expire_minutes)
    jti = str(uuid.uuid4())
    payload: dict[str, Any] = {
        "sub": user_id,
        "jti": jti,
        "typ": "mfa_challenge",
        "iss": settings.jwt_issuer,
        "aud": settings.jwt_audience,
        "iat": int(issued_at.timestamp()),
        "nbf": int(issued_at.timestamp()),
        "exp": int(expires_at.timestamp()),
    }
    token = jwt.encode(payload, _require_jwt_secret(settings), algorithm=settings.jwt_algorithm)
    return token, jti, expires_at


def decode_jwt_token(
    token: str,
    *,
    settings: Settings,
    expected_type: str = "access",
) -> dict[str, Any]:
    """Decode & strictly validate algorithm, signature, issuer, audience, expiry, jti, and typ."""
    header = jwt.get_unverified_header(token)
    alg = header.get("alg")
    if alg not in _ALLOWED_JWT_ALGS or alg != settings.jwt_algorithm:
        raise jwt.InvalidAlgorithmError("Disallowed JWT algorithm.")

    claims = jwt.decode(
        token,
        _require_jwt_secret(settings),
        algorithms=list(_ALLOWED_JWT_ALGS),
        issuer=settings.jwt_issuer,
        audience=settings.jwt_audience,
        options={
            "require": ["sub", "jti", "exp", "iat", "nbf", "iss", "aud", "typ"],
        },
    )
    if claims.get("typ") != expected_type:
        raise jwt.InvalidTokenError("Unexpected token type.")
    if expected_type == "access" and not claims.get("sid"):
        raise jwt.InvalidTokenError("Access token missing session identifier.")
    return claims


def _mfa_aes_key(settings: Settings) -> bytes:
    key = settings.mfa_encryption_key.strip()
    if len(key) < 16:
        raise RuntimeError("MFA_ENCRYPTION_KEY is not configured securely on the server.")
    return hashlib.sha256(key.encode("utf-8")).digest()


def encrypt_mfa_secret(plaintext: str, settings: Settings) -> str:
    iv = secrets.token_bytes(12)
    ct = AESGCM(_mfa_aes_key(settings)).encrypt(iv, plaintext.encode("utf-8"), None)
    return "mfa1:" + base64.b64encode(iv + ct).decode("ascii")


def decrypt_mfa_secret(ciphertext: str, settings: Settings) -> str:
    if not ciphertext.startswith("mfa1:"):
        raise ValueError("Invalid encrypted MFA secret format.")
    raw = base64.b64decode(ciphertext[5:])
    iv, ct = raw[:12], raw[12:]
    return AESGCM(_mfa_aes_key(settings)).decrypt(iv, ct, None).decode("utf-8")
