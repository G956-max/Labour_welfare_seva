"""Compatibility REST API router matching the existing Labour Welfare Seva frontend (/api/*)."""

from __future__ import annotations

import json
import re
from typing import Any

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.database import get_db
from app.core.security import (
    DUMMY_PASSWORD_HASH,
    SESSION_COOKIE,
    can_manage,
    can_manage_user,
    decrypt_secret,
    encrypt_secret,
    hash_password,
    is_standard_admin,
    normalize_aadhaar,
    sanitize_details,
    timing_safe_eq,
    validate_aadhaar,
    validate_aadhaar_photo,
    validate_image_data_url,
    validate_password,
    validate_username,
    verhoeff_valid,
    verify_password,
)
from app.models.core import User
from app.services import compat_service as svc

router = APIRouter(prefix="/api", tags=["compat"], include_in_schema=False)


def _err(status_code: int, message: str, **extra: Any) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={"error": message, **extra},
        headers={"Cache-Control": "no-store"},
    )


def _ok(payload: dict[str, Any], status_code: int = 200) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content=payload,
        headers={"Cache-Control": "no-store"},
    )


def _client_ip(request: Request) -> str:
    settings: Settings | None = getattr(request.app.state, "settings", None)
    if settings and settings.trust_proxy_headers:
        vercel_ip = request.headers.get("x-vercel-forwarded-for", "").split(",")[0].strip()
        if vercel_ip:
            return vercel_ip
        forwarded = request.headers.get("x-forwarded-for", "").split(",")[0].strip()
        if forwarded:
            return forwarded
    return request.client.host if request.client else "unknown"


async def _parse_json_dict(request: Request) -> tuple[dict[str, Any] | None, JSONResponse | None]:
    """Parse request body as a JSON object, returning clean 400 on malformed or non-dict input."""
    try:
        body = await request.json()
    except (json.JSONDecodeError, UnicodeDecodeError, ValueError):
        return None, _err(400, "Invalid JSON request body.")
    if not isinstance(body, dict):
        return None, _err(400, "Request body must be a JSON object.")
    return body, None


def _check_csrf(request: Request) -> JSONResponse | None:
    if request.method != "GET" and request.headers.get("x-requested-with") != "maiyam":
        return _err(403, "Bad request")
    return None


def _current_user(request: Request, db: Session = Depends(get_db)) -> User | None:
    return svc.get_session_user(db, request.cookies.get(SESSION_COOKIE))


def _require_user(request: Request, db: Session) -> tuple[User | None, JSONResponse | None]:
    csrf = _check_csrf(request)
    if csrf is not None:
        return None, csrf
    user = svc.get_session_user(db, request.cookies.get(SESSION_COOKIE))
    if user is None:
        return None, _err(401, "Login required")
    return user, None


def _require_role(user: User, *roles: str) -> JSONResponse | None:
    if user.role not in roles:
        return _err(403, "Permission denied for this action.")
    return None


def _set_session_cookie(
    response: Response, request: Request, token: str, settings: Settings
) -> None:
    secure = bool(
        settings.cookie_secure
        or request.url.scheme == "https"
        or request.headers.get("x-forwarded-proto") == "https"
    )
    response.set_cookie(
        key=SESSION_COOKIE,
        value=token,
        max_age=settings.session_days * 86400,
        path="/",
        httponly=True,
        samesite="strict",
        secure=secure,
    )


# ================= Auth =================
@router.get("/setup-status")
def setup_status(request: Request, db: Session = Depends(get_db)) -> JSONResponse:
    settings: Settings = request.app.state.settings
    svc.ensure_standard_admin(db, settings, only_if_missing=True)
    dialect = db.bind.dialect.name if db.bind is not None else "unknown"
    return _ok({"needsSetup": False, "needsCode": False, "db": dialect})


@router.post("/setup")
def setup_blocked(request: Request) -> JSONResponse:
    csrf = _check_csrf(request)
    if csrf is not None:
        return csrf
    return _err(403, "Admin account is already configured with a fixed standard password.")


@router.post("/login")
async def login(request: Request, db: Session = Depends(get_db)) -> JSONResponse:
    csrf = _check_csrf(request)
    if csrf is not None:
        return csrf
    settings: Settings = request.app.state.settings
    svc.ensure_standard_admin(db, settings, only_if_missing=True)

    body, body_err = await _parse_json_dict(request)
    if body_err is not None or body is None:
        return body_err or _err(400, "Invalid JSON request body.")
    username = body.get("username")
    password = body.get("password")
    if not isinstance(username, str) or not isinstance(password, str):
        return _err(400, "Username and password are required.")

    uname = username.strip()
    ip_key = f"{_client_ip(request)}|{uname.lower()}"
    user_key = f"user|{uname.lower()}"
    locked_mins = svc.is_locked(db, ip_key) or svc.is_locked(db, user_key, limit=40)
    if locked_mins:
        return _err(429, f"Too many failed attempts. Retry in {locked_mins} minutes.")

    user = svc.get_user_by_username(db, uname)
    is_std = bool(
        settings.admin_password
        and user is not None
        and user.role == "admin"
        and user.username.lower() == settings.admin_username.lower()
    )
    valid = (
        timing_safe_eq(password, settings.admin_password)
        if is_std
        else (
            verify_password(password, user.pass_hash if user else DUMMY_PASSWORD_HASH)
            and user is not None
        )
    )
    if not valid or user is None:
        svc.note_fail(db, ip_key)
        svc.note_fail(db, user_key)
        return _err(401, "Invalid username or password.")
    if not user.active and not is_std:
        return _err(403, "This account is deactivated. Contact Admin.")

    svc.clear_fail(db, ip_key)
    svc.clear_fail(db, user_key)
    user.last_login = svc.utc_now_iso()
    if is_std:
        user.active = 1
    db.commit()

    token = svc.create_session(db, user.id, settings.session_days)
    response = _ok({"user": svc.public_user(user)})
    _set_session_cookie(response, request, token, settings)
    return response


@router.post("/logout")
def logout(request: Request, db: Session = Depends(get_db)) -> JSONResponse:
    csrf = _check_csrf(request)
    if csrf is not None:
        return csrf
    svc.destroy_session(db, request.cookies.get(SESSION_COOKIE))
    response = _ok({"ok": True})
    response.delete_cookie(key=SESSION_COOKIE, path="/")
    return response


@router.get("/me")
def me(request: Request, db: Session = Depends(get_db)) -> JSONResponse:
    user, err = _require_user(request, db)
    if err is not None or user is None:
        return err or _err(401, "Login required")
    settings: Settings = request.app.state.settings
    locked = is_standard_admin(user.role, user.username, settings)
    return _ok({"user": svc.public_user(user, include_lock=True, password_locked=locked)})


@router.post("/me/password")
async def change_my_password(request: Request, db: Session = Depends(get_db)) -> JSONResponse:
    user, err = _require_user(request, db)
    if err is not None or user is None:
        return err or _err(401, "Login required")
    settings: Settings = request.app.state.settings
    if is_standard_admin(user.role, user.username, settings):
        return _err(403, "Admin password is fixed and cannot be changed.")

    body, body_err = await _parse_json_dict(request)
    if body_err is not None or body is None:
        return body_err or _err(400, "Invalid JSON request body.")
    current = str(body.get("current") or "")
    nxt = body.get("next")
    if not verify_password(current, user.pass_hash):
        return _err(400, "Current password is incorrect.")
    pw_err = validate_password(nxt)
    if pw_err:
        return _err(400, pw_err)
    user.pass_hash = hash_password(str(nxt))
    svc.kill_user_sessions(db, user.id)
    db.commit()
    token = svc.create_session(db, user.id, settings.session_days)
    response = _ok({"ok": True})
    _set_session_cookie(response, request, token, settings)
    return response


# ================= Staff / Users =================
@router.get("/staff")
def staff_names(request: Request, db: Session = Depends(get_db)) -> JSONResponse:
    user, err = _require_user(request, db)
    if err is not None or user is None:
        return err or _err(401, "Login required")
    names = db.execute(select(User.name).where(User.active == 1)).scalars().all()
    return _ok({"names": sorted(names, key=str.lower)})


@router.get("/leaderboard")
def leaderboard(request: Request, db: Session = Depends(get_db)) -> JSONResponse:
    user, err = _require_user(request, db)
    if err is not None or user is None:
        return err or _err(401, "Login required")
    return _ok(
        svc.compute_leaderboard(
            db,
            request.query_params.get("week"),
            include_revenue=(user.role == "admin"),
        )
    )


@router.get("/counts")
def counts(request: Request, db: Session = Depends(get_db)) -> JSONResponse:
    """Count-only analytics endpoint (ZERO customer personal details, ZERO monetary amounts)."""
    user, err = _require_user(request, db)
    if err is not None or user is None:
        return err or _err(401, "Login required")
    return _ok(
        svc.compute_counts(
            db,
            user.role,
            user.id,
            date_ref=request.query_params.get("date"),
            month_ref=request.query_params.get("month"),
            year_ref=request.query_params.get("year"),
            employee_filter=request.query_params.get("employee"),
        )
    )


@router.get("/users")
def list_users(request: Request, db: Session = Depends(get_db)) -> JSONResponse:
    user, err = _require_user(request, db)
    if err is not None or user is None:
        return err or _err(401, "Login required")
    denied = _require_role(user, "admin", "manager")
    if denied is not None:
        return denied
    return _ok({"users": svc.list_users_payload(db, user.role, user.id)})


@router.get("/lookup-aadhaar")
def lookup_aadhaar(request: Request, db: Session = Depends(get_db)) -> JSONResponse:
    user, err = _require_user(request, db)
    if err is not None or user is None:
        return err or _err(401, "Login required")
    denied = _require_role(user, "admin", "manager")
    if denied is not None:
        return denied
    aadhaar = normalize_aadhaar(request.query_params.get("aadhaar"))
    a_err = validate_aadhaar(aadhaar, required=True)
    if a_err:
        return _err(400, a_err)
    checksum_ok = verhoeff_valid(aadhaar)
    dup = svc.get_user_by_aadhaar(db, aadhaar)
    match = svc.lookup_customer_by_aadhaar(db, aadhaar, actor_role=user.role, actor_id=user.id)
    dup_visible = (
        dup is None
        or user.role == "admin"
        or dup.id == user.id
        or (dup.role == "employee" and dup.created_by == user.id)
    )
    dup_info = (
        (
            {"id": dup.id, "name": dup.name, "username": dup.username, "role": dup.role}
            if dup_visible
            else {"exists": True, "role": dup.role}
        )
        if dup
        else None
    )
    if match is not None:
        return _ok(
            {
                "found": True,
                "checksumValid": checksum_ok,
                "source": match["source"],
                "duplicateUser": dup_info,
                "profile": match["profile"],
                "externalKycConfigured": False,
                "message": "Auto-filled from local database record.",
            }
        )
    return _ok(
        {
            "found": False,
            "checksumValid": checksum_ok,
            "source": None,
            "duplicateUser": dup_info,
            "profile": (
                {
                    "name": dup.name,
                    "mobile": dup.mobile or "",
                    "dob": dup.dob or "",
                    "gender": dup.gender or "",
                    "address": dup.address or "",
                    "details": svc.parse_details(dup.details),
                }
                if dup and dup_visible
                else None
            ),
            "externalKycConfigured": False,
            "message": (
                (
                    f'This Aadhaar is already linked to "{dup.name}".'
                    if dup_visible
                    else "This Aadhaar number is already registered on another account."
                )
                if dup
                else "No local record found for this Aadhaar number."
            ),
        }
    )


@router.post("/users")
async def create_user(request: Request, db: Session = Depends(get_db)) -> JSONResponse:
    user, err = _require_user(request, db)
    if err is not None or user is None:
        return err or _err(401, "Login required")
    denied = _require_role(user, "admin", "manager")
    if denied is not None:
        return denied

    body, body_err = await _parse_json_dict(request)
    if body_err is not None or body is None:
        return body_err or _err(400, "Invalid JSON request body.")
    role = body.get("role")
    if not isinstance(role, str) or not can_manage(user.role, role):
        msg = (
            "Only Admin can create Managers."
            if role == "manager"
            else "You are not permitted to create this role."
        )
        return _err(403, msg)

    name = str(body.get("name") or "").strip()
    clean_aadhaar = normalize_aadhaar(body.get("aadhaar"))
    username = body.get("username")
    password = body.get("password")
    photo = body.get("photo")
    signature = body.get("signature")
    raw_details = body.get("details")
    aadhaar_photo = raw_details.get("aadhaarPhoto") if isinstance(raw_details, dict) else None
    val_err = (
        ("Name is required." if not name else None)
        or validate_aadhaar(clean_aadhaar, required=True)
        or validate_image_data_url(photo, label="Photo", max_len=450000)
        or validate_image_data_url(signature, label="Signature", max_len=300000)
        or validate_aadhaar_photo(aadhaar_photo)
        or validate_username(username)
        or validate_password(password)
    )
    if val_err:
        return _err(400, val_err)

    dup_a = svc.get_user_by_aadhaar(db, clean_aadhaar)
    if dup_a is not None:
        return _err(409, f'Aadhaar is already linked to "{dup_a.name}".')
    if svc.get_user_by_username(db, str(username)) is not None:
        return _err(409, "Username already exists.")

    gender = body.get("gender")
    new_user = User(
        id=svc.new_id(),
        username=str(username).strip(),
        name=name,
        role=role,
        pass_hash=hash_password(str(password)),
        aadhaar=clean_aadhaar,
        mobile=re.sub(r"\D", "", str(body.get("mobile") or ""))[:15] or None,
        dob=str(body.get("dob") or "").strip()[:10] or None,
        gender=gender if gender in {"M", "F", "O"} else None,
        address=str(body.get("address") or "").strip()[:400] or None,
        photo=photo or None,
        signature=signature or None,
        details=json.dumps(sanitize_details(body.get("details"))),
        active=1,
        created_by=user.id,
        created_at=svc.utc_now_iso(),
    )
    db.add(new_user)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        return _err(409, "Username or Aadhaar already exists.")
    return _ok({"user": svc.public_user(new_user)})


@router.patch("/users/{user_id}")
async def update_user(
    user_id: str, request: Request, db: Session = Depends(get_db)
) -> JSONResponse:
    user, err = _require_user(request, db)
    if err is not None or user is None:
        return err or _err(401, "Login required")
    denied = _require_role(user, "admin", "manager")
    if denied is not None:
        return denied

    settings: Settings = request.app.state.settings
    target = db.get(User, user_id)
    if target is None:
        return _err(404, "User not found.")
    if is_standard_admin(target.role, target.username, settings):
        return _err(403, "Admin account cannot be modified.")
    if not can_manage_user(user.role, user.id, target.role, target.created_by):
        return _err(403, "You are not permitted to modify this user.")

    body, body_err = await _parse_json_dict(request)
    if body_err is not None or body is None:
        return body_err or _err(400, "Invalid JSON request body.")
    if "name" in body:
        nm = str(body.get("name") or "").strip()
        if not nm:
            return _err(400, "Name is required.")
        target.name = nm
    if "aadhaar" in body:
        clean_aadhaar = normalize_aadhaar(body.get("aadhaar"))
        a_err = validate_aadhaar(clean_aadhaar, required=False)
        if a_err:
            return _err(400, a_err)
        if clean_aadhaar:
            dup_a = svc.get_user_by_aadhaar(db, clean_aadhaar)
            if dup_a is not None and dup_a.id != target.id:
                return _err(409, f'Aadhaar is already linked to "{dup_a.name}".')
        target.aadhaar = clean_aadhaar or None
    if "photo" in body:
        p_err = validate_image_data_url(body.get("photo"), label="Photo", max_len=450000)
        if p_err:
            return _err(400, p_err)
        target.photo = body.get("photo") or None
    if "signature" in body:
        s_err = validate_image_data_url(body.get("signature"), label="Signature", max_len=300000)
        if s_err:
            return _err(400, s_err)
        target.signature = body.get("signature") or None
    if "mobile" in body:
        target.mobile = re.sub(r"\D", "", str(body.get("mobile") or ""))[:15] or None
    if "dob" in body:
        target.dob = str(body.get("dob") or "").strip()[:10] or None
    if "gender" in body:
        g = body.get("gender")
        target.gender = g if g in {"M", "F", "O"} else None
    if "address" in body:
        target.address = str(body.get("address") or "").strip()[:400] or None
    if "details" in body:
        raw_details = body.get("details")
        if isinstance(raw_details, dict) and "aadhaarPhoto" in raw_details:
            ap_err = validate_aadhaar_photo(raw_details.get("aadhaarPhoto"))
            if ap_err:
                return _err(400, ap_err)
        target.details = json.dumps(sanitize_details(raw_details))

    kill = False
    if body.get("password"):
        pw_err = validate_password(body["password"])
        if pw_err:
            return _err(400, pw_err)
        target.pass_hash = hash_password(str(body["password"]))
        kill = True
    if "active" in body:
        target.active = 1 if body["active"] else 0
        if not target.active:
            kill = True
    if kill:
        svc.kill_user_sessions(db, target.id)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        return _err(409, "Username or Aadhaar already exists.")
    return _ok({"user": svc.public_user(target)})


# ================= Sync Data =================
@router.get("/data")
def data_snapshot(request: Request, db: Session = Depends(get_db)) -> JSONResponse:
    user, err = _require_user(request, db)
    if err is not None or user is None:
        return err or _err(401, "Login required")
    return _ok(svc.get_all_data(db, user.role, user.id))


@router.get("/changes")
def changes(request: Request, db: Session = Depends(get_db)) -> JSONResponse:
    user, err = _require_user(request, db)
    if err is not None or user is None:
        return err or _err(401, "Login required")
    try:
        since = int(request.query_params.get("since") or 0)
    except ValueError:
        since = 0
    return _ok(svc.get_changes_since(db, user.role, since, user.id))


@router.post("/sync")
async def sync(request: Request, db: Session = Depends(get_db)) -> JSONResponse:
    user, err = _require_user(request, db)
    if err is not None or user is None:
        return err or _err(401, "Login required")
    body, body_err = await _parse_json_dict(request)
    if body_err is not None or body is None:
        return body_err or _err(400, "Invalid JSON request body.")
    try:
        version = svc.sync_changes(db, user, body)
    except svc.BadCompatPayloadError as exc:
        db.rollback()
        return _err(400, str(exc))
    except svc.ForbiddenCompatError as exc:
        db.rollback()
        return _err(403, str(exc))
    return _ok({"version": version})


@router.post("/receipt-no")
async def next_receipt(request: Request, db: Session = Depends(get_db)) -> JSONResponse:
    user, err = _require_user(request, db)
    if err is not None or user is None:
        return err or _err(401, "Login required")
    body, body_err = await _parse_json_dict(request)
    if body_err is not None or body is None:
        return body_err or _err(400, "Invalid JSON request body.")
    prefix = re.sub(r"[^\w-]", "", str(body.get("prefix") or "R"))[:8] or "R"
    num = svc.incr_counter(db, "receipt")
    db.commit()
    return _ok({"receiptNo": f"{prefix}-{num:05d}"})


@router.get("/upi-qr")
def upi_qr(request: Request, db: Session = Depends(get_db)) -> JSONResponse:
    user, err = _require_user(request, db)
    if err is not None or user is None:
        return err or _err(401, "Login required")
    status_code, payload = svc.generate_upi_qr(
        db,
        amount_raw=request.query_params.get("amount"),
        note=request.query_params.get("note", ""),
        upi_id_override=request.query_params.get("upiId"),
        payee_override=request.query_params.get("payee"),
        bank_acc_override=request.query_params.get("bankAccountNo"),
        bank_ifsc_override=request.query_params.get("bankIfsc"),
        preview=request.query_params.get("preview") == "1",
        actor_role=user.role,
    )
    return JSONResponse(
        status_code=status_code, content=payload, headers={"Cache-Control": "no-store"}
    )


# ================= Portal Secrets =================
@router.post("/secret/encrypt")
async def secret_encrypt(request: Request, db: Session = Depends(get_db)) -> JSONResponse:
    user, err = _require_user(request, db)
    if err is not None or user is None:
        return err or _err(401, "Login required")
    denied = _require_role(user, "admin", "manager")
    if denied is not None:
        return denied
    settings: Settings = request.app.state.settings
    body, body_err = await _parse_json_dict(request)
    if body_err is not None or body is None:
        return body_err or _err(400, "Invalid JSON request body.")
    try:
        blob = encrypt_secret(str(body.get("text") or ""), settings)
    except RuntimeError:
        return _err(500, "SECRET_KEY is not configured on the server.", code="SECRET_KEY_MISSING")
    return _ok({"blob": blob})


@router.post("/secret/decrypt")
async def secret_decrypt(request: Request, db: Session = Depends(get_db)) -> JSONResponse:
    user, err = _require_user(request, db)
    if err is not None or user is None:
        return err or _err(401, "Login required")
    denied = _require_role(user, "admin", "manager")
    if denied is not None:
        return denied
    settings: Settings = request.app.state.settings
    body, body_err = await _parse_json_dict(request)
    if body_err is not None or body is None:
        return body_err or _err(400, "Invalid JSON request body.")
    try:
        text = decrypt_secret(str(body.get("blob") or ""), settings)
    except RuntimeError:
        return _err(500, "SECRET_KEY is not configured on the server.", code="SECRET_KEY_MISSING")
    return _ok({"text": text})


# ================= Backup / Restore =================
@router.get("/backup")
def backup(request: Request, db: Session = Depends(get_db)) -> JSONResponse:
    user, err = _require_user(request, db)
    if err is not None or user is None:
        return err or _err(401, "Login required")
    denied = _require_role(user, "admin")
    if denied is not None:
        return denied
    payload = svc.export_backup_payload(db, actor_id=user.id)
    filename = f"sevaflow-backup-{svc.utc_now_iso()[:10]}.json"
    return JSONResponse(
        status_code=200,
        content=payload,
        headers={
            "Cache-Control": "no-store",
            "Content-Disposition": f'attachment; filename="{filename}"',
        },
    )


@router.post("/restore")
async def restore(request: Request, db: Session = Depends(get_db)) -> JSONResponse:
    user, err = _require_user(request, db)
    if err is not None or user is None:
        return err or _err(401, "Login required")
    denied = _require_role(user, "admin")
    if denied is not None:
        return denied
    body, body_err = await _parse_json_dict(request)
    if body_err is not None or body is None:
        return body_err or _err(400, "Invalid JSON request body.")
    if not body.get("schema") or not isinstance(body.get("customers"), list):
        return _err(400, "Invalid Labour Welfare Seva backup file.")
    try:
        return _ok(svc.restore_backup_payload(db, body, user.name, actor_id=user.id))
    except svc.BadCompatPayloadError as exc:
        db.rollback()
        return _err(400, str(exc))
