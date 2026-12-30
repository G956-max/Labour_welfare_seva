"""Password hashing (scrypt), AES-256-GCM secret encryption, and input validation helpers."""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import re
import secrets
from typing import Any

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from app.core.config import Settings

ROLES = ("admin", "manager", "employee")
ROLE_ORDER = {"admin": 0, "manager": 1, "employee": 2}
SESSION_COOKIE = "md_sess"

_USERNAME_RE = re.compile(r"^[a-zA-Z0-9._-]{3,32}$")
_DATA_URL_RE = re.compile(r"^data:image/(png|jpeg|jpg|webp);base64,[A-Za-z0-9+/=]+$", re.IGNORECASE)
_UPI_RE = re.compile(r"^[a-zA-Z0-9._-]{2,256}@[a-zA-Z][a-zA-Z0-9.-]{1,64}$")

DETAIL_KEYS = (
    "altMobile",
    "email",
    "guardian",
    "district",
    "taluk",
    "pincode",
    "qualification",
    "joiningDate",
    "bankName",
    "accNo",
    "ifsc",
    "notes",
    "aadhaarPhoto",
    "aadhaarPhotoName",
    "aadhaarPhotoOrigBytes",
    "aadhaarPhotoBytes",
)

_VERHOEFF_D = (
    (0, 1, 2, 3, 4, 5, 6, 7, 8, 9),
    (1, 2, 3, 4, 0, 6, 7, 8, 9, 5),
    (2, 3, 4, 0, 1, 7, 8, 9, 5, 6),
    (3, 4, 0, 1, 2, 8, 9, 5, 6, 7),
    (4, 0, 1, 2, 3, 9, 5, 6, 7, 8),
    (5, 9, 8, 7, 6, 0, 4, 3, 2, 1),
    (6, 5, 9, 8, 7, 1, 0, 4, 3, 2),
    (7, 6, 5, 9, 8, 2, 1, 0, 4, 3),
    (8, 7, 6, 5, 9, 3, 2, 1, 0, 4),
    (9, 8, 7, 6, 5, 4, 3, 2, 1, 0),
)
_VERHOEFF_P = (
    (0, 1, 2, 3, 4, 5, 6, 7, 8, 9),
    (1, 5, 7, 6, 2, 8, 3, 0, 9, 4),
    (5, 8, 0, 3, 7, 9, 6, 1, 4, 2),
    (8, 9, 1, 6, 0, 4, 3, 5, 2, 7),
    (9, 4, 5, 3, 1, 2, 6, 8, 7, 0),
    (4, 2, 8, 6, 5, 7, 3, 9, 0, 1),
    (2, 7, 9, 3, 8, 0, 6, 4, 1, 5),
    (7, 0, 4, 6, 9, 1, 3, 2, 5, 8),
)


def hash_password(password: str) -> str:
    """Hash password with scrypt using the exact wire format shared with the legacy server."""
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=16384, r=8, p=1, dklen=64)
    return f"scrypt${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    """Constant-time verification of scrypt password hashes."""
    parts = str(stored or "").split("$")
    if len(parts) != 3 or parts[0] != "scrypt":
        return False
    try:
        salt = bytes.fromhex(parts[1])
        expected = bytes.fromhex(parts[2])
    except ValueError:
        return False
    actual = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=16384,
        r=8,
        p=1,
        dklen=len(expected),
    )
    return hmac.compare_digest(actual, expected)


DUMMY_PASSWORD_HASH = hash_password(secrets.token_hex(8))


def timing_safe_eq(left: str, right: str) -> bool:
    """Constant-time string comparison via SHA-256 digests."""
    return hmac.compare_digest(
        hashlib.sha256(str(left).encode("utf-8")).digest(),
        hashlib.sha256(str(right).encode("utf-8")).digest(),
    )


def sha256_hex(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def validate_username(username: object) -> str | None:
    if not isinstance(username, str) or not _USERNAME_RE.match(username):
        return "Username: 3-32 characters (a-z, 0-9, . _ -) only."
    return None


def validate_password(password: object) -> str | None:
    if not isinstance(password, str) or len(password) < 6:
        return "Password must be at least 6 characters."
    if len(password) > 128:
        return "Password is too long."
    return None


def normalize_aadhaar(value: object) -> str:
    return re.sub(r"\D", "", str(value or ""))


def verhoeff_valid(number: str) -> bool:
    if not re.match(r"^[2-9]\d{11}$", number):
        return False
    checksum = 0
    for idx, ch in enumerate(reversed(number)):
        checksum = _VERHOEFF_D[checksum][_VERHOEFF_P[idx % 8][int(ch)]]
    return checksum == 0


def validate_aadhaar(value: object, *, required: bool = False) -> str | None:
    digits = normalize_aadhaar(value)
    if not digits:
        return "12-digit Aadhaar number is required." if required else None
    if len(digits) != 12:
        return "Aadhaar number must be exactly 12 digits."
    return None


def validate_image_data_url(
    value: object, *, label: str = "Image", max_len: int = 450000
) -> str | None:
    if not value:
        return None
    if not isinstance(value, str):
        return f"Invalid {label}."
    if len(value) > max_len:
        return f"{label} exceeds maximum allowed size."
    if not _DATA_URL_RE.match(value):
        return f"{label} must be PNG, JPG, or WebP base64 data URL."
    return None


_AADHAAR_PHOTO_MAX_BYTES = 50 * 1024
_AADHAAR_PHOTO_RE = re.compile(
    r"^data:image/(?:png|jpeg|jpg|webp);base64,([A-Za-z0-9+/]+={0,2})$", re.IGNORECASE
)


def validate_aadhaar_photo(value: object) -> str | None:
    if not value:
        return None
    if not isinstance(value, str):
        return "Invalid Aadhaar Photo."
    if len(value) > 72000:
        return "Aadhaar Photo must be 50 KB or smaller."
    match = _AADHAAR_PHOTO_RE.match(value)
    if match is None:
        return "Aadhaar Photo must be PNG, JPG, or WebP base64 data URL."
    try:
        raw = base64.b64decode(match.group(1), validate=True)
    except (ValueError, binascii.Error):
        return "Invalid Aadhaar Photo base64 data."
    if not raw or len(raw) > _AADHAAR_PHOTO_MAX_BYTES:
        return "Aadhaar Photo must be 50 KB or smaller."
    return None


def sanitize_details(raw: Any) -> dict[str, str]:
    out: dict[str, str] = {}
    if not isinstance(raw, dict):
        return out
    for key in DETAIL_KEYS:
        val = raw.get(key)
        if val is not None:
            if key == "aadhaarPhoto":
                cleaned = str(val).strip()
                if cleaned and validate_aadhaar_photo(cleaned) is None:
                    out[key] = cleaned
                continue
            if key in {"aadhaarPhotoOrigBytes", "aadhaarPhotoBytes"}:
                digits = re.sub(r"\D", "", str(val))[:12]
                if digits:
                    out[key] = digits
                continue
            limit = 500 if key == "notes" else 120
            cleaned = str(val).strip()[:limit]
            if cleaned:
                out[key] = cleaned
    return out


def validate_upi_id(upi_id: str) -> bool:
    return bool(_UPI_RE.match(upi_id.strip()))


def can_manage(actor_role: str, target_role: str) -> bool:
    if actor_role == "admin":
        return target_role in {"manager", "employee"}
    if actor_role == "manager":
        return target_role == "employee"
    return False


def can_manage_user(
    actor_role: str, actor_id: str, target_role: str, target_created_by: str | None
) -> bool:
    if actor_role == "admin":
        return target_role in {"manager", "employee"}
    if actor_role == "manager":
        return target_role == "employee" and target_created_by == actor_id
    return False


def is_standard_admin(user_role: str, username: str, settings: Settings) -> bool:
    return user_role == "admin" or username.lower() == settings.admin_username.lower()


def _aes_key(settings: Settings) -> bytes:
    if not settings.secret_key:
        raise RuntimeError("SECRET_KEY_MISSING")
    return hashlib.sha256(settings.secret_key.encode("utf-8")).digest()


def encrypt_secret(text: str, settings: Settings) -> str:
    """Encrypt text with AES-256-GCM matching the Node server's `gcm:` format."""
    if not text:
        return ""
    iv = secrets.token_bytes(12)
    aes = AESGCM(_aes_key(settings))
    # cryptography returns ciphertext + 16-byte tag; Node stores iv + tag + ciphertext
    ct_and_tag = aes.encrypt(iv, text.encode("utf-8"), None)
    ciphertext, tag = ct_and_tag[:-16], ct_and_tag[-16:]
    return "gcm:" + base64.b64encode(iv + tag + ciphertext).decode("ascii")


def decrypt_secret(blob: str, settings: Settings) -> str | None:
    """Decrypt a `gcm:` AES-256-GCM blob produced by Python or Node."""
    if not blob:
        return ""
    if not blob.startswith("gcm:"):
        return None
    aes = AESGCM(_aes_key(settings))
    try:
        raw = base64.b64decode(blob[4:])
        iv, tag, ciphertext = raw[:12], raw[12:28], raw[28:]
        return aes.decrypt(iv, ciphertext + tag, None).decode("utf-8")
    except Exception:
        return None
