"""Service layer backing the existing Labour Welfare Seva frontend endpoints."""

from __future__ import annotations

import base64
import io
import json
import re
import secrets
import time
from datetime import UTC, date, datetime, timedelta
from typing import Any
from urllib.parse import quote

import qrcode
from sqlalchemy import delete, func, select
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


def visible_record(role: str, coll: str, data: dict[str, Any] | None) -> dict[str, Any] | None:
    if role == "employee":
        if coll == "ledger":
            return None
        if coll == "links" and data is not None:
            return {**data, "password": "(hidden)" if data.get("password") else ""}
    return data


def get_user_by_username(db: Session, username: str) -> User | None:
    stmt = select(User).where(func.lower(User.username) == username.strip().lower())
    return db.execute(stmt).scalar_one_or_none()


def get_user_by_aadhaar(db: Session, aadhaar: str) -> User | None:
    return db.execute(select(User).where(User.aadhaar == aadhaar)).scalar_one_or_none()


def ensure_standard_admin(db: Session, settings: Settings) -> None:
    """Create or repair the immutable standard Admin account when ADMIN_PASSWORD is configured."""
    if not settings.admin_password:
        return
    existing = get_user_by_username(db, settings.admin_username)
    if existing is None:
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
        return
    if existing.role != "admin":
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


# ---------- counters ----------
def get_counter(db: Session, key: str) -> int:
    entry = db.get(MetaEntry, key)
    return int(entry.value) if entry is not None else 0


def incr_counter(db: Session, key: str) -> int:
    entry = db.get(MetaEntry, key)
    if entry is None:
        entry = MetaEntry(key=key, value="1")
        db.add(entry)
        db.flush()
        return 1
    next_val = int(entry.value) + 1
    entry.value = str(next_val)
    db.flush()
    return next_val


def raise_counter(db: Session, key: str, target: int) -> None:
    entry = db.get(MetaEntry, key)
    if entry is None:
        db.add(MetaEntry(key=key, value=str(target)))
    elif int(entry.value) < target:
        entry.value = str(target)
    db.flush()


def set_counter(db: Session, key: str, value: int) -> None:
    entry = db.get(MetaEntry, key)
    if entry is None:
        db.add(MetaEntry(key=key, value=str(value)))
    else:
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
    return [x for x in items if x["role"] == "employee" or x["id"] == actor_id]


# ---------- aadhaar local lookup ----------
def lookup_customer_by_aadhaar(db: Session, aadhaar: str) -> dict[str, Any] | None:
    stmt = select(SyncRecord).where(SyncRecord.coll == "customers", SyncRecord.deleted == 0)
    for rec in db.execute(stmt).scalars():
        if not rec.data:
            continue
        cust = json.loads(rec.data)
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
    if coll == "applications" and isinstance(rec.get("history"), list):
        old_len = len(old["history"]) if old and isinstance(old.get("history"), list) else 0
        for idx, entry in enumerate(rec["history"]):
            if idx >= old_len and isinstance(entry, dict):
                entry["by"] = actor_name
    if coll == "customers" and isinstance(rec.get("notes"), list):
        old_ids = {n.get("id") for n in ((old or {}).get("notes") or []) if isinstance(n, dict)}
        for note in rec["notes"]:
            if isinstance(note, dict) and note.get("id") not in old_ids:
                note["by"] = actor_name


def get_all_data(db: Session, role: str) -> dict[str, Any]:
    version = get_counter(db, "version")
    out: dict[str, Any] = {"version": version, "docs": {}}
    for coll in COLLS:
        out[coll] = []
    rows = db.execute(select(SyncRecord).where(SyncRecord.deleted == 0)).scalars().all()
    for row in rows:
        data = json.loads(row.data) if row.data else None
        vis = visible_record(role, row.coll, data)
        if vis is None:
            continue
        if row.coll == "doc":
            out["docs"][row.id] = vis
        elif row.coll in out:
            out[row.coll].append(vis)
    return out


def get_changes_since(db: Session, role: str, since_version: int) -> dict[str, Any]:
    version = get_counter(db, "version")
    stmt = (
        select(SyncRecord)
        .where(SyncRecord.version > since_version, SyncRecord.version <= version)
        .order_by(SyncRecord.version)
    )
    records = []
    for row in db.execute(stmt).scalars():
        if row.deleted:
            records.append({"coll": row.coll, "id": row.id, "deleted": True, "data": None})
        else:
            vis = visible_record(role, row.coll, json.loads(row.data) if row.data else None)
            if vis is not None:
                records.append({"coll": row.coll, "id": row.id, "deleted": False, "data": vis})
    return {"version": version, "records": records}


def sync_changes(db: Session, user: User, body: dict[str, Any]) -> int:
    ts = utc_now_iso()
    items: list[tuple[str, str, dict[str, Any] | None, bool, bool]] = []

    for coll, recs in (body.get("upserts") or {}).items():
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

    for coll, ids in (body.get("deletes") or {}).items():
        if coll not in COLLS or not isinstance(ids, list):
            raise ForbiddenCompatError(f"Unknown collection {coll}")
        if ids and user.role == "employee":
            raise ForbiddenCompatError("Employees cannot delete records.")
        for rid in ids:
            items.append((coll, str(rid)[:64], None, True, False))

    for key, val in (body.get("docs") or {}).items():
        if key not in DOCS:
            raise ForbiddenCompatError(f"Unknown doc {key}")
        if key == "settings" and user.role != "admin":
            raise ForbiddenCompatError("Only Admin can update Settings.")
        items.append(("doc", key, val, False, True))

    for coll, rid, rec, is_del, is_doc in items:
        existing = db.get(SyncRecord, (coll, rid))
        old_data = (
            json.loads(existing.data)
            if existing and not existing.deleted and existing.data
            else None
        )

        if not is_del and not is_doc and rec is not None:
            if user.role == "employee":
                if coll == "links":
                    raise ForbiddenCompatError("Employees cannot modify links.")
                if coll == "ledger" and old_data is not None:
                    raise ForbiddenCompatError("Employees cannot edit existing ledger entries.")
            if coll == "links" and rec.get("password") == "(hidden)":
                rec["password"] = old_data.get("password", "") if old_data else ""
            _stamp(user.name, coll, rec, old_data)
            if coll == "applications":
                rnum = receipt_num(rec.get("receiptNo"))
                if rnum:
                    raise_counter(db, "receipt", rnum)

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
    preview: bool = False,
    actor_role: str = "",
) -> tuple[int, dict[str, Any]]:
    try:
        amt = float(amount_raw or 0)
    except ValueError:
        amt = 0
    if not (0 < amt <= 1_000_000):
        return 400, {"error": "Enter a valid amount (1 - 10,00,000).", "code": "BAD_AMOUNT"}

    settings_doc = get_settings_doc(db)
    allow_override = preview and actor_role == "admin"
    pa = str(
        upi_id_override
        if (allow_override and upi_id_override is not None)
        else (settings_doc.get("upiId") or "")
    ).strip()
    if not pa:
        return 400, {"error": "UPI ID is not configured in Settings.", "code": "UPI_NOT_CONFIGURED"}
    if not validate_upi_id(pa):
        return 400, {"error": "Invalid UPI ID format (e.g., name@okaxis).", "code": "BAD_UPI_ID"}

    pn = str(
        payee_override
        if (allow_override and payee_override is not None)
        else (
            settings_doc.get("upiName") or settings_doc.get("centerName") or "Labour Welfare Seva"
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
    return 200, {
        "upiUrl": upi_url,
        "qrDataUrl": data_url,
        "upiId": pa,
        "payeeName": pn,
        "amount": float(am_str),
        "note": tn,
    }


# ---------- weekly leaderboard ----------
def _local_date(raw_iso: str | None) -> str:
    if not raw_iso:
        return date.today().isoformat()
    try:
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw_iso):
            return raw_iso
        dt = datetime.fromisoformat(raw_iso.replace("Z", "+00:00"))
        return dt.astimezone().date().isoformat()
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


def compute_leaderboard(db: Session, week_ref: str | None = None) -> dict[str, Any]:
    start, end = _week_bounds(week_ref)
    users = db.execute(select(User)).scalars().all()
    users_by_id = {u.id: u for u in users}
    names_by_id = {u.id: u.name for u in users}

    by_name: dict[str, dict[str, Any]] = {}
    for u in users:
        by_name[(u.name or "").strip().lower()] = {
            "id": u.id,
            "name": u.name,
            "role": u.role,
            "active": bool(u.active),
            "photo": u.photo,
            "managerId": u.created_by,
            "managerName": names_by_id.get(u.created_by) if u.created_by else None,
            "forms": 0,
            "income": 0.0,
        }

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
        history = app_data.get("history") or []
        fallback_by = history[0].get("by") if history and isinstance(history[0], dict) else None
        staff = (
            str(app_data.get("handledBy") or fallback_by or "Unassigned").strip() or "Unassigned"
        )
        key = staff.lower()
        if key not in by_name:
            by_name[key] = {
                "id": None,
                "name": staff,
                "role": "employee",
                "active": True,
                "photo": None,
                "managerId": None,
                "managerName": None,
                "forms": 0,
                "income": 0.0,
            }
        entry = by_name[key]
        entry["forms"] += 1
        paid = app_data.get("paid")
        fee = app_data.get("fee")
        entry["income"] += float(paid) if (paid is not None and paid != "") else float(fee or 0)

    all_stats = list(by_name.values())
    employees = sorted(
        [s for s in all_stats if s["role"] == "employee"],
        key=lambda x: (-x["income"], -x["forms"], x["name"].lower()),
    )
    for idx, emp in enumerate(employees, start=1):
        emp["rank"] = idx

    staff_all = sorted(
        all_stats,
        key=lambda x: (-x["income"], -x["forms"], x["name"].lower()),
    )
    for idx, member in enumerate(staff_all, start=1):
        member["rank"] = idx

    team_map: dict[str, dict[str, Any]] = {}
    for u in users:
        if u.role != "manager":
            continue
        own = by_name.get((u.name or "").strip().lower(), {"forms": 0, "income": 0.0})
        team_map[u.id] = {
            "managerId": u.id,
            "managerName": u.name,
            "active": bool(u.active),
            "photo": u.photo,
            "isDirectAdmin": False,
            "ownForms": own["forms"],
            "ownIncome": own["income"],
            "empForms": 0,
            "empIncome": 0.0,
            "teamForms": own["forms"],
            "teamIncome": own["income"],
            "members": [],
        }

    direct_members: list[dict[str, Any]] = []
    for emp in employees:
        mgr = users_by_id.get(emp["managerId"]) if emp["managerId"] else None
        member_summary = {
            "id": emp["id"],
            "name": emp["name"],
            "active": emp["active"],
            "photo": emp["photo"],
            "forms": emp["forms"],
            "income": emp["income"],
        }
        if mgr and mgr.role == "manager" and mgr.id in team_map:
            team = team_map[mgr.id]
            team["members"].append(member_summary)
            team["empForms"] += emp["forms"]
            team["empIncome"] += emp["income"]
            team["teamForms"] += emp["forms"]
            team["teamIncome"] += emp["income"]
        else:
            direct_members.append(member_summary)

    teams = list(team_map.values())
    if direct_members:
        emp_forms = sum(m["forms"] for m in direct_members)
        emp_income = sum(m["income"] for m in direct_members)
        teams.append(
            {
                "managerId": "direct-admin",
                "managerName": "Admin Direct Team",
                "active": True,
                "photo": None,
                "isDirectAdmin": True,
                "ownForms": 0,
                "ownIncome": 0.0,
                "empForms": emp_forms,
                "empIncome": emp_income,
                "teamForms": emp_forms,
                "teamIncome": emp_income,
                "members": direct_members,
            }
        )

    for team in teams:
        team["members"].sort(key=lambda x: (-x["income"], -x["forms"], x["name"].lower()))
    teams.sort(key=lambda x: (-x["teamIncome"], -x["teamForms"], x["managerName"].lower()))
    for idx, team in enumerate(teams, start=1):
        team["rank"] = idx

    return {
        "weekStart": start,
        "weekEnd": end,
        "totalForms": sum(s["forms"] for s in all_stats),
        "totalIncome": sum(s["income"] for s in all_stats),
        "topEmployee": next((e for e in employees if e["income"] > 0 or e["forms"] > 0), None),
        "topTeam": next((t for t in teams if t["teamIncome"] > 0 or t["teamForms"] > 0), None),
        "employees": employees,
        "staffAll": staff_all,
        "teams": teams,
    }


# ---------- backup / restore ----------
def export_backup_payload(db: Session) -> dict[str, Any]:
    out: dict[str, Any] = {
        "schema": 1,
        "exportedAt": utc_now_iso(),
        "counters": {"receipt": get_counter(db, "receipt")},
    }
    for coll in COLLS:
        out[coll] = []
    for row in db.execute(select(SyncRecord).where(SyncRecord.deleted == 0)).scalars():
        data = json.loads(row.data) if row.data else None
        if row.coll == "doc":
            out[row.id] = data
        elif row.coll in out:
            out[row.coll].append(data)
    return out


def restore_backup_payload(db: Session, body: dict[str, Any], actor_name: str) -> dict[str, Any]:
    ts = utc_now_iso()
    rows: list[tuple[str, str, dict[str, Any]]] = []
    for coll in COLLS:
        for rec in body.get(coll) or []:
            if isinstance(rec, dict) and rec.get("id"):
                rows.append((coll, str(rec["id"])[:64], rec))
    if body.get("settings"):
        rows.append(("doc", "settings", body["settings"]))
    if body.get("dismissed"):
        rows.append(("doc", "dismissed", body["dismissed"]))

    counter_val = int((body.get("counters") or {}).get("receipt") or 0)
    max_app_receipt = max(
        (
            receipt_num(a.get("receiptNo"))
            for a in body.get("applications") or []
            if isinstance(a, dict)
        ),
        default=0,
    )
    receipt = max(counter_val, max_app_receipt)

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

    set_counter(db, "receipt", receipt)
    db.commit()
    return {
        "ok": True,
        "customers": len(body.get("customers") or []),
        "applications": len(body.get("applications") or []),
    }
