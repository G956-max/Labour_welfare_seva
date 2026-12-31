"""Tenant-safe background worker draining persisted jobs across active centres.

Processes:
1. Document jobs (`document_jobs`: SCAN_DOCUMENT, PROCESS_IMAGE, DELETE_OBJECT, RECONCILE_ORPHANS)
2. Notification jobs (`notification_jobs`: IN_APP, EMAIL, SMS, WHATSAPP)
3. Due scheduled reports (`scheduled_reports` -> `report_generation_jobs` + report metadata)
4. Expired free trials (`centre_subscriptions`: TRIAL with `trial_end_at <= now` -> EXPIRED)

Never fakes delivery, malware scan results, or payments. Always executes tenant work inside
`run_in_tenant_context()` so PostgreSQL RLS remains enforced with NOBYPASSRLS roles.
"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.database import DatabaseManager
from app.core.tenancy import run_in_tenant_context
from app.models.analytics import ReportGenerationJob, ScheduledReport
from app.models.applications import DocumentJob
from app.models.auth import AuthUser
from app.models.notifications import NotificationJob
from app.models.saas_billing import CentreSubscription, SubscriptionHistory
from app.models.tenant import Centre
from app.services.analytics_service import generate_and_record_report
from app.services.document_service import process_document_job
from app.services.notification_service import NotificationDispatcher

logger = logging.getLogger(__name__)

_CADENCE_DAYS = {"DAILY": 1, "WEEKLY": 7, "MONTHLY": 30}


def _utcnow() -> datetime:
    return datetime.now(tz=UTC)


def _active_centre_ids(db_manager: DatabaseManager) -> list[str]:
    with db_manager.session_factory() as db:
        rows = db.execute(select(Centre.id).where(Centre.status == "active")).scalars().all()
        return list(rows)


def drain_document_jobs(
    db_manager: DatabaseManager,
    settings: Settings,
    *,
    tenant_ids: list[str],
    limit_per_tenant: int = 25,
) -> dict[str, int]:
    stats = {"processed": 0, "completed": 0, "failed": 0, "skipped": 0}
    for tid in tenant_ids:

        def _fetch(db: Session, safe_tid: str) -> list[str]:
            return list(
                db.execute(
                    select(DocumentJob.id)
                    .where(
                        DocumentJob.tenant_id == safe_tid,
                        DocumentJob.status == "PENDING",
                    )
                    .order_by(DocumentJob.created_at.asc())
                    .limit(limit_per_tenant)
                )
                .scalars()
                .all()
            )

        job_ids = run_in_tenant_context(db_manager, tenant_id=tid, job=_fetch)
        for job_id in job_ids:
            stats["processed"] += 1
            result = process_document_job(
                db_manager,
                settings=settings,
                job_id=job_id,
                tenant_id=tid,
            )
            if result == "COMPLETED":
                stats["completed"] += 1
            elif result == "SKIPPED":
                stats["skipped"] += 1
            else:
                stats["failed"] += 1
    return stats


def drain_notification_jobs(
    db_manager: DatabaseManager,
    settings: Settings,
    *,
    tenant_ids: list[str],
    limit_per_tenant: int = 50,
) -> dict[str, int]:
    dispatcher = NotificationDispatcher()
    now = _utcnow()
    stats = {"processed": 0, "sent": 0, "failed_or_retry": 0}
    for tid in tenant_ids:

        def _fetch(db: Session, safe_tid: str) -> list[str]:
            return list(
                db.execute(
                    select(NotificationJob.id)
                    .where(
                        NotificationJob.tenant_id == safe_tid,
                        NotificationJob.status.in_(("QUEUED", "RETRY_PENDING")),
                        NotificationJob.next_run_at <= now,
                    )
                    .order_by(NotificationJob.next_run_at.asc())
                    .limit(limit_per_tenant)
                )
                .scalars()
                .all()
            )

        job_ids = run_in_tenant_context(db_manager, tenant_id=tid, job=_fetch)
        for job_id in job_ids:
            stats["processed"] += 1
            res = dispatcher.process_job(
                db_manager,
                settings=settings,
                tenant_id=tid,
                job_id=job_id,
            )
            if res is not None and res.status in {"SENT", "DELIVERED"}:
                stats["sent"] += 1
            else:
                stats["failed_or_retry"] += 1
    return stats


def drain_due_scheduled_reports(
    db_manager: DatabaseManager,
    *,
    tenant_ids: list[str],
    limit_per_tenant: int = 10,
) -> dict[str, int]:
    now = _utcnow()
    stats = {"processed": 0, "completed": 0, "failed": 0}
    for tid in tenant_ids:

        def _fetch_due(db: Session, safe_tid: str) -> list[dict[str, str]]:
            rows = (
                db.execute(
                    select(ScheduledReport)
                    .where(
                        ScheduledReport.tenant_id == safe_tid,
                        ScheduledReport.is_active.is_(True),
                        ScheduledReport.next_run_at <= now,
                    )
                    .order_by(ScheduledReport.next_run_at.asc())
                    .limit(limit_per_tenant)
                )
                .scalars()
                .all()
            )
            items: list[dict[str, str]] = []
            for sched in rows:
                rj = ReportGenerationJob(
                    id=str(uuid.uuid4()),
                    tenant_id=safe_tid,
                    schedule_id=sched.id,
                    report_type=sched.report_type,
                    export_format=sched.export_format,
                    status="PROCESSING",
                    attempts=1,
                )
                db.add(rj)
                db.flush()
                creator = db.get(AuthUser, sched.created_by)
                items.append(
                    {
                        "job_id": rj.id,
                        "schedule_id": sched.id,
                        "report_type": sched.report_type,
                        "export_format": sched.export_format,
                        "cadence": sched.cadence,
                        "created_by": sched.created_by,
                        "actor_name": creator.full_name if creator else "Scheduled Worker",
                    }
                )
            return items

        due_items = run_in_tenant_context(db_manager, tenant_id=tid, job=_fetch_due)
        for item in due_items:
            stats["processed"] += 1
            try:

                def _gen(db: Session, safe_tid: str, _it: dict[str, str] = item) -> str:
                    rec = generate_and_record_report(
                        db,
                        tenant_id=safe_tid,
                        actor_user_id=_it["created_by"],
                        actor_name=_it["actor_name"],
                        report_type=_it["report_type"],
                        export_format=_it["export_format"],
                        preset="LAST_30_DAYS" if _it["cadence"] == "MONTHLY" else "LAST_7_DAYS",
                    )
                    return rec.id

                report_id = run_in_tenant_context(db_manager, tenant_id=tid, job=_gen)

                def _mark_done(
                    db: Session,
                    safe_tid: str,
                    _it: dict[str, str] = item,
                    _rid: str = report_id,
                ) -> None:
                    rj = db.execute(
                        select(ReportGenerationJob).where(
                            ReportGenerationJob.id == _it["job_id"],
                            ReportGenerationJob.tenant_id == safe_tid,
                        )
                    ).scalar_one_or_none()
                    if rj is not None:
                        rj.report_id = _rid
                        rj.status = "COMPLETED"
                        rj.completed_at = _utcnow()
                    sched = db.execute(
                        select(ScheduledReport).where(
                            ScheduledReport.id == _it["schedule_id"],
                            ScheduledReport.tenant_id == safe_tid,
                        )
                    ).scalar_one_or_none()
                    if sched is not None:
                        sched.last_run_at = _utcnow()
                        sched.next_run_at = _utcnow() + timedelta(
                            days=_CADENCE_DAYS.get(_it["cadence"], 7)
                        )

                run_in_tenant_context(db_manager, tenant_id=tid, job=_mark_done)
                stats["completed"] += 1
            except Exception as exc:
                err_msg = f"{type(exc).__name__}: {str(exc)[:240]}"
                logger.exception(
                    "Scheduled report failed tenant=%s schedule=%s", tid, item["schedule_id"]
                )

                def _mark_fail(
                    db: Session,
                    safe_tid: str,
                    _it: dict[str, str] = item,
                    _err: str = err_msg,
                ) -> None:
                    rj = db.execute(
                        select(ReportGenerationJob).where(
                            ReportGenerationJob.id == _it["job_id"],
                            ReportGenerationJob.tenant_id == safe_tid,
                        )
                    ).scalar_one_or_none()
                    if rj is not None:
                        rj.status = "FAILED"
                        rj.error_message = _err

                run_in_tenant_context(db_manager, tenant_id=tid, job=_mark_fail)
                stats["failed"] += 1
    return stats


def expire_due_trials(
    db_manager: DatabaseManager,
    *,
    tenant_ids: list[str],
) -> int:
    now = _utcnow()
    expired_count = 0
    for tid in tenant_ids:

        def _expire(db: Session, safe_tid: str) -> int:
            subs = (
                db.execute(
                    select(CentreSubscription).where(
                        CentreSubscription.tenant_id == safe_tid,
                        CentreSubscription.is_current.is_(True),
                        CentreSubscription.status == "TRIAL",
                        CentreSubscription.trial_end_at.is_not(None),
                        CentreSubscription.trial_end_at <= now,
                    )
                )
                .scalars()
                .all()
            )
            cnt = 0
            for sub in subs:
                prev = sub.status
                sub.status = "EXPIRED"
                db.add(
                    SubscriptionHistory(
                        tenant_id=safe_tid,
                        subscription_id=sub.id,
                        event_type="TRIAL_EXPIRED",
                        previous_status=prev,
                        new_status="EXPIRED",
                        actor_user_id=None,
                        reason="Trial period ended (automated worker transition; no auto-charge).",
                    )
                )
                cnt += 1
            return cnt

        expired_count += run_in_tenant_context(db_manager, tenant_id=tid, job=_expire)
    return expired_count


def run_worker_tick(db_manager: DatabaseManager, settings: Settings) -> dict[str, Any]:
    """Execute one full poll cycle across active centres and return structured counts."""
    tenant_ids = _active_centre_ids(db_manager)
    errors: list[str] = []
    docs = {"processed": 0, "completed": 0, "failed": 0, "skipped": 0}
    notifs = {"processed": 0, "sent": 0, "failed_or_retry": 0}
    reports = {"processed": 0, "completed": 0, "failed": 0}
    expired_trials = 0

    try:
        docs = drain_document_jobs(db_manager, settings, tenant_ids=tenant_ids)
    except Exception as exc:
        logger.exception("Document worker step failed")
        errors.append(f"documents:{type(exc).__name__}")

    try:
        notifs = drain_notification_jobs(db_manager, settings, tenant_ids=tenant_ids)
    except Exception as exc:
        logger.exception("Notification worker step failed")
        errors.append(f"notifications:{type(exc).__name__}")

    try:
        reports = drain_due_scheduled_reports(db_manager, tenant_ids=tenant_ids)
    except Exception as exc:
        logger.exception("Scheduled reports worker step failed")
        errors.append(f"reports:{type(exc).__name__}")

    try:
        expired_trials = expire_due_trials(db_manager, tenant_ids=tenant_ids)
    except Exception as exc:
        logger.exception("Trial expiration worker step failed")
        errors.append(f"trials:{type(exc).__name__}")

    return {
        "at": _utcnow().isoformat(),
        "active_centres": len(tenant_ids),
        "documents": docs,
        "notifications": notifs,
        "scheduled_reports": reports,
        "expired_trials": expired_trials,
        "errors": errors,
    }
