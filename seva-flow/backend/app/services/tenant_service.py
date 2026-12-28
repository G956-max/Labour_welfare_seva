"""Phase 3 multi-tenant centre, membership, settings, storage, and Super Admin services."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.auth_security import (
    generate_opaque_token,
    hash_token,
    mask_ip,
    normalize_email,
    normalize_phone,
    validate_email_address,
    validate_phone_number,
)
from app.core.config import Settings
from app.core.exceptions import AppError, NotFoundError
from app.core.tenancy import apply_pg_tenant_context, validate_tenant_id
from app.models.auth import AuthUser
from app.models.tenant import (
    Applicant,
    Application,
    Centre,
    CentreAuditLog,
    CentreInvitation,
    CentreMember,
    CentreSetting,
    CentreSettingHistory,
    Document,
    Expense,
    Payment,
    Receipt,
)
from app.services.email_service import EmailService
from app.services.storage_service import (
    StorageNotConfiguredError,
    StorageSecurityError,
    TenantStorageService,
    build_document_storage_key,
    sanitize_filename,
)
from app.utils.redaction import redact_value


def _utcnow() -> datetime:
    return datetime.now(tz=UTC)


def _as_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


def record_centre_audit(
    db: Session,
    *,
    tenant_id: str | None,
    actor_user_id: str | None,
    event_type: str,
    resource_type: str,
    resource_id: str | None = None,
    ip_address: str | None = None,
    request_id: str | None = None,
    metadata: dict[str, Any] | None = None,
) -> None:
    safe_meta = json.dumps(redact_value(metadata or {})) if metadata else None
    db.add(
        CentreAuditLog(
            tenant_id=tenant_id,
            actor_user_id=actor_user_id,
            event_type=event_type,
            resource_type=resource_type,
            resource_id=resource_id,
            ip_masked=mask_ip(ip_address),
            request_id=request_id,
            metadata_json=safe_meta,
        )
    )


def _serialize_centre(c: Centre, my_role: str | None = None) -> dict[str, Any]:
    return {
        "id": c.id,
        "centre_code": c.centre_code,
        "centre_name": c.centre_name,
        "owner_user_id": c.owner_user_id,
        "business_email": c.business_email,
        "business_phone": c.business_phone,
        "address": c.address,
        "district": c.district,
        "state": c.state,
        "pincode": c.pincode,
        "status": c.status,
        "verification_status": c.verification_status,
        "subscription_status": c.subscription_status,
        "my_role": my_role,
        "created_at": _as_utc(c.created_at),
        "updated_at": _as_utc(c.updated_at),
    }


def _serialize_settings(s: CentreSetting) -> dict[str, Any]:
    return {
        "tenant_id": s.tenant_id,
        "display_name": s.display_name,
        "contact_email": s.contact_email,
        "contact_phone": s.contact_phone,
        "address": s.address,
        "receipt_prefix": s.receipt_prefix,
        "application_prefix": s.application_prefix,
        "next_application_seq": s.next_application_seq,
        "next_receipt_seq": s.next_receipt_seq,
        "timezone": s.timezone,
        "notifications": json.loads(s.notifications_json or "{}"),
        "operational": json.loads(s.operational_json or "{}"),
        "updated_at": _as_utc(s.updated_at),
    }


# ==================== Centre Lifecycle ====================
def create_centre(
    db: Session,
    *,
    owner: AuthUser,
    centre_code: str,
    centre_name: str,
    business_email: str,
    business_phone: str,
    address: str,
    district: str,
    state: str,
    pincode: str,
    ip_address: str | None,
    request_id: str | None,
) -> dict[str, Any]:
    clean_code = centre_code.strip().upper()
    clean_email = normalize_email(business_email)
    clean_phone = normalize_phone(business_phone)

    if validate_email_address(clean_email):
        raise AppError(
            "Enter a valid business email address.", status_code=422, code="VALIDATION_ERROR"
        )
    if validate_phone_number(clean_phone):
        raise AppError(
            "Enter a valid business phone number.", status_code=422, code="VALIDATION_ERROR"
        )

    existing = db.execute(
        select(Centre).where(Centre.centre_code == clean_code)
    ).scalar_one_or_none()
    if existing is not None:
        raise AppError("Centre code already exists.", status_code=409, code="DUPLICATE_CENTRE_CODE")

    centre_id = str(uuid.uuid4())
    # Set transaction-local PG context matching the newly created tenant + owner.
    apply_pg_tenant_context(db, tenant_id=centre_id, user_id=owner.id, is_platform_admin=False)

    centre = Centre(
        id=centre_id,
        centre_code=clean_code,
        centre_name=centre_name.strip(),
        owner_user_id=owner.id,
        business_email=clean_email,
        business_phone=clean_phone,
        address=address.strip(),
        district=district.strip(),
        state=state.strip(),
        pincode=pincode.strip(),
        status="pending",
        verification_status="unverified",
        subscription_status="trial",
    )
    try:
        db.add(centre)
        db.flush()
        db.add(
            CentreMember(
                tenant_id=centre.id,
                user_id=owner.id,
                role_code="CENTRE_OWNER",
                status="active",
                invited_by=owner.id,
            )
        )
        db.add(
            CentreSetting(
                tenant_id=centre.id,
                display_name=centre.centre_name,
                contact_email=clean_email,
                contact_phone=clean_phone,
                address=centre.address,
                updated_by=owner.id,
            )
        )
        record_centre_audit(
            db,
            tenant_id=centre.id,
            actor_user_id=owner.id,
            event_type="CENTRE_CREATED",
            resource_type="centre",
            resource_id=centre.id,
            ip_address=ip_address,
            request_id=request_id,
            metadata={"centre_code": clean_code, "status": "pending"},
        )
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise AppError(
            "Centre code already exists.", status_code=409, code="DUPLICATE_CENTRE_CODE"
        ) from exc
    return _serialize_centre(centre, my_role="CENTRE_OWNER")


def list_user_centres(
    db: Session,
    *,
    user_id: str,
    limit: int = 20,
    offset: int = 0,
) -> tuple[list[dict[str, Any]], int]:
    safe_limit = max(1, min(limit, 100))
    safe_offset = max(0, offset)
    apply_pg_tenant_context(db, tenant_id=None, user_id=user_id, is_platform_admin=False)
    base_q = (
        select(Centre, CentreMember.role_code)
        .join(CentreMember, CentreMember.tenant_id == Centre.id)
        .where(CentreMember.user_id == user_id, CentreMember.status == "active")
    )
    total = db.execute(
        select(func.count(CentreMember.id)).where(
            CentreMember.user_id == user_id, CentreMember.status == "active"
        )
    ).scalar_one()
    rows = db.execute(
        base_q.order_by(Centre.created_at.desc()).limit(safe_limit).offset(safe_offset)
    ).all()
    return [_serialize_centre(c, my_role=r) for c, r in rows], int(total)


def update_centre_details(
    db: Session,
    *,
    centre: Centre,
    actor: AuthUser,
    my_role: str,
    updates: dict[str, Any],
    ip_address: str | None,
    request_id: str | None,
) -> dict[str, Any]:
    allowed = (
        "centre_name",
        "business_email",
        "business_phone",
        "address",
        "district",
        "state",
        "pincode",
    )
    changed: list[str] = []
    for field in allowed:
        if field in updates and updates[field] is not None:
            val = updates[field].strip()
            if field == "business_email":
                val = normalize_email(val)
                if validate_email_address(val):
                    raise AppError(
                        "Enter a valid business email address.",
                        status_code=422,
                        code="VALIDATION_ERROR",
                    )
            elif field == "business_phone":
                val = normalize_phone(val)
                if validate_phone_number(val):
                    raise AppError(
                        "Enter a valid business phone number.",
                        status_code=422,
                        code="VALIDATION_ERROR",
                    )
            setattr(centre, field, val)
            changed.append(field)

    if changed:
        record_centre_audit(
            db,
            tenant_id=centre.id,
            actor_user_id=actor.id,
            event_type="CENTRE_UPDATED",
            resource_type="centre",
            resource_id=centre.id,
            ip_address=ip_address,
            request_id=request_id,
            metadata={"changed_fields": changed},
        )
        db.commit()
    return _serialize_centre(centre, my_role=my_role)


# ==================== Membership & Invitations ====================
def create_invitation(
    db: Session,
    *,
    settings: Settings,
    centre: Centre,
    actor: AuthUser,
    actor_role: str,
    email: str,
    role_code: str,
    ip_address: str | None,
    request_id: str | None,
) -> dict[str, Any]:
    if actor_role == "CENTRE_MANAGER" and role_code != "EMPLOYEE":
        raise AppError(
            "Managers may only invite EMPLOYEE accounts.",
            status_code=403,
            code="FORBIDDEN",
        )
    clean_email = normalize_email(email)
    if validate_email_address(clean_email):
        raise AppError("Enter a valid email address.", status_code=422, code="VALIDATION_ERROR")

    existing_member = db.execute(
        select(CentreMember)
        .join(AuthUser, AuthUser.id == CentreMember.user_id)
        .where(
            CentreMember.tenant_id == centre.id,
            func.lower(AuthUser.email) == clean_email,
            CentreMember.status != "removed",
        )
    ).scalar_one_or_none()
    if existing_member is not None:
        raise AppError(
            "User is already a member of this centre.", status_code=409, code="ALREADY_MEMBER"
        )

    now = _utcnow()
    raw_token = generate_opaque_token(32)
    inv = CentreInvitation(
        tenant_id=centre.id,
        email=clean_email,
        role_code=role_code,
        token_hash=hash_token(raw_token),
        status="pending",
        invited_by=actor.id,
        expires_at=now + timedelta(hours=settings.centre_invitation_expire_hours),
    )
    db.add(inv)
    db.flush()
    record_centre_audit(
        db,
        tenant_id=centre.id,
        actor_user_id=actor.id,
        event_type="MEMBER_INVITED",
        resource_type="centre_invitation",
        resource_id=inv.id,
        ip_address=ip_address,
        request_id=request_id,
        metadata={"role_code": role_code},
    )
    db.commit()

    delivery = EmailService(settings).send_centre_invitation_email(
        to_email=clean_email,
        centre_name=centre.centre_name,
        role_code=role_code,
        token=raw_token,
    )
    return {
        "id": inv.id,
        "tenant_id": inv.tenant_id,
        "email": inv.email,
        "role_code": inv.role_code,
        "status": inv.status,
        "expires_at": _as_utc(inv.expires_at),
        "email_sent": delivery.sent,
        "message": (
            "Invitation created and emailed."
            if delivery.sent
            else "Invitation created. Email provider is not configured; delivery was skipped."
        ),
    }


def _set_invite_token_guc(db: Session, token_hash_val: str) -> None:
    if db.get_bind().dialect.name == "postgresql":
        db.execute(
            text("SELECT set_config('app.current_invite_token_hash', :th, true)"),
            {"th": token_hash_val},
        )


def respond_to_invitation(
    db: Session,
    *,
    user: AuthUser,
    token: str,
    accept: bool,
    ip_address: str | None,
    request_id: str | None,
) -> dict[str, Any]:
    tok_hash = hash_token(token)
    _set_invite_token_guc(db, tok_hash)
    inv = db.execute(
        select(CentreInvitation).where(CentreInvitation.token_hash == tok_hash)
    ).scalar_one_or_none()
    now = _utcnow()
    if inv is None or inv.status != "pending":
        raise AppError(
            "Invitation is invalid or already used.", status_code=400, code="INVALID_INVITATION"
        )
    if _as_utc(inv.expires_at) < now:
        inv.status = "expired"
        inv.responded_at = now
        db.commit()
        raise AppError("Invitation has expired.", status_code=400, code="INVITATION_EXPIRED")
    if user.email.lower() != inv.email.lower():
        raise AppError(
            "Invitation does not match your account email.", status_code=403, code="FORBIDDEN"
        )
    if accept and user.email_verified_at is None:
        raise AppError(
            "Verify your email before accepting an invitation.",
            status_code=403,
            code="EMAIL_NOT_VERIFIED",
        )

    apply_pg_tenant_context(db, tenant_id=inv.tenant_id, user_id=user.id, is_platform_admin=False)
    inv.responded_at = now
    inv.accepted_by = user.id
    if not accept:
        inv.status = "rejected"
        record_centre_audit(
            db,
            tenant_id=inv.tenant_id,
            actor_user_id=user.id,
            event_type="INVITATION_REJECTED",
            resource_type="centre_invitation",
            resource_id=inv.id,
            ip_address=ip_address,
            request_id=request_id,
        )
        db.commit()
        return {"message": "Invitation rejected."}

    inv.status = "accepted"
    existing = db.execute(
        select(CentreMember).where(
            CentreMember.tenant_id == inv.tenant_id, CentreMember.user_id == user.id
        )
    ).scalar_one_or_none()
    if existing is None:
        db.add(
            CentreMember(
                tenant_id=inv.tenant_id,
                user_id=user.id,
                role_code=inv.role_code,
                status="active",
                invited_by=inv.invited_by,
                joined_at=now,
            )
        )
    elif existing.status == "removed":
        existing.status = "active"
        existing.role_code = inv.role_code
        existing.removed_at = None
        existing.suspended_at = None
        existing.suspension_reason = None
        existing.joined_at = now
    else:
        raise AppError(
            "User is already a member of this centre.", status_code=409, code="ALREADY_MEMBER"
        )

    record_centre_audit(
        db,
        tenant_id=inv.tenant_id,
        actor_user_id=user.id,
        event_type="INVITATION_ACCEPTED",
        resource_type="centre_invitation",
        resource_id=inv.id,
        ip_address=ip_address,
        request_id=request_id,
        metadata={"role_code": inv.role_code},
    )
    db.commit()
    return {
        "message": "Invitation accepted.",
        "tenant_id": inv.tenant_id,
        "role_code": inv.role_code,
    }


def list_centre_members(
    db: Session,
    *,
    tenant_id: str,
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[dict[str, Any]], int]:
    safe_limit = max(1, min(limit, 100))
    safe_offset = max(0, offset)
    total = db.execute(
        select(func.count(CentreMember.id)).where(
            CentreMember.tenant_id == tenant_id, CentreMember.status != "removed"
        )
    ).scalar_one()
    rows = db.execute(
        select(CentreMember, AuthUser.full_name, AuthUser.email)
        .join(AuthUser, AuthUser.id == CentreMember.user_id)
        .where(CentreMember.tenant_id == tenant_id, CentreMember.status != "removed")
        .order_by(CentreMember.joined_at.asc())
        .limit(safe_limit)
        .offset(safe_offset)
    ).all()
    items = [
        {
            "id": m.id,
            "tenant_id": m.tenant_id,
            "user_id": m.user_id,
            "full_name": fname,
            "email": email,
            "role_code": m.role_code,
            "status": m.status,
            "joined_at": _as_utc(m.joined_at),
            "suspended_at": _as_utc(m.suspended_at),
            "suspension_reason": m.suspension_reason,
        }
        for m, fname, email in rows
    ]
    return items, int(total)


def _get_target_member(db: Session, tenant_id: str, target_user_id: str) -> CentreMember:
    member = db.execute(
        select(CentreMember).where(
            CentreMember.tenant_id == tenant_id,
            CentreMember.user_id == target_user_id,
            CentreMember.status != "removed",
        )
    ).scalar_one_or_none()
    if member is None:
        raise NotFoundError("Centre member not found.")
    return member


def suspend_member(
    db: Session,
    *,
    tenant_id: str,
    actor: AuthUser,
    actor_role: str,
    target_user_id: str,
    reason: str,
    ip_address: str | None,
    request_id: str | None,
) -> None:
    target = _get_target_member(db, tenant_id, target_user_id)
    if target.role_code == "CENTRE_OWNER":
        raise AppError("Centre owner cannot be suspended.", status_code=403, code="FORBIDDEN")
    if actor_role == "CENTRE_MANAGER" and target.role_code != "EMPLOYEE":
        raise AppError("Managers may only suspend employees.", status_code=403, code="FORBIDDEN")

    target.status = "suspended"
    target.suspended_at = _utcnow()
    target.suspension_reason = reason.strip()[:300]
    record_centre_audit(
        db,
        tenant_id=tenant_id,
        actor_user_id=actor.id,
        event_type="MEMBER_SUSPENDED",
        resource_type="centre_member",
        resource_id=target.id,
        ip_address=ip_address,
        request_id=request_id,
        metadata={"target_user_id": target_user_id},
    )
    db.commit()


def reactivate_member(
    db: Session,
    *,
    tenant_id: str,
    actor: AuthUser,
    actor_role: str,
    target_user_id: str,
    ip_address: str | None,
    request_id: str | None,
) -> None:
    target = _get_target_member(db, tenant_id, target_user_id)
    if actor_role == "CENTRE_MANAGER" and target.role_code != "EMPLOYEE":
        raise AppError("Managers may only reactivate employees.", status_code=403, code="FORBIDDEN")

    target.status = "active"
    target.suspended_at = None
    target.suspension_reason = None
    record_centre_audit(
        db,
        tenant_id=tenant_id,
        actor_user_id=actor.id,
        event_type="MEMBER_REACTIVATED",
        resource_type="centre_member",
        resource_id=target.id,
        ip_address=ip_address,
        request_id=request_id,
        metadata={"target_user_id": target_user_id},
    )
    db.commit()


def remove_member(
    db: Session,
    *,
    tenant_id: str,
    actor: AuthUser,
    actor_role: str,
    target_user_id: str,
    ip_address: str | None,
    request_id: str | None,
) -> None:
    target = _get_target_member(db, tenant_id, target_user_id)
    if target.role_code == "CENTRE_OWNER":
        raise AppError("Centre owner cannot be removed.", status_code=403, code="FORBIDDEN")
    if actor_role == "CENTRE_MANAGER" and target.role_code != "EMPLOYEE":
        raise AppError("Managers may only remove employees.", status_code=403, code="FORBIDDEN")

    target.status = "removed"
    target.removed_at = _utcnow()
    record_centre_audit(
        db,
        tenant_id=tenant_id,
        actor_user_id=actor.id,
        event_type="MEMBER_REMOVED",
        resource_type="centre_member",
        resource_id=target.id,
        ip_address=ip_address,
        request_id=request_id,
        metadata={"target_user_id": target_user_id},
    )
    db.commit()


def change_member_role(
    db: Session,
    *,
    tenant_id: str,
    actor: AuthUser,
    target_user_id: str,
    new_role: str,
    ip_address: str | None,
    request_id: str | None,
) -> None:
    target = _get_target_member(db, tenant_id, target_user_id)
    if target.role_code == "CENTRE_OWNER":
        raise AppError(
            "Owner role cannot be reassigned via member endpoint.",
            status_code=403,
            code="FORBIDDEN",
        )
    old_role = target.role_code
    target.role_code = new_role
    record_centre_audit(
        db,
        tenant_id=tenant_id,
        actor_user_id=actor.id,
        event_type="MEMBER_ROLE_CHANGED",
        resource_type="centre_member",
        resource_id=target.id,
        ip_address=ip_address,
        request_id=request_id,
        metadata={"old_role": old_role, "new_role": new_role, "target_user_id": target_user_id},
    )
    db.commit()


# ==================== Centre Settings ====================
def get_centre_settings(db: Session, *, tenant_id: str) -> dict[str, Any]:
    s = db.get(CentreSetting, tenant_id)
    if s is None:
        raise NotFoundError("Centre settings not found.")
    return _serialize_settings(s)


def update_centre_settings(
    db: Session,
    *,
    tenant_id: str,
    actor: AuthUser,
    updates: dict[str, Any],
    ip_address: str | None,
    request_id: str | None,
) -> dict[str, Any]:
    s = db.get(CentreSetting, tenant_id)
    if s is None:
        raise NotFoundError("Centre settings not found.")
    changed: list[str] = []
    for field in (
        "display_name",
        "contact_email",
        "contact_phone",
        "address",
        "receipt_prefix",
        "application_prefix",
        "timezone",
    ):
        if field in updates and updates[field] is not None:
            setattr(s, field, updates[field].strip())
            changed.append(field)
    if updates.get("notifications") is not None:
        s.notifications_json = json.dumps(redact_value(updates["notifications"]))
        changed.append("notifications")
    if updates.get("operational") is not None:
        s.operational_json = json.dumps(redact_value(updates["operational"]))
        changed.append("operational")

    if changed:
        s.updated_by = actor.id
        db.add(
            CentreSettingHistory(
                tenant_id=tenant_id,
                actor_user_id=actor.id,
                changed_fields_json=json.dumps(changed),
            )
        )
        record_centre_audit(
            db,
            tenant_id=tenant_id,
            actor_user_id=actor.id,
            event_type="CENTRE_SETTINGS_UPDATED",
            resource_type="centre_settings",
            resource_id=tenant_id,
            ip_address=ip_address,
            request_id=request_id,
            metadata={"changed_fields": changed},
        )
        db.commit()
    return _serialize_settings(s)


# ==================== Tenant-Scoped Business Operations ====================
def create_applicant(
    db: Session,
    *,
    tenant_id: str,
    actor: AuthUser,
    reference_code: str,
    full_name: str,
    phone: str | None,
    email: str | None,
) -> Applicant:
    app_rec = Applicant(
        tenant_id=tenant_id,
        reference_code=reference_code.strip().upper(),
        full_name=full_name.strip(),
        phone=normalize_phone(phone) if phone else None,
        email=normalize_email(email) if email else None,
        created_by=actor.id,
    )
    try:
        db.add(app_rec)
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise AppError(
            "Applicant reference code already exists in this centre.",
            status_code=409,
            code="CONFLICT",
        ) from exc
    return app_rec


def create_application(
    db: Session,
    *,
    tenant_id: str,
    actor: AuthUser,
    applicant_id: str,
    service_name: str,
    amount_paise: int,
    ip_address: str | None,
    request_id: str | None,
) -> Application:
    # Verify applicant strictly belongs to this tenant (defense-in-depth alongside composite FK).
    applicant = db.execute(
        select(Applicant).where(Applicant.id == applicant_id, Applicant.tenant_id == tenant_id)
    ).scalar_one_or_none()
    if applicant is None:
        raise NotFoundError("Applicant not found in this centre.")

    settings_row = db.get(CentreSetting, tenant_id)
    seq = settings_row.next_application_seq if settings_row else 1
    prefix = settings_row.application_prefix if settings_row else "APP"
    if settings_row:
        settings_row.next_application_seq += 1

    app_num = f"{prefix}-{seq:06d}"
    application = Application(
        tenant_id=tenant_id,
        applicant_id=applicant.id,
        application_number=app_num,
        service_name=service_name.strip(),
        amount_paise=amount_paise,
        status="submitted",
        created_by=actor.id,
    )
    db.add(application)
    db.flush()
    record_centre_audit(
        db,
        tenant_id=tenant_id,
        actor_user_id=actor.id,
        event_type="APPLICATION_CREATED",
        resource_type="application",
        resource_id=application.id,
        ip_address=ip_address,
        request_id=request_id,
    )
    db.commit()
    return application


def get_application_strict(db: Session, *, tenant_id: str, application_id: str) -> Application:
    app_row = db.execute(
        select(Application).where(
            Application.id == application_id, Application.tenant_id == tenant_id
        )
    ).scalar_one_or_none()
    if app_row is None:
        raise NotFoundError("Application not found.")
    return app_row


def register_document(
    db: Session,
    *,
    tenant_id: str,
    application_id: str,
    actor: AuthUser,
    original_filename: str,
    content_type: str,
    size_bytes: int,
    sha256_hex: str,
    ip_address: str | None,
    request_id: str | None,
) -> Document:
    application = get_application_strict(db, tenant_id=tenant_id, application_id=application_id)
    try:
        clean_name = sanitize_filename(original_filename)
        doc_id = str(uuid.uuid4())
        storage_key = build_document_storage_key(
            centre_id=tenant_id,
            application_id=application.id,
            document_id=doc_id,
        )
    except StorageSecurityError as exc:
        raise AppError(str(exc), status_code=422, code="INVALID_FILENAME") from exc

    doc = Document(
        id=doc_id,
        tenant_id=tenant_id,
        application_id=application.id,
        storage_key=storage_key,
        original_filename=clean_name,
        content_type=content_type.strip(),
        size_bytes=size_bytes,
        sha256_hex=sha256_hex.lower(),
        uploaded_by=actor.id,
    )
    db.add(doc)
    db.flush()
    record_centre_audit(
        db,
        tenant_id=tenant_id,
        actor_user_id=actor.id,
        event_type="DOCUMENT_REGISTERED",
        resource_type="document",
        resource_id=doc.id,
        ip_address=ip_address,
        request_id=request_id,
    )
    db.commit()
    return doc


def get_document_signed_access(
    db: Session,
    *,
    settings: Settings,
    tenant_id: str,
    document_id: str,
    actor: AuthUser,
    ip_address: str | None,
    request_id: str | None,
) -> dict[str, Any]:
    doc = db.execute(
        select(Document).where(Document.id == document_id, Document.tenant_id == tenant_id)
    ).scalar_one_or_none()
    if doc is None:
        raise NotFoundError("Document not found.")

    svc = TenantStorageService(settings)
    try:
        signed = svc.create_signed_download_descriptor(
            centre_id=tenant_id, storage_key=doc.storage_key
        )
    except StorageSecurityError as exc:
        raise AppError(str(exc), status_code=403, code="FORBIDDEN") from exc
    except StorageNotConfiguredError as exc:
        raise AppError(str(exc), status_code=503, code="STORAGE_NOT_CONFIGURED") from exc

    record_centre_audit(
        db,
        tenant_id=tenant_id,
        actor_user_id=actor.id,
        event_type="DOCUMENT_ACCESS_SIGNED",
        resource_type="document",
        resource_id=doc.id,
        ip_address=ip_address,
        request_id=request_id,
    )
    db.commit()
    return {
        "storage_key": signed.storage_key,
        "signed_url": signed.signed_url,
        "expires_at": signed.expires_at,
        "ttl_seconds": signed.ttl_seconds,
        "provider": signed.provider,
    }


def record_payment(
    db: Session,
    *,
    tenant_id: str,
    actor: AuthUser,
    application_id: str,
    amount_paise: int,
    method: str,
    status: str,
    reference_no: str | None,
    ip_address: str | None,
    request_id: str | None,
) -> Payment:
    application = get_application_strict(db, tenant_id=tenant_id, application_id=application_id)
    payment = Payment(
        tenant_id=tenant_id,
        application_id=application.id,
        amount_paise=amount_paise,
        method=method.strip().upper(),
        status=status,
        reference_no=reference_no.strip() if reference_no else None,
        recorded_by=actor.id,
    )
    try:
        db.add(payment)
        db.flush()
        if status == "completed":
            settings_row = db.get(CentreSetting, tenant_id)
            seq = settings_row.next_receipt_seq if settings_row else 1
            prefix = settings_row.receipt_prefix if settings_row else "RCP"
            if settings_row:
                settings_row.next_receipt_seq += 1
            db.add(
                Receipt(
                    tenant_id=tenant_id,
                    payment_id=payment.id,
                    receipt_number=f"{prefix}-{seq:06d}",
                    issued_by=actor.id,
                )
            )
        record_centre_audit(
            db,
            tenant_id=tenant_id,
            actor_user_id=actor.id,
            event_type="PAYMENT_RECORDED",
            resource_type="payment",
            resource_id=payment.id,
            ip_address=ip_address,
            request_id=request_id,
            metadata={"status": status, "amount_paise": amount_paise},
        )
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise AppError(
            "Duplicate payment reference in this centre.", status_code=409, code="CONFLICT"
        ) from exc
    return payment


def build_centre_report(db: Session, *, tenant_id: str) -> dict[str, Any]:
    total_applicants = db.execute(
        select(func.count(Applicant.id)).where(Applicant.tenant_id == tenant_id)
    ).scalar_one()
    total_applications = db.execute(
        select(func.count(Application.id)).where(Application.tenant_id == tenant_id)
    ).scalar_one()
    pay_count, pay_sum = db.execute(
        select(func.count(Payment.id), func.coalesce(func.sum(Payment.amount_paise), 0)).where(
            Payment.tenant_id == tenant_id, Payment.status == "completed"
        )
    ).one()
    exp_sum = db.execute(
        select(func.coalesce(func.sum(Expense.amount_paise), 0)).where(
            Expense.tenant_id == tenant_id
        )
    ).scalar_one()
    return {
        "tenant_id": tenant_id,
        "total_applicants": int(total_applicants),
        "total_applications": int(total_applications),
        "total_payments_count": int(pay_count),
        "total_payments_paise": int(pay_sum),
        "total_expenses_paise": int(exp_sum),
        "generated_at": _utcnow(),
    }


# ==================== Super Admin Platform ====================
def admin_update_centre_status(
    db: Session,
    *,
    actor: AuthUser,
    centre_id: str,
    new_status: str,
    verification_status: str | None,
    reason: str,
    ip_address: str | None,
    request_id: str | None,
) -> dict[str, Any]:
    try:
        safe_id = validate_tenant_id(centre_id)
    except ValueError as exc:
        raise NotFoundError("Centre not found.") from exc

    centre = db.get(Centre, safe_id)
    if centre is None:
        raise NotFoundError("Centre not found.")

    old_status = centre.status
    centre.status = new_status
    now = _utcnow()
    if new_status == "suspended":
        centre.suspended_at = now
        centre.suspension_reason = reason.strip()[:300] or "Suspended by platform admin"
    elif new_status == "active":
        centre.suspended_at = None
        centre.suspension_reason = None

    if verification_status is not None:
        centre.verification_status = verification_status
        if verification_status == "verified":
            centre.verified_at = now
            centre.verified_by = actor.id

    record_centre_audit(
        db,
        tenant_id=centre.id,
        actor_user_id=actor.id,
        event_type=f"CENTRE_STATUS_{new_status.upper()}",
        resource_type="centre",
        resource_id=centre.id,
        ip_address=ip_address,
        request_id=request_id,
        metadata={
            "old_status": old_status,
            "new_status": new_status,
            "verification_status": centre.verification_status,
        },
    )
    db.commit()
    return _serialize_centre(centre)


def get_platform_usage(db: Session) -> dict[str, Any]:
    total = db.execute(select(func.count(Centre.id))).scalar_one()
    active = db.execute(select(func.count(Centre.id)).where(Centre.status == "active")).scalar_one()
    pending = db.execute(
        select(func.count(Centre.id)).where(Centre.status == "pending")
    ).scalar_one()
    suspended = db.execute(
        select(func.count(Centre.id)).where(Centre.status == "suspended")
    ).scalar_one()
    members = db.execute(select(func.count(CentreMember.id))).scalar_one()
    apps = db.execute(select(func.count(Application.id))).scalar_one()
    return {
        "total_centres": int(total),
        "active_centres": int(active),
        "pending_centres": int(pending),
        "suspended_centres": int(suspended),
        "total_memberships": int(members),
        "total_applications": int(apps),
        "generated_at": _utcnow(),
    }
