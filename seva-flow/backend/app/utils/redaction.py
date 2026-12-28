"""Sensitive-data redaction utilities for structured application logging."""

from __future__ import annotations

import re
from typing import Any

REDACTED = "[REDACTED]"

_SENSITIVE_KEY_PARTS = (
    "password",
    "passwd",
    "pwd",
    "secret",
    "token",
    "authorization",
    "cookie",
    "api_key",
    "apikey",
    "aadhaar",
    "aadhar",
    "pan_no",
    "pan_number",
    "ssn",
    "database_url",
    "db_url",
    "dsn",
    "credential",
    "private_key",
    "signature",
    "totp",
    "hotp",
    "otp_code",
    "recovery_code",
    "csrf",
    "mfa_challenge",
    "signed_url",
    "presigned",
    "r2_access_key",
    "r2_secret",
    "aws_secret",
    "x_amz_signature",
    "whatsapp_access_token",
    "sms_api_key",
    "webhook_secret",
    "webhook_verify_token",
    "hub_signature",
    "message_body",
    "rendered_body",
    "mobile",
    "phone",
    "email",
    "address",
    "dob",
    "bank_account",
    "acc_no",
    "account_no",
)

# Scrub connection-string credentials (e.g. postgresql+psycopg://user:pass@host/db)
_DSN_CRED_RE = re.compile(r"([a-zA-Z][a-zA-Z0-9+.-]*://)([^:/\s@]+):([^@/\s]+)@")
# Scrub Bearer / Basic authorization header values
_AUTH_HEADER_RE = re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]{6,}")
# Scrub Aadhaar-shaped 12-digit numbers (plain or 4-4-4 grouped)
_AADHAAR_RE = re.compile(r"(?<!\d)[2-9]\d{3}[\s-]?\d{4}[\s-]?\d{4}(?!\d)")
# Scrub Indian PAN-shaped identifiers (e.g. ABCDE1234F)
_PAN_RE = re.compile(r"\b[A-Z]{5}\d{4}[A-Z]\b")
# Scrub JWT tokens, otpauth URIs, and encrypted MFA blobs
_JWT_RE = re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{6,}")
_OTPAUTH_RE = re.compile(r"(?i)otpauth://[^\s'\"]+")
_MFA_BLOB_RE = re.compile(r"\bmfa1:[A-Za-z0-9+/=]{16,}")
# Scrub signed URL query signatures (S3/R2 SigV4 and local HMAC)
_SIGNED_QUERY_RE = re.compile(r"(?i)(X-Amz-Signature|sig)=([^&\s'\"]+)")
# Scrub key=value / key:value password & token snippets
_INLINE_SECRET_RE = re.compile(
    r"(?i)\b(password|passwd|pwd|secret|token|api[_-]?key|totp_code|recovery_code|csrf)\s*[:=]\s*['\"]?([^\s,'\";&]+)"
)


def is_sensitive_key(key: str) -> bool:
    """Return True when a mapping key represents sensitive data or PII."""
    normalized = key.strip().lower().replace("-", "_")
    return normalized in {"pan", "otp"} or any(part in normalized for part in _SENSITIVE_KEY_PARTS)


def scrub_text(text: str) -> str:
    """Scrub secrets, DSN credentials, tokens, Aadhaar, and PAN patterns from text."""
    if not text:
        return text
    cleaned = _DSN_CRED_RE.sub(rf"\1{REDACTED}:{REDACTED}@", text)
    cleaned = _AUTH_HEADER_RE.sub(rf"\1 {REDACTED}", cleaned)
    cleaned = _JWT_RE.sub(REDACTED, cleaned)
    cleaned = _OTPAUTH_RE.sub(REDACTED, cleaned)
    cleaned = _MFA_BLOB_RE.sub(REDACTED, cleaned)
    cleaned = _SIGNED_QUERY_RE.sub(rf"\1={REDACTED}", cleaned)
    cleaned = _INLINE_SECRET_RE.sub(rf"\1={REDACTED}", cleaned)
    cleaned = _AADHAAR_RE.sub(REDACTED, cleaned)
    cleaned = _PAN_RE.sub(REDACTED, cleaned)
    return cleaned


def redact_value(value: Any, *, key: str | None = None, depth: int = 0) -> Any:
    """Recursively redact sensitive keys and string patterns inside log payloads."""
    if key is not None and is_sensitive_key(key):
        return REDACTED
    if depth >= 6:
        return "[TRUNCATED]"
    if isinstance(value, str):
        return scrub_text(value)
    if isinstance(value, dict):
        return {str(k): redact_value(v, key=str(k), depth=depth + 1) for k, v in value.items()}
    if isinstance(value, list):
        return [redact_value(item, depth=depth + 1) for item in value]
    if isinstance(value, tuple):
        return [redact_value(item, depth=depth + 1) for item in value]
    return value
