"""Phase 10 API endpoints: centre subscriptions, platform admin SaaS billing & support desk."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Header, Request, Response, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.v1.deps import AuthContext, client_ip
from app.api.v1.deps_tenant import (
    TenantContext,
    require_header_tenant,
    require_super_admin_mfa,
)
from app.core.config import Settings
from app.core.database import get_db
from app.core.exceptions import NotFoundError
from app.core.logging import request_id_ctx
from app.models.auth import AuthUser
from app.models.saas_billing import (
    CentreSubscription,
    PlatformAuditLog,
    SubscriptionInvoice,
    SubscriptionPlan,
    SubscriptionUsageCounter,
    SupportTicket,
    SupportTicketMessage,
)
from app.models.tenant import Centre
from app.schemas.common import ApiResponse, ResponseMeta
from app.schemas.saas_billing import (
    CancelSubscriptionRequest,
    PlanChangeRequest,
    PlanCreateRequest,
    PlanUpdateRequest,
    StartTrialRequest,
    SubscriptionCheckoutRequest,
    SupportMessageCreateRequest,
    SupportTicketCreateRequest,
)
from app.services import saas_billing_service as svc

router = APIRouter(tags=["SaaS Billing & Platform"])


def _meta(request: Request) -> ResponseMeta:
    rid = getattr(request.state, "request_id", None) or request_id_ctx.get()
    return ResponseMeta(request_id=rid)


def _req_id(request: Request) -> str:
    return getattr(request.state, "request_id", None) or request_id_ctx.get()


# ==================== Centre Subscription Portal (Owner-Only) ====================
@router.get("/subscriptions/plans", response_model=ApiResponse[list[dict[str, Any]]])
def list_available_plans(
    request: Request,
    db: Session = Depends(get_db),
) -> ApiResponse[list[dict[str, Any]]]:
    rows = (
        db.execute(
            select(SubscriptionPlan)
            .where(SubscriptionPlan.is_active.is_(True))
            .order_by(SubscriptionPlan.monthly_price_inr.asc())
        )
        .scalars()
        .all()
    )
    return ApiResponse(
        success=True, data=[svc.serialize_plan(db, p) for p in rows], meta=_meta(request)
    )


@router.get("/subscriptions/current", response_model=ApiResponse[dict[str, Any] | None])
def get_current_subscription(
    request: Request,
    tctx: TenantContext = Depends(
        require_header_tenant(allowed_roles=("CENTRE_OWNER",), require_active_centre=False)
    ),
    db: Session = Depends(get_db),
) -> ApiResponse[dict[str, Any] | None]:
    sub = svc._get_current_sub(db, tctx.tenant_id)
    return ApiResponse(
        success=True,
        data=svc.serialize_subscription(db, sub) if sub else None,
        meta=_meta(request),
    )


@router.post(
    "/subscriptions/trial",
    status_code=status.HTTP_201_CREATED,
    response_model=ApiResponse[dict[str, Any]],
)
def start_free_trial(
    payload: StartTrialRequest,
    request: Request,
    tctx: TenantContext = Depends(
        require_header_tenant(
            allowed_roles=("CENTRE_OWNER",), require_active_centre=False, enforce_csrf=True
        )
    ),
    db: Session = Depends(get_db),
) -> ApiResponse[dict[str, Any]]:
    sub = svc.start_trial(
        db,
        settings=request.app.state.settings,
        tenant_id=tctx.tenant_id,
        actor_user_id=tctx.auth.user.id,
        plan_code=payload.plan_code,
        billing_cycle=payload.billing_cycle,
        ip_address=client_ip(request),
        request_id=_req_id(request),
    )
    return ApiResponse(success=True, data=svc.serialize_subscription(db, sub), meta=_meta(request))


@router.get("/subscriptions/usage", response_model=ApiResponse[list[dict[str, Any]]])
def get_subscription_usage(
    request: Request,
    tctx: TenantContext = Depends(
        require_header_tenant(allowed_roles=("CENTRE_OWNER",), require_active_centre=False)
    ),
    db: Session = Depends(get_db),
) -> ApiResponse[list[dict[str, Any]]]:
    rows = (
        db.execute(
            select(SubscriptionUsageCounter)
            .where(SubscriptionUsageCounter.tenant_id == tctx.tenant_id)
            .order_by(SubscriptionUsageCounter.period_key.desc())
        )
        .scalars()
        .all()
    )
    return ApiResponse(
        success=True,
        data=[
            {
                "period_key": r.period_key,
                "metric_key": r.metric_key,
                "used_value": int(r.used_value),
            }
            for r in rows
        ],
        meta=_meta(request),
    )


@router.get("/subscriptions/invoices", response_model=ApiResponse[list[dict[str, Any]]])
def list_subscription_invoices(
    request: Request,
    tctx: TenantContext = Depends(
        require_header_tenant(allowed_roles=("CENTRE_OWNER",), require_active_centre=False)
    ),
    db: Session = Depends(get_db),
) -> ApiResponse[list[dict[str, Any]]]:
    rows = (
        db.execute(
            select(SubscriptionInvoice)
            .where(SubscriptionInvoice.tenant_id == tctx.tenant_id)
            .order_by(SubscriptionInvoice.issued_at.desc())
        )
        .scalars()
        .all()
    )
    return ApiResponse(
        success=True,
        data=[
            {
                "id": i.id,
                "invoice_number": i.invoice_number,
                "billing_cycle": i.billing_cycle,
                "subtotal_inr": svc._fmt(i.subtotal_inr),
                "discount_inr": svc._fmt(i.discount_inr),
                "tax_rate_pct": svc._fmt(i.tax_rate_pct),
                "tax_amount_inr": svc._fmt(i.tax_amount_inr),
                "total_amount_inr": svc._fmt(i.total_amount_inr),
                "is_gst_verified_tax_invoice": i.is_gst_verified_tax_invoice,
                "status": i.status,
                "issued_at": i.issued_at.isoformat(),
            }
            for i in rows
        ],
        meta=_meta(request),
    )


@router.get("/subscriptions/invoices/{invoice_id}/pdf")
def download_invoice_pdf(
    invoice_id: str,
    tctx: TenantContext = Depends(
        require_header_tenant(allowed_roles=("CENTRE_OWNER",), require_active_centre=False)
    ),
    db: Session = Depends(get_db),
) -> Response:
    inv = db.execute(
        select(SubscriptionInvoice).where(
            SubscriptionInvoice.tenant_id == tctx.tenant_id,
            SubscriptionInvoice.id == invoice_id,
        )
    ).scalar_one_or_none()
    if inv is None:
        raise NotFoundError("Subscription invoice not found.")
    centre = db.get(Centre, tctx.tenant_id)
    pdf = svc.render_subscription_invoice_pdf(inv, centre)
    return Response(
        content=pdf,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="invoice-{inv.invoice_number}.pdf"'},
    )


@router.post(
    "/subscriptions/checkout",
    status_code=status.HTTP_201_CREATED,
    response_model=ApiResponse[dict[str, Any]],
)
def subscription_checkout(
    payload: SubscriptionCheckoutRequest,
    request: Request,
    response: Response,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    tctx: TenantContext = Depends(
        require_header_tenant(
            allowed_roles=("CENTRE_OWNER",), require_active_centre=False, enforce_csrf=True
        )
    ),
    db: Session = Depends(get_db),
) -> ApiResponse[dict[str, Any]]:
    if payload.discount_inr and payload.discount_inr > 0:
        from app.core.exceptions import AppError

        raise AppError(
            "Client-supplied discounts are not allowed; discounts require server authorization.",
            status_code=403,
            code="CLIENT_DISCOUNT_FORBIDDEN",
        )
    data = svc.create_checkout(
        db,
        settings=request.app.state.settings,
        tenant_id=tctx.tenant_id,
        actor_user_id=tctx.auth.user.id,
        plan_code=payload.plan_code,
        billing_cycle=payload.billing_cycle,
        discount_inr=payload.discount_inr,
        idempotency_key=idempotency_key or payload.idempotency_key,
        ip_address=client_ip(request),
        request_id=_req_id(request),
    )
    if data.get("replayed"):
        response.status_code = status.HTTP_200_OK
    return ApiResponse(success=True, data=data, meta=_meta(request))


@router.post("/subscriptions/upgrade", response_model=ApiResponse[dict[str, Any]])
def upgrade_subscription(
    payload: PlanChangeRequest,
    request: Request,
    tctx: TenantContext = Depends(
        require_header_tenant(
            allowed_roles=("CENTRE_OWNER",), require_active_centre=False, enforce_csrf=True
        )
    ),
    db: Session = Depends(get_db),
) -> ApiResponse[dict[str, Any]]:
    data = svc.change_plan(
        db,
        tenant_id=tctx.tenant_id,
        actor_user_id=tctx.auth.user.id,
        target_plan_code=payload.target_plan_code,
        change_type="UPGRADE",
        confirmed=payload.confirmed,
        paid_invoice_id=payload.paid_invoice_id,
        ip_address=client_ip(request),
        request_id=_req_id(request),
    )
    return ApiResponse(success=True, data=data, meta=_meta(request))


@router.post("/subscriptions/downgrade", response_model=ApiResponse[dict[str, Any]])
def downgrade_subscription(
    payload: PlanChangeRequest,
    request: Request,
    tctx: TenantContext = Depends(
        require_header_tenant(
            allowed_roles=("CENTRE_OWNER",), require_active_centre=False, enforce_csrf=True
        )
    ),
    db: Session = Depends(get_db),
) -> ApiResponse[dict[str, Any]]:
    data = svc.change_plan(
        db,
        tenant_id=tctx.tenant_id,
        actor_user_id=tctx.auth.user.id,
        target_plan_code=payload.target_plan_code,
        change_type="DOWNGRADE",
        confirmed=payload.confirmed,
        ip_address=client_ip(request),
        request_id=_req_id(request),
    )
    return ApiResponse(success=True, data=data, meta=_meta(request))


@router.post("/subscriptions/cancel", response_model=ApiResponse[dict[str, Any]])
def cancel_subscription(
    payload: CancelSubscriptionRequest,
    request: Request,
    tctx: TenantContext = Depends(
        require_header_tenant(
            allowed_roles=("CENTRE_OWNER",), require_active_centre=False, enforce_csrf=True
        )
    ),
    db: Session = Depends(get_db),
) -> ApiResponse[dict[str, Any]]:
    sub = svc.cancel_subscription(
        db,
        tenant_id=tctx.tenant_id,
        actor_user_id=tctx.auth.user.id,
        reason=payload.reason,
        immediate=payload.immediate,
        ip_address=client_ip(request),
        request_id=_req_id(request),
    )
    return ApiResponse(success=True, data=svc.serialize_subscription(db, sub), meta=_meta(request))


@router.post("/subscriptions/webhooks/{provider}")
async def subscription_webhook(
    provider: str,
    request: Request,
    x_webhook_signature: str | None = Header(default=None, alias="X-Webhook-Signature"),
    x_razorpay_signature: str | None = Header(default=None, alias="X-Razorpay-Signature"),
    x_webhook_timestamp: str | None = Header(default=None, alias="X-Webhook-Timestamp"),
    db: Session = Depends(get_db),
) -> ApiResponse[dict[str, Any]]:
    raw = await request.body()
    sig = x_razorpay_signature or x_webhook_signature or ""
    settings: Settings = request.app.state.settings
    result = svc.process_subscription_webhook(
        db,
        settings=settings,
        provider=provider,
        raw_body=raw,
        signature=sig,
        timestamp=x_webhook_timestamp or "",
        ip_address=client_ip(request),
        request_id=_req_id(request),
    )
    return ApiResponse(success=True, data=result, meta=_meta(request))


# ==================== Platform Admin APIs (SUPER_ADMIN + MFA) ====================
@router.get("/platform/centres", response_model=ApiResponse[list[dict[str, Any]]])
def platform_list_centres(
    request: Request,
    _ctx: AuthContext = Depends(require_super_admin_mfa),
    db: Session = Depends(get_db),
) -> ApiResponse[list[dict[str, Any]]]:
    rows = db.execute(select(Centre).order_by(Centre.created_at.desc()).limit(200)).scalars().all()
    return ApiResponse(
        success=True,
        data=[
            {
                "id": c.id,
                "centre_code": c.centre_code,
                "centre_name": c.centre_name,
                "status": c.status,
            }
            for c in rows
        ],
        meta=_meta(request),
    )


@router.get("/platform/subscriptions", response_model=ApiResponse[list[dict[str, Any]]])
def platform_list_subscriptions(
    request: Request,
    _ctx: AuthContext = Depends(require_super_admin_mfa),
    db: Session = Depends(get_db),
) -> ApiResponse[list[dict[str, Any]]]:
    rows = (
        db.execute(
            select(CentreSubscription).order_by(CentreSubscription.created_at.desc()).limit(200)
        )
        .scalars()
        .all()
    )
    return ApiResponse(
        success=True, data=[svc.serialize_subscription(db, s) for s in rows], meta=_meta(request)
    )


@router.get("/platform/revenue", response_model=ApiResponse[dict[str, Any]])
def platform_revenue(
    request: Request,
    _ctx: AuthContext = Depends(require_super_admin_mfa),
    db: Session = Depends(get_db),
) -> ApiResponse[dict[str, Any]]:
    return ApiResponse(success=True, data=svc.compute_platform_revenue(db), meta=_meta(request))


@router.post(
    "/platform/plans",
    status_code=status.HTTP_201_CREATED,
    response_model=ApiResponse[dict[str, Any]],
)
def platform_create_plan(
    payload: PlanCreateRequest,
    request: Request,
    ctx: AuthContext = Depends(require_super_admin_mfa),
    db: Session = Depends(get_db),
) -> ApiResponse[dict[str, Any]]:
    plan = svc.create_plan(
        db,
        actor_user_id=ctx.user.id,
        payload=payload.model_dump(),
        ip_address=client_ip(request),
        request_id=_req_id(request),
    )
    return ApiResponse(success=True, data=svc.serialize_plan(db, plan), meta=_meta(request))


@router.patch("/platform/plans/{plan_id}", response_model=ApiResponse[dict[str, Any]])
def platform_update_plan(
    plan_id: str,
    payload: PlanUpdateRequest,
    request: Request,
    ctx: AuthContext = Depends(require_super_admin_mfa),
    db: Session = Depends(get_db),
) -> ApiResponse[dict[str, Any]]:
    plan = svc.update_plan(
        db,
        actor_user_id=ctx.user.id,
        plan_id=plan_id,
        updates=payload.model_dump(exclude_unset=True),
        ip_address=client_ip(request),
        request_id=_req_id(request),
    )
    return ApiResponse(success=True, data=svc.serialize_plan(db, plan), meta=_meta(request))


@router.get("/platform/usage", response_model=ApiResponse[dict[str, Any]])
def platform_usage(
    request: Request,
    _ctx: AuthContext = Depends(require_super_admin_mfa),
    db: Session = Depends(get_db),
) -> ApiResponse[dict[str, Any]]:
    users_cnt = int(db.execute(select(func.count(AuthUser.id))).scalar_one())
    centres_cnt = int(db.execute(select(func.count(Centre.id))).scalar_one())
    return ApiResponse(
        success=True,
        data={"total_users": users_cnt, "total_centres": centres_cnt},
        meta=_meta(request),
    )


@router.get("/platform/audit-logs", response_model=ApiResponse[list[dict[str, Any]]])
def platform_audit_logs(
    request: Request,
    limit: int = 100,
    _ctx: AuthContext = Depends(require_super_admin_mfa),
    db: Session = Depends(get_db),
) -> ApiResponse[list[dict[str, Any]]]:
    rows = (
        db.execute(
            select(PlatformAuditLog)
            .order_by(PlatformAuditLog.created_at.desc())
            .limit(max(1, min(limit, 200)))
        )
        .scalars()
        .all()
    )
    return ApiResponse(
        success=True,
        data=[
            {
                "id": r.id,
                "tenant_id": r.tenant_id,
                "event_type": r.event_type,
                "resource_type": r.resource_type,
                "resource_id": r.resource_id,
                "created_at": r.created_at.isoformat(),
            }
            for r in rows
        ],
        meta=_meta(request),
    )


# ==================== Support Tickets (Internal Notes Hidden from Centres) ====================
@router.post(
    "/support/tickets",
    status_code=status.HTTP_201_CREATED,
    response_model=ApiResponse[dict[str, Any]],
)
def create_ticket(
    payload: SupportTicketCreateRequest,
    request: Request,
    tctx: TenantContext = Depends(
        require_header_tenant(require_active_centre=False, enforce_csrf=True)
    ),
    db: Session = Depends(get_db),
) -> ApiResponse[dict[str, Any]]:
    t = svc.create_support_ticket(
        db,
        tenant_id=tctx.tenant_id,
        user=tctx.auth.user,
        category=payload.category,
        subject=payload.subject,
        message=payload.message,
        priority=payload.priority,
    )
    return ApiResponse(
        success=True,
        data={"id": t.id, "subject": t.subject, "status": t.status, "priority": t.priority},
        meta=_meta(request),
    )


@router.get("/support/tickets", response_model=ApiResponse[list[dict[str, Any]]])
def list_tickets(
    request: Request,
    tctx: TenantContext = Depends(require_header_tenant(require_active_centre=False)),
    db: Session = Depends(get_db),
) -> ApiResponse[list[dict[str, Any]]]:
    rows = (
        db.execute(
            select(SupportTicket)
            .where(SupportTicket.tenant_id == tctx.tenant_id)
            .order_by(SupportTicket.created_at.desc())
        )
        .scalars()
        .all()
    )
    return ApiResponse(
        success=True,
        data=[
            {"id": t.id, "category": t.category, "subject": t.subject, "status": t.status}
            for t in rows
        ],
        meta=_meta(request),
    )


@router.get("/support/tickets/{ticket_id}", response_model=ApiResponse[dict[str, Any]])
def get_ticket(
    ticket_id: str,
    request: Request,
    tctx: TenantContext = Depends(require_header_tenant(require_active_centre=False)),
    db: Session = Depends(get_db),
) -> ApiResponse[dict[str, Any]]:
    t = db.execute(
        select(SupportTicket).where(
            SupportTicket.tenant_id == tctx.tenant_id, SupportTicket.id == ticket_id
        )
    ).scalar_one_or_none()
    if t is None:
        raise NotFoundError("Support ticket not found.")
    # INTERNAL notes are strictly hidden from centre callers.
    msgs = (
        db.execute(
            select(SupportTicketMessage)
            .where(
                SupportTicketMessage.tenant_id == tctx.tenant_id,
                SupportTicketMessage.ticket_id == t.id,
                SupportTicketMessage.visibility == "PUBLIC",
            )
            .order_by(SupportTicketMessage.created_at.asc())
        )
        .scalars()
        .all()
    )
    return ApiResponse(
        success=True,
        data={
            "id": t.id,
            "subject": t.subject,
            "status": t.status,
            "messages": [{"id": m.id, "body": m.body} for m in msgs],
        },
        meta=_meta(request),
    )


@router.post("/support/tickets/{ticket_id}/messages", response_model=ApiResponse[dict[str, Any]])
def add_ticket_message(
    ticket_id: str,
    payload: SupportMessageCreateRequest,
    request: Request,
    tctx: TenantContext = Depends(
        require_header_tenant(require_active_centre=False, enforce_csrf=True)
    ),
    db: Session = Depends(get_db),
) -> ApiResponse[dict[str, Any]]:
    t = db.execute(
        select(SupportTicket).where(
            SupportTicket.tenant_id == tctx.tenant_id, SupportTicket.id == ticket_id
        )
    ).scalar_one_or_none()
    if t is None:
        raise NotFoundError("Support ticket not found.")
    # Non-platform callers can only post PUBLIC messages.
    msg = SupportTicketMessage(
        tenant_id=tctx.tenant_id,
        ticket_id=t.id,
        author_user_id=tctx.auth.user.id,
        visibility="PUBLIC",
        body=payload.body.strip(),
    )
    db.add(msg)
    db.commit()
    return ApiResponse(
        success=True, data={"id": msg.id, "visibility": "PUBLIC"}, meta=_meta(request)
    )
