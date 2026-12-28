"""Phase 4 applicant, service catalog, numbering, workflow, notes & audit services."""

from __future__ import annotations

import json
import time
import uuid
from datetime import UTC, date, datetime
from typing import Any

from sqlalchemy import func, or_, select, text
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session

from app.core.auth_security import (
    mask_ip,
    normalize_email,
    normalize_phone,
    validate_email_address,
    validate_phone_number,
)
from app.core.config import get_settings
from app.core.exceptions import AppError, NotFoundError
from app.models.applications import (
    ApplicationAssignment,
    ApplicationAuditLog,
    ApplicationDocument,
    ApplicationNote,
    ApplicationNumberSequence,
    ApplicationStatusHistory,
    ServiceCategory,
    ServiceDefinition,
    ServiceDocumentRequirement,
)
from app.models.auth import AuthUser
from app.models.tenant import Applicant, Application, CentreMember, CentreSetting
from app.services.application_workflow import validate_transition
from app.services.notification_service import NotificationService
from app.utils.redaction import redact_value

_notif = NotificationService()

_STATUS_TO_EVENT: dict[str, str] = {
    "SUBMITTED": "APPLICATION_SUBMITTED",
    "UNDER_REVIEW": "APPLICATION_UNDER_REVIEW",
    "DOCUMENT_REQUIRED": "DOCUMENTS_REQUESTED",
    "APPROVED": "APPLICATION_APPROVED",
    "REJECTED": "APPLICATION_REJECTED",
    "COMPLETED": "APPLICATION_COMPLETED",
    "CANCELLED": "APPLICATION_CANCELLED",
}


def _utcnow() -> datetime:
    return datetime.now(tz=UTC)


def _utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


def _record_app_audit(
    db: Session,
    *,
    tenant_id: str,
    application_id: str,
    actor_user_id: str | None,
    event_type: str,
    previous_value: dict[str, Any] | None = None,
    new_value: dict[str, Any] | None = None,
    reason: str | None = None,
    ip_address: str | None = None,
    request_id: str | None = None,
) -> None:
    db.add(
        ApplicationAuditLog(
            tenant_id=tenant_id,
            application_id=application_id,
            actor_user_id=actor_user_id,
            event_type=event_type,
            previous_value_json=json.dumps(redact_value(previous_value))
            if previous_value
            else None,
            new_value_json=json.dumps(redact_value(new_value)) if new_value else None,
            reason=(reason or "").strip()[:500] or None,
            ip_masked=mask_ip(ip_address),
            request_id=request_id,
        )
    )


# ==================== Concurrency-Safe Application Numbering ====================
def next_application_number(db: Session, *, tenant_id: str, year: int | None = None) -> str:
    """Allocate the next unique human-readable number (e.g., SF-2026-000001).

    PostgreSQL uses atomic `INSERT ... ON CONFLICT DO UPDATE ... RETURNING`.
    SQLite test runs serialize via locked UPDATE + retry loop (never COUNT(*)+1).
    """
    yr = year or _utcnow().year
    settings_row = db.get(CentreSetting, tenant_id)
    prefix = (settings_row.application_prefix if settings_row else "SF").strip().upper() or "SF"

    if db.get_bind().dialect.name == "postgresql":
        seq_val = db.execute(
            text(
                "INSERT INTO application_number_sequences (tenant_id, year, prefix, last_number) "
                "VALUES (:tid, :yr, :pfx, 1) "
                "ON CONFLICT (tenant_id, year) DO UPDATE "
                "SET last_number = application_number_sequences.last_number + 1, "
                "    updated_at = NOW() "
                "RETURNING last_number"
            ),
            {"tid": tenant_id, "yr": yr, "pfx": prefix},
        ).scalar_one()
        return f"{prefix}-{yr}-{int(seq_val):06d}"

    # SQLite atomic increment with retry against concurrent writers.
    for attempt in range(25):
        try:
            row = db.execute(
                select(ApplicationNumberSequence).where(
                    ApplicationNumberSequence.tenant_id == tenant_id,
                    ApplicationNumberSequence.year == yr,
                )
            ).scalar_one_or_none()
            if row is None:
                db.execute(
                    text(
                        "INSERT INTO application_number_sequences "
                        "(tenant_id, year, prefix, last_number) "
                        "VALUES (:tid, :yr, :pfx, 1)"
                    ),
                    {"tid": tenant_id, "yr": yr, "pfx": prefix},
                )
                return f"{prefix}-{yr}-{1:06d}"

            updated = db.execute(
                text(
                    "UPDATE application_number_sequences "
                    "SET last_number = last_number + 1 "
                    "WHERE tenant_id = :tid AND year = :yr "
                    "RETURNING last_number"
                ),
                {"tid": tenant_id, "yr": yr},
            ).scalar_one()
            return f"{prefix}-{yr}-{int(updated):06d}"
        except (IntegrityError, OperationalError):
            db.rollback()
            if attempt == 24:
                raise
            time.sleep(0.01 * (attempt + 1))
    raise RuntimeError("Failed to allocate application number.")


# ==================== Applicants ====================
def _serialize_applicant(a: Applicant) -> dict[str, Any]:
    return {
        "id": a.id,
        "tenant_id": a.tenant_id,
        "reference_code": a.reference_code,
        "full_name": a.full_name,
        "dob": a.dob,
        "gender": a.gender,
        "mobile": a.phone,
        "email": a.email,
        "address": a.address,
        "district": a.district,
        "state": a.state,
        "pincode": a.pincode,
        "status": a.status,
        "created_at": _utc(a.created_at),
        "updated_at": _utc(a.updated_at),
    }


def register_applicant(
    db: Session,
    *,
    tenant_id: str,
    actor: AuthUser,
    payload: dict[str, Any],
) -> dict[str, Any]:
    clean_mobile = normalize_phone(payload["mobile"])
    if validate_phone_number(clean_mobile):
        raise AppError("Enter a valid mobile number.", status_code=422, code="VALIDATION_ERROR")

    clean_email: str | None = None
    if payload.get("email"):
        clean_email = normalize_email(payload["email"])
        if validate_email_address(clean_email):
            raise AppError("Enter a valid email address.", status_code=422, code="VALIDATION_ERROR")

    dup = db.execute(
        select(Applicant).where(Applicant.tenant_id == tenant_id, Applicant.phone == clean_mobile)
    ).scalar_one_or_none()
    if dup is not None:
        raise AppError(
            "An applicant with this mobile number already exists in this centre.",
            status_code=409,
            code="DUPLICATE_APPLICANT",
        )

    rec = Applicant(
        tenant_id=tenant_id,
        reference_code=f"APL-{uuid.uuid4().hex[:8].upper()}",
        full_name=payload["full_name"].strip(),
        dob=payload.get("dob"),
        gender=payload.get("gender"),
        phone=clean_mobile,
        email=clean_email,
        address=(payload.get("address") or "").strip(),
        district=(payload.get("district") or "").strip(),
        state=(payload.get("state") or "").strip(),
        pincode=(payload.get("pincode") or "").strip(),
        status="active",
        created_by=actor.id,
    )
    try:
        db.add(rec)
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise AppError(
            "An applicant with this mobile number already exists in this centre.",
            status_code=409,
            code="DUPLICATE_APPLICANT",
        ) from exc
    return _serialize_applicant(rec)


def list_applicants_search(
    db: Session,
    *,
    tenant_id: str,
    q: str = "",
    status: str | None = None,
    limit: int = 25,
    offset: int = 0,
) -> tuple[list[dict[str, Any]], int]:
    lim, off = max(1, min(limit, 100)), max(0, offset)
    stmt = select(Applicant).where(Applicant.tenant_id == tenant_id)
    cnt_stmt = select(func.count(Applicant.id)).where(Applicant.tenant_id == tenant_id)
    if status:
        stmt = stmt.where(Applicant.status == status)
        cnt_stmt = cnt_stmt.where(Applicant.status == status)
    if q.strip():
        pat = f"%{q.strip()}%"
        cond = or_(
            Applicant.full_name.ilike(pat),
            Applicant.phone.ilike(pat),
            Applicant.reference_code.ilike(pat),
        )
        stmt = stmt.where(cond)
        cnt_stmt = cnt_stmt.where(cond)
    total = db.execute(cnt_stmt).scalar_one()
    rows = db.execute(stmt.order_by(Applicant.created_at.desc()).limit(lim).offset(off)).scalars()
    return [_serialize_applicant(r) for r in rows], int(total)


def get_applicant(db: Session, *, tenant_id: str, applicant_id: str) -> Applicant:
    rec = db.execute(
        select(Applicant).where(Applicant.id == applicant_id, Applicant.tenant_id == tenant_id)
    ).scalar_one_or_none()
    if rec is None:
        raise NotFoundError("Applicant not found.")
    return rec


def update_applicant(
    db: Session,
    *,
    tenant_id: str,
    applicant_id: str,
    updates: dict[str, Any],
) -> dict[str, Any]:
    rec = get_applicant(db, tenant_id=tenant_id, applicant_id=applicant_id)
    if "mobile" in updates and updates["mobile"] is not None:
        clean_mobile = normalize_phone(updates["mobile"])
        if validate_phone_number(clean_mobile):
            raise AppError("Enter a valid mobile number.", status_code=422, code="VALIDATION_ERROR")
        rec.phone = clean_mobile
    if "email" in updates and updates["email"] is not None:
        clean_email = normalize_email(updates["email"])
        if validate_email_address(clean_email):
            raise AppError("Enter a valid email address.", status_code=422, code="VALIDATION_ERROR")
        rec.email = clean_email
    for field in ("full_name", "address", "district", "state", "pincode"):
        if field in updates and updates[field] is not None:
            setattr(rec, field, updates[field].strip())
    for field in ("dob", "gender"):
        if field in updates:
            setattr(rec, field, updates[field])
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise AppError(
            "Another applicant already uses this mobile number.",
            status_code=409,
            code="DUPLICATE_APPLICANT",
        ) from exc
    return _serialize_applicant(rec)


def deactivate_applicant(db: Session, *, tenant_id: str, applicant_id: str) -> dict[str, Any]:
    rec = get_applicant(db, tenant_id=tenant_id, applicant_id=applicant_id)
    rec.status = "deactivated"
    db.commit()
    return _serialize_applicant(rec)


# ==================== Service Categories & Definitions ====================
def create_service_category(
    db: Session,
    *,
    tenant_id: str,
    code: str,
    name: str,
    description: str,
) -> ServiceCategory:
    cat = ServiceCategory(
        tenant_id=tenant_id,
        code=code.strip().upper(),
        name=name.strip(),
        description=description.strip(),
        is_active=True,
    )
    try:
        db.add(cat)
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise AppError(
            "Service category code already exists.", status_code=409, code="CONFLICT"
        ) from exc
    return cat


def _serialize_service(db: Session, svc_row: ServiceDefinition, cat_name: str) -> dict[str, Any]:
    reqs = (
        db.execute(
            select(ServiceDocumentRequirement)
            .where(
                ServiceDocumentRequirement.tenant_id == svc_row.tenant_id,
                ServiceDocumentRequirement.service_id == svc_row.id,
            )
            .order_by(ServiceDocumentRequirement.sort_order.asc())
        )
        .scalars()
        .all()
    )
    return {
        "id": svc_row.id,
        "tenant_id": svc_row.tenant_id,
        "category_id": svc_row.category_id,
        "category_name": cat_name,
        "code": svc_row.code,
        "name": svc_row.name,
        "description": svc_row.description,
        "default_fee_paise": svc_row.default_fee_paise,
        "require_distinct_approver": svc_row.require_distinct_approver,
        "is_active": svc_row.is_active,
        "document_requirements": [
            {
                "id": r.id,
                "document_type": r.document_type,
                "label": r.label,
                "is_mandatory": r.is_mandatory,
                "sort_order": r.sort_order,
            }
            for r in reqs
        ],
    }


def create_service_definition(
    db: Session,
    *,
    tenant_id: str,
    payload: dict[str, Any],
) -> dict[str, Any]:
    cat = db.execute(
        select(ServiceCategory).where(
            ServiceCategory.id == payload["category_id"],
            ServiceCategory.tenant_id == tenant_id,
        )
    ).scalar_one_or_none()
    if cat is None:
        raise NotFoundError("Service category not found in this centre.")

    svc_row = ServiceDefinition(
        tenant_id=tenant_id,
        category_id=cat.id,
        code=payload["code"].strip().upper(),
        name=payload["name"].strip(),
        description=(payload.get("description") or "").strip(),
        default_fee_paise=int(payload.get("default_fee_paise", 0)),
        require_distinct_approver=bool(payload.get("require_distinct_approver", False)),
        is_active=True,
    )
    try:
        db.add(svc_row)
        db.flush()
        for req in payload.get("document_requirements", []):
            db.add(
                ServiceDocumentRequirement(
                    tenant_id=tenant_id,
                    service_id=svc_row.id,
                    document_type=req["document_type"].strip().upper(),
                    label=req["label"].strip(),
                    is_mandatory=bool(req.get("is_mandatory", True)),
                    sort_order=int(req.get("sort_order", 0)),
                )
            )
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise AppError(
            "Service code or requirement already exists.", status_code=409, code="CONFLICT"
        ) from exc
    return _serialize_service(db, svc_row, cat.name)


def list_services(
    db: Session, *, tenant_id: str, active_only: bool = False
) -> list[dict[str, Any]]:
    stmt = (
        select(ServiceDefinition, ServiceCategory.name)
        .join(
            ServiceCategory,
            (ServiceCategory.tenant_id == ServiceDefinition.tenant_id)
            & (ServiceCategory.id == ServiceDefinition.category_id),
        )
        .where(ServiceDefinition.tenant_id == tenant_id)
    )
    if active_only:
        stmt = stmt.where(ServiceDefinition.is_active.is_(True))
    rows = db.execute(stmt.order_by(ServiceDefinition.name.asc())).all()
    return [_serialize_service(db, s, cname) for s, cname in rows]


def update_service_definition(
    db: Session, *, tenant_id: str, service_id: str, updates: dict[str, Any]
) -> dict[str, Any]:
    row = db.execute(
        select(ServiceDefinition, ServiceCategory.name)
        .join(
            ServiceCategory,
            (ServiceCategory.tenant_id == ServiceDefinition.tenant_id)
            & (ServiceCategory.id == ServiceDefinition.category_id),
        )
        .where(ServiceDefinition.id == service_id, ServiceDefinition.tenant_id == tenant_id)
    ).one_or_none()
    if row is None:
        raise NotFoundError("Service not found.")
    svc_row, cat_name = row
    for field in ("name", "description"):
        if field in updates and updates[field] is not None:
            setattr(svc_row, field, updates[field].strip())
    for field in ("default_fee_paise", "require_distinct_approver", "is_active"):
        if field in updates and updates[field] is not None:
            setattr(svc_row, field, updates[field])
    db.commit()
    return _serialize_service(db, svc_row, cat_name)


# ==================== Applications ====================
def serialize_application(
    db: Session, app_row: Application, applicant_name: str, *, include_docs: bool = True
) -> dict[str, Any]:
    docs: list[dict[str, Any]] = []
    if include_docs:
        doc_rows = (
            db.execute(
                select(ApplicationDocument)
                .where(
                    ApplicationDocument.tenant_id == app_row.tenant_id,
                    ApplicationDocument.application_id == app_row.id,
                )
                .order_by(ApplicationDocument.created_at.asc())
            )
            .scalars()
            .all()
        )
        docs = [
            {
                "id": d.id,
                "document_type": d.document_type,
                "label": d.label,
                "is_mandatory": d.is_mandatory,
                "status": d.status,
                "rejection_reason": d.rejection_reason,
                "verified_by_user_id": d.verified_by_user_id,
                "verified_at": _utc(d.verified_at),
            }
            for d in doc_rows
        ]
    return {
        "id": app_row.id,
        "tenant_id": app_row.tenant_id,
        "application_number": app_row.application_number,
        "applicant_id": app_row.applicant_id,
        "applicant_name": applicant_name,
        "service_id": app_row.service_id,
        "service_category": app_row.service_category,
        "service_name": app_row.service_name,
        "amount_paise": app_row.amount_paise,
        "priority": app_row.priority,
        "status": app_row.status,
        "assigned_to_user_id": app_row.assigned_to_user_id,
        "notes_summary": app_row.notes_summary,
        "rejection_reason": app_row.rejection_reason,
        "document_request_reason": app_row.document_request_reason,
        "submitted_at": _utc(app_row.submitted_at),
        "approved_at": _utc(app_row.approved_at),
        "rejected_at": _utc(app_row.rejected_at),
        "completed_at": _utc(app_row.completed_at),
        "created_at": _utc(app_row.created_at),
        "updated_at": _utc(app_row.updated_at),
        "documents": docs,
    }


def _get_application_and_applicant(
    db: Session, tenant_id: str, application_id: str
) -> tuple[Application, str]:
    row = db.execute(
        select(Application, Applicant.full_name)
        .join(
            Applicant,
            (Applicant.tenant_id == Application.tenant_id)
            & (Applicant.id == Application.applicant_id),
        )
        .where(Application.id == application_id, Application.tenant_id == tenant_id)
    ).one_or_none()
    if row is None:
        raise NotFoundError("Application not found.")
    return row[0], row[1]


def create_application_v4(
    db: Session,
    *,
    tenant_id: str,
    actor: AuthUser,
    applicant_id: str,
    service_id: str,
    priority: str,
    amount_paise: int | None,
    notes_summary: str,
    idempotency_key: str | None,
    ip_address: str | None,
    request_id: str | None,
) -> tuple[dict[str, Any], bool]:
    # Idempotency check returns existing application cleanly without creating duplicates.
    clean_idem = (idempotency_key or "").strip() or None
    if clean_idem:
        existing = db.execute(
            select(Application, Applicant.full_name)
            .join(
                Applicant,
                (Applicant.tenant_id == Application.tenant_id)
                & (Applicant.id == Application.applicant_id),
            )
            .where(Application.tenant_id == tenant_id, Application.idempotency_key == clean_idem)
        ).one_or_none()
        if existing is not None:
            return serialize_application(db, existing[0], existing[1]), True

    applicant = db.execute(
        select(Applicant).where(Applicant.id == applicant_id, Applicant.tenant_id == tenant_id)
    ).scalar_one_or_none()
    if applicant is None or applicant.status != "active":
        raise NotFoundError("Active applicant not found in this centre.")

    svc_pair = db.execute(
        select(ServiceDefinition, ServiceCategory.name)
        .join(
            ServiceCategory,
            (ServiceCategory.tenant_id == ServiceDefinition.tenant_id)
            & (ServiceCategory.id == ServiceDefinition.category_id),
        )
        .where(
            ServiceDefinition.id == service_id,
            ServiceDefinition.tenant_id == tenant_id,
            ServiceDefinition.is_active.is_(True),
        )
    ).one_or_none()
    if svc_pair is None:
        raise NotFoundError("Active service not found in this centre.")
    svc_def, cat_name = svc_pair

    fee = svc_def.default_fee_paise if amount_paise is None else amount_paise
    app_no = next_application_number(db, tenant_id=tenant_id)

    app_row = Application(
        tenant_id=tenant_id,
        applicant_id=applicant.id,
        service_id=svc_def.id,
        service_category=cat_name,
        application_number=app_no,
        service_name=svc_def.name,
        amount_paise=fee,
        priority=priority,
        status="DRAFT",
        notes_summary=notes_summary.strip(),
        idempotency_key=clean_idem,
        created_by=actor.id,
    )
    db.add(app_row)
    db.flush()

    # Copy configured document requirements for checklist tracking (no fake file uploads).
    reqs = (
        db.execute(
            select(ServiceDocumentRequirement)
            .where(
                ServiceDocumentRequirement.tenant_id == tenant_id,
                ServiceDocumentRequirement.service_id == svc_def.id,
            )
            .order_by(ServiceDocumentRequirement.sort_order.asc())
        )
        .scalars()
        .all()
    )
    for req in reqs:
        db.add(
            ApplicationDocument(
                tenant_id=tenant_id,
                application_id=app_row.id,
                requirement_id=req.id,
                document_type=req.document_type,
                label=req.label,
                is_mandatory=req.is_mandatory,
                status="MISSING",
            )
        )

    db.add(
        ApplicationStatusHistory(
            tenant_id=tenant_id,
            application_id=app_row.id,
            from_status=None,
            to_status="DRAFT",
            changed_by_user_id=actor.id,
            reason="Application created",
        )
    )
    _record_app_audit(
        db,
        tenant_id=tenant_id,
        application_id=app_row.id,
        actor_user_id=actor.id,
        event_type="APPLICATION_CREATED",
        new_value={"application_number": app_no, "status": "DRAFT", "priority": priority},
        ip_address=ip_address,
        request_id=request_id,
    )
    db.commit()
    result = serialize_application(db, app_row, applicant.full_name)
    _notif.emit_application_event(
        db,
        settings=get_settings(),
        tenant_id=tenant_id,
        event_type="APPLICATION_CREATED",
        application_id=app_row.id,
        request_id=request_id,
    )
    return result, False


def search_applications(
    db: Session,
    *,
    tenant_id: str,
    q: str = "",
    status: str | None = None,
    service_category: str | None = None,
    service_id: str | None = None,
    assigned_to_user_id: str | None = None,
    priority: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    limit: int = 25,
    offset: int = 0,
) -> tuple[list[dict[str, Any]], int]:
    lim, off = max(1, min(limit, 100)), max(0, offset)
    base = (
        select(Application, Applicant.full_name)
        .join(
            Applicant,
            (Applicant.tenant_id == Application.tenant_id)
            & (Applicant.id == Application.applicant_id),
        )
        .where(Application.tenant_id == tenant_id)
    )
    cnt = (
        select(func.count(Application.id))
        .join(
            Applicant,
            (Applicant.tenant_id == Application.tenant_id)
            & (Applicant.id == Application.applicant_id),
        )
        .where(Application.tenant_id == tenant_id)
    )
    filters = []
    if status:
        filters.append(Application.status == status.strip().upper())
    if service_category:
        filters.append(Application.service_category.ilike(service_category.strip()))
    if service_id:
        filters.append(Application.service_id == service_id)
    if assigned_to_user_id:
        filters.append(Application.assigned_to_user_id == assigned_to_user_id)
    if priority:
        filters.append(Application.priority == priority.strip().upper())
    if date_from:
        filters.append(
            Application.created_at
            >= datetime(date_from.year, date_from.month, date_from.day, tzinfo=UTC)
        )
    if date_to:
        filters.append(
            Application.created_at
            <= datetime(date_to.year, date_to.month, date_to.day, 23, 59, 59, tzinfo=UTC)
        )
    if q.strip():
        pat = f"%{q.strip()}%"
        filters.append(
            or_(
                Application.application_number.ilike(pat),
                Applicant.full_name.ilike(pat),
                Applicant.phone.ilike(pat),
                Application.service_name.ilike(pat),
            )
        )
    for flt in filters:
        base = base.where(flt)
        cnt = cnt.where(flt)
    total = db.execute(cnt).scalar_one()
    rows = db.execute(base.order_by(Application.created_at.desc()).limit(lim).offset(off)).all()
    return [serialize_application(db, a, aname, include_docs=False) for a, aname in rows], int(
        total
    )


def transition_application(
    db: Session,
    *,
    tenant_id: str,
    application_id: str,
    target_status: str,
    actor: AuthUser,
    actor_role: str,
    reason: str = "",
    ip_address: str | None = None,
    request_id: str | None = None,
) -> dict[str, Any]:
    app_row, applicant_name = _get_application_and_applicant(db, tenant_id, application_id)
    require_distinct = False
    if app_row.service_id:
        svc_def = db.execute(
            select(ServiceDefinition).where(
                ServiceDefinition.tenant_id == tenant_id,
                ServiceDefinition.id == app_row.service_id,
            )
        ).scalar_one_or_none()
        if svc_def:
            require_distinct = svc_def.require_distinct_approver

    curr, nxt = validate_transition(
        current_status=app_row.status,
        target_status=target_status,
        actor_role=actor_role,
        reason=reason,
        creator_user_id=app_row.created_by,
        actor_user_id=actor.id,
        require_distinct_approver=require_distinct,
    )

    now = _utcnow()
    app_row.status = nxt
    if nxt == "SUBMITTED":
        app_row.submitted_at = now
    elif nxt == "DOCUMENT_REQUIRED":
        app_row.document_request_reason = reason.strip()
    elif nxt == "APPROVED":
        app_row.approved_at = now
    elif nxt == "REJECTED":
        app_row.rejected_at = now
        app_row.rejection_reason = reason.strip()
    elif nxt == "COMPLETED":
        app_row.completed_at = now

    db.add(
        ApplicationStatusHistory(
            tenant_id=tenant_id,
            application_id=app_row.id,
            from_status=curr,
            to_status=nxt,
            changed_by_user_id=actor.id,
            reason=reason.strip(),
        )
    )
    _record_app_audit(
        db,
        tenant_id=tenant_id,
        application_id=app_row.id,
        actor_user_id=actor.id,
        event_type=f"STATUS_{nxt}",
        previous_value={"status": curr},
        new_value={"status": nxt},
        reason=reason.strip() or None,
        ip_address=ip_address,
        request_id=request_id,
    )
    db.commit()
    result = serialize_application(db, app_row, applicant_name)
    evt = _STATUS_TO_EVENT.get(nxt)
    if evt:
        _notif.emit_application_event(
            db,
            settings=get_settings(),
            tenant_id=tenant_id,
            event_type=evt,
            application_id=app_row.id,
            extra_vars={"reason": reason.strip()[:200]} if reason.strip() else None,
            event_key_suffix=f"{curr}-{nxt}",
            request_id=request_id,
        )
    if nxt == "SUBMITTED":
        _notif.emit_application_event(
            db,
            settings=get_settings(),
            tenant_id=tenant_id,
            event_type="APPLICATION_RECEIVED",
            application_id=app_row.id,
            event_key_suffix="recv",
            request_id=request_id,
        )
    return result


def assign_application(
    db: Session,
    *,
    tenant_id: str,
    application_id: str,
    assigned_to_user_id: str,
    reason: str,
    actor: AuthUser,
    ip_address: str | None,
    request_id: str | None,
) -> dict[str, Any]:
    app_row, applicant_name = _get_application_and_applicant(db, tenant_id, application_id)
    # Assignee MUST be an active member of this exact centre.
    member = db.execute(
        select(CentreMember).where(
            CentreMember.tenant_id == tenant_id,
            CentreMember.user_id == assigned_to_user_id,
            CentreMember.status == "active",
        )
    ).scalar_one_or_none()
    if member is None:
        raise AppError(
            "Assignee must be an active member of this centre.",
            status_code=400,
            code="INVALID_ASSIGNEE",
        )

    prev = app_row.assigned_to_user_id
    app_row.assigned_to_user_id = assigned_to_user_id
    db.add(
        ApplicationAssignment(
            tenant_id=tenant_id,
            application_id=app_row.id,
            assigned_to_user_id=assigned_to_user_id,
            previous_user_id=prev,
            assigned_by_user_id=actor.id,
            reason=reason.strip(),
        )
    )
    _record_app_audit(
        db,
        tenant_id=tenant_id,
        application_id=app_row.id,
        actor_user_id=actor.id,
        event_type="APPLICATION_ASSIGNED",
        previous_value={"assigned_to_user_id": prev},
        new_value={"assigned_to_user_id": assigned_to_user_id},
        reason=reason.strip() or None,
        ip_address=ip_address,
        request_id=request_id,
    )
    db.commit()
    result = serialize_application(db, app_row, applicant_name)
    _notif.emit_application_event(
        db,
        settings=get_settings(),
        tenant_id=tenant_id,
        event_type="APPLICATION_ASSIGNED",
        application_id=app_row.id,
        target_user_id=assigned_to_user_id,
        event_key_suffix=assigned_to_user_id,
        request_id=request_id,
    )
    return result


def verify_application_documents(
    db: Session,
    *,
    tenant_id: str,
    application_id: str,
    items: list[dict[str, Any]],
    reason: str,
    actor: AuthUser,
    actor_role: str,
    ip_address: str | None,
    request_id: str | None,
) -> dict[str, Any]:
    app_row, applicant_name = _get_application_and_applicant(db, tenant_id, application_id)
    now = _utcnow()
    for item in items:
        doc = db.execute(
            select(ApplicationDocument).where(
                ApplicationDocument.tenant_id == tenant_id,
                ApplicationDocument.application_id == app_row.id,
                ApplicationDocument.id == item["document_id"],
            )
        ).scalar_one_or_none()
        if doc is None:
            raise NotFoundError("Application document requirement not found.")
        if item["status"] == "REJECTED" and not (item.get("rejection_reason") or "").strip():
            raise AppError(
                "Rejection reason required when rejecting a document.",
                status_code=422,
                code="REASON_REQUIRED",
            )
        prev_st = doc.status
        doc.status = item["status"]
        doc.rejection_reason = (item.get("rejection_reason") or "").strip() or None
        if item["status"] in {"VERIFIED", "REJECTED"}:
            doc.verified_by_user_id = actor.id
            doc.verified_at = now
        _record_app_audit(
            db,
            tenant_id=tenant_id,
            application_id=app_row.id,
            actor_user_id=actor.id,
            event_type="DOCUMENT_STATUS_UPDATED",
            previous_value={"document_id": doc.id, "status": prev_st},
            new_value={"document_id": doc.id, "status": doc.status},
            reason=doc.rejection_reason or reason or None,
            ip_address=ip_address,
            request_id=request_id,
        )

    if app_row.status in {"SUBMITTED", "UNDER_REVIEW", "DOCUMENT_REQUIRED"}:
        curr, nxt = validate_transition(
            current_status=app_row.status,
            target_status="DOCUMENT_VERIFICATION",
            actor_role=actor_role,
            reason=reason,
        )
        app_row.status = nxt
        db.add(
            ApplicationStatusHistory(
                tenant_id=tenant_id,
                application_id=app_row.id,
                from_status=curr,
                to_status=nxt,
                changed_by_user_id=actor.id,
                reason=reason.strip() or "Documents reviewed",
            )
        )
    db.commit()
    result = serialize_application(db, app_row, applicant_name)
    _notif.emit_application_event(
        db,
        settings=get_settings(),
        tenant_id=tenant_id,
        event_type="DOCUMENTS_VERIFIED",
        application_id=app_row.id,
        event_key_suffix=str(len(items)),
        request_id=request_id,
    )
    return result


def list_application_history(
    db: Session, *, tenant_id: str, application_id: str
) -> list[dict[str, Any]]:
    _get_application_and_applicant(db, tenant_id, application_id)
    rows = (
        db.execute(
            select(ApplicationAuditLog)
            .where(
                ApplicationAuditLog.tenant_id == tenant_id,
                ApplicationAuditLog.application_id == application_id,
            )
            .order_by(ApplicationAuditLog.created_at.asc())
        )
        .scalars()
        .all()
    )
    return [
        {
            "id": r.id,
            "event_type": r.event_type,
            "actor_user_id": r.actor_user_id,
            "previous_value": json.loads(r.previous_value_json) if r.previous_value_json else None,
            "new_value": json.loads(r.new_value_json) if r.new_value_json else None,
            "reason": r.reason,
            "created_at": _utc(r.created_at),
        }
        for r in rows
    ]


def add_application_note(
    db: Session,
    *,
    tenant_id: str,
    application_id: str,
    actor: AuthUser,
    visibility: str,
    content: str,
    ip_address: str | None,
    request_id: str | None,
) -> ApplicationNote:
    _get_application_and_applicant(db, tenant_id, application_id)
    note = ApplicationNote(
        tenant_id=tenant_id,
        application_id=application_id,
        author_user_id=actor.id,
        visibility=visibility,
        content=content.strip(),
    )
    db.add(note)
    _record_app_audit(
        db,
        tenant_id=tenant_id,
        application_id=application_id,
        actor_user_id=actor.id,
        event_type="NOTE_ADDED",
        new_value={"visibility": visibility},
        ip_address=ip_address,
        request_id=request_id,
    )
    db.commit()
    return note


def list_application_notes(
    db: Session,
    *,
    tenant_id: str,
    application_id: str,
    actor_role: str,
    visibility_filter: str | None = None,
) -> list[ApplicationNote]:
    _get_application_and_applicant(db, tenant_id, application_id)
    stmt = select(ApplicationNote).where(
        ApplicationNote.tenant_id == tenant_id,
        ApplicationNote.application_id == application_id,
    )
    # Non-processing roles (e.g. ACCOUNTANT) or explicit applicant view NEVER see INTERNAL notes.
    can_view_internal = actor_role in {"CENTRE_OWNER", "CENTRE_MANAGER", "EMPLOYEE"}
    if not can_view_internal or visibility_filter == "APPLICANT":
        stmt = stmt.where(ApplicationNote.visibility == "APPLICANT")
    elif visibility_filter == "INTERNAL":
        stmt = stmt.where(ApplicationNote.visibility == "INTERNAL")
    return list(db.execute(stmt.order_by(ApplicationNote.created_at.asc())).scalars().all())
