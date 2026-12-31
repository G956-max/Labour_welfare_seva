"""Phase 10 SaaS plans, subscriptions, invoices, webhooks, metering, revenue & support service.

Strictly isolated from Phase 6 customer payments (`payment_transactions`).
"""

from __future__ import annotations

import hashlib
import hmac
import io
import json
import threading
import uuid
from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.pdfgen import canvas
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.auth_security import mask_ip
from app.core.config import Settings
from app.core.exceptions import AppError, NotFoundError
from app.models.auth import AuthUser
from app.models.saas_billing import (
    CentreSubscription,
    PlanEntitlement,
    PlatformAuditLog,
    SubscriptionHistory,
    SubscriptionInvoice,
    SubscriptionInvoiceSequence,
    SubscriptionPayment,
    SubscriptionPlan,
    SubscriptionPlanChange,
    SubscriptionRefund,
    SubscriptionUsageCounter,
    SubscriptionUsageEvent,
    SubscriptionWebhookEvent,
    SupportTicket,
    SupportTicketMessage,
)
from app.models.tenant import Centre
from app.utils.redaction import redact_value

ZERO = Decimal("0.00")
_SQLITE_SUB_LOCK = threading.Lock()


def _utcnow() -> datetime:
    return datetime.now(tz=UTC)


def _money(val: Any) -> Decimal:
    if val is None:
        return ZERO
    if isinstance(val, bool | float):
        raise ValueError("Float/bool forbidden for monetary arithmetic.")
    return Decimal(str(val)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _fmt(val: Any) -> str:
    return f"{_money(val):.2f}"


def record_platform_audit(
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
        PlatformAuditLog(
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


def _next_invoice_number(db: Session, year: int | None = None) -> str:
    yr = year or _utcnow().year
    if db.get_bind().dialect.name == "postgresql":
        seq = db.execute(
            text(
                "INSERT INTO subscription_invoice_sequences (year, prefix, last_number) "
                "VALUES (:yr, 'SFINV', 1) "
                "ON CONFLICT (year) DO UPDATE "
                "SET last_number = subscription_invoice_sequences.last_number + 1, "
                "    updated_at = NOW() "
                "RETURNING last_number"
            ),
            {"yr": yr},
        ).scalar_one()
        return f"SFINV-{yr}-{int(seq):06d}"

    row = db.get(SubscriptionInvoiceSequence, yr)
    if row is None:
        row = SubscriptionInvoiceSequence(year=yr, prefix="SFINV", last_number=1)
        db.add(row)
        db.flush()
        return f"SFINV-{yr}-{1:06d}"
    row.last_number += 1
    db.flush()
    return f"SFINV-{yr}-{row.last_number:06d}"


# ==================== Plans & Entitlements ====================
def serialize_plan(db: Session, p: SubscriptionPlan) -> dict[str, Any]:
    ents = (
        db.execute(select(PlanEntitlement).where(PlanEntitlement.plan_id == p.id)).scalars().all()
    )
    return {
        "id": p.id,
        "code": p.code,
        "name": p.name,
        "description": p.description,
        "monthly_price_inr": _fmt(p.monthly_price_inr),
        "annual_price_inr": _fmt(p.annual_price_inr),
        "tax_rate_pct": _fmt(p.tax_rate_pct),
        "trial_days": p.trial_days,
        "is_custom_enterprise": p.is_custom_enterprise,
        "is_active": p.is_active,
        "entitlements": [
            {
                "entitlement_key": e.entitlement_key,
                "limit_value_int": e.limit_value_int,
                "feature_enabled": e.feature_enabled,
            }
            for e in ents
        ],
    }


def create_plan(
    db: Session,
    *,
    actor_user_id: str,
    payload: dict[str, Any],
    ip_address: str | None = None,
    request_id: str | None = None,
) -> SubscriptionPlan:
    code = payload["code"].strip().upper()
    if db.execute(
        select(SubscriptionPlan.id).where(SubscriptionPlan.code == code)
    ).scalar_one_or_none():
        raise AppError("Plan code already exists.", status_code=409, code="DUPLICATE_PLAN")
    plan = SubscriptionPlan(
        code=code,
        name=payload["name"].strip(),
        description=(payload.get("description") or "").strip(),
        monthly_price_inr=_money(payload["monthly_price_inr"]),
        annual_price_inr=_money(payload["annual_price_inr"]),
        tax_rate_pct=_money(payload.get("tax_rate_pct", ZERO)),
        trial_days=int(payload.get("trial_days", 14)),
        is_custom_enterprise=bool(payload.get("is_custom_enterprise", False)),
        is_active=True,
    )
    db.add(plan)
    db.flush()
    for ent in payload.get("entitlements", []):
        db.add(
            PlanEntitlement(
                plan_id=plan.id,
                entitlement_key=ent["entitlement_key"].strip(),
                limit_value_int=ent.get("limit_value_int"),
                feature_enabled=bool(ent.get("feature_enabled", True)),
            )
        )
    record_platform_audit(
        db,
        tenant_id=None,
        actor_user_id=actor_user_id,
        event_type="PLAN_CREATED",
        resource_type="subscription_plan",
        resource_id=plan.id,
        ip_address=ip_address,
        request_id=request_id,
        metadata={"code": code},
    )
    db.commit()
    return plan


def update_plan(
    db: Session,
    *,
    actor_user_id: str,
    plan_id: str,
    updates: dict[str, Any],
    ip_address: str | None = None,
    request_id: str | None = None,
) -> SubscriptionPlan:
    plan = db.get(SubscriptionPlan, plan_id)
    if plan is None:
        raise NotFoundError("Subscription plan not found.")
    for k in ("name", "description", "trial_days", "is_active"):
        if k in updates and updates[k] is not None:
            setattr(plan, k, updates[k])
    for k in ("monthly_price_inr", "annual_price_inr", "tax_rate_pct"):
        if k in updates and updates[k] is not None:
            setattr(plan, k, _money(updates[k]))
    if updates.get("entitlements") is not None:
        for ent in updates["entitlements"]:
            key = ent["entitlement_key"].strip()
            existing = db.execute(
                select(PlanEntitlement).where(
                    PlanEntitlement.plan_id == plan.id,
                    PlanEntitlement.entitlement_key == key,
                )
            ).scalar_one_or_none()
            if existing is None:
                db.add(
                    PlanEntitlement(
                        plan_id=plan.id,
                        entitlement_key=key,
                        limit_value_int=ent.get("limit_value_int"),
                        feature_enabled=bool(ent.get("feature_enabled", True)),
                    )
                )
            else:
                existing.limit_value_int = ent.get("limit_value_int")
                existing.feature_enabled = bool(ent.get("feature_enabled", True))
    record_platform_audit(
        db,
        tenant_id=None,
        actor_user_id=actor_user_id,
        event_type="PLAN_UPDATED",
        resource_type="subscription_plan",
        resource_id=plan.id,
        ip_address=ip_address,
        request_id=request_id,
        metadata={"fields": sorted(updates.keys())},
    )
    db.commit()
    return plan


# ==================== Subscription Lifecycle & Invoices ====================
def _get_current_sub(db: Session, tenant_id: str) -> CentreSubscription | None:
    return (
        db.execute(
            select(CentreSubscription).where(
                CentreSubscription.tenant_id == tenant_id,
                CentreSubscription.is_current.is_(True),
            )
        )
        .scalars()
        .first()
    )


def _record_sub_history(
    db: Session,
    *,
    sub: CentreSubscription,
    event_type: str,
    prev_status: str | None,
    new_status: str | None,
    actor_user_id: str | None,
    prev_plan_id: str | None = None,
    new_plan_id: str | None = None,
    reason: str = "",
) -> None:
    db.add(
        SubscriptionHistory(
            tenant_id=sub.tenant_id,
            subscription_id=sub.id,
            event_type=event_type,
            previous_status=prev_status,
            new_status=new_status,
            previous_plan_id=prev_plan_id,
            new_plan_id=new_plan_id,
            actor_user_id=actor_user_id,
            reason=reason[:400],
        )
    )


def serialize_subscription(db: Session, s: CentreSubscription) -> dict[str, Any]:
    plan = db.get(SubscriptionPlan, s.plan_id)
    now = _utcnow()
    # Auto-detect expired trial view safely without deleting any customer data.
    status_view = s.status
    if s.status == "TRIAL" and s.trial_end_at:
        te = s.trial_end_at if s.trial_end_at.tzinfo else s.trial_end_at.replace(tzinfo=UTC)
        if te < now:
            status_view = "EXPIRED"
    return {
        "id": s.id,
        "tenant_id": s.tenant_id,
        "plan_id": s.plan_id,
        "plan_code": plan.code if plan else None,
        "billing_cycle": s.billing_cycle,
        "status": status_view,
        "trial_start_at": s.trial_start_at.isoformat() if s.trial_start_at else None,
        "trial_end_at": s.trial_end_at.isoformat() if s.trial_end_at else None,
        "current_period_start": s.current_period_start.isoformat(),
        "current_period_end": s.current_period_end.isoformat(),
        "next_billing_at": s.next_billing_at.isoformat() if s.next_billing_at else None,
        "pending_downgrade_plan_id": s.pending_downgrade_plan_id,
        "cancel_at_period_end": s.cancel_at_period_end,
        "cancelled_at": s.cancelled_at.isoformat() if s.cancelled_at else None,
    }


def start_trial(
    db: Session,
    *,
    settings: Settings,
    tenant_id: str,
    actor_user_id: str,
    plan_code: str,
    billing_cycle: str = "MONTHLY",
    ip_address: str | None = None,
    request_id: str | None = None,
) -> CentreSubscription:
    prior_trial = db.execute(
        select(CentreSubscription.id).where(
            CentreSubscription.tenant_id == tenant_id,
            CentreSubscription.trial_start_at.is_not(None),
        )
    ).first()
    if prior_trial is not None:
        raise AppError(
            "This centre has already used its free trial.",
            status_code=409,
            code="TRIAL_ALREADY_USED",
        )
    plan = db.execute(
        select(SubscriptionPlan).where(
            SubscriptionPlan.code == plan_code.strip().upper(),
            SubscriptionPlan.is_active.is_(True),
        )
    ).scalar_one_or_none()
    if plan is None:
        raise NotFoundError("Active subscription plan not found.")

    now = _utcnow()
    days = plan.trial_days or settings.subscription_default_trial_days
    sub = CentreSubscription(
        tenant_id=tenant_id,
        plan_id=plan.id,
        billing_cycle=billing_cycle,
        status="TRIAL",
        is_current=True,
        trial_start_at=now,
        trial_end_at=now + timedelta(days=days),
        current_period_start=now,
        current_period_end=now + timedelta(days=days),
        next_billing_at=None,
    )
    db.add(sub)
    db.flush()
    _record_sub_history(
        db,
        sub=sub,
        event_type="TRIAL_STARTED",
        prev_status=None,
        new_status="TRIAL",
        actor_user_id=actor_user_id,
        new_plan_id=plan.id,
    )
    record_platform_audit(
        db,
        tenant_id=tenant_id,
        actor_user_id=actor_user_id,
        event_type="TRIAL_STARTED",
        resource_type="centre_subscription",
        resource_id=sub.id,
        ip_address=ip_address,
        request_id=request_id,
        metadata={"plan": plan.code, "days": days},
    )
    db.commit()
    return sub


def create_checkout(
    db: Session,
    *,
    settings: Settings,
    tenant_id: str,
    actor_user_id: str,
    plan_code: str,
    billing_cycle: str,
    discount_inr: Decimal = ZERO,
    idempotency_key: str | None = None,
    ip_address: str | None = None,
    request_id: str | None = None,
) -> dict[str, Any]:
    """Create PENDING invoice + payment order from DB plan prices (never trusts client amounts)."""
    clean_idem = (idempotency_key or "").strip()[:100] or None
    use_lock = db.get_bind().dialect.name == "sqlite"
    if use_lock:
        _SQLITE_SUB_LOCK.acquire()
    try:
        if clean_idem:
            dup_inv = db.execute(
                select(SubscriptionInvoice).where(
                    SubscriptionInvoice.tenant_id == tenant_id,
                    SubscriptionInvoice.idempotency_key == clean_idem,
                )
            ).scalar_one_or_none()
            if dup_inv is not None:
                dup_pay = (
                    db.execute(
                        select(SubscriptionPayment).where(
                            SubscriptionPayment.tenant_id == tenant_id,
                            SubscriptionPayment.invoice_id == dup_inv.id,
                        )
                    )
                    .scalars()
                    .first()
                )
                return {
                    "invoice_id": dup_inv.id,
                    "invoice_number": dup_inv.invoice_number,
                    "total_amount_inr": _fmt(dup_inv.total_amount_inr),
                    "tax_amount_inr": _fmt(dup_inv.tax_amount_inr),
                    "payment_id": dup_pay.id if dup_pay else None,
                    "payment_status": dup_pay.status if dup_pay else "PENDING",
                    "replayed": True,
                    "gateway_configured": settings.subscription_gateway_provider != "none",
                }

        plan = db.execute(
            select(SubscriptionPlan).where(
                SubscriptionPlan.code == plan_code.strip().upper(),
                SubscriptionPlan.is_active.is_(True),
            )
        ).scalar_one_or_none()
        if plan is None:
            raise NotFoundError("Subscription plan not found.")

        subtotal = _money(
            plan.annual_price_inr if billing_cycle == "YEARLY" else plan.monthly_price_inr
        )
        disc = min(subtotal, _money(discount_inr))
        taxable = subtotal - disc
        tax_pct = _money(plan.tax_rate_pct)
        tax_amt = _money((taxable * tax_pct) / Decimal("100"))
        total = taxable + tax_amt

        now = _utcnow()
        sub = _get_current_sub(db, tenant_id)
        if sub is None:
            sub = CentreSubscription(
                tenant_id=tenant_id,
                plan_id=plan.id,
                billing_cycle=billing_cycle,
                status="PAYMENT_PENDING",
                is_current=True,
                current_period_start=now,
                current_period_end=now + timedelta(days=365 if billing_cycle == "YEARLY" else 30),
            )
            db.add(sub)
            db.flush()

        inv_no = _next_invoice_number(db)
        inv = SubscriptionInvoice(
            tenant_id=tenant_id,
            subscription_id=sub.id,
            invoice_number=inv_no,
            billing_cycle=billing_cycle,
            subtotal_inr=subtotal,
            discount_inr=disc,
            taxable_amount_inr=taxable,
            tax_rate_pct=tax_pct,
            tax_amount_inr=tax_amt,
            total_amount_inr=total,
            currency="INR",
            is_gst_verified_tax_invoice=settings.subscription_gst_verified_billing,
            status="PENDING",
            idempotency_key=clean_idem,
            issued_at=now,
            due_at=now + timedelta(days=7),
        )
        db.add(inv)
        db.flush()

        pay = SubscriptionPayment(
            tenant_id=tenant_id,
            invoice_id=inv.id,
            payment_reference=f"SUBPAY-{uuid.uuid4().hex[:10].upper()}",
            provider=(
                settings.subscription_gateway_provider.upper()
                if settings.subscription_gateway_provider != "none"
                else "UNCONFIGURED"
            ),
            provider_order_id=f"ord_{uuid.uuid4().hex[:14]}",
            amount_inr=total,
            currency="INR",
            status="CREATED",
            signature_verified=False,
            idempotency_key=clean_idem,
        )
        db.add(pay)
        db.flush()
        record_platform_audit(
            db,
            tenant_id=tenant_id,
            actor_user_id=actor_user_id,
            event_type="SUBSCRIPTION_CHECKOUT_CREATED",
            resource_type="subscription_invoice",
            resource_id=inv.id,
            ip_address=ip_address,
            request_id=request_id,
            metadata={"plan": plan.code, "invoice_number": inv_no},
        )
        db.commit()
    finally:
        if use_lock:
            _SQLITE_SUB_LOCK.release()

    return {
        "invoice_id": inv.id,
        "invoice_number": inv.invoice_number,
        "subtotal_inr": _fmt(inv.subtotal_inr),
        "discount_inr": _fmt(inv.discount_inr),
        "tax_rate_pct": _fmt(inv.tax_rate_pct),
        "tax_amount_inr": _fmt(inv.tax_amount_inr),
        "total_amount_inr": _fmt(inv.total_amount_inr),
        "is_gst_verified_tax_invoice": inv.is_gst_verified_tax_invoice,
        "payment_id": pay.id,
        "payment_reference": pay.payment_reference,
        "payment_status": pay.status,
        "provider_order_id": pay.provider_order_id,
        "gateway_configured": settings.subscription_gateway_provider != "none",
        "replayed": False,
    }


def process_subscription_webhook(
    db: Session,
    *,
    settings: Settings,
    provider: str,
    raw_body: bytes,
    signature: str,
    timestamp: str = "",
    ip_address: str | None = None,
    request_id: str | None = None,
) -> dict[str, Any]:
    """Verify HMAC signature, dedup, lock, and activate ONLY on verified payment."""
    import base64

    clean = (provider or "").strip().lower()
    secret = {
        "razorpay": settings.subscription_razorpay_webhook_secret.strip(),
        "cashfree": settings.subscription_cashfree_webhook_secret.strip(),
    }.get(clean, "")
    if not secret:
        raise AppError(
            "Subscription webhook secret is not configured.",
            status_code=503,
            code="GATEWAY_NOT_CONFIGURED",
        )
    sig_ok = False
    if clean == "cashfree" and timestamp:
        signed = timestamp.encode("utf-8") + raw_body
        expected_b64 = base64.b64encode(
            hmac.new(secret.encode("utf-8"), signed, hashlib.sha256).digest()
        ).decode("ascii")
        sig_ok = bool(signature) and hmac.compare_digest(expected_b64, signature.strip())
    if not sig_ok:
        expected = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
        sig_ok = bool(signature) and hmac.compare_digest(expected, signature.strip())
    if not sig_ok:
        record_platform_audit(
            db,
            tenant_id=None,
            actor_user_id=None,
            event_type="SUB_WEBHOOK_INVALID_SIG",
            resource_type="subscription_webhook",
            resource_id=clean,
            ip_address=ip_address,
            request_id=request_id,
        )
        db.commit()
        raise AppError("Invalid webhook signature.", status_code=401, code="INVALID_SIGNATURE")

    try:
        payload = json.loads(raw_body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise AppError("Malformed webhook JSON.", status_code=400, code="BAD_WEBHOOK_JSON") from exc
    if not isinstance(payload, dict):
        raise AppError("Malformed webhook payload.", status_code=400, code="BAD_WEBHOOK_JSON")
    sha = hashlib.sha256(raw_body).hexdigest()
    evt_id = str(payload.get("event_id") or sha)[:160]
    existing = db.execute(
        select(SubscriptionWebhookEvent).where(
            SubscriptionWebhookEvent.provider == clean.upper(),
            SubscriptionWebhookEvent.provider_event_id == evt_id,
        )
    ).scalar_one_or_none()
    if existing is not None:
        return {"duplicate": True, "outcome": "IGNORED_DUPLICATE"}

    wh = SubscriptionWebhookEvent(
        provider=clean.upper(),
        provider_event_id=evt_id,
        signature_valid=True,
        processed=False,
        outcome="RECEIVED",
        payload_sha256=sha,
    )
    db.add(wh)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        return {"duplicate": True, "outcome": "IGNORED_DUPLICATE"}

    # Support both SevaFlow normalized payload and official Razorpay payment.entity payload.
    rzp_entity = (
        payload.get("payload", {}).get("payment", {}).get("entity")
        if isinstance(payload.get("payload"), dict)
        else None
    )
    if isinstance(rzp_entity, dict):
        order_id = str(rzp_entity.get("order_id") or "").strip()
        event_status = "PAID" if rzp_entity.get("status") == "captured" else "FAILED"
        claimed_amt = _money(Decimal(int(rzp_entity.get("amount") or 0)) / Decimal("100"))
        provider_pay_id = str(rzp_entity.get("id") or "")[:120] or None
    else:
        order_id = str(payload.get("provider_order_id") or "").strip()
        event_status = str(payload.get("status") or "").strip().upper()
        claimed_amt = _money(payload.get("amount_inr", ZERO))
        provider_pay_id = str(payload.get("provider_payment_id") or "")[:120] or None

    pay_stmt = select(SubscriptionPayment).where(SubscriptionPayment.provider_order_id == order_id)
    if db.get_bind().dialect.name == "postgresql":
        pay_stmt = pay_stmt.with_for_update()
    pay = db.execute(pay_stmt).scalar_one_or_none()
    if pay is None:
        wh.processed = True
        wh.outcome = "ORDER_NOT_FOUND"
        db.commit()
        return {"duplicate": False, "outcome": "ORDER_NOT_FOUND"}
    if pay.status == "VERIFIED_SUCCESS" and pay.signature_verified:
        wh.processed = True
        wh.outcome = "ALREADY_PROCESSED"
        db.commit()
        return {"duplicate": True, "outcome": "ALREADY_PROCESSED"}

    now = _utcnow()
    inv = db.get(SubscriptionInvoice, pay.invoice_id)
    if event_status == "PAID":
        if claimed_amt != _money(pay.amount_inr):
            wh.processed = True
            wh.outcome = "AMOUNT_MISMATCH"
            db.commit()
            raise AppError("Payment amount mismatch.", status_code=409, code="AMOUNT_MISMATCH")
        pay.status = "VERIFIED_SUCCESS"
        pay.signature_verified = True
        pay.provider_payment_id = provider_pay_id
        pay.verified_at = now
        if inv is not None:
            inv.status = "PAID"
            inv.paid_at = now
            sub = db.get(CentreSubscription, inv.subscription_id)
            if sub is not None:
                prev_st = sub.status
                sub.status = "ACTIVE"
                days = 365 if inv.billing_cycle == "YEARLY" else 30
                sub.current_period_start = now
                sub.current_period_end = now + timedelta(days=days)
                sub.next_billing_at = now + timedelta(days=days)
                _record_sub_history(
                    db,
                    sub=sub,
                    event_type="SUBSCRIPTION_ACTIVATED",
                    prev_status=prev_st,
                    new_status="ACTIVE",
                    actor_user_id=None,
                    new_plan_id=sub.plan_id,
                    reason=f"Verified webhook {clean}",
                )
        wh.outcome = "ACTIVATED"
    else:
        pay.status = "FAILED"
        if inv is not None:
            inv.status = "FAILED"
            sub = db.get(CentreSubscription, inv.subscription_id)
            if sub is not None and sub.status != "ACTIVE":
                sub.status = "PAST_DUE"
        wh.outcome = "PAYMENT_FAILED"

    wh.processed = True
    db.commit()
    return {"duplicate": False, "outcome": wh.outcome}


def change_plan(
    db: Session,
    *,
    tenant_id: str,
    actor_user_id: str,
    target_plan_code: str,
    change_type: str,
    confirmed: bool,
    paid_invoice_id: str | None = None,
    ip_address: str | None = None,
    request_id: str | None = None,
) -> dict[str, Any]:
    if not confirmed:
        raise AppError(
            "Plan change requires explicit confirmation=true.",
            status_code=422,
            code="CONFIRMATION_REQUIRED",
        )
    sub = _get_current_sub(db, tenant_id)
    if sub is None:
        raise NotFoundError("No active subscription found.")
    curr_plan = db.get(SubscriptionPlan, sub.plan_id)
    target = db.execute(
        select(SubscriptionPlan).where(
            SubscriptionPlan.code == target_plan_code.strip().upper(),
            SubscriptionPlan.is_active.is_(True),
        )
    ).scalar_one_or_none()
    if target is None or curr_plan is None:
        raise NotFoundError("Target plan not found.")

    curr_p = _money(
        curr_plan.annual_price_inr if sub.billing_cycle == "YEARLY" else curr_plan.monthly_price_inr
    )
    new_p = _money(
        target.annual_price_inr if sub.billing_cycle == "YEARLY" else target.monthly_price_inr
    )
    diff = new_p - curr_p
    tax = _money((max(ZERO, diff) * _money(target.tax_rate_pct)) / Decimal("100"))
    prev_plan_id = sub.plan_id
    if change_type == "UPGRADE":
        # Prevent unpaid immediate upgrades to higher-priced plans!
        if diff > ZERO:
            if not paid_invoice_id:
                raise AppError(
                    "Paid upgrade requires a verified paid invoice (complete checkout first).",
                    status_code=402,
                    code="PAYMENT_REQUIRED",
                )
            paid_inv = db.execute(
                select(SubscriptionInvoice).where(
                    SubscriptionInvoice.id == paid_invoice_id,
                    SubscriptionInvoice.tenant_id == tenant_id,
                    SubscriptionInvoice.status == "PAID",
                )
            ).scalar_one_or_none()
            if paid_inv is None or _money(paid_inv.subtotal_inr) < new_p:
                raise AppError(
                    "Verified paid invoice for the target plan is required before upgrading.",
                    status_code=402,
                    code="PAYMENT_REQUIRED",
                )
            verified_pay = db.execute(
                select(SubscriptionPayment.id).where(
                    SubscriptionPayment.tenant_id == tenant_id,
                    SubscriptionPayment.invoice_id == paid_inv.id,
                    SubscriptionPayment.status == "VERIFIED_SUCCESS",
                    SubscriptionPayment.signature_verified.is_(True),
                )
            ).first()
            if verified_pay is None:
                raise AppError(
                    "Invoice payment has not been verified by the payment gateway.",
                    status_code=402,
                    code="PAYMENT_REQUIRED",
                )
        sub.plan_id = target.id
        sub.pending_downgrade_plan_id = None
        mode = "IMMEDIATE"
    else:
        sub.pending_downgrade_plan_id = target.id
        mode = "NEXT_CYCLE"

    db.add(
        SubscriptionPlanChange(
            tenant_id=tenant_id,
            subscription_id=sub.id,
            from_plan_id=prev_plan_id,
            to_plan_id=target.id,
            change_type=change_type,
            price_difference_inr=diff,
            tax_amount_inr=tax,
            effective_mode=mode,
            confirmed_by=actor_user_id,
        )
    )
    _record_sub_history(
        db,
        sub=sub,
        event_type=f"PLAN_{change_type}",
        prev_status=sub.status,
        new_status=sub.status,
        actor_user_id=actor_user_id,
        prev_plan_id=prev_plan_id,
        new_plan_id=target.id,
    )
    record_platform_audit(
        db,
        tenant_id=tenant_id,
        actor_user_id=actor_user_id,
        event_type=f"PLAN_{change_type}",
        resource_type="centre_subscription",
        resource_id=sub.id,
        ip_address=ip_address,
        request_id=request_id,
        metadata={"to_plan": target.code, "mode": mode},
    )
    db.commit()
    return {
        "subscription_id": sub.id,
        "change_type": change_type,
        "effective_mode": mode,
        "price_difference_inr": _fmt(diff),
        "tax_amount_inr": _fmt(tax),
        "data_deleted": False,
    }


def cancel_subscription(
    db: Session,
    *,
    tenant_id: str,
    actor_user_id: str,
    reason: str,
    immediate: bool,
    ip_address: str | None = None,
    request_id: str | None = None,
) -> CentreSubscription:
    sub = _get_current_sub(db, tenant_id)
    if sub is None:
        raise NotFoundError("No active subscription found.")
    prev = sub.status
    now = _utcnow()
    sub.cancellation_reason = reason.strip()[:400] or None
    if immediate:
        sub.status = "CANCELLED"
        sub.cancelled_at = now
    else:
        sub.cancel_at_period_end = True
    _record_sub_history(
        db,
        sub=sub,
        event_type="SUBSCRIPTION_CANCELLED",
        prev_status=prev,
        new_status=sub.status,
        actor_user_id=actor_user_id,
        reason=reason,
    )
    record_platform_audit(
        db,
        tenant_id=tenant_id,
        actor_user_id=actor_user_id,
        event_type="SUBSCRIPTION_CANCELLED",
        resource_type="centre_subscription",
        resource_id=sub.id,
        ip_address=ip_address,
        request_id=request_id,
        metadata={"immediate": immediate},
    )
    db.commit()
    return sub


# ==================== Usage Metering & Hard Quota Enforcement ====================
def record_usage_and_enforce(
    db: Session,
    *,
    tenant_id: str,
    metric_key: str,
    quantity: int,
    idempotency_key: str,
    enforce_limit: bool = True,
) -> tuple[bool, int, int | None]:
    """Idempotent usage metering + transactional entitlement quota check."""
    if quantity <= 0:
        raise AppError("Usage quantity must be positive.", status_code=422)
    period = _utcnow().strftime("%Y-%m")
    use_lock = db.get_bind().dialect.name == "sqlite"
    if use_lock:
        _SQLITE_SUB_LOCK.acquire()
    try:
        dup = db.execute(
            select(SubscriptionUsageEvent.id).where(
                SubscriptionUsageEvent.tenant_id == tenant_id,
                SubscriptionUsageEvent.idempotency_key == idempotency_key,
            )
        ).scalar_one_or_none()
        counter = db.get(SubscriptionUsageCounter, (tenant_id, period, metric_key))
        curr_used = int(counter.used_value) if counter else 0
        if dup is not None:
            return True, curr_used, None

        limit_val: int | None = None
        sub = _get_current_sub(db, tenant_id)
        if sub is not None:
            now_utc = _utcnow()
            trial_expired = (
                sub.status == "TRIAL"
                and sub.trial_end_at is not None
                and (
                    sub.trial_end_at
                    if sub.trial_end_at.tzinfo
                    else sub.trial_end_at.replace(tzinfo=UTC)
                )
                < now_utc
            )
            if enforce_limit and (
                sub.status in {"EXPIRED", "CANCELLED", "SUSPENDED"} or trial_expired
            ):
                return False, curr_used, 0
            ent = db.execute(
                select(PlanEntitlement).where(
                    PlanEntitlement.plan_id == sub.plan_id,
                    PlanEntitlement.entitlement_key == metric_key,
                )
            ).scalar_one_or_none()
            if ent is not None and ent.limit_value_int is not None:
                limit_val = int(ent.limit_value_int)

        if enforce_limit and limit_val is not None and curr_used + quantity > limit_val:
            return False, curr_used, limit_val

        db.add(
            SubscriptionUsageEvent(
                tenant_id=tenant_id,
                metric_key=metric_key,
                period_key=period,
                quantity=quantity,
                idempotency_key=idempotency_key,
            )
        )
        if counter is None:
            counter = SubscriptionUsageCounter(
                tenant_id=tenant_id, period_key=period, metric_key=metric_key, used_value=quantity
            )
            db.add(counter)
        else:
            counter.used_value = curr_used + quantity
        db.commit()
        return True, int(counter.used_value), limit_val
    except IntegrityError:
        db.rollback()
        return True, 0, None
    finally:
        if use_lock:
            _SQLITE_SUB_LOCK.release()


# ==================== Subscription Invoice PDF ====================
def render_subscription_invoice_pdf(inv: SubscriptionInvoice, centre: Centre) -> bytes:
    from app.services.pdf_fonts import get_pdf_fonts

    reg_font, bold_font, ital_font, _ = get_pdf_fonts()
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    _, height = A4
    y = height - 22 * mm
    c.setFont(bold_font, 16)
    c.setFillColor(colors.HexColor("#0f2b5b"))
    heading = (
        "SevaFlow Tax Invoice"
        if inv.is_gst_verified_tax_invoice
        else "SevaFlow Subscription Invoice (Proforma / Non-GST-Verified)"
    )
    c.drawString(20 * mm, y, heading)
    y -= 8 * mm
    c.setFont(reg_font, 10)
    c.setFillColor(colors.black)
    lines = [
        f"Invoice Number: {inv.invoice_number}",
        f"Centre: {centre.centre_name} ({centre.centre_code})",
        f"Billing Cycle: {inv.billing_cycle} | Status: {inv.status}",
        f"Subtotal (INR): Rs. {_fmt(inv.subtotal_inr)}",
        f"Discount (INR): Rs. {_fmt(inv.discount_inr)}",
        f"Taxable Amount (INR): Rs. {_fmt(inv.taxable_amount_inr)}",
        f"Tax ({_fmt(inv.tax_rate_pct)}%): Rs. {_fmt(inv.tax_amount_inr)}",
        f"Total (INR): Rs. {_fmt(inv.total_amount_inr)}",
    ]
    for line in lines:
        c.drawString(20 * mm, y, line)
        y -= 7 * mm
    y -= 8 * mm
    c.setFont(ital_font, 8)
    c.setFillColor(colors.HexColor("#64748b"))
    c.drawString(
        20 * mm,
        y,
        "Note: Tax treatment must be verified by a qualified tax professional before GST filing.",
    )
    c.showPage()
    c.save()
    return buf.getvalue()


# ==================== Platform SaaS Revenue Analytics ====================
def compute_platform_revenue(db: Session) -> dict[str, Any]:
    """Strictly aggregates Phase 10 subscription revenue (ZERO Phase 6 customer payments)."""
    total_centres = int(db.execute(select(func.count(Centre.id))).scalar_one())
    sub_rows = db.execute(
        select(CentreSubscription.status, func.count(CentreSubscription.id))
        .where(CentreSubscription.is_current.is_(True))
        .group_by(CentreSubscription.status)
    ).all()
    by_st = {str(s): int(c) for s, c in sub_rows}

    active_subs = db.execute(
        select(
            CentreSubscription.billing_cycle,
            SubscriptionPlan.monthly_price_inr,
            SubscriptionPlan.annual_price_inr,
        )
        .join(SubscriptionPlan, SubscriptionPlan.id == CentreSubscription.plan_id)
        .where(
            CentreSubscription.is_current.is_(True),
            CentreSubscription.status == "ACTIVE",
        )
    ).all()
    mrr = ZERO
    for cycle, mp, ap in active_subs:
        if cycle == "YEARLY":
            mrr += _money(ap) / Decimal("12")
        else:
            mrr += _money(mp)
    mrr = _money(mrr)
    arr = _money(mrr * Decimal("12"))

    collected = _money(
        db.execute(
            select(func.coalesce(func.sum(SubscriptionPayment.amount_inr), 0)).where(
                SubscriptionPayment.status == "VERIFIED_SUCCESS",
                SubscriptionPayment.signature_verified.is_(True),
            )
        ).scalar_one()
    )
    refunded = _money(
        db.execute(
            select(func.coalesce(func.sum(SubscriptionRefund.amount_inr), 0)).where(
                SubscriptionRefund.status == "COMPLETED"
            )
        ).scalar_one()
    )
    failed_count = int(
        db.execute(
            select(func.count(SubscriptionPayment.id)).where(SubscriptionPayment.status == "FAILED")
        ).scalar_one()
    )
    plan_dist_rows = db.execute(
        select(SubscriptionPlan.code, func.count(CentreSubscription.id))
        .join(CentreSubscription, CentreSubscription.plan_id == SubscriptionPlan.id)
        .where(CentreSubscription.is_current.is_(True))
        .group_by(SubscriptionPlan.code)
    ).all()
    total_trials_ever = int(
        db.execute(
            select(func.count(CentreSubscription.id)).where(
                CentreSubscription.trial_start_at.is_not(None)
            )
        ).scalar_one()
    )
    converted = int(
        db.execute(
            select(func.count(CentreSubscription.id)).where(
                CentreSubscription.trial_start_at.is_not(None),
                CentreSubscription.status == "ACTIVE",
            )
        ).scalar_one()
    )
    return {
        "total_centres": total_centres,
        "active_paying_centres": by_st.get("ACTIVE", 0),
        "trial_centres": by_st.get("TRIAL", 0),
        "expired_subscriptions": by_st.get("EXPIRED", 0),
        "cancelled_subscriptions": by_st.get("CANCELLED", 0),
        "mrr_inr": _fmt(mrr),
        "arr_inr": _fmt(arr),
        "verified_collected_cash_inr": _fmt(collected),
        "refunds_inr": _fmt(refunded),
        "net_collected_cash_inr": _fmt(collected - refunded),
        "failed_payments_count": failed_count,
        "trial_conversion_rate_pct": (
            round(converted * 100.0 / total_trials_ever, 2) if total_trials_ever else 0.0
        ),
        "plan_distribution": {str(code): int(cnt) for code, cnt in plan_dist_rows},
        "disclaimer": (
            "Operational SaaS billing metrics strictly excluding centre customer payments; "
            "not audited revenue."
        ),
    }


# ==================== Support Desk ====================
def create_support_ticket(
    db: Session,
    *,
    tenant_id: str,
    user: AuthUser,
    category: str,
    subject: str,
    message: str,
    priority: str,
) -> SupportTicket:
    t = SupportTicket(
        tenant_id=tenant_id,
        created_by=user.id,
        category=category.strip(),
        subject=subject.strip(),
        priority=priority,
        status="OPEN",
    )
    db.add(t)
    db.flush()
    db.add(
        SupportTicketMessage(
            tenant_id=tenant_id,
            ticket_id=t.id,
            author_user_id=user.id,
            visibility="PUBLIC",
            body=message.strip(),
        )
    )
    db.commit()
    return t
