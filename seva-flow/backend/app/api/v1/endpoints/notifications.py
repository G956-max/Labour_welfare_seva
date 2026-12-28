"""Phase 7 API endpoints: in-app inbox, preferences, consents, templates, deliveries & webhooks."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from fastapi import APIRouter, Depends, Header, Query, Request, Response, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.v1.deps import client_ip
from app.api.v1.deps_tenant import TenantContext, require_header_tenant, require_tenant
from app.core.config import Settings
from app.core.database import get_db
from app.core.exceptions import AppError, NotFoundError
from app.core.logging import request_id_ctx
from app.models.notifications import (
    NotificationConsent,
    NotificationDelivery,
    NotificationTemplate,
)
from app.models.tenant import Applicant, Application
from app.schemas.common import ApiResponse, ResponseMeta
from app.schemas.notifications import (
    MarkAllReadData,
    NotificationConsentData,
    NotificationConsentRequest,
    NotificationDeliveryData,
    NotificationItemData,
    NotificationPreferencesData,
    NotificationPreferencesUpdateRequest,
    NotificationTemplateCreateRequest,
    NotificationTemplateData,
    NotificationTemplateUpdateRequest,
    NotificationUsageData,
    UnreadCountData,
)
from app.schemas.tenant import PaginatedData
from app.services.finance_service import _application_net_paid, _money
from app.services.notification_service import (
    NotificationPreferenceService,
    NotificationService,
    ensure_notification_quota,
    process_provider_webhook,
    verify_whatsapp_challenge,
)

router = APIRouter(tags=["Notifications & Communication"])
_notif = NotificationService()
_prefs = NotificationPreferenceService()


def _meta(request: Request) -> ResponseMeta:
    rid = getattr(request.state, "request_id", None) or request_id_ctx.get()
    return ResponseMeta(request_id=rid)


def _req_id(request: Request) -> str:
    return getattr(request.state, "request_id", None) or request_id_ctx.get()


def _utc(dt):
    from datetime import UTC

    if dt is None:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


def _tpl_data(t: NotificationTemplate) -> NotificationTemplateData:
    return NotificationTemplateData(
        id=t.id,
        tenant_id=t.tenant_id,
        template_name=t.template_name,
        event_type=t.event_type,
        channel=t.channel,
        language=t.language,
        subject=t.subject,
        body=t.body,
        provider_template_id=t.provider_template_id,
        provider_template_locked=t.provider_template_locked,
        version=t.version,
        is_active=t.is_active,
    )


def _pref_data(p: Any) -> NotificationPreferencesData:
    return NotificationPreferencesData(
        in_app_enabled=p.in_app_enabled,
        email_enabled=p.email_enabled,
        sms_enabled=p.sms_enabled,
        whatsapp_enabled=p.whatsapp_enabled,
        language=p.language,
        category_application=p.category_application,
        category_payment=p.category_payment,
        category_document=p.category_document,
        category_system=p.category_system,
        category_security=p.category_security,
    )


# ==================== In-App Notifications ====================
@router.get("/notifications", response_model=ApiResponse[PaginatedData])
def list_notifications(
    request: Request,
    category: str | None = None,
    unread_only: bool = False,
    limit: int = 25,
    offset: int = 0,
    tctx: TenantContext = Depends(require_header_tenant(require_active_centre=True)),
    db: Session = Depends(get_db),
) -> ApiResponse[PaginatedData]:
    rows, total = _notif.list_user_notifications(
        db,
        tenant_id=tctx.tenant_id,
        user_id=tctx.auth.user.id,
        category=category,
        unread_only=unread_only,
        limit=limit,
        offset=offset,
    )
    items = [
        NotificationItemData(
            id=n.id,
            tenant_id=n.tenant_id,
            category=n.category,
            event_type=n.event_type,
            title=n.title,
            body=n.body,
            language=n.language,
            reference_type=n.reference_type,
            reference_id=n.reference_id,
            is_read=n.is_read,
            read_at=_utc(n.read_at),
            created_at=_utc(n.created_at),
        ).model_dump(mode="json")
        for n in rows
    ]
    return ApiResponse(
        success=True,
        data=PaginatedData(
            items=items, total=total, limit=max(1, min(limit, 100)), offset=max(0, offset)
        ),
        meta=_meta(request),
    )


@router.get("/notifications/unread-count", response_model=ApiResponse[UnreadCountData])
def get_unread_count(
    request: Request,
    tctx: TenantContext = Depends(require_header_tenant(require_active_centre=True)),
    db: Session = Depends(get_db),
) -> ApiResponse[UnreadCountData]:
    cnt = _notif.unread_count(db, tenant_id=tctx.tenant_id, user_id=tctx.auth.user.id)
    return ApiResponse(success=True, data=UnreadCountData(unread_count=cnt), meta=_meta(request))


@router.patch(
    "/notifications/{notification_id}/read", response_model=ApiResponse[NotificationItemData]
)
def mark_notification_read(
    notification_id: str,
    request: Request,
    tctx: TenantContext = Depends(
        require_header_tenant(require_active_centre=True, enforce_csrf=True)
    ),
    db: Session = Depends(get_db),
) -> ApiResponse[NotificationItemData]:
    n = _notif.mark_read(
        db,
        tenant_id=tctx.tenant_id,
        user_id=tctx.auth.user.id,
        notification_id=notification_id,
    )
    return ApiResponse(
        success=True,
        data=NotificationItemData(
            id=n.id,
            tenant_id=n.tenant_id,
            category=n.category,
            event_type=n.event_type,
            title=n.title,
            body=n.body,
            language=n.language,
            reference_type=n.reference_type,
            reference_id=n.reference_id,
            is_read=n.is_read,
            read_at=_utc(n.read_at),
            created_at=_utc(n.created_at),
        ),
        meta=_meta(request),
    )


@router.post("/notifications/mark-all-read", response_model=ApiResponse[MarkAllReadData])
def mark_all_notifications_read(
    request: Request,
    tctx: TenantContext = Depends(
        require_header_tenant(require_active_centre=True, enforce_csrf=True)
    ),
    db: Session = Depends(get_db),
) -> ApiResponse[MarkAllReadData]:
    cnt = _notif.mark_all_read(db, tenant_id=tctx.tenant_id, user_id=tctx.auth.user.id)
    return ApiResponse(success=True, data=MarkAllReadData(marked_count=cnt), meta=_meta(request))


# ==================== User Notification Preferences ====================
@router.get("/notification-preferences", response_model=ApiResponse[NotificationPreferencesData])
def get_preferences(
    request: Request,
    tctx: TenantContext = Depends(require_header_tenant(require_active_centre=True)),
    db: Session = Depends(get_db),
) -> ApiResponse[NotificationPreferencesData]:
    settings: Settings = request.app.state.settings
    pref = _prefs.get_or_create_preferences(
        db,
        tenant_id=tctx.tenant_id,
        user_id=tctx.auth.user.id,
        default_lang=settings.notification_default_language,
    )
    db.commit()
    return ApiResponse(success=True, data=_pref_data(pref), meta=_meta(request))


@router.put("/notification-preferences", response_model=ApiResponse[NotificationPreferencesData])
def update_preferences(
    payload: NotificationPreferencesUpdateRequest,
    request: Request,
    tctx: TenantContext = Depends(
        require_header_tenant(require_active_centre=True, enforce_csrf=True)
    ),
    db: Session = Depends(get_db),
) -> ApiResponse[NotificationPreferencesData]:
    pref = _prefs.update_preferences(
        db,
        tenant_id=tctx.tenant_id,
        user_id=tctx.auth.user.id,
        updates=payload.model_dump(exclude_unset=True),
        ip_address=client_ip(request),
        request_id=_req_id(request),
    )
    return ApiResponse(success=True, data=_pref_data(pref), meta=_meta(request))


# ==================== Customer/User Consent Management ====================
@router.post(
    "/centres/{centre_id}/notification-consents",
    status_code=status.HTTP_200_OK,
    response_model=ApiResponse[NotificationConsentData],
)
def upsert_consent(
    centre_id: str,
    payload: NotificationConsentRequest,
    request: Request,
    tctx: TenantContext = Depends(
        require_tenant(
            allowed_roles=("CENTRE_OWNER", "CENTRE_MANAGER", "EMPLOYEE"),
            require_active_centre=True,
            enforce_csrf=True,
        )
    ),
    db: Session = Depends(get_db),
) -> ApiResponse[NotificationConsentData]:
    _ = centre_id
    c = _prefs.set_consent(
        db,
        tenant_id=tctx.tenant_id,
        subject_type=payload.subject_type,
        subject_id=payload.subject_id,
        channel=payload.channel,
        status=payload.status,
        consent_source=payload.consent_source,
        actor_user_id=tctx.auth.user.id,
        ip_address=client_ip(request),
        request_id=_req_id(request),
    )
    return ApiResponse(
        success=True,
        data=NotificationConsentData(
            id=c.id,
            subject_type=c.subject_type,
            subject_id=c.subject_id,
            channel=c.channel,
            status=c.status,
            consent_source=c.consent_source,
            consent_timestamp=_utc(c.consent_timestamp),
            opt_out_timestamp=_utc(c.opt_out_timestamp),
        ),
        meta=_meta(request),
    )


@router.get(
    "/centres/{centre_id}/notification-consents",
    response_model=ApiResponse[list[NotificationConsentData]],
)
def list_consents(
    centre_id: str,
    request: Request,
    subject_id: str | None = None,
    tctx: TenantContext = Depends(
        require_tenant(
            allowed_roles=("CENTRE_OWNER", "CENTRE_MANAGER", "EMPLOYEE"),
            require_active_centre=True,
        )
    ),
    db: Session = Depends(get_db),
) -> ApiResponse[list[NotificationConsentData]]:
    _ = centre_id
    conds = [NotificationConsent.tenant_id == tctx.tenant_id]
    if subject_id:
        conds.append(NotificationConsent.subject_id == subject_id)
    rows = db.execute(select(NotificationConsent).where(*conds).limit(200)).scalars().all()
    return ApiResponse(
        success=True,
        data=[
            NotificationConsentData(
                id=c.id,
                subject_type=c.subject_type,
                subject_id=c.subject_id,
                channel=c.channel,
                status=c.status,
                consent_source=c.consent_source,
                consent_timestamp=_utc(c.consent_timestamp),
                opt_out_timestamp=_utc(c.opt_out_timestamp),
            )
            for c in rows
        ],
        meta=_meta(request),
    )


# ==================== Tenant-Aware Templates ====================
@router.get(
    "/centres/{centre_id}/notification-templates",
    response_model=ApiResponse[list[NotificationTemplateData]],
)
def list_templates(
    centre_id: str,
    request: Request,
    channel: str | None = None,
    language: str | None = None,
    tctx: TenantContext = Depends(
        require_tenant(
            allowed_roles=("CENTRE_OWNER", "CENTRE_MANAGER", "ACCOUNTANT", "EMPLOYEE"),
            require_active_centre=True,
        )
    ),
    db: Session = Depends(get_db),
) -> ApiResponse[list[NotificationTemplateData]]:
    _ = centre_id
    conds = [
        (NotificationTemplate.tenant_id == tctx.tenant_id)
        | (NotificationTemplate.tenant_id.is_(None))
    ]
    if channel:
        conds.append(NotificationTemplate.channel == channel.upper())
    if language:
        conds.append(NotificationTemplate.language == language.lower())
    rows = (
        db.execute(
            select(NotificationTemplate)
            .where(*conds)
            .order_by(NotificationTemplate.event_type, NotificationTemplate.version.desc())
        )
        .scalars()
        .all()
    )
    return ApiResponse(success=True, data=[_tpl_data(t) for t in rows], meta=_meta(request))


@router.post(
    "/centres/{centre_id}/notification-templates",
    status_code=status.HTTP_201_CREATED,
    response_model=ApiResponse[NotificationTemplateData],
)
def create_template(
    centre_id: str,
    payload: NotificationTemplateCreateRequest,
    request: Request,
    tctx: TenantContext = Depends(
        require_tenant(
            allowed_roles=("CENTRE_OWNER", "CENTRE_MANAGER"),
            require_active_centre=True,
            enforce_csrf=True,
        )
    ),
    db: Session = Depends(get_db),
) -> ApiResponse[NotificationTemplateData]:
    _ = centre_id
    tpl = _notif.create_template(
        db,
        tenant_id=tctx.tenant_id,
        actor_user_id=tctx.auth.user.id,
        template_name=payload.template_name,
        event_type=payload.event_type,
        channel=payload.channel,
        language=payload.language,
        subject=payload.subject,
        body=payload.body,
        provider_template_id=payload.provider_template_id,
        provider_template_locked=payload.provider_template_locked,
        ip_address=client_ip(request),
        request_id=_req_id(request),
    )
    return ApiResponse(success=True, data=_tpl_data(tpl), meta=_meta(request))


@router.patch(
    "/centres/{centre_id}/notification-templates/{template_id}",
    response_model=ApiResponse[NotificationTemplateData],
)
def update_template(
    centre_id: str,
    template_id: str,
    payload: NotificationTemplateUpdateRequest,
    request: Request,
    tctx: TenantContext = Depends(
        require_tenant(
            allowed_roles=("CENTRE_OWNER", "CENTRE_MANAGER"),
            require_active_centre=True,
            enforce_csrf=True,
        )
    ),
    db: Session = Depends(get_db),
) -> ApiResponse[NotificationTemplateData]:
    _ = centre_id
    tpl = _notif.update_template(
        db,
        tenant_id=tctx.tenant_id,
        actor_user_id=tctx.auth.user.id,
        template_id=template_id,
        subject=payload.subject,
        body=payload.body,
        is_active=payload.is_active,
        ip_address=client_ip(request),
        request_id=_req_id(request),
    )
    return ApiResponse(success=True, data=_tpl_data(tpl), meta=_meta(request))


# ==================== Deliveries, Usage & Balance Reminder ====================
@router.get(
    "/centres/{centre_id}/notification-deliveries", response_model=ApiResponse[PaginatedData]
)
def list_deliveries(
    centre_id: str,
    request: Request,
    channel: str | None = None,
    status_filter: str | None = Query(default=None, alias="status"),
    event_type: str | None = None,
    limit: int = 25,
    offset: int = 0,
    tctx: TenantContext = Depends(
        require_tenant(
            allowed_roles=("CENTRE_OWNER", "CENTRE_MANAGER", "ACCOUNTANT"),
            require_active_centre=True,
        )
    ),
    db: Session = Depends(get_db),
) -> ApiResponse[PaginatedData]:
    _ = centre_id
    limit = max(1, min(limit, 100))
    offset = max(0, offset)
    conds = [NotificationDelivery.tenant_id == tctx.tenant_id]
    if channel:
        conds.append(NotificationDelivery.channel == channel.upper())
    if status_filter:
        conds.append(NotificationDelivery.status == status_filter.upper())
    if event_type:
        conds.append(NotificationDelivery.event_type == event_type.upper())
    total = db.execute(select(func.count(NotificationDelivery.id)).where(*conds)).scalar_one()
    rows = (
        db.execute(
            select(NotificationDelivery)
            .where(*conds)
            .order_by(NotificationDelivery.created_at.desc())
            .limit(limit)
            .offset(offset)
        )
        .scalars()
        .all()
    )
    items = [
        NotificationDeliveryData(
            id=d.id,
            job_id=d.job_id,
            event_type=d.event_type,
            channel=d.channel,
            language=d.language,
            provider_name=d.provider_name,
            provider_message_id=d.provider_message_id,
            status=d.status,
            http_status=d.http_status,
            latency_ms=d.latency_ms,
            error_code=d.error_code,
            estimated_cost_inr=f"{Decimal(str(d.estimated_cost_inr)):.4f}",
            sent_at=_utc(d.sent_at),
            delivered_at=_utc(d.delivered_at),
            failed_at=_utc(d.failed_at),
            created_at=_utc(d.created_at),
        ).model_dump(mode="json")
        for d in rows
    ]
    return ApiResponse(
        success=True,
        data=PaginatedData(items=items, total=int(total), limit=limit, offset=offset),
        meta=_meta(request),
    )


@router.get(
    "/centres/{centre_id}/notification-usage", response_model=ApiResponse[NotificationUsageData]
)
def get_notification_usage(
    centre_id: str,
    request: Request,
    tctx: TenantContext = Depends(
        require_tenant(
            allowed_roles=("CENTRE_OWNER", "CENTRE_MANAGER", "ACCOUNTANT"),
            require_active_centre=True,
        )
    ),
    db: Session = Depends(get_db),
) -> ApiResponse[NotificationUsageData]:
    _ = centre_id
    settings: Settings = request.app.state.settings
    quota = ensure_notification_quota(db, tenant_id=tctx.tenant_id, settings=settings)
    db.commit()
    status_rows = db.execute(
        select(NotificationDelivery.status, func.count(NotificationDelivery.id))
        .where(NotificationDelivery.tenant_id == tctx.tenant_id)
        .group_by(NotificationDelivery.status)
    ).all()
    pct = (quota.used_count * 100 // quota.monthly_limit) if quota.monthly_limit > 0 else 100
    return ApiResponse(
        success=True,
        data=NotificationUsageData(
            period=quota.current_period,
            monthly_limit=quota.monthly_limit,
            used_count=quota.used_count,
            remaining_count=max(0, quota.monthly_limit - quota.used_count),
            alert_threshold_pct=quota.alert_threshold_pct,
            alert_active=pct >= quota.alert_threshold_pct,
            channel_counts={
                "IN_APP": quota.in_app_count,
                "EMAIL": quota.email_count,
                "SMS": quota.sms_count,
                "WHATSAPP": quota.whatsapp_count,
            },
            status_counts={st: int(cnt) for st, cnt in status_rows},
            estimated_cost_inr=f"{Decimal(str(quota.estimated_cost_inr)):.4f}",
            cost_note=("Estimated from configured per-message unit costs; not a billing invoice."),
        ),
        meta=_meta(request),
    )


@router.post("/centres/{centre_id}/applications/{application_id}/remind-balance")
def send_balance_reminder(
    centre_id: str,
    application_id: str,
    request: Request,
    tctx: TenantContext = Depends(
        require_tenant(
            allowed_roles=("CENTRE_OWNER", "CENTRE_MANAGER", "ACCOUNTANT"),
            require_active_centre=True,
            enforce_csrf=True,
        )
    ),
    db: Session = Depends(get_db),
) -> ApiResponse[dict[str, Any]]:
    _ = centre_id
    app_row = db.execute(
        select(Application).where(
            Application.tenant_id == tctx.tenant_id, Application.id == application_id
        )
    ).scalar_one_or_none()
    if app_row is None:
        raise NotFoundError("Application not found.")
    expected = _money(Decimal(int(app_row.amount_paise or 0)) / Decimal("100"))
    net_paid = _application_net_paid(db, tenant_id=tctx.tenant_id, application_id=application_id)
    remaining = max(Decimal("0.00"), expected - net_paid)
    if remaining <= Decimal("0.00"):
        raise AppError(
            "No outstanding balance remains on this application.",
            status_code=409,
            code="NO_OUTSTANDING_BALANCE",
        )
    applicant = db.execute(
        select(Applicant).where(
            Applicant.tenant_id == tctx.tenant_id, Applicant.id == app_row.applicant_id
        )
    ).scalar_one_or_none()
    if applicant is None:
        raise NotFoundError("Applicant not found.")
    settings: Settings = request.app.state.settings
    job_ids = _notif.emit_application_event(
        db,
        settings=settings,
        tenant_id=tctx.tenant_id,
        event_type="OUTSTANDING_BALANCE_REMINDER",
        application_id=application_id,
        extra_vars={"remaining_balance_inr": f"{remaining:.2f}"},
        event_key_suffix=f"rem-{remaining:.2f}",
        request_id=_req_id(request),
    )
    return ApiResponse(
        success=True,
        data={"queued_jobs": len(job_ids), "remaining_balance_inr": f"{remaining:.2f}"},
        meta=_meta(request),
    )


# ==================== Provider Delivery Webhooks ====================
@router.get("/notifications/webhooks/whatsapp")
def whatsapp_webhook_verify(
    request: Request,
    hub_mode: str | None = Query(default=None, alias="hub.mode"),
    hub_verify_token: str | None = Query(default=None, alias="hub.verify_token"),
    hub_challenge: str | None = Query(default=None, alias="hub.challenge"),
) -> Response:
    settings: Settings = request.app.state.settings
    challenge = verify_whatsapp_challenge(
        mode=hub_mode,
        verify_token=hub_verify_token,
        challenge=hub_challenge,
        settings=settings,
    )
    return Response(content=challenge, media_type="text/plain")


@router.post("/notifications/webhooks/{provider}")
async def receive_provider_webhook(
    provider: str,
    request: Request,
    x_webhook_signature: str | None = Header(default=None, alias="X-Webhook-Signature"),
    x_hub_signature_256: str | None = Header(default=None, alias="X-Hub-Signature-256"),
    x_webhook_timestamp: str | None = Header(default=None, alias="X-Webhook-Timestamp"),
    db: Session = Depends(get_db),
) -> ApiResponse[dict[str, Any]]:
    raw = await request.body()
    sig = x_hub_signature_256 or x_webhook_signature or ""
    settings: Settings = request.app.state.settings
    result = process_provider_webhook(
        db,
        settings=settings,
        provider=provider,
        raw_body=raw,
        signature=sig,
        timestamp_header=x_webhook_timestamp,
        ip_address=client_ip(request),
        request_id=_req_id(request),
    )
    return ApiResponse(success=True, data=result, meta=_meta(request))
