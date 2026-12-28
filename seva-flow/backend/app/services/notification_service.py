"""Phase 7 centralized NotificationService, Dispatcher, Preferences, Queue & DeliveryTracker."""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import threading
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.auth_security import mask_ip
from app.core.config import Settings
from app.core.database import DatabaseManager
from app.core.exceptions import AppError, NotFoundError
from app.core.tenancy import run_in_tenant_context
from app.models.auth import AuthUser
from app.models.finance import PaymentReceipt, PaymentTransaction, RefundTransaction
from app.models.notifications import (
    CentreNotificationQuota,
    Notification,
    NotificationAuditLog,
    NotificationConsent,
    NotificationDelivery,
    NotificationJob,
    NotificationPreference,
    NotificationTemplate,
    NotificationWebhookEvent,
)
from app.models.tenant import Applicant, Application, Centre, CentreMember
from app.services.notification_providers import (
    get_channel_provider,
    verify_provider_webhook_signature,
)
from app.services.notification_templates import (
    ALLOWED_TEMPLATE_VARS,
    NotificationTemplateService,
    validate_template_content,
)
from app.utils.redaction import redact_value, scrub_text

logger = logging.getLogger(__name__)
_SQLITE_NOTIF_LOCK = threading.Lock()
_ZERO_COST = Decimal("0.0000")

EVENT_CATEGORY: dict[str, str] = {
    "APPLICATION_CREATED": "APPLICATION",
    "APPLICATION_SUBMITTED": "APPLICATION",
    "APPLICATION_RECEIVED": "APPLICATION",
    "APPLICATION_ASSIGNED": "APPLICATION",
    "APPLICATION_UNDER_REVIEW": "APPLICATION",
    "DOCUMENTS_REQUESTED": "DOCUMENT",
    "DOCUMENT_UPLOADED": "DOCUMENT",
    "DOCUMENTS_VERIFIED": "DOCUMENT",
    "APPLICATION_APPROVED": "APPLICATION",
    "APPLICATION_REJECTED": "APPLICATION",
    "APPLICATION_COMPLETED": "APPLICATION",
    "APPLICATION_CANCELLED": "APPLICATION",
    "PAYMENT_RECEIVED": "PAYMENT",
    "PARTIAL_PAYMENT_RECEIVED": "PAYMENT",
    "PAYMENT_FAILED": "PAYMENT",
    "OUTSTANDING_BALANCE_REMINDER": "PAYMENT",
    "RECEIPT_GENERATED": "PAYMENT",
    "REFUND_INITIATED": "PAYMENT",
    "REFUND_COMPLETED": "PAYMENT",
    "WELCOME": "SYSTEM",
    "EMPLOYEE_INVITED": "SYSTEM",
    "EMPLOYEE_INVITATION_ACCEPTED": "SYSTEM",
    "LEAVE_REQUEST_SUBMITTED": "SYSTEM",
    "LEAVE_APPROVED": "SYSTEM",
    "LEAVE_REJECTED": "SYSTEM",
    "ATTENDANCE_CORRECTED": "SYSTEM",
    "PAYROLL_GENERATED": "PAYMENT",
    "PAYROLL_APPROVED": "PAYMENT",
    "SALARY_PAYMENT_RECORDED": "PAYMENT",
    "SHIFT_CHANGED": "SYSTEM",
}


def _utcnow() -> datetime:
    return datetime.now(tz=UTC)


def _utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


def _current_period() -> str:
    return _utcnow().strftime("%Y-%m")


def _mask_destination(channel: str, value: str | None) -> str:
    raw = (value or "").strip()
    if not raw:
        return ""
    if channel == "EMAIL" and "@" in raw:
        local, dom = raw.split("@", 1)
        return f"{local[:1]}***@{dom}"
    if len(raw) >= 4:
        return f"***{raw[-4:]}"
    return "***"


def _unit_cost(channel: str, settings: Settings) -> Decimal:
    raw = {
        "EMAIL": settings.email_unit_cost_inr,
        "SMS": settings.sms_unit_cost_inr,
        "WHATSAPP": settings.whatsapp_unit_cost_inr,
    }.get(channel.upper(), "0.0000")
    try:
        val = Decimal(str(raw))
        return val if val >= 0 else _ZERO_COST
    except Exception:
        return _ZERO_COST


def record_notification_audit(
    db: Session,
    *,
    tenant_id: str | None,
    actor_user_id: str | None = None,
    event_type: str,
    resource_type: str,
    resource_id: str | None = None,
    outcome: str = "SUCCESS",
    ip_address: str | None = None,
    request_id: str | None = None,
    metadata: dict[str, Any] | None = None,
) -> None:
    safe_meta = json.dumps(redact_value(metadata or {})) if metadata else None
    db.add(
        NotificationAuditLog(
            tenant_id=tenant_id,
            actor_user_id=actor_user_id,
            event_type=event_type,
            resource_type=resource_type,
            resource_id=resource_id,
            outcome=outcome,
            ip_masked=mask_ip(ip_address),
            request_id=request_id,
            metadata_json=safe_meta,
        )
    )


def ensure_notification_quota(
    db: Session, *, tenant_id: str, settings: Settings
) -> CentreNotificationQuota:
    period = _current_period()
    row = db.get(CentreNotificationQuota, tenant_id)
    if row is not None:
        if row.current_period != period:
            row.current_period = period
            row.used_count = 0
            row.email_count = 0
            row.sms_count = 0
            row.whatsapp_count = 0
            row.in_app_count = 0
            row.estimated_cost_inr = _ZERO_COST
            db.flush()
        return row
    try:
        with db.begin_nested():
            row = CentreNotificationQuota(
                tenant_id=tenant_id,
                monthly_limit=settings.centre_default_monthly_notification_quota,
                current_period=period,
            )
            db.add(row)
            db.flush()
        return row
    except IntegrityError:
        existing = db.get(CentreNotificationQuota, tenant_id)
        if existing is None:
            raise
        return existing


def _consume_quota(
    db: Session,
    *,
    tenant_id: str,
    channel: str,
    estimated_cost: Decimal,
    settings: Settings,
) -> tuple[bool, bool]:
    """Reserve 1 quota slot atomically. Returns (allowed, alert_threshold_crossed)."""
    quota = ensure_notification_quota(db, tenant_id=tenant_id, settings=settings)
    use_sqlite_lock = db.get_bind().dialect.name == "sqlite"
    if use_sqlite_lock:
        _SQLITE_NOTIF_LOCK.acquire()
    try:
        if db.get_bind().dialect.name == "postgresql":
            quota = db.execute(
                select(CentreNotificationQuota)
                .where(CentreNotificationQuota.tenant_id == tenant_id)
                .with_for_update()
            ).scalar_one()
        else:
            db.refresh(quota)

        if quota.used_count >= quota.monthly_limit:
            return False, True

        quota.used_count += 1
        ch = channel.upper()
        if ch == "EMAIL":
            quota.email_count += 1
        elif ch == "SMS":
            quota.sms_count += 1
        elif ch == "WHATSAPP":
            quota.whatsapp_count += 1
        elif ch == "IN_APP":
            quota.in_app_count += 1
        quota.estimated_cost_inr = Decimal(str(quota.estimated_cost_inr)) + estimated_cost
        db.flush()

        crossed = (
            quota.monthly_limit > 0
            and (quota.used_count * 100 // quota.monthly_limit) >= quota.alert_threshold_pct
        )
        return True, crossed
    finally:
        if use_sqlite_lock:
            _SQLITE_NOTIF_LOCK.release()


class NotificationPreferenceService:
    """Manages per-user channel preferences and explicit customer opt-in/opt-out consent."""

    def get_or_create_preferences(
        self, db: Session, *, tenant_id: str, user_id: str, default_lang: str = "en"
    ) -> NotificationPreference:
        pref = db.execute(
            select(NotificationPreference).where(
                NotificationPreference.tenant_id == tenant_id,
                NotificationPreference.user_id == user_id,
            )
        ).scalar_one_or_none()
        if pref is not None:
            return pref
        lang = "ta" if default_lang == "ta" else "en"
        try:
            with db.begin_nested():
                pref = NotificationPreference(
                    tenant_id=tenant_id,
                    user_id=user_id,
                    language=lang,
                )
                db.add(pref)
                db.flush()
            return pref
        except IntegrityError:
            existing = db.execute(
                select(NotificationPreference).where(
                    NotificationPreference.tenant_id == tenant_id,
                    NotificationPreference.user_id == user_id,
                )
            ).scalar_one()
            return existing

    def update_preferences(
        self,
        db: Session,
        *,
        tenant_id: str,
        user_id: str,
        updates: dict[str, Any],
        ip_address: str | None = None,
        request_id: str | None = None,
    ) -> NotificationPreference:
        pref = self.get_or_create_preferences(db, tenant_id=tenant_id, user_id=user_id)
        changed: list[str] = []
        for field in (
            "in_app_enabled",
            "email_enabled",
            "sms_enabled",
            "whatsapp_enabled",
            "language",
            "category_application",
            "category_payment",
            "category_document",
            "category_system",
        ):
            if field in updates and updates[field] is not None:
                setattr(pref, field, updates[field])
                changed.append(field)
        # SECURITY notices cannot be disabled.
        pref.category_security = True
        if changed:
            record_notification_audit(
                db,
                tenant_id=tenant_id,
                actor_user_id=user_id,
                event_type="PREFERENCES_UPDATED",
                resource_type="notification_preferences",
                resource_id=pref.id,
                ip_address=ip_address,
                request_id=request_id,
                metadata={"changed_fields": changed},
            )
        db.commit()
        return pref

    def set_consent(
        self,
        db: Session,
        *,
        tenant_id: str,
        subject_type: str,
        subject_id: str,
        channel: str,
        status: str,
        consent_source: str,
        actor_user_id: str | None,
        ip_address: str | None = None,
        request_id: str | None = None,
    ) -> NotificationConsent:
        subj_type = subject_type.upper()
        ch = channel.upper()
        st = status.upper()
        # Validate subject ownership strictly within this tenant.
        if subj_type == "APPLICANT":
            found = db.execute(
                select(Applicant.id).where(
                    Applicant.tenant_id == tenant_id, Applicant.id == subject_id
                )
            ).scalar_one_or_none()
            if found is None:
                raise NotFoundError("Applicant not found in this centre.")
        else:
            member = db.execute(
                select(CentreMember.id).where(
                    CentreMember.tenant_id == tenant_id,
                    CentreMember.user_id == subject_id,
                    CentreMember.status == "active",
                )
            ).scalar_one_or_none()
            if member is None:
                raise NotFoundError("User membership not found in this centre.")

        now = _utcnow()
        consent = db.execute(
            select(NotificationConsent).where(
                NotificationConsent.tenant_id == tenant_id,
                NotificationConsent.subject_type == subj_type,
                NotificationConsent.subject_id == subject_id,
                NotificationConsent.channel == ch,
            )
        ).scalar_one_or_none()
        if consent is None:
            consent = NotificationConsent(
                tenant_id=tenant_id,
                subject_type=subj_type,
                subject_id=subject_id,
                channel=ch,
                status=st,
                consent_source=consent_source[:64],
                consent_timestamp=now if st == "OPTED_IN" else None,
                opt_out_timestamp=now if st == "OPTED_OUT" else None,
                updated_by_user_id=actor_user_id,
            )
            db.add(consent)
        else:
            consent.status = st
            consent.consent_source = consent_source[:64]
            if st == "OPTED_IN":
                consent.consent_timestamp = now
            else:
                consent.opt_out_timestamp = now
            consent.updated_by_user_id = actor_user_id
        db.flush()
        record_notification_audit(
            db,
            tenant_id=tenant_id,
            actor_user_id=actor_user_id,
            event_type=f"CONSENT_{st}",
            resource_type="notification_consent",
            resource_id=consent.id,
            ip_address=ip_address,
            request_id=request_id,
            metadata={"subject_type": subj_type, "channel": ch, "source": consent_source[:40]},
        )
        db.commit()
        return consent

    def check_channel_consent(
        self,
        db: Session,
        *,
        tenant_id: str,
        subject_type: str,
        subject_id: str,
        channel: str,
    ) -> tuple[bool, str]:
        """Enforce DPDP/TRAI/WhatsApp opt-in and opt-out rules."""
        ch = channel.upper()
        if ch == "IN_APP":
            return True, "ok"
        row = db.execute(
            select(NotificationConsent).where(
                NotificationConsent.tenant_id == tenant_id,
                NotificationConsent.subject_type == subject_type.upper(),
                NotificationConsent.subject_id == subject_id,
                NotificationConsent.channel == ch,
            )
        ).scalar_one_or_none()
        if row is not None and row.status == "OPTED_OUT":
            return False, "OPTED_OUT"
        if ch in {"SMS", "WHATSAPP"} and (row is None or row.status != "OPTED_IN"):
            return False, "MISSING_OPT_IN"
        return True, "ok"


class NotificationDeliveryTracker:
    """Persists delivery state transitions; never sets DELIVERED without confirmation."""

    def record_attempt(
        self,
        db: Session,
        *,
        job: NotificationJob,
        provider_name: str,
        status: str,
        provider_message_id: str | None = None,
        http_status: int | None = None,
        latency_ms: int | None = None,
        error_code: str | None = None,
        error_detail: str | None = None,
        estimated_cost_inr: Decimal = _ZERO_COST,
    ) -> NotificationDelivery:
        now = _utcnow()
        deliv = NotificationDelivery(
            tenant_id=job.tenant_id,
            job_id=job.id,
            event_type=job.event_type,
            channel=job.channel,
            language=job.language,
            provider_name=provider_name,
            provider_message_id=provider_message_id,
            status=status,
            http_status=http_status,
            latency_ms=latency_ms,
            error_code=error_code,
            error_detail=scrub_text(error_detail or "")[:300] or None,
            estimated_cost_inr=estimated_cost_inr,
            sent_at=now if status == "SENT" else None,
            delivered_at=now if status == "DELIVERED" else None,
            failed_at=now if status in {"FAILED", "DEAD_LETTER"} else None,
        )
        db.add(deliv)
        db.flush()
        return deliv


class NotificationQueue:
    """Persistent DB-backed notification queue with idempotency, rate & quota enforcement."""

    def __init__(self, template_service: NotificationTemplateService | None = None) -> None:
        self._templates = template_service or NotificationTemplateService()
        self._prefs = NotificationPreferenceService()

    def _check_rate_limit(self, db: Session, *, tenant_id: str, settings: Settings) -> bool:
        since = _utcnow() - timedelta(seconds=60)
        count = db.execute(
            select(func.count(NotificationJob.id)).where(
                NotificationJob.tenant_id == tenant_id,
                NotificationJob.created_at >= since,
            )
        ).scalar_one()
        return int(count) < settings.notification_rate_limit_per_minute

    def enqueue(
        self,
        db: Session,
        *,
        settings: Settings,
        tenant_id: str,
        event_type: str,
        channel: str,
        recipient_type: str,
        recipient_id: str,
        destination_masked: str,
        language: str,
        variables: dict[str, Any],
        idempotency_key: str,
        reference_type: str | None = None,
        reference_id: str | None = None,
        is_security_critical: bool = False,
        ip_address: str | None = None,
        request_id: str | None = None,
    ) -> tuple[NotificationJob | None, str]:
        """Enqueue a notification job or execute safe suppression. Returns (job, reason)."""
        ch = channel.upper()
        idem = idempotency_key.strip()[:140]
        existing = db.execute(
            select(NotificationJob).where(
                NotificationJob.tenant_id == tenant_id,
                NotificationJob.idempotency_key == idem,
            )
        ).scalar_one_or_none()
        if existing is not None:
            return existing, "duplicate_suppressed"

        # Rate limit (bypass only for security-critical notices).
        if not is_security_critical and not self._check_rate_limit(
            db, tenant_id=tenant_id, settings=settings
        ):
            record_notification_audit(
                db,
                tenant_id=tenant_id,
                event_type="NOTIFICATION_RATE_LIMITED",
                resource_type="notification_job",
                resource_id=idem,
                outcome="DENIED",
                ip_address=ip_address,
                request_id=request_id,
                metadata={"channel": ch, "event_type": event_type},
            )
            return None, "rate_limited"

        # Explicit consent gate for external channels (DPDP / TRAI / WhatsApp Business Policy).
        if not is_security_critical:
            allowed_consent, reason = self._prefs.check_channel_consent(
                db,
                tenant_id=tenant_id,
                subject_type=recipient_type,
                subject_id=recipient_id,
                channel=ch,
            )
            if not allowed_consent:
                record_notification_audit(
                    db,
                    tenant_id=tenant_id,
                    event_type="NOTIFICATION_SUPPRESSED_CONSENT",
                    resource_type="notification_job",
                    resource_id=idem,
                    outcome="SUPPRESSED",
                    ip_address=ip_address,
                    request_id=request_id,
                    metadata={"channel": ch, "reason": reason},
                )
                return None, reason

        # Monthly centre quota enforcement.
        est_cost = _unit_cost(ch, settings)
        allowed_quota, alert_crossed = _consume_quota(
            db,
            tenant_id=tenant_id,
            channel=ch,
            estimated_cost=est_cost,
            settings=settings,
        )
        if not allowed_quota:
            record_notification_audit(
                db,
                tenant_id=tenant_id,
                event_type="NOTIFICATION_QUOTA_EXCEEDED",
                resource_type="centre_notification_quotas",
                resource_id=tenant_id,
                outcome="DENIED",
                ip_address=ip_address,
                request_id=request_id,
                metadata={"channel": ch, "event_type": event_type},
            )
            return None, "quota_exceeded"
        if alert_crossed:
            record_notification_audit(
                db,
                tenant_id=tenant_id,
                event_type="NOTIFICATION_QUOTA_ALERT",
                resource_type="centre_notification_quotas",
                resource_id=tenant_id,
                outcome="WARNING",
                request_id=request_id,
            )

        rendered = self._templates.resolve_and_render(
            db,
            tenant_id=tenant_id,
            event_type=event_type,
            channel=ch,
            language=language,
            variables=variables,
        )
        safe_vars = {
            k: str(v)[:120]
            for k, v in variables.items()
            if k in ALLOWED_TEMPLATE_VARS and v is not None
        }
        job = NotificationJob(
            tenant_id=tenant_id,
            event_type=event_type,
            channel=ch,
            recipient_type=recipient_type.upper(),
            recipient_user_id=recipient_id if recipient_type.upper() == "USER" else None,
            recipient_applicant_id=recipient_id if recipient_type.upper() == "APPLICANT" else None,
            recipient_destination_masked=destination_masked,
            language=rendered.language,
            template_id=rendered.template_id,
            provider_template_id=rendered.provider_template_id,
            rendered_subject=rendered.subject,
            rendered_body=rendered.text_body,
            variables_json=json.dumps(safe_vars, ensure_ascii=False),
            reference_type=reference_type,
            reference_id=reference_id,
            idempotency_key=idem,
            status="QUEUED",
            max_attempts=settings.notification_max_retries,
            next_run_at=_utcnow(),
        )
        db.add(job)
        try:
            db.flush()
        except IntegrityError:
            db.rollback()
            existing = db.execute(
                select(NotificationJob).where(
                    NotificationJob.tenant_id == tenant_id,
                    NotificationJob.idempotency_key == idem,
                )
            ).scalar_one_or_none()
            return existing, "duplicate_suppressed"
        return job, "queued"


class NotificationDispatcher:
    """Executes queued notification jobs inside tenant RLS context with retries & dead-letter."""

    def __init__(self) -> None:
        self._tracker = NotificationDeliveryTracker()

    def _resolve_destination(self, db: Session, job: NotificationJob) -> str | None:
        if job.recipient_type == "USER" and job.recipient_user_id:
            # Verify active centre membership to block cross-tenant messaging.
            member = db.execute(
                select(AuthUser)
                .join(CentreMember, CentreMember.user_id == AuthUser.id)
                .where(
                    CentreMember.tenant_id == job.tenant_id,
                    CentreMember.user_id == job.recipient_user_id,
                    CentreMember.status == "active",
                )
            ).scalar_one_or_none()
            if member is None:
                return None
            return member.email if job.channel == "EMAIL" else member.phone
        if job.recipient_type == "APPLICANT" and job.recipient_applicant_id:
            app = db.execute(
                select(Applicant).where(
                    Applicant.tenant_id == job.tenant_id,
                    Applicant.id == job.recipient_applicant_id,
                )
            ).scalar_one_or_none()
            if app is None:
                return None
            return app.email if job.channel == "EMAIL" else app.phone
        return None

    def dispatch_job_in_session(
        self,
        db: Session,
        *,
        settings: Settings,
        job_id: str,
        tenant_id: str,
        provider_override: Any | None = None,
        auto_commit: bool = True,
    ) -> NotificationJob | None:
        job = db.execute(
            select(NotificationJob).where(
                NotificationJob.tenant_id == tenant_id, NotificationJob.id == job_id
            )
        ).scalar_one_or_none()
        if job is None or job.status in {"SENT", "DELIVERED", "CANCELLED", "DEAD_LETTER"}:
            return job

        now = _utcnow()
        job.status = "PROCESSING"
        job.attempts += 1
        db.flush()

        # Re-verify IN_APP handling cleanly (direct DB insert IS inbox delivery).
        if job.channel == "IN_APP":
            if not job.recipient_user_id:
                job.status = "FAILED"
                job.last_error_code = "MISSING_USER"
                job.completed_at = now
                self._tracker.record_attempt(
                    db,
                    job=job,
                    provider_name="IN_APP_DB",
                    status="FAILED",
                    error_code="MISSING_USER",
                )
                if auto_commit:
                    db.commit()
                else:
                    db.flush()
                return job
            existing_n = db.execute(
                select(Notification).where(
                    Notification.tenant_id == job.tenant_id,
                    Notification.idempotency_key == job.idempotency_key,
                )
            ).scalar_one_or_none()
            if existing_n is None:
                db.add(
                    Notification(
                        tenant_id=job.tenant_id,
                        user_id=job.recipient_user_id,
                        category=EVENT_CATEGORY.get(job.event_type, "SYSTEM"),
                        event_type=job.event_type,
                        title=job.rendered_subject[:180],
                        body=job.rendered_body[:600],
                        language=job.language,
                        reference_type=job.reference_type,
                        reference_id=job.reference_id,
                        idempotency_key=job.idempotency_key,
                        expires_at=now + timedelta(days=settings.notification_retention_days),
                    )
                )
            job.status = "DELIVERED"
            job.provider_name = "IN_APP_DB"
            job.provider_message_id = job.id
            job.completed_at = now
            self._tracker.record_attempt(
                db,
                job=job,
                provider_name="IN_APP_DB",
                status="DELIVERED",
                provider_message_id=job.id,
            )
            if auto_commit:
                db.commit()
            else:
                db.flush()
            return job

        dest = self._resolve_destination(db, job)
        if not dest:
            job.status = "FAILED"
            job.last_error_code = "RECIPIENT_UNAVAILABLE"
            job.last_error_message = "Recipient missing, inactive, or lacks contact channel."
            job.completed_at = now
            self._tracker.record_attempt(
                db,
                job=job,
                provider_name="NONE",
                status="FAILED",
                error_code="RECIPIENT_UNAVAILABLE",
                error_detail=job.last_error_message,
            )
            if auto_commit:
                db.commit()
            else:
                db.flush()
            return job

        provider = provider_override or get_channel_provider(job.channel, settings)
        vars_dict = json.loads(job.variables_json) if job.variables_json else {}
        template_vars = [str(v) for v in vars_dict.values()][:6]
        result = provider.send(
            destination=dest,
            subject=job.rendered_subject,
            text_body=job.rendered_body,
            html_body=None,
            language=job.language,
            provider_template_id=job.provider_template_id,
            template_vars=template_vars,
        )
        job.provider_name = result.provider_name

        if result.accepted:
            # Strict honesty rule: provider acceptance = SENT (never DELIVERED without webhook).
            job.status = "SENT"
            job.provider_message_id = result.provider_message_id
            job.last_error_code = None
            job.last_error_message = None
            job.completed_at = now
            self._tracker.record_attempt(
                db,
                job=job,
                provider_name=result.provider_name,
                status="SENT",
                provider_message_id=result.provider_message_id,
                http_status=result.http_status,
                latency_ms=result.latency_ms,
                estimated_cost_inr=_unit_cost(job.channel, settings),
            )
        elif result.retryable and job.attempts < job.max_attempts:
            delay = settings.notification_retry_base_seconds * (2 ** (job.attempts - 1))
            job.status = "RETRY_PENDING"
            job.next_run_at = now + timedelta(seconds=delay)
            job.last_error_code = result.error_code
            job.last_error_message = scrub_text(result.error_detail or "")[:300]
            self._tracker.record_attempt(
                db,
                job=job,
                provider_name=result.provider_name,
                status="RETRY_PENDING",
                http_status=result.http_status,
                latency_ms=result.latency_ms,
                error_code=result.error_code,
                error_detail=result.error_detail,
            )
        else:
            terminal = "DEAD_LETTER" if result.retryable else "FAILED"
            job.status = terminal
            job.last_error_code = result.error_code
            job.last_error_message = scrub_text(result.error_detail or "")[:300]
            job.completed_at = now
            self._tracker.record_attempt(
                db,
                job=job,
                provider_name=result.provider_name,
                status=terminal,
                http_status=result.http_status,
                latency_ms=result.latency_ms,
                error_code=result.error_code,
                error_detail=result.error_detail,
            )
            record_notification_audit(
                db,
                tenant_id=job.tenant_id,
                event_type=f"NOTIFICATION_{terminal}",
                resource_type="notification_job",
                resource_id=job.id,
                outcome="FAILURE",
                metadata={"channel": job.channel, "error_code": result.error_code},
            )
        if auto_commit:
            db.commit()
        else:
            db.flush()
        return job

    def process_job(
        self,
        db_manager: DatabaseManager,
        *,
        settings: Settings,
        tenant_id: str,
        job_id: str,
        provider_override: Any | None = None,
    ) -> NotificationJob | None:
        def _run(db: Session, safe_tid: str) -> NotificationJob | None:
            return self.dispatch_job_in_session(
                db,
                settings=settings,
                job_id=job_id,
                tenant_id=safe_tid,
                provider_override=provider_override,
                auto_commit=False,
            )

        return run_in_tenant_context(db_manager, tenant_id=tenant_id, job=_run)


class NotificationService:
    """High-level post-commit event emission & inbox/template/usage API facade."""

    def __init__(self) -> None:
        self._queue = NotificationQueue()
        self._dispatcher = NotificationDispatcher()
        self._prefs = NotificationPreferenceService()

    def emit_application_event(
        self,
        db: Session,
        *,
        settings: Settings,
        tenant_id: str,
        event_type: str,
        application_id: str,
        extra_vars: dict[str, Any] | None = None,
        target_user_id: str | None = None,
        event_key_suffix: str = "",
        request_id: str | None = None,
    ) -> list[str]:
        """Emit post-commit notifications using committed DB state (never leaks internal notes)."""
        try:
            row = db.execute(
                select(Application, Applicant, Centre.centre_name)
                .join(
                    Applicant,
                    (Applicant.tenant_id == Application.tenant_id)
                    & (Applicant.id == Application.applicant_id),
                )
                .join(Centre, Centre.id == Application.tenant_id)
                .where(Application.tenant_id == tenant_id, Application.id == application_id)
            ).one_or_none()
            if row is None:
                return []
            app_row, applicant, centre_name = row
            variables: dict[str, Any] = {
                "centre_name": centre_name,
                "applicant_name": applicant.full_name,
                "application_number": app_row.application_number,
                "service_name": app_row.service_name,
                "status": app_row.status,
            }
            if extra_vars:
                for k, v in extra_vars.items():
                    if k in ALLOWED_TEMPLATE_VARS and v is not None:
                        variables[k] = v

            created_job_ids: list[str] = []
            # 1. Staff in-app notification (assigned/target user or creator).
            staff_uid = target_user_id or app_row.assigned_to_user_id or app_row.created_by
            if staff_uid:
                staff_user = db.get(AuthUser, staff_uid)
                pref = self._prefs.get_or_create_preferences(
                    db,
                    tenant_id=tenant_id,
                    user_id=staff_uid,
                    default_lang=settings.notification_default_language,
                )
                if staff_user and pref.in_app_enabled:
                    variables.setdefault("recipient_name", staff_user.full_name)
                    job, _ = self._queue.enqueue(
                        db,
                        settings=settings,
                        tenant_id=tenant_id,
                        event_type=event_type,
                        channel="IN_APP",
                        recipient_type="USER",
                        recipient_id=staff_uid,
                        destination_masked="in-app",
                        language=pref.language,
                        variables=variables,
                        idempotency_key=f"app:{application_id}:{event_type}:{staff_uid}:IN_APP:{event_key_suffix}",
                        reference_type="application",
                        reference_id=application_id,
                        request_id=request_id,
                    )
                    if job is not None:
                        db.commit()
                        self._dispatcher.dispatch_job_in_session(
                            db, settings=settings, job_id=job.id, tenant_id=tenant_id
                        )
                        created_job_ids.append(job.id)

            # 2. Customer external channel queue (EMAIL/SMS/WHATSAPP only when opted-in & present).
            if event_type != "APPLICATION_ASSIGNED":
                lang = settings.notification_default_language
                for ch, dest in (
                    ("EMAIL", applicant.email),
                    ("SMS", applicant.phone),
                    ("WHATSAPP", applicant.phone),
                ):
                    if not dest:
                        continue
                    job, reason = self._queue.enqueue(
                        db,
                        settings=settings,
                        tenant_id=tenant_id,
                        event_type=event_type,
                        channel=ch,
                        recipient_type="APPLICANT",
                        recipient_id=applicant.id,
                        destination_masked=_mask_destination(ch, dest),
                        language=lang,
                        variables=variables,
                        idempotency_key=f"app:{application_id}:{event_type}:{applicant.id}:{ch}:{event_key_suffix}",
                        reference_type="application",
                        reference_id=application_id,
                        request_id=request_id,
                    )
                    if job is not None and reason == "queued":
                        created_job_ids.append(job.id)
                db.commit()
            return created_job_ids
        except Exception as exc:
            logger.warning(
                "Post-commit application notification failed safely",
                extra={"event_type": event_type, "error_type": type(exc).__name__},
            )
            db.rollback()
            return []

    def emit_payment_event(
        self,
        db: Session,
        *,
        settings: Settings,
        tenant_id: str,
        payment_id: str,
        event_type: str,
        refund_id: str | None = None,
        request_id: str | None = None,
    ) -> list[str]:
        """Emit payment/receipt/refund notices ONLY after verifying committed DB state."""
        try:
            row = db.execute(
                select(PaymentTransaction, Application, Applicant, Centre.centre_name)
                .join(
                    Application,
                    (Application.tenant_id == PaymentTransaction.tenant_id)
                    & (Application.id == PaymentTransaction.application_id),
                )
                .join(
                    Applicant,
                    (Applicant.tenant_id == PaymentTransaction.tenant_id)
                    & (Applicant.id == PaymentTransaction.applicant_id),
                )
                .join(Centre, Centre.id == PaymentTransaction.tenant_id)
                .where(
                    PaymentTransaction.tenant_id == tenant_id,
                    PaymentTransaction.id == payment_id,
                )
            ).one_or_none()
            if row is None:
                return []
            tx, app_row, applicant, centre_name = row

            # Never emit payment success confirmation unless DB confirms SUCCESS/PARTIALLY_PAID.
            if event_type in {
                "PAYMENT_RECEIVED",
                "PARTIAL_PAYMENT_RECEIVED",
                "RECEIPT_GENERATED",
            } and tx.status not in {"SUCCESS", "PARTIALLY_PAID"}:
                return []

            rcpt_no = db.execute(
                select(PaymentReceipt.receipt_number).where(
                    PaymentReceipt.tenant_id == tenant_id,
                    PaymentReceipt.payment_id == tx.id,
                )
            ).scalar_one_or_none()

            amt_str = f"{Decimal(str(tx.amount)):.2f}"
            refund_ref = ""
            if event_type in {"REFUND_INITIATED", "REFUND_COMPLETED"}:
                if not refund_id:
                    return []
                ref = db.execute(
                    select(RefundTransaction).where(
                        RefundTransaction.tenant_id == tenant_id,
                        RefundTransaction.id == refund_id,
                    )
                ).scalar_one_or_none()
                if ref is None:
                    return []
                if event_type == "REFUND_COMPLETED" and ref.status != "COMPLETED":
                    return []
                amt_str = f"{Decimal(str(ref.amount)):.2f}"
                refund_ref = ref.refund_reference

            variables: dict[str, Any] = {
                "centre_name": centre_name,
                "applicant_name": applicant.full_name,
                "application_number": app_row.application_number,
                "amount_inr": amt_str,
                "receipt_number": rcpt_no or "",
                "refund_reference": refund_ref,
            }

            created: list[str] = []
            # In-app notice to receiving staff user.
            pref = self._prefs.get_or_create_preferences(
                db,
                tenant_id=tenant_id,
                user_id=tx.received_by,
                default_lang=settings.notification_default_language,
            )
            if pref.in_app_enabled:
                job, _ = self._queue.enqueue(
                    db,
                    settings=settings,
                    tenant_id=tenant_id,
                    event_type=event_type,
                    channel="IN_APP",
                    recipient_type="USER",
                    recipient_id=tx.received_by,
                    destination_masked="in-app",
                    language=pref.language,
                    variables=variables,
                    idempotency_key=f"pay:{payment_id}:{event_type}:{refund_id or 'main'}:IN_APP",
                    reference_type="payment_transaction",
                    reference_id=payment_id,
                    request_id=request_id,
                )
                if job is not None:
                    db.commit()
                    self._dispatcher.dispatch_job_in_session(
                        db, settings=settings, job_id=job.id, tenant_id=tenant_id
                    )
                    created.append(job.id)

            # Customer external channel notices (queued, gated by consent).
            for ch, dest in (
                ("EMAIL", applicant.email),
                ("SMS", applicant.phone),
                ("WHATSAPP", applicant.phone),
            ):
                if not dest:
                    continue
                job, reason = self._queue.enqueue(
                    db,
                    settings=settings,
                    tenant_id=tenant_id,
                    event_type=event_type,
                    channel=ch,
                    recipient_type="APPLICANT",
                    recipient_id=applicant.id,
                    destination_masked=_mask_destination(ch, dest),
                    language=settings.notification_default_language,
                    variables=variables,
                    idempotency_key=f"pay:{payment_id}:{event_type}:{refund_id or 'main'}:{ch}",
                    reference_type="payment_transaction",
                    reference_id=payment_id,
                    request_id=request_id,
                )
                if job is not None and reason == "queued":
                    created.append(job.id)
            db.commit()
            return created
        except Exception as exc:
            logger.warning(
                "Post-commit payment notification failed safely",
                extra={"event_type": event_type, "error_type": type(exc).__name__},
            )
            db.rollback()
            return []

    def list_user_notifications(
        self,
        db: Session,
        *,
        tenant_id: str,
        user_id: str,
        category: str | None = None,
        unread_only: bool = False,
        limit: int = 25,
        offset: int = 0,
    ) -> tuple[list[Notification], int]:
        limit = max(1, min(limit, 100))
        offset = max(0, offset)
        conds = [Notification.tenant_id == tenant_id, Notification.user_id == user_id]
        if category:
            conds.append(Notification.category == category.upper())
        if unread_only:
            conds.append(Notification.is_read.is_(False))
        total = db.execute(select(func.count(Notification.id)).where(*conds)).scalar_one()
        rows = (
            db.execute(
                select(Notification)
                .where(*conds)
                .order_by(Notification.created_at.desc())
                .limit(limit)
                .offset(offset)
            )
            .scalars()
            .all()
        )
        return list(rows), int(total)

    def unread_count(self, db: Session, *, tenant_id: str, user_id: str) -> int:
        return int(
            db.execute(
                select(func.count(Notification.id)).where(
                    Notification.tenant_id == tenant_id,
                    Notification.user_id == user_id,
                    Notification.is_read.is_(False),
                )
            ).scalar_one()
        )

    def mark_read(
        self, db: Session, *, tenant_id: str, user_id: str, notification_id: str
    ) -> Notification:
        row = db.execute(
            select(Notification).where(
                Notification.tenant_id == tenant_id,
                Notification.user_id == user_id,
                Notification.id == notification_id,
            )
        ).scalar_one_or_none()
        if row is None:
            raise NotFoundError("Notification not found.")
        if not row.is_read:
            row.is_read = True
            row.read_at = _utcnow()
            db.commit()
        return row

    def mark_all_read(self, db: Session, *, tenant_id: str, user_id: str) -> int:
        now = _utcnow()
        res = db.execute(
            update(Notification)
            .where(
                Notification.tenant_id == tenant_id,
                Notification.user_id == user_id,
                Notification.is_read.is_(False),
            )
            .values(is_read=True, read_at=now)
        )
        db.commit()
        return int(res.rowcount or 0)

    def create_template(
        self,
        db: Session,
        *,
        tenant_id: str,
        actor_user_id: str,
        template_name: str,
        event_type: str,
        channel: str,
        language: str,
        subject: str,
        body: str,
        provider_template_id: str | None = None,
        provider_template_locked: bool = False,
        ip_address: str | None = None,
        request_id: str | None = None,
    ) -> NotificationTemplate:
        validate_template_content(subject=subject, body=body)
        tpl = NotificationTemplate(
            tenant_id=tenant_id,
            template_name=template_name.strip(),
            event_type=event_type.strip().upper(),
            channel=channel.strip().upper(),
            language=language.strip().lower(),
            subject=subject.strip(),
            body=body.strip(),
            provider_template_id=(provider_template_id or "").strip() or None,
            provider_template_locked=provider_template_locked,
            version=1,
            is_active=True,
            created_by=actor_user_id,
        )
        db.add(tpl)
        db.flush()
        record_notification_audit(
            db,
            tenant_id=tenant_id,
            actor_user_id=actor_user_id,
            event_type="TEMPLATE_CREATED",
            resource_type="notification_template",
            resource_id=tpl.id,
            ip_address=ip_address,
            request_id=request_id,
            metadata={"channel": tpl.channel, "language": tpl.language, "event": tpl.event_type},
        )
        db.commit()
        return tpl

    def update_template(
        self,
        db: Session,
        *,
        tenant_id: str,
        actor_user_id: str,
        template_id: str,
        subject: str | None = None,
        body: str | None = None,
        is_active: bool | None = None,
        ip_address: str | None = None,
        request_id: str | None = None,
    ) -> NotificationTemplate:
        tpl = db.get(NotificationTemplate, template_id)
        # Never permit modifying platform defaults (tenant_id NULL) or another centre's template.
        if tpl is None or tpl.tenant_id != tenant_id:
            raise NotFoundError("Template not found.")
        if tpl.provider_template_locked and (subject is not None or body is not None):
            raise AppError(
                "Provider-approved templates are locked and cannot be altered.",
                status_code=409,
                code="TEMPLATE_LOCKED",
            )
        new_subj = subject.strip() if subject is not None else tpl.subject
        new_body = body.strip() if body is not None else tpl.body
        validate_template_content(subject=new_subj, body=new_body)
        tpl.subject = new_subj
        tpl.body = new_body
        if is_active is not None:
            tpl.is_active = is_active
        tpl.version += 1
        record_notification_audit(
            db,
            tenant_id=tenant_id,
            actor_user_id=actor_user_id,
            event_type="TEMPLATE_UPDATED",
            resource_type="notification_template",
            resource_id=tpl.id,
            ip_address=ip_address,
            request_id=request_id,
            metadata={"version": tpl.version},
        )
        db.commit()
        return tpl


def process_provider_webhook(
    db: Session,
    *,
    settings: Settings,
    provider: str,
    raw_body: bytes,
    signature: str,
    timestamp_header: str | None = None,
    ip_address: str | None = None,
    request_id: str | None = None,
) -> dict[str, Any]:
    """Verify HMAC signature + replay window + dedup, then update delivery status strictly."""
    clean_provider = (provider or "").strip().lower()
    if clean_provider not in {"email", "sms", "whatsapp"}:
        raise AppError("Unsupported notification webhook provider.", status_code=404)

    sig_valid = verify_provider_webhook_signature(
        provider=clean_provider, raw_body=raw_body, signature=signature, settings=settings
    )
    payload_sha = hashlib.sha256(raw_body).hexdigest()
    if not sig_valid:
        record_notification_audit(
            db,
            tenant_id=None,
            event_type="WEBHOOK_INVALID_SIGNATURE",
            resource_type="notification_webhook",
            resource_id=clean_provider,
            outcome="DENIED",
            ip_address=ip_address,
            request_id=request_id,
        )
        db.commit()
        raise AppError("Invalid webhook signature.", status_code=401, code="INVALID_SIGNATURE")

    # Replay protection using optional X-Webhook-Timestamp / payload timestamp.
    event_ts: datetime | None = None
    if timestamp_header:
        try:
            event_ts = datetime.fromtimestamp(int(timestamp_header), tz=UTC)
        except ValueError as exc:
            raise AppError("Invalid webhook timestamp.", status_code=400) from exc
        max_age = settings.notification_webhook_max_age_seconds
        if abs((_utcnow() - event_ts).total_seconds()) > max_age:
            raise AppError("Webhook timestamp expired.", status_code=401, code="WEBHOOK_EXPIRED")

    try:
        payload = json.loads(raw_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise AppError("Invalid JSON webhook payload.", status_code=400) from exc

    provider_event_id = str(payload.get("event_id") or payload.get("id") or payload_sha)[:160]
    existing = db.execute(
        select(NotificationWebhookEvent).where(
            NotificationWebhookEvent.provider == clean_provider.upper(),
            NotificationWebhookEvent.provider_event_id == provider_event_id,
        )
    ).scalar_one_or_none()
    if existing is not None:
        return {"duplicate": True, "outcome": "IGNORED_DUPLICATE"}

    wh_row = NotificationWebhookEvent(
        provider=clean_provider.upper(),
        provider_event_id=provider_event_id,
        event_timestamp=event_ts,
        signature_valid=True,
        processed=False,
        outcome="RECEIVED",
        payload_sha256=payload_sha,
    )
    db.add(wh_row)
    db.flush()

    # Never trust tenant_id from webhook body; match strictly by server-stored provider_message_id.
    msg_id = str(payload.get("provider_message_id") or payload.get("message_id") or "").strip()
    raw_status = str(payload.get("status") or "").strip().upper()
    allowed_statuses = {"DELIVERED", "FAILED", "SENT", "UNKNOWN"}
    updated = 0
    if msg_id and raw_status in allowed_statuses:
        deliv = (
            db.execute(
                select(NotificationDelivery).where(
                    NotificationDelivery.provider_message_id == msg_id,
                    NotificationDelivery.channel == clean_provider.upper(),
                )
            )
            .scalars()
            .first()
        )
        if deliv is not None:
            now = _utcnow()
            deliv.status = raw_status
            if raw_status == "DELIVERED":
                deliv.delivered_at = now
            elif raw_status == "FAILED":
                deliv.failed_at = now
                deliv.error_code = str(payload.get("error_code") or "PROVIDER_FAILED")[:64]
            job = db.get(NotificationJob, deliv.job_id)
            if job is not None and job.tenant_id == deliv.tenant_id:
                job.status = raw_status
            updated = 1

    wh_row.processed = True
    wh_row.outcome = f"UPDATED_{updated}"
    db.commit()
    return {"duplicate": False, "updated_deliveries": updated, "outcome": wh_row.outcome}


def verify_whatsapp_challenge(
    *, mode: str | None, verify_token: str | None, challenge: str | None, settings: Settings
) -> str:
    expected = settings.whatsapp_webhook_verify_token.strip()
    if (
        mode == "subscribe"
        and expected
        and verify_token
        and hmac.compare_digest(expected, verify_token)
        and challenge
    ):
        return challenge
    raise AppError("Webhook verification failed.", status_code=403, code="FORBIDDEN")
