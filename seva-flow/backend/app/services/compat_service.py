"""Service layer backing the existing Labour Welfare Seva frontend endpoints."""

from __future__ import annotations

import base64
import binascii
import io
import json
import re
import secrets
import time
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any
from urllib.parse import quote
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import qrcode
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.security import (
    ROLE_ORDER,
    hash_password,
    sha256_hex,
    validate_upi_id,
    verify_password,
)
from app.models.core import LoginFail, MetaEntry, SyncRecord, User, UserSession

COLLS = ("customers", "applications", "enquiries", "links", "ledger", "reminders")
DOCS = ("settings", "dismissed")
THROTTLE_WINDOW_MS = 15 * 60 * 1000
_RECEIPT_NUM_RE = re.compile(r"(\d+)\s*$")


class ForbiddenCompatError(Exception):
    """Raised when a role attempts an unauthorized sync mutation."""


class BadCompatPayloadError(Exception):
    """Raised when a sync or restore request payload is malformed."""


def _safe_money(raw: object) -> Decimal:
    """Parse monetary inputs strictly as finite non-negative-safe Decimal (zero float drift)."""
    if raw is None or raw == "" or isinstance(raw, bool):
        return Decimal("0.00")
    try:
        val = Decimal(str(raw).strip())
    except (InvalidOperation, ValueError):
        return Decimal("0.00")
    if not val.is_finite():
        return Decimal("0.00")
    return val.quantize(Decimal("0.01"))


def utc_now_iso() -> str:
    return datetime.now(tz=UTC).isoformat().replace("+00:00", "Z")


def now_ms() -> int:
    return int(time.time() * 1000)


def new_id() -> str:
    return hex(now_ms())[2:] + secrets.token_hex(4)


def receipt_num(no: object) -> int:
    match = _RECEIPT_NUM_RE.search(str(no or ""))
    return int(match.group(1)) if match else 0


def parse_details(raw: str | None) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except (TypeError, ValueError):
        return {}


def public_user(
    user: User, *, include_lock: bool = False, password_locked: bool = False
) -> dict[str, Any]:
    data: dict[str, Any] = {
        "id": user.id,
        "username": user.username,
        "name": user.name,
        "role": user.role,
    }
    if include_lock:
        data["passwordLocked"] = password_locked
    return data


_BANK_ACC_RE = re.compile(r"^[0-9]{9,18}$")
_IFSC_RE = re.compile(r"^[A-Z]{4}0[A-Z0-9]{6}$")


def visible_record(role: str, coll: str, data: dict[str, Any] | None) -> dict[str, Any] | None:
    if role == "employee" and coll == "links" and data is not None:
        return {**data, "password": "(hidden)" if data.get("password") else ""}
    if role != "admin" and coll == "doc" and data is not None and data.get("bankAccountNo"):
        acc = re.sub(r"\D", "", str(data.get("bankAccountNo") or ""))
        masked = f"****{acc[-4:]}" if len(acc) >= 4 else "****"
        return {**data, "bankAccountNo": masked}
    return data


def get_user_by_username(db: Session, username: str) -> User | None:
    stmt = select(User).where(func.lower(User.username) == username.strip().lower())
    return db.execute(stmt).scalar_one_or_none()


def get_user_by_aadhaar(db: Session, aadhaar: str) -> User | None:
    return db.execute(select(User).where(User.aadhaar == aadhaar)).scalar_one_or_none()


def ensure_standard_admin(
    db: Session, settings: Settings, *, only_if_missing: bool = False
) -> None:
    """Create or repair the immutable standard Admin account when ADMIN_PASSWORD is configured."""
    if not settings.admin_password:
        return
    existing = get_user_by_username(db, settings.admin_username)
    if existing is None:
        try:
            with db.begin_nested():
                db.add(
                    User(
                        id="u-admin-std",
                        username=settings.admin_username,
                        name=settings.admin_name,
                        role="admin",
                        pass_hash=hash_password(settings.admin_password),
                        active=1,
                        created_by=None,
                        created_at=utc_now_iso(),
                    )
                )
            db.commit()
        except IntegrityError:
            db.rollback()
        return
    if only_if_missing or existing.role != "admin":
        return
    changed = False
    if not existing.active:
        existing.active = 1
        changed = True
    if not verify_password(settings.admin_password, existing.pass_hash):
        existing.pass_hash = hash_password(settings.admin_password)
        changed = True
    if changed:
        db.commit()


# ---------- sessions ----------
def create_session(db: Session, user_id: str, session_days: int) -> str:
    raw_token = secrets.token_hex(32)
    expires_at = now_ms() + session_days * 86400 * 1000
    db.add(UserSession(token_hash=sha256_hex(raw_token), user_id=user_id, expires_at=expires_at))
    if secrets.randbelow(20) == 0:
        db.execute(delete(UserSession).where(UserSession.expires_at < now_ms()))
    db.commit()
    return raw_token


def get_session_user(db: Session, raw_token: str | None) -> User | None:
    if not raw_token or not re.fullmatch(r"[a-f0-9]{64}", raw_token):
        return None
    token_hash = sha256_hex(raw_token)
    stmt = (
        select(User, UserSession.expires_at)
        .join(UserSession, UserSession.user_id == User.id)
        .where(UserSession.token_hash == token_hash)
    )
    row = db.execute(stmt).first()
    if row is None:
        return None
    user, expires_at = row
    if expires_at < now_ms() or not user.active:
        return None
    return user


def destroy_session(db: Session, raw_token: str | None) -> None:
    if raw_token and re.fullmatch(r"[a-f0-9]{64}", raw_token):
        db.execute(delete(UserSession).where(UserSession.token_hash == sha256_hex(raw_token)))
        db.commit()


def kill_user_sessions(db: Session, user_id: str) -> None:
    db.execute(delete(UserSession).where(UserSession.user_id == user_id))


# ---------- login throttling ----------
def is_locked(db: Session, key: str, limit: int = 8) -> int:
    entry = db.get(LoginFail, key)
    if entry is None:
        return 0
    elapsed = now_ms() - entry.first_at
    if elapsed > THROTTLE_WINDOW_MS:
        db.delete(entry)
        db.commit()
        return 0
    if entry.count >= limit:
        remaining = THROTTLE_WINDOW_MS - elapsed
        return max(1, (remaining + 59999) // 60000)
    return 0


def note_fail(db: Session, key: str) -> None:
    current = now_ms()
    entry = db.get(LoginFail, key)
    if entry is None:
        db.add(LoginFail(key=key, count=1, first_at=current))
    elif entry.first_at < current - THROTTLE_WINDOW_MS:
        entry.count = 1
        entry.first_at = current
    else:
        entry.count += 1
    db.commit()


def clear_fail(db: Session, key: str) -> None:
    entry = db.get(LoginFail, key)
    if entry is not None:
        db.delete(entry)
        db.commit()


# ---------- counters (row-locked for concurrent safety on PostgreSQL) ----------
def _lock_counter(db: Session, key: str) -> MetaEntry | None:
    stmt = select(MetaEntry).where(MetaEntry.key == key).with_for_update()
    return db.execute(stmt).scalar_one_or_none()


def get_counter(db: Session, key: str) -> int:
    entry = db.get(MetaEntry, key)
    return int(entry.value) if entry is not None else 0


def incr_counter(db: Session, key: str) -> int:
    entry = _lock_counter(db, key)
    if entry is None:
        try:
            with db.begin_nested():
                db.add(MetaEntry(key=key, value="1"))
                db.flush()
            return 1
        except IntegrityError:
            entry = _lock_counter(db, key)
            if entry is None:
                raise
    next_val = int(entry.value) + 1
    entry.value = str(next_val)
    db.flush()
    return next_val


def raise_counter(db: Session, key: str, target: int) -> None:
    entry = _lock_counter(db, key)
    if entry is None:
        try:
            with db.begin_nested():
                db.add(MetaEntry(key=key, value=str(target)))
                db.flush()
            return
        except IntegrityError:
            entry = _lock_counter(db, key)
            if entry is None:
                raise
    if int(entry.value) < target:
        entry.value = str(target)
    db.flush()


def set_counter(db: Session, key: str, value: int) -> None:
    entry = _lock_counter(db, key)
    if entry is None:
        try:
            with db.begin_nested():
                db.add(MetaEntry(key=key, value=str(value)))
                db.flush()
            return
        except IntegrityError:
            entry = _lock_counter(db, key)
            if entry is None:
                raise
    entry.value = str(value)
    db.flush()


# ---------- users list ----------
def list_users_payload(db: Session, actor_role: str, actor_id: str) -> list[dict[str, Any]]:
    rows = db.execute(select(User)).scalars().all()
    names = {u.id: u.name for u in rows}
    items = [
        {
            "id": u.id,
            "username": u.username,
            "name": u.name,
            "role": u.role,
            "aadhaar": u.aadhaar,
            "mobile": u.mobile,
            "dob": u.dob,
            "gender": u.gender,
            "address": u.address,
            "photo": u.photo,
            "signature": u.signature,
            "details": parse_details(u.details),
            "active": u.active,
            "created_by": u.created_by,
            "created_at": u.created_at,
            "last_login": u.last_login,
            "created_by_name": names.get(u.created_by) if u.created_by else None,
        }
        for u in rows
    ]
    items.sort(key=lambda x: (ROLE_ORDER.get(x["role"], 9), (x["name"] or "").lower()))
    if actor_role == "admin":
        return items
    return [
        x
        for x in items
        if x["id"] == actor_id or (x["role"] == "employee" and x["created_by"] == actor_id)
    ]


# ---------- hierarchical team visibility ----------
_SCOPED_COLLS = ("customers", "applications", "enquiries", "reminders")
_SYNC_PRIORITY = {
    "customers": 0,
    "applications": 1,
    "enquiries": 2,
    "reminders": 2,
    "ledger": 3,
}


def _allowed_creator_ids(_db: Session, _actor_role: str, actor_id: str) -> set[str] | None:
    """Strict creator-only isolation for raw customer details & amounts across ALL roles."""
    return {actor_id}


def _count_scope_user_ids(db: Session, actor_role: str, actor_id: str) -> set[str] | None:
    """Count-only analytics scope: Admin = all users, Manager = own + team, Employee = self."""
    if actor_role == "admin":
        return None
    if actor_role == "manager":
        emp_ids = (
            db.execute(select(User.id).where(User.created_by == actor_id, User.role == "employee"))
            .scalars()
            .all()
        )
        return {actor_id, *emp_ids}
    return {actor_id}


def _build_visibility_sets(
    rows: list[SyncRecord], allowed_ids: set[str] | None
) -> tuple[set[str], set[str]]:
    """Return (visible_customer_ids, visible_app_ids) for non-admin actors."""
    if allowed_ids is None:
        return set(), set()
    cust_ids: set[str] = set()
    app_ids: set[str] = set()
    for row in rows:
        if row.deleted or not row.data:
            continue
        if row.coll == "customers":
            data = json.loads(row.data)
            if data.get("createdById") in allowed_ids:
                cust_ids.add(row.id)
    for row in rows:
        if row.deleted or not row.data:
            continue
        if row.coll == "applications":
            data = json.loads(row.data)
            cid = data.get("customerId")
            if (cid and cid in cust_ids) or (not cid and data.get("createdById") in allowed_ids):
                app_ids.add(row.id)
    return cust_ids, app_ids


def _is_record_visible_to_scope(
    coll: str,
    rid: str,
    data: dict[str, Any] | None,
    allowed_ids: set[str] | None,
    vis_cust_ids: set[str],
    vis_app_ids: set[str],
) -> bool:
    if allowed_ids is None or coll in ("links", "doc"):
        return True
    if data is None:
        return False
    if coll == "customers":
        return rid in vis_cust_ids or data.get("createdById") in allowed_ids
    if coll in ("applications", "enquiries", "reminders"):
        cid = data.get("customerId")
        if cid:
            return cid in vis_cust_ids
        return data.get("createdById") in allowed_ids
    if coll == "ledger":
        app_id = data.get("appId")
        if app_id:
            return app_id in vis_app_ids
        return data.get("createdById") in allowed_ids
    return False


# ---------- aadhaar local lookup ----------
def lookup_customer_by_aadhaar(
    db: Session,
    aadhaar: str,
    *,
    actor_role: str = "admin",
    actor_id: str = "",
) -> dict[str, Any] | None:
    allowed_ids = _allowed_creator_ids(db, actor_role, actor_id)
    stmt = select(SyncRecord).where(SyncRecord.coll == "customers", SyncRecord.deleted == 0)
    for rec in db.execute(stmt).scalars():
        if not rec.data:
            continue
        cust = json.loads(rec.data)
        if allowed_ids is not None and cust.get("createdById") not in allowed_ids:
            continue
        addr = ", ".join(
            p for p in (cust.get("address"), cust.get("taluk"), cust.get("district")) if p
        )
        if re.sub(r"\D", "", str(cust.get("aadhaar") or "")) == aadhaar:
            return {
                "source": "customer",
                "profile": {
                    "name": cust.get("name") or "",
                    "mobile": cust.get("mobile") or "",
                    "dob": cust.get("dob") or "",
                    "gender": cust.get("gender") or "",
                    "address": addr,
                },
            }
        for member in cust.get("family") or []:
            if re.sub(r"\D", "", str(member.get("aadhaar") or "")) == aadhaar:
                return {
                    "source": "family",
                    "profile": {
                        "name": member.get("name") or "",
                        "mobile": cust.get("mobile") or "",
                        "dob": member.get("dob") or "",
                        "gender": member.get("gender") or "",
                        "address": addr,
                    },
                }
    return None


# ---------- collection sync ----------
def _stamp(actor_name: str, coll: str, rec: dict[str, Any], old: dict[str, Any] | None) -> None:
    if coll == "applications":
        old_hist = old.get("history", []) if old and isinstance(old.get("history"), list) else []
        if isinstance(rec.get("history"), list):
            added = [
                {**entry, "by": actor_name}
                for entry in rec["history"][len(old_hist) :]
                if isinstance(entry, dict)
            ]
            rec["history"] = [*old_hist, *added]
        elif old_hist:
            rec["history"] = old_hist
    if coll == "customers":
        old_notes = old.get("notes", []) if old and isinstance(old.get("notes"), list) else []
        if isinstance(rec.get("notes"), list):
            old_by_id = {
                n["id"]: n for n in old_notes if isinstance(n, dict) and n.get("id") is not None
            }
            rec["notes"] = [
                old_by_id[n["id"]]
                if isinstance(n, dict) and n.get("id") in old_by_id
                else ({**n, "by": actor_name} if isinstance(n, dict) else n)
                for n in rec["notes"]
            ]
        elif old_notes:
            rec["notes"] = old_notes


def get_all_data(db: Session, role: str, user_id: str = "") -> dict[str, Any]:
    version = get_counter(db, "version")
    out: dict[str, Any] = {"version": version, "docs": {}}
    for coll in COLLS:
        out[coll] = []
    rows = db.execute(select(SyncRecord).where(SyncRecord.deleted == 0)).scalars().all()
    allowed_ids = _allowed_creator_ids(db, role, user_id)
    vis_cust_ids, vis_app_ids = _build_visibility_sets(rows, allowed_ids)
    my_dismissed_key = f"dismissed:{user_id}"
    for row in rows:
        data = json.loads(row.data) if row.data else None
        if row.coll == "doc":
            if row.id not in ("settings", my_dismissed_key):
                continue
            vis = visible_record(role, row.coll, data)
            if vis is not None:
                out["docs"]["dismissed" if row.id == my_dismissed_key else row.id] = vis
            continue
        if not _is_record_visible_to_scope(
            row.coll, row.id, data, allowed_ids, vis_cust_ids, vis_app_ids
        ):
            continue
        vis = visible_record(role, row.coll, data)
        if vis is None:
            continue
        if row.coll in out:
            out[row.coll].append(vis)
    return out


def get_changes_since(
    db: Session, role: str, since_version: int, user_id: str = ""
) -> dict[str, Any]:
    version = get_counter(db, "version")
    allowed_ids = _allowed_creator_ids(db, role, user_id)
    live_rows = (
        db.execute(select(SyncRecord).where(SyncRecord.deleted == 0)).scalars().all()
        if allowed_ids is not None
        else []
    )
    vis_cust_ids, vis_app_ids = _build_visibility_sets(live_rows, allowed_ids)
    my_dismissed_key = f"dismissed:{user_id}"
    stmt = (
        select(SyncRecord)
        .where(SyncRecord.version > since_version, SyncRecord.version <= version)
        .order_by(SyncRecord.version)
    )
    records = []
    for row in db.execute(stmt).scalars():
        if row.coll == "doc" and row.id not in ("settings", my_dismissed_key):
            continue
        mapped_id = "dismissed" if (row.coll == "doc" and row.id == my_dismissed_key) else row.id
        if row.deleted:
            records.append({"coll": row.coll, "id": mapped_id, "deleted": True, "data": None})
        else:
            raw_data = json.loads(row.data) if row.data else None
            if row.coll != "doc" and not _is_record_visible_to_scope(
                row.coll, row.id, raw_data, allowed_ids, vis_cust_ids, vis_app_ids
            ):
                continue
            vis = visible_record(role, row.coll, raw_data)
            if vis is not None:
                records.append({"coll": row.coll, "id": mapped_id, "deleted": False, "data": vis})
    return {"version": version, "records": records}


_REQUIRED_CUSTOMER_FIELDS = (
    ("name", "Name"),
    ("mobile", "Mobile"),
    ("gender", "Gender"),
    ("dob", "DOB"),
    ("aadhaar", "Aadhaar"),
    ("occupation", "Occupation"),
    ("guardian", "Guardian"),
    ("address", "Address"),
    ("district", "District"),
    ("taluk", "Taluk"),
    ("village", "Village"),
    ("pincode", "Pincode"),
    ("rationNo", "Ration Card"),
    ("bankName", "Bank Name"),
    ("bankBranch", "Bank Branch"),
    ("accNo", "Account No"),
    ("ifsc", "IFSC"),
)


_REQUIRED_CUSTOMER_DOCS = (
    ("aadhaar", "Aadhaar Card"),
    ("rationCard", "Ration Card"),
    ("passbook", "Bank Passbook"),
)
_DOC_MAX_BYTES = 50 * 1024  # 50 KB binary limit
_DOC_DATA_URL_RE = re.compile(r"^data:image/(?:jpeg|jpg|png|webp);base64,([A-Za-z0-9+/]+={0,2})$")


def _validate_customer_documents(
    docs: object, *, required_all: bool, old_docs: object = None
) -> None:
    """Validate customer KYC document images are valid base64 images <= 50 KB each."""
    if docs is None:
        if required_all:
            raise BadCompatPayloadError(
                "Aadhaar, Ration Card, and Bank Passbook photos are required."
            )
        return
    if not isinstance(docs, dict):
        raise BadCompatPayloadError("Invalid documents format.")
    allowed_doc_keys = {key for key, _ in _REQUIRED_CUSTOMER_DOCS}
    has_legacy_welfare = (
        not required_all
        and isinstance(old_docs, dict)
        and isinstance(old_docs.get("welfareCard"), dict)
        and bool(old_docs["welfareCard"].get("dataUrl"))
    )
    for extra_key in docs:
        if extra_key not in allowed_doc_keys and not (
            extra_key == "welfareCard" and has_legacy_welfare
        ):
            raise BadCompatPayloadError(
                "Only Aadhaar Card, Ration Card, and Bank Passbook documents are allowed."
            )
    for key, label in _REQUIRED_CUSTOMER_DOCS:
        item = docs.get(key)
        had_old = bool(
            isinstance(old_docs, dict)
            and isinstance(old_docs.get(key), dict)
            and old_docs[key].get("dataUrl")
        )
        if item is None or item == {}:
            if required_all:
                raise BadCompatPayloadError(f"{label} photo is required for a new customer.")
            if had_old:
                raise BadCompatPayloadError(f"{label} photo cannot be removed.")
            continue
        if not isinstance(item, dict):
            raise BadCompatPayloadError(f"Invalid {label} document entry.")
        data_url = item.get("dataUrl")
        if not data_url:
            if required_all:
                raise BadCompatPayloadError(f"{label} photo is required for a new customer.")
            if had_old:
                raise BadCompatPayloadError(f"{label} photo cannot be removed.")
            continue
        if not isinstance(data_url, str) or len(data_url) > 72000:
            raise BadCompatPayloadError(f"{label} photo must be 50 KB or smaller.")
        match = _DOC_DATA_URL_RE.match(data_url)
        if match is None:
            raise BadCompatPayloadError(f"{label} photo must be a valid JPG, PNG, or WebP image.")
        try:
            raw = base64.b64decode(match.group(1), validate=True)
        except (ValueError, binascii.Error) as exc:
            raise BadCompatPayloadError(f"{label} photo base64 data is invalid.") from exc
        if not raw or len(raw) > _DOC_MAX_BYTES:
            raise BadCompatPayloadError(f"{label} photo must be 50 KB or smaller.")


def _validate_new_customer(rec: dict[str, Any]) -> None:
    """Enforce that all customer profile fields are provided and formatted when creating."""
    for key, label in _REQUIRED_CUSTOMER_FIELDS:
        if not str(rec.get(key) or "").strip():
            raise BadCompatPayloadError(f"{label} is required for a new customer.")
    mobile = re.sub(r"\D", "", str(rec.get("mobile") or ""))
    alt_mobile = re.sub(r"\D", "", str(rec.get("altMobile") or ""))
    aadhaar = re.sub(r"\D", "", str(rec.get("aadhaar") or ""))
    pincode = re.sub(r"\D", "", str(rec.get("pincode") or ""))
    acc_no = re.sub(r"\D", "", str(rec.get("accNo") or ""))
    ifsc = str(rec.get("ifsc") or "").strip().upper()
    if not re.fullmatch(r"\d{10}", mobile):
        raise BadCompatPayloadError("Mobile must be 10 digits.")
    if alt_mobile and not re.fullmatch(r"\d{10}", alt_mobile):
        raise BadCompatPayloadError("Alt Mobile must be 10 digits.")
    if rec.get("gender") not in {"M", "F", "T"}:
        raise BadCompatPayloadError("Gender must be M, F, or T.")
    if not re.fullmatch(r"\d{12}", aadhaar):
        raise BadCompatPayloadError("Aadhaar must be 12 digits.")
    if not re.fullmatch(r"\d{6}", pincode):
        raise BadCompatPayloadError("Pincode must be 6 digits.")
    if not _BANK_ACC_RE.match(acc_no):
        raise BadCompatPayloadError("Account No must be 9-18 digits.")
    if not _IFSC_RE.match(ifsc):
        raise BadCompatPayloadError("Invalid IFSC code format.")
    if (
        rec.get("cardRegDate")
        and rec.get("cardExpiry")
        and str(rec.get("cardExpiry")) < str(rec.get("cardRegDate"))
    ):
        raise BadCompatPayloadError("Card Expiry must be on or after Card Reg Date.")
    _validate_customer_documents(rec.get("documents"), required_all=True)


def _validate_whole_rupee_amount(raw: object, label: str) -> None:
    """Reject fractional (paise) or negative amounts when creating an application."""
    if raw is None or raw == "" or isinstance(raw, bool):
        return
    try:
        val = Decimal(str(raw).strip())
    except (InvalidOperation, ValueError) as exc:
        raise BadCompatPayloadError(f"{label} must be a valid whole rupee amount.") from exc
    if not val.is_finite() or val < 0:
        raise BadCompatPayloadError(f"{label} must be a non-negative whole rupee amount.")
    if val != val.to_integral_value():
        raise BadCompatPayloadError(f"{label} must be in whole rupees only (no paise).")


def _validate_new_application(rec: dict[str, Any]) -> None:
    _validate_whole_rupee_amount(rec.get("fee"), "Amount")
    _validate_whole_rupee_amount(rec.get("paid"), "Paid amount")


def sync_changes(db: Session, user: User, body: dict[str, Any]) -> int:
    ts = utc_now_iso()
    items: list[tuple[str, str, dict[str, Any] | None, bool, bool]] = []

    raw_upserts = body.get("upserts")
    raw_deletes = body.get("deletes")
    raw_docs = body.get("docs")
    if raw_upserts is not None and not isinstance(raw_upserts, dict):
        raise BadCompatPayloadError("upserts must be an object.")
    if raw_deletes is not None and not isinstance(raw_deletes, dict):
        raise BadCompatPayloadError("deletes must be an object.")
    if raw_docs is not None and not isinstance(raw_docs, dict):
        raise BadCompatPayloadError("docs must be an object.")

    for coll, recs in (raw_upserts or {}).items():
        if coll not in COLLS or not isinstance(recs, list):
            raise ForbiddenCompatError(f"Unknown collection {coll}")
        for rec in recs:
            if (
                not isinstance(rec, dict)
                or not isinstance(rec.get("id"), str)
                or len(rec["id"]) > 64
            ):
                raise ForbiddenCompatError("Bad record")
            items.append((coll, rec["id"], rec, False, False))

    for coll, ids in (raw_deletes or {}).items():
        if coll not in COLLS or not isinstance(ids, list):
            raise ForbiddenCompatError(f"Unknown collection {coll}")
        if ids and user.role == "employee":
            raise ForbiddenCompatError("Employees cannot delete records.")
        for rid in ids:
            items.append((coll, str(rid)[:64], None, True, False))

    for key, val in (raw_docs or {}).items():
        if key not in DOCS:
            raise ForbiddenCompatError(f"Unknown doc {key}")
        if key == "settings" and user.role != "admin":
            raise ForbiddenCompatError("Only Admin can update Settings.")
        doc_id = f"dismissed:{user.id}" if key == "dismissed" else key
        items.append(("doc", doc_id, val, False, True))

    items.sort(key=lambda x: _SYNC_PRIORITY.get(x[0], 4))
    allowed_ids = _allowed_creator_ids(db, user.role, user.id)
    live_rows = (
        db.execute(select(SyncRecord).where(SyncRecord.deleted == 0)).scalars().all()
        if allowed_ids is not None
        else []
    )
    vis_cust_ids, vis_app_ids = _build_visibility_sets(live_rows, allowed_ids)

    for coll, rid, rec, is_del, is_doc in items:
        existing = db.get(SyncRecord, (coll, rid))
        old_data = (
            json.loads(existing.data)
            if existing and not existing.deleted and existing.data
            else None
        )

        # Enforce server-side team isolation on updates and deletes.
        if (
            allowed_ids is not None
            and not is_doc
            and old_data is not None
            and coll in (*_SCOPED_COLLS, "ledger")
            and not _is_record_visible_to_scope(
                coll, rid, old_data, allowed_ids, vis_cust_ids, vis_app_ids
            )
        ):
            raise ForbiddenCompatError("You do not have permission to modify this record.")

        if not is_del and not is_doc and rec is not None:
            if coll == "customers" and old_data is None:
                _validate_new_customer(rec)
            elif coll == "customers" and old_data is not None:
                _validate_customer_documents(
                    rec.get("documents"), required_all=False, old_docs=old_data.get("documents")
                )
            if coll == "applications":
                _validate_new_application(rec)
            if user.role == "employee" and coll == "links":
                raise ForbiddenCompatError("Employees cannot modify links.")

            # Authoritative server-side ownership stamping (never trust client createdById).
            if coll in (*_SCOPED_COLLS, "ledger"):
                if old_data is None:
                    rec["createdById"] = user.id
                    rec["createdByName"] = user.name
                elif old_data.get("createdById"):
                    rec["createdById"] = old_data["createdById"]
                    if old_data.get("createdByName"):
                        rec["createdByName"] = old_data["createdByName"]
                else:
                    rec.pop("createdById", None)
                    rec.pop("createdByName", None)

            # Prevent attaching applications/enquiries/reminders/ledger to another team's records.
            if allowed_ids is not None and coll in ("applications", "enquiries", "reminders"):
                cid = rec.get("customerId")
                if cid and cid not in vis_cust_ids:
                    raise ForbiddenCompatError("You cannot access another team's customer.")
            if allowed_ids is not None and coll == "ledger":
                app_id = rec.get("appId")
                if app_id and app_id not in vis_app_ids:
                    raise ForbiddenCompatError("You cannot access another team's application.")

            if coll == "links" and rec.get("password") == "(hidden)":
                rec["password"] = old_data.get("password", "") if old_data else ""
            _stamp(user.name, coll, rec, old_data)
            if coll == "applications":
                rnum = receipt_num(rec.get("receiptNo"))
                if rnum:
                    raise_counter(db, "receipt", rnum)

            if allowed_ids is not None:
                if coll == "customers":
                    vis_cust_ids.add(rid)
                elif coll == "applications":
                    vis_app_ids.add(rid)

        next_ver = incr_counter(db, "version")
        if existing is None:
            db.add(
                SyncRecord(
                    coll=coll,
                    id=rid,
                    data=None if is_del else json.dumps(rec),
                    version=next_ver,
                    deleted=1 if is_del else 0,
                    updated_by=user.name,
                    updated_at=ts,
                )
            )
        else:
            existing.data = None if is_del else json.dumps(rec)
            existing.version = next_ver
            existing.deleted = 1 if is_del else 0
            existing.updated_by = user.name
            existing.updated_at = ts

    version = get_counter(db, "version")
    db.commit()
    return version


# ---------- UPI QR ----------
def get_settings_doc(db: Session) -> dict[str, Any]:
    row = db.get(SyncRecord, ("doc", "settings"))
    if row is None or row.deleted or not row.data:
        return {}
    return json.loads(row.data)


def generate_upi_qr(
    db: Session,
    *,
    amount_raw: str | None,
    note: str,
    upi_id_override: str | None = None,
    payee_override: str | None = None,
    bank_acc_override: str | None = None,
    bank_ifsc_override: str | None = None,
    preview: bool = False,
    actor_role: str = "",
) -> tuple[int, dict[str, Any]]:
    amt = _safe_money(amount_raw)
    if not (Decimal("0.00") < amt <= Decimal("1000000.00")):
        return 400, {"error": "Enter a valid amount (1 - 10,00,000).", "code": "BAD_AMOUNT"}

    settings_doc = get_settings_doc(db)
    allow_override = preview and actor_role == "admin"
    upi_id = str(
        upi_id_override
        if (allow_override and upi_id_override is not None)
        else (settings_doc.get("upiId") or "")
    ).strip()
    bank_acc = re.sub(
        r"\D",
        "",
        str(
            bank_acc_override
            if (allow_override and bank_acc_override is not None)
            else (settings_doc.get("bankAccountNo") or "")
        ),
    )
    bank_ifsc = (
        str(
            bank_ifsc_override
            if (allow_override and bank_ifsc_override is not None)
            else (settings_doc.get("bankIfsc") or "")
        )
        .strip()
        .upper()
    )
    bank_name = str(settings_doc.get("bankName") or "Bank").strip()[:50]

    mode = "upi"
    warning = ""
    if upi_id:
        if not validate_upi_id(upi_id):
            return 400, {
                "error": "Invalid UPI ID format (e.g., name@okaxis).",
                "code": "BAD_UPI_ID",
            }
        pa = upi_id
        display_id = upi_id
    elif bank_acc and bank_ifsc:
        if not _BANK_ACC_RE.match(bank_acc):
            return 400, {"error": "Invalid Bank Account Number (9-18 digits).", "code": "BAD_BANK"}
        if not _IFSC_RE.match(bank_ifsc):
            return 400, {
                "error": "Invalid IFSC Code format (e.g., UBIN0576077).",
                "code": "BAD_IFSC",
            }
        mode = "bank"
        pa = f"{bank_acc}@{bank_ifsc}.ifsc.npci"
        display_id = f"{bank_name} · ****{bank_acc[-4:]} · {bank_ifsc}"
        warning = (
            "Direct Bank QR (GPay / BHIM-ல் scan ஆகும்). "
            "PhonePe / Paytm compatibility-க்கு Settings-ல் UPI ID சேர்க்கவும்."
        )
    else:
        return 400, {
            "error": "UPI ID or Bank Account + IFSC is not configured in Settings.",
            "code": "UPI_NOT_CONFIGURED",
        }

    pn = str(
        payee_override
        if (allow_override and payee_override is not None)
        else (
            settings_doc.get("upiName")
            or settings_doc.get("bankAccountHolder")
            or settings_doc.get("centerName")
            or "Labour Welfare Seva"
        )
    ).strip()[:50]
    tn = re.sub(r"[^\w\s-]", "", note or "").strip()[:40]
    am_str = f"{amt:.2f}"
    upi_url = f"upi://pay?pa={quote(pa, safe='')}&pn={quote(pn, safe='')}&am={am_str}&cu=INR"
    if tn:
        upi_url += f"&tn={quote(tn, safe='')}"

    qr = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_M, box_size=8, border=2)
    qr.add_data(upi_url)
    qr.make(fit=True)
    img = qr.make_image(fill_color="black", back_color="white")
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    data_url = "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")
    payload: dict[str, Any] = {
        "mode": mode,
        "upiUrl": upi_url,
        "qrDataUrl": data_url,
        "upiId": display_id,
        "displayId": display_id,
        "payeeName": pn,
        "amount": float(am_str),
        "note": tn,
    }
    if warning:
        payload["warning"] = warning
    return 200, payload


# ---------- weekly leaderboard ----------
try:
    _APP_TZ: Any = ZoneInfo("Asia/Kolkata")
except ZoneInfoNotFoundError:
    _APP_TZ = UTC


def _local_date(raw_iso: str | None) -> str:
    if not raw_iso:
        return datetime.now(tz=_APP_TZ).date().isoformat()
    try:
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw_iso):
            return raw_iso
        dt = datetime.fromisoformat(raw_iso.replace("Z", "+00:00"))
        return dt.astimezone(_APP_TZ).date().isoformat()
    except ValueError:
        return str(raw_iso)[:10]


def _week_bounds(ref_iso: str | None) -> tuple[str, str]:
    try:
        base = date.fromisoformat(_local_date(ref_iso))
    except ValueError:
        base = date.today()
    start = base - timedelta(days=base.weekday())
    end = start + timedelta(days=6)
    return start.isoformat(), end.isoformat()


def _app_revenue_decimal(app_data: dict[str, Any]) -> Decimal:
    """Net application revenue using Decimal arithmetic (respects payments & refunds)."""
    payments = app_data.get("payments")
    if isinstance(payments, list) and payments:
        paid = Decimal("0.00")
        refunded = Decimal("0.00")
        for p in payments:
            if not isinstance(p, dict):
                continue
            amt = _safe_money(p.get("amount"))
            if p.get("type") == "refund":
                refunded += amt
            else:
                paid += amt
        return (paid - refunded).quantize(Decimal("0.01"))
    if app_data.get("paid") not in (None, ""):
        return max(Decimal("0.00"), _safe_money(app_data.get("paid")))
    return max(Decimal("0.00"), _safe_money(app_data.get("fee")))


def compute_counts(
    db: Session,
    actor_role: str,
    actor_id: str,
    *,
    date_ref: str | None = None,
    month_ref: str | None = None,
    year_ref: str | None = None,
    employee_filter: str | None = None,
) -> dict[str, Any]:
    """Admin sees counts + revenue aggregates; Manager/Employee see counts ONLY."""
    import calendar

    include_revenue = actor_role == "admin"
    ref_date = _local_date(date_ref)
    ref_month = (
        month_ref if (month_ref and re.fullmatch(r"\d{4}-\d{2}", month_ref)) else ref_date[:7]
    )
    ref_year = year_ref if (year_ref and re.fullmatch(r"\d{4}", year_ref)) else ref_month[:4]
    y_int, m_int = int(ref_month[:4]), int(ref_month[5:7])
    days_in_month = calendar.monthrange(y_int, m_int)[1]

    users = db.execute(select(User)).scalars().all()
    scope_ids = _count_scope_user_ids(db, actor_role, actor_id)
    users_by_id = {u.id: u for u in users}
    names_by_id = {u.id: u.name for u in users}

    by_uid: dict[str, dict[str, Any]] = {}
    for u in users:
        if scope_ids is not None and u.id not in scope_ids:
            continue
        rec: dict[str, Any] = {
            "id": u.id,
            "name": u.name,
            "username": u.username,
            "role": u.role,
            "active": bool(u.active),
            "photo": u.photo,
            "managerName": names_by_id.get(u.created_by) if u.created_by else None,
            "customers": 0,
            "dayForms": 0,
            "monthForms": 0,
            "yearForms": 0,
            "totalForms": 0,
        }
        if include_revenue:
            rec["dayIncome"] = Decimal("0.00")
            rec["monthIncome"] = Decimal("0.00")
            rec["yearIncome"] = Decimal("0.00")
            rec["totalIncome"] = Decimal("0.00")
        by_uid[u.id] = rec

    daily_counts = [0] * days_in_month
    monthly_counts = [0] * 12
    daily_inc = [Decimal("0.00")] * days_in_month if include_revenue else None
    monthly_inc = [Decimal("0.00")] * 12 if include_revenue else None
    emp_filter_lc = (employee_filter or "").strip().lower()
    available_years = {str(date.today().year), ref_year}

    def _matches_emp(owner_id: str | None) -> bool:
        if not emp_filter_lc:
            return True
        if not owner_id:
            return False
        u = users_by_id.get(owner_id)
        return bool(u and u.name.strip().lower() == emp_filter_lc)

    rows = (
        db.execute(
            select(SyncRecord).where(
                SyncRecord.coll.in_(("customers", "applications")), SyncRecord.deleted == 0
            )
        )
        .scalars()
        .all()
    )
    for row in rows:
        if not row.data:
            continue
        data = json.loads(row.data)
        owner_id = data.get("createdById")
        if scope_ids is not None and owner_id not in scope_ids:
            continue
        if row.coll == "customers":
            if owner_id in by_uid:
                by_uid[owner_id]["customers"] += 1
        elif row.coll == "applications":
            d = _local_date(data.get("createdAt"))
            rev = _app_revenue_decimal(data) if include_revenue else Decimal("0.00")
            if re.fullmatch(r"\d{4}", d[:4]):
                available_years.add(d[:4])
            if owner_id in by_uid:
                rec = by_uid[owner_id]
                rec["totalForms"] += 1
                if include_revenue:
                    rec["totalIncome"] += rev
                if d == ref_date:
                    rec["dayForms"] += 1
                    if include_revenue:
                        rec["dayIncome"] += rev
                if d[:7] == ref_month:
                    rec["monthForms"] += 1
                    if include_revenue:
                        rec["monthIncome"] += rev
                if d[:4] == ref_year:
                    rec["yearForms"] += 1
                    if include_revenue:
                        rec["yearIncome"] += rev
            if _matches_emp(owner_id):
                if d[:7] == ref_month:
                    idx = int(d[8:10]) - 1
                    if 0 <= idx < days_in_month:
                        daily_counts[idx] += 1
                        if daily_inc is not None:
                            daily_inc[idx] += rev
                if d[:4] == ref_year:
                    m_idx = int(d[5:7]) - 1
                    if 0 <= m_idx < 12:
                        monthly_counts[m_idx] += 1
                        if monthly_inc is not None:
                            monthly_inc[m_idx] += rev

    staff_rows = sorted(
        by_uid.values(),
        key=lambda x: (-x["dayForms"], -x["monthForms"], -x["totalForms"], x["name"].lower()),
    )
    totals: dict[str, Any] = {
        "customers": sum(r["customers"] for r in staff_rows),
        "dayForms": sum(r["dayForms"] for r in staff_rows),
        "monthForms": sum(r["monthForms"] for r in staff_rows),
        "yearForms": sum(r["yearForms"] for r in staff_rows),
        "totalForms": sum(r["totalForms"] for r in staff_rows),
    }
    if include_revenue:
        totals["dayIncome"] = float(sum((r["dayIncome"] for r in staff_rows), Decimal("0.00")))
        totals["monthIncome"] = float(sum((r["monthIncome"] for r in staff_rows), Decimal("0.00")))
        totals["yearIncome"] = float(sum((r["yearIncome"] for r in staff_rows), Decimal("0.00")))
        totals["totalIncome"] = float(sum((r["totalIncome"] for r in staff_rows), Decimal("0.00")))
        for r in staff_rows:
            r["dayIncome"] = float(r["dayIncome"])
            r["monthIncome"] = float(r["monthIncome"])
            r["yearIncome"] = float(r["yearIncome"])
            r["totalIncome"] = float(r["totalIncome"])
    payload: dict[str, Any] = {
        "date": ref_date,
        "month": ref_month,
        "year": ref_year,
        "years": sorted(available_years, reverse=True),
        "includeRevenue": include_revenue,
        "scope": "all"
        if actor_role == "admin"
        else ("team" if actor_role == "manager" else "self"),
        "employee": employee_filter or None,
        "totals": totals,
        "rows": staff_rows,
        "daily": daily_counts,
        "monthly": monthly_counts,
    }
    if include_revenue and daily_inc is not None and monthly_inc is not None:
        payload["dailyIncome"] = [float(x) for x in daily_inc]
        payload["monthlyIncome"] = [float(x) for x in monthly_inc]
    return payload


def compute_leaderboard(
    db: Session, week_ref: str | None = None, *, include_revenue: bool = False
) -> dict[str, Any]:
    """Weekly leaderboard (Admin sees weekly revenue + counts; Manager/Employee counts ONLY)."""
    start, end = _week_bounds(week_ref)
    users = db.execute(select(User)).scalars().all()
    users_by_id = {u.id: u for u in users}
    names_by_id = {u.id: u.name for u in users}

    by_id: dict[str, dict[str, Any]] = {}
    unassigned_by_name: dict[str, dict[str, Any]] = {}
    for u in users:
        rec: dict[str, Any] = {
            "id": u.id,
            "name": u.name,
            "role": u.role,
            "active": bool(u.active),
            "photo": u.photo,
            "managerId": u.created_by,
            "managerName": names_by_id.get(u.created_by) if u.created_by else None,
            "forms": 0,
        }
        if include_revenue:
            rec["income"] = Decimal("0.00")
        by_id[u.id] = rec

    app_rows = db.execute(
        select(SyncRecord).where(SyncRecord.coll == "applications", SyncRecord.deleted == 0)
    ).scalars()
    for row in app_rows:
        if not row.data:
            continue
        app_data = json.loads(row.data)
        d = _local_date(app_data.get("createdAt"))
        if not (start <= d <= end):
            continue
        owner_id = app_data.get("createdById")
        if owner_id and owner_id in by_id:
            entry = by_id[owner_id]
        else:
            history = app_data.get("history") or []
            fallback_by = history[0].get("by") if history and isinstance(history[0], dict) else None
            staff = (
                str(app_data.get("handledBy") or fallback_by or "Unassigned").strip()
                or "Unassigned"
            )
            key = staff.lower()
            if key not in unassigned_by_name:
                unassigned_by_name[key] = {
                    "id": None,
                    "name": staff,
                    "role": "employee",
                    "active": True,
                    "photo": None,
                    "managerId": None,
                    "managerName": None,
                    "forms": 0,
                    **({"income": Decimal("0.00")} if include_revenue else {}),
                }
            entry = unassigned_by_name[key]
        entry["forms"] += 1
        if include_revenue:
            entry["income"] += _app_revenue_decimal(app_data)

    all_stats = [*by_id.values(), *unassigned_by_name.values()]
    if include_revenue:
        for s in all_stats:
            s["income"] = float(s["income"])
    employees = sorted(
        [s for s in all_stats if s["role"] == "employee"],
        key=lambda x: (-x["forms"], x["name"].lower()),
    )
    for idx, emp in enumerate(employees, start=1):
        emp["rank"] = idx

    staff_all = sorted(
        all_stats,
        key=lambda x: (-x["forms"], x["name"].lower()),
    )
    for idx, member in enumerate(staff_all, start=1):
        member["rank"] = idx

    team_map: dict[str, dict[str, Any]] = {}
    for u in users:
        if u.role != "manager":
            continue
        own = by_id.get(u.id, {"forms": 0, "income": 0.0})
        own_inc = float(own.get("income", 0.0)) if include_revenue else 0.0
        team_map[u.id] = {
            "managerId": u.id,
            "managerName": u.name,
            "active": bool(u.active),
            "photo": u.photo,
            "isDirectAdmin": False,
            "ownForms": own["forms"],
            "empForms": 0,
            "teamForms": own["forms"],
            **(
                {"ownIncome": own_inc, "empIncome": 0.0, "teamIncome": own_inc}
                if include_revenue
                else {}
            ),
            "members": [],
        }

    direct_members: list[dict[str, Any]] = []
    for emp in employees:
        mgr = users_by_id.get(emp["managerId"]) if emp["managerId"] else None
        member_summary: dict[str, Any] = {
            "id": emp["id"],
            "name": emp["name"],
            "active": emp["active"],
            "photo": emp["photo"],
            "forms": emp["forms"],
        }
        if include_revenue:
            member_summary["income"] = emp["income"]
        if mgr and mgr.role == "manager" and mgr.id in team_map:
            team = team_map[mgr.id]
            team["members"].append(member_summary)
            team["empForms"] += emp["forms"]
            team["teamForms"] += emp["forms"]
            if include_revenue:
                team["empIncome"] = round(team["empIncome"] + emp["income"], 2)
                team["teamIncome"] = round(team["teamIncome"] + emp["income"], 2)
        else:
            direct_members.append(member_summary)

    teams = list(team_map.values())
    if direct_members:
        emp_forms = sum(m["forms"] for m in direct_members)
        emp_inc = (
            round(sum(m.get("income", 0.0) for m in direct_members), 2) if include_revenue else 0.0
        )
        teams.append(
            {
                "managerId": "direct-admin",
                "managerName": "Admin Direct Team",
                "active": True,
                "photo": None,
                "isDirectAdmin": True,
                "ownForms": 0,
                "empForms": emp_forms,
                "teamForms": emp_forms,
                **(
                    {"ownIncome": 0.0, "empIncome": emp_inc, "teamIncome": emp_inc}
                    if include_revenue
                    else {}
                ),
                "members": direct_members,
            }
        )

    for team in teams:
        team["members"].sort(key=lambda x: (-x["forms"], x["name"].lower()))
    teams.sort(key=lambda x: (-x["teamForms"], x["managerName"].lower()))
    for idx, team in enumerate(teams, start=1):
        team["rank"] = idx

    out: dict[str, Any] = {
        "weekStart": start,
        "weekEnd": end,
        "includeRevenue": include_revenue,
        "totalForms": sum(s["forms"] for s in all_stats),
        "topEmployee": next((e for e in employees if e["forms"] > 0), None),
        "topTeam": next((t for t in teams if t["teamForms"] > 0), None),
        "employees": employees,
        "staffAll": staff_all,
        "teams": teams,
    }
    if include_revenue:
        out["totalIncome"] = round(sum(s.get("income", 0.0) for s in all_stats), 2)
    return out


# ---------- backup / restore ----------
def export_backup_payload(db: Session, actor_id: str | None = None) -> dict[str, Any]:
    """Export only the requesting actor's own records + shared docs (never expose other users)."""
    out: dict[str, Any] = {
        "schema": 1,
        "scope": "self" if actor_id else "all",
        "exportedAt": utc_now_iso(),
        "counters": {"receipt": get_counter(db, "receipt")},
    }
    for coll in COLLS:
        out[coll] = []
    rows = db.execute(select(SyncRecord).where(SyncRecord.deleted == 0)).scalars().all()
    allowed_ids = {actor_id} if actor_id else None
    vis_cust_ids, vis_app_ids = _build_visibility_sets(rows, allowed_ids)
    my_dismissed_key = f"dismissed:{actor_id}" if actor_id else "dismissed"
    for row in rows:
        data = json.loads(row.data) if row.data else None
        if row.coll == "doc":
            if row.id == "settings":
                out["settings"] = data
            elif row.id == my_dismissed_key:
                out["dismissed"] = data
            continue
        if not _is_record_visible_to_scope(
            row.coll, row.id, data, allowed_ids, vis_cust_ids, vis_app_ids
        ):
            continue
        if row.coll in out:
            out[row.coll].append(data)
    return out


def restore_backup_payload(
    db: Session, body: dict[str, Any], actor_name: str, *, actor_id: str | None = None
) -> dict[str, Any]:
    ts = utc_now_iso()
    rows: list[tuple[str, str, dict[str, Any]]] = []
    doc_keys: list[str] = []
    for coll in COLLS:
        for rec in body.get(coll) or []:
            if isinstance(rec, dict) and rec.get("id"):
                copy = dict(rec)
                if actor_id and coll in (*_SCOPED_COLLS, "ledger"):
                    copy["createdById"] = actor_id
                    copy["createdByName"] = actor_name
                rows.append((coll, str(rec["id"])[:64], copy))
    if body.get("settings"):
        rows.append(("doc", "settings", body["settings"]))
        doc_keys.append("settings")
    if body.get("dismissed"):
        dk = f"dismissed:{actor_id}" if actor_id else "dismissed"
        rows.append(("doc", dk, body["dismissed"]))
        doc_keys.append(dk)

    raw_counter = (
        body.get("counters", {}).get("receipt") if isinstance(body.get("counters"), dict) else 0
    )
    try:
        counter_val = max(0, int(raw_counter or 0))
    except (TypeError, ValueError) as exc:
        raise BadCompatPayloadError("Invalid receipt counter in backup file.") from exc
    max_app_receipt = max(
        (
            receipt_num(a.get("receiptNo"))
            for a in body.get("applications") or []
            if isinstance(a, dict)
        ),
        default=0,
    )
    receipt = max(counter_val, max_app_receipt)

    if actor_id:
        live_rows = db.execute(select(SyncRecord).where(SyncRecord.deleted == 0)).scalars().all()
        allowed_ids = {actor_id}
        vis_cust_ids, vis_app_ids = _build_visibility_sets(live_rows, allowed_ids)
        for live in live_rows:
            if live.coll == "doc":
                if live.id not in doc_keys:
                    continue
            elif live.coll != "links":
                parsed = json.loads(live.data) if live.data else None
                if not _is_record_visible_to_scope(
                    live.coll, live.id, parsed, allowed_ids, vis_cust_ids, vis_app_ids
                ):
                    continue
            live.data = None
            live.deleted = 1
            live.version = incr_counter(db, "version")
    else:
        clear_ver = incr_counter(db, "version")
        for live in db.execute(select(SyncRecord).where(SyncRecord.deleted == 0)).scalars():
            live.data = None
            live.deleted = 1
            live.version = clear_ver

    for coll, rid, data in rows:
        ver = incr_counter(db, "version")
        existing = db.get(SyncRecord, (coll, rid))
        if existing is None:
            db.add(
                SyncRecord(
                    coll=coll,
                    id=rid,
                    data=json.dumps(data),
                    version=ver,
                    deleted=0,
                    updated_by=actor_name,
                    updated_at=ts,
                )
            )
        else:
            existing.data = json.dumps(data)
            existing.version = ver
            existing.deleted = 0
            existing.updated_by = actor_name
            existing.updated_at = ts

    if actor_id:
        if receipt > 0:
            raise_counter(db, "receipt", receipt)
    else:
        set_counter(db, "receipt", receipt)
    db.commit()
    return {
        "ok": True,
        "scope": "self" if actor_id else "all",
        "customers": len(body.get("customers") or []),
        "applications": len(body.get("applications") or []),
    }
