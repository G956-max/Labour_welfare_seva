"""Phase 9 SQL-aggregated analytics, rule-based insights, report datasets & scheduling."""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import UTC, date, datetime, time, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.auth_security import mask_ip
from app.core.exceptions import AppError
from app.models.analytics import (
    BusinessInsightRecord,
    GeneratedReportMetadata,
    ReportAccessAuditLog,
    ScheduledReport,
)
from app.models.applications import ApplicationDocument, CentreStorageQuota
from app.models.finance import CentreExpense, PaymentTransaction, RefundTransaction
from app.models.notifications import NotificationDelivery
from app.models.tenant import Application, Centre, CentreSetting
from app.models.workforce import (
    CentreEmployee,
    EmployeeAttendance,
    EmployeeLeaveRequest,
)
from app.services.export_service import render_csv_safe, render_pdf_numbered, render_xlsx_safe
from app.utils.redaction import redact_value

ZERO = Decimal("0.00")
_IST = timezone(timedelta(hours=5, minutes=30))


def _utcnow() -> datetime:
    return datetime.now(tz=UTC)


def _money(val: Any) -> Decimal:
    if val is None:
        return ZERO
    return Decimal(str(val)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _fmt(val: Any) -> str:
    return f"{_money(val):.2f}"


def _centre_tz(db: Session, tenant_id: str) -> tuple[str, Any]:
    settings_row = db.get(CentreSetting, tenant_id)
    tz_name = settings_row.timezone if settings_row and settings_row.timezone else "Asia/Kolkata"
    if tz_name == "Asia/Kolkata":
        return tz_name, _IST
    try:
        from zoneinfo import ZoneInfo

        return tz_name, ZoneInfo(tz_name)
    except Exception:
        return "Asia/Kolkata", _IST


def resolve_date_range(
    db: Session,
    *,
    tenant_id: str,
    preset: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
) -> tuple[date, date, datetime, datetime, str]:
    """Convert preset/custom dates in centre timezone to UTC bounds [start_utc, end_utc)."""
    tz_name, tz = _centre_tz(db, tenant_id)
    today_local = _utcnow().astimezone(tz).date()

    p = (preset or "").strip().lower()
    if p == "today":
        d_from, d_to = today_local, today_local
    elif p == "yesterday":
        y = today_local - timedelta(days=1)
        d_from, d_to = y, y
    elif p == "last_7_days":
        d_from, d_to = today_local - timedelta(days=6), today_local
    elif p == "last_30_days":
        d_from, d_to = today_local - timedelta(days=29), today_local
    elif p == "this_month":
        d_from, d_to = today_local.replace(day=1), today_local
    elif p == "previous_month":
        first_this = today_local.replace(day=1)
        last_prev = first_this - timedelta(days=1)
        d_from, d_to = last_prev.replace(day=1), last_prev
    elif p == "this_year":
        d_from, d_to = today_local.replace(month=1, day=1), today_local
    else:
        d_from = date_from or today_local.replace(day=1)
        d_to = date_to or today_local

    if d_to < d_from:
        raise AppError("date_to cannot precede date_from.", status_code=422, code="INVALID_RANGE")
    if (d_to - d_from).days > 366:
        raise AppError(
            "Date range cannot exceed 366 days.", status_code=422, code="RANGE_TOO_LARGE"
        )

    start_utc = datetime.combine(d_from, time.min, tzinfo=tz).astimezone(UTC)
    end_utc = datetime.combine(d_to + timedelta(days=1), time.min, tzinfo=tz).astimezone(UTC)
    return d_from, d_to, start_utc, end_utc, tz_name


def record_report_audit(
    db: Session,
    *,
    tenant_id: str,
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
        ReportAccessAuditLog(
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


def _sum_payments(db: Session, *, tenant_id: str, d_from: date, d_to: date) -> Decimal:
    return _money(
        db.execute(
            select(func.coalesce(func.sum(PaymentTransaction.amount), 0)).where(
                PaymentTransaction.tenant_id == tenant_id,
                PaymentTransaction.status.in_(
                    ("SUCCESS", "PARTIALLY_PAID", "PARTIALLY_REFUNDED", "REFUNDED")
                ),
                PaymentTransaction.payment_date >= d_from,
                PaymentTransaction.payment_date <= d_to,
            )
        ).scalar_one()
    )


def _sum_refunds(db: Session, *, tenant_id: str, start_utc: datetime, end_utc: datetime) -> Decimal:
    return _money(
        db.execute(
            select(func.coalesce(func.sum(RefundTransaction.amount), 0)).where(
                RefundTransaction.tenant_id == tenant_id,
                RefundTransaction.status == "COMPLETED",
                RefundTransaction.completed_at >= start_utc,
                RefundTransaction.completed_at < end_utc,
            )
        ).scalar_one()
    )


def _sum_expenses(db: Session, *, tenant_id: str, d_from: date, d_to: date) -> Decimal:
    return _money(
        db.execute(
            select(func.coalesce(func.sum(CentreExpense.amount), 0)).where(
                CentreExpense.tenant_id == tenant_id,
                CentreExpense.status == "APPROVED",
                CentreExpense.expense_date >= d_from,
                CentreExpense.expense_date <= d_to,
            )
        ).scalar_one()
    )


# ==================== 1. Business Overview Dashboard ====================
def compute_overview(
    db: Session,
    *,
    tenant_id: str,
    include_financial: bool = True,
    preset: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
) -> dict[str, Any]:
    d_from, d_to, start_utc, end_utc, tz_name = resolve_date_range(
        db, tenant_id=tenant_id, preset=preset, date_from=date_from, date_to=date_to
    )
    _, tz = _centre_tz(db, tenant_id)
    today_local = _utcnow().astimezone(tz).date()
    today_start = datetime.combine(today_local, time.min, tzinfo=tz).astimezone(UTC)
    today_end = today_start + timedelta(days=1)
    week_start = today_local - timedelta(days=today_local.weekday())
    month_start = today_local.replace(day=1)

    # Applications SQL aggregation
    status_rows = db.execute(
        select(Application.status, func.count(Application.id))
        .where(Application.tenant_id == tenant_id)
        .group_by(Application.status)
    ).all()
    by_status = {str(st).upper(): int(cnt) for st, cnt in status_rows}
    total_apps = sum(by_status.values())
    apps_today = int(
        db.execute(
            select(func.count(Application.id)).where(
                Application.tenant_id == tenant_id,
                Application.created_at >= today_start,
                Application.created_at < today_end,
            )
        ).scalar_one()
    )
    apps_range = int(
        db.execute(
            select(func.count(Application.id)).where(
                Application.tenant_id == tenant_id,
                Application.created_at >= start_utc,
                Application.created_at < end_utc,
            )
        ).scalar_one()
    )

    apps_summary = {
        "total": total_apps,
        "created_today": apps_today,
        "created_in_period": apps_range,
        "pending": by_status.get("DRAFT", 0)
        + by_status.get("SUBMITTED", 0)
        + by_status.get("DOCUMENT_REQUIRED", 0)
        + by_status.get("DOCUMENT_VERIFICATION", 0),
        "under_review": by_status.get("UNDER_REVIEW", 0),
        "approved": by_status.get("APPROVED", 0),
        "rejected": by_status.get("REJECTED", 0),
        "completed": by_status.get("COMPLETED", 0),
        "cancelled": by_status.get("CANCELLED", 0),
    }

    # Employees SQL aggregation (no salaries exposed!)
    emp_rows = db.execute(
        select(CentreEmployee.status, func.count(CentreEmployee.id))
        .where(CentreEmployee.tenant_id == tenant_id)
        .group_by(CentreEmployee.status)
    ).all()
    emp_by_st = {str(s): int(c) for s, c in emp_rows}
    att_today = int(
        db.execute(
            select(func.count(EmployeeAttendance.id)).where(
                EmployeeAttendance.tenant_id == tenant_id,
                EmployeeAttendance.attendance_date == today_local,
                EmployeeAttendance.status.in_(("PRESENT", "LATE", "HALF_DAY")),
            )
        ).scalar_one()
    )
    pending_leaves = int(
        db.execute(
            select(func.count(EmployeeLeaveRequest.id)).where(
                EmployeeLeaveRequest.tenant_id == tenant_id,
                EmployeeLeaveRequest.status == "PENDING",
            )
        ).scalar_one()
    )

    # Documents SQL aggregation
    total_docs = int(
        db.execute(
            select(func.count(ApplicationDocument.id)).where(
                ApplicationDocument.tenant_id == tenant_id,
                ApplicationDocument.deleted_at.is_(None),
                ApplicationDocument.object_key.is_not(None),
            )
        ).scalar_one()
    )
    pending_scans = int(
        db.execute(
            select(func.count(ApplicationDocument.id)).where(
                ApplicationDocument.tenant_id == tenant_id,
                ApplicationDocument.deleted_at.is_(None),
                ApplicationDocument.scan_status.in_(("QUARANTINED", "PENDING_SCAN")),
            )
        ).scalar_one()
    )
    failed_docs = int(
        db.execute(
            select(func.count(ApplicationDocument.id)).where(
                ApplicationDocument.tenant_id == tenant_id,
                ApplicationDocument.scan_status.in_(("SCAN_FAILED", "REJECTED", "INFECTED")),
            )
        ).scalar_one()
    )
    quota = db.get(CentreStorageQuota, tenant_id)

    # Notifications SQL aggregation
    notif_rows = db.execute(
        select(NotificationDelivery.status, func.count(NotificationDelivery.id))
        .where(NotificationDelivery.tenant_id == tenant_id)
        .group_by(NotificationDelivery.status)
    ).all()
    notif_map = {str(s): int(c) for s, c in notif_rows}

    payload: dict[str, Any] = {
        "timezone": tz_name,
        "period": {"date_from": str(d_from), "date_to": str(d_to)},
        "applications": apps_summary,
        "employees": {
            "total": sum(emp_by_st.values()),
            "active": emp_by_st.get("ACTIVE", 0),
            "on_leave": emp_by_st.get("ON_LEAVE", 0),
            "today_attendance_present": att_today,
            "pending_leave_requests": pending_leaves,
        },
        "documents": {
            "total_uploaded": total_docs,
            "storage_used_bytes": int(quota.used_storage_bytes) if quota else 0,
            "storage_quota_bytes": int(quota.max_storage_bytes) if quota else 0,
            "pending_scans": pending_scans,
            "failed_or_blocked": failed_docs,
        },
        "notifications": {
            "sent": notif_map.get("SENT", 0),
            "delivered": notif_map.get("DELIVERED", 0),
            "failed": notif_map.get("FAILED", 0) + notif_map.get("DEAD_LETTER", 0),
            "pending": notif_map.get("QUEUED", 0) + notif_map.get("RETRY_PENDING", 0),
        },
        "disclaimer": (
            "Operational management dashboard computed from database records; "
            "not an audited financial statement."
        ),
    }

    if include_financial:
        gross_period = _sum_payments(db, tenant_id=tenant_id, d_from=d_from, d_to=d_to)
        refunds_period = _sum_refunds(db, tenant_id=tenant_id, start_utc=start_utc, end_utc=end_utc)
        expenses_period = _sum_expenses(db, tenant_id=tenant_id, d_from=d_from, d_to=d_to)
        expected_total = _money(
            Decimal(
                int(
                    db.execute(
                        select(func.coalesce(func.sum(Application.amount_paise), 0)).where(
                            Application.tenant_id == tenant_id,
                            Application.status != "CANCELLED",
                        )
                    ).scalar_one()
                )
            )
            / Decimal("100")
        )
        all_gross = _sum_payments(
            db, tenant_id=tenant_id, d_from=date(2000, 1, 1), d_to=date(2099, 12, 31)
        )
        all_ref = _sum_refunds(
            db,
            tenant_id=tenant_id,
            start_utc=datetime(2000, 1, 1, tzinfo=UTC),
            end_utc=datetime(2099, 12, 31, tzinfo=UTC),
        )
        all_net = max(ZERO, all_gross - all_ref)
        payload["financial"] = {
            "today_collection": _fmt(
                _sum_payments(db, tenant_id=tenant_id, d_from=today_local, d_to=today_local)
            ),
            "week_collection": _fmt(
                _sum_payments(db, tenant_id=tenant_id, d_from=week_start, d_to=today_local)
            ),
            "month_collection": _fmt(
                _sum_payments(db, tenant_id=tenant_id, d_from=month_start, d_to=today_local)
            ),
            "period_gross_collection": _fmt(gross_period),
            "period_refunds": _fmt(refunds_period),
            "period_net_collection": _fmt(gross_period - refunds_period),
            "period_approved_expenses": _fmt(expenses_period),
            "outstanding_balance": _fmt(max(ZERO, expected_total - all_net)),
            "note": (
                "Profit is intentionally omitted because statutory/accrual accounting "
                "data may be incomplete."
            ),
        }
    return payload


# ==================== 2. Application Analytics ====================
def compute_application_analytics(
    db: Session,
    *,
    tenant_id: str,
    preset: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
) -> dict[str, Any]:
    d_from, d_to, start_utc, end_utc, tz_name = resolve_date_range(
        db, tenant_id=tenant_id, preset=preset, date_from=date_from, date_to=date_to
    )
    apps = db.execute(
        select(
            Application.status,
            Application.service_category,
            Application.created_at,
            Application.completed_at,
            Application.assigned_to_user_id,
        ).where(
            Application.tenant_id == tenant_id,
            Application.created_at >= start_utc,
            Application.created_at < end_utc,
        )
    ).all()
    by_status: dict[str, int] = {}
    by_cat: dict[str, int] = {}
    by_emp: dict[str, int] = {}
    by_day: dict[str, int] = {}
    durations_h: list[float] = []
    pending_ages_h: list[float] = []
    now = _utcnow()
    _, tz = _centre_tz(db, tenant_id)

    for st, cat, created_at, completed_at, assigned_uid in apps:
        su = str(st).upper()
        by_status[su] = by_status.get(su, 0) + 1
        by_cat[str(cat)] = by_cat.get(str(cat), 0) + 1
        ekey = assigned_uid or "unassigned"
        by_emp[ekey] = by_emp.get(ekey, 0) + 1
        c1 = created_at if created_at.tzinfo else created_at.replace(tzinfo=UTC)
        day_k = str(c1.astimezone(tz).date())
        by_day[day_k] = by_day.get(day_k, 0) + 1
        if su == "COMPLETED" and completed_at:
            c2 = completed_at if completed_at.tzinfo else completed_at.replace(tzinfo=UTC)
            durations_h.append(max(0.0, (c2 - c1).total_seconds() / 3600.0))
        elif su not in {"COMPLETED", "REJECTED", "CANCELLED"}:
            pending_ages_h.append(max(0.0, (now - c1).total_seconds() / 3600.0))

    active_denom = max(0, len(apps) - by_status.get("CANCELLED", 0))
    appr_cnt = by_status.get("APPROVED", 0) + by_status.get("COMPLETED", 0)
    return {
        "timezone": tz_name,
        "period": {"date_from": str(d_from), "date_to": str(d_to)},
        "total_applications": len(apps),
        "by_status": by_status,
        "by_service_category": by_cat,
        "by_assigned_user": by_emp,
        "daily_trend": [{"date": k, "count": by_day[k]} for k in sorted(by_day)],
        "approval_rate_pct": round(appr_cnt * 100.0 / active_denom, 2) if active_denom else 0.0,
        "rejection_rate_pct": (
            round(by_status.get("REJECTED", 0) * 100.0 / active_denom, 2) if active_denom else 0.0
        ),
        "completion_rate_pct": (
            round(by_status.get("COMPLETED", 0) * 100.0 / active_denom, 2) if active_denom else 0.0
        ),
        "avg_processing_hours": (
            round(sum(durations_h) / len(durations_h), 2) if durations_h else None
        ),
        "avg_pending_age_hours": (
            round(sum(pending_ages_h) / len(pending_ages_h), 2) if pending_ages_h else None
        ),
    }


# ==================== 3. Financial Analytics (DECIMAL-Safe) ====================
def compute_financial_analytics(
    db: Session,
    *,
    tenant_id: str,
    preset: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
) -> dict[str, Any]:
    d_from, d_to, start_utc, end_utc, tz_name = resolve_date_range(
        db, tenant_id=tenant_id, preset=preset, date_from=date_from, date_to=date_to
    )
    tx_rows = db.execute(
        select(
            PaymentTransaction.payment_date,
            PaymentTransaction.method,
            PaymentTransaction.amount,
            Application.service_name,
        )
        .join(
            Application,
            (Application.tenant_id == PaymentTransaction.tenant_id)
            & (Application.id == PaymentTransaction.application_id),
        )
        .where(
            PaymentTransaction.tenant_id == tenant_id,
            PaymentTransaction.status.in_(
                ("SUCCESS", "PARTIALLY_PAID", "PARTIALLY_REFUNDED", "REFUNDED")
            ),
            PaymentTransaction.payment_date >= d_from,
            PaymentTransaction.payment_date <= d_to,
        )
    ).all()

    by_method: dict[str, Decimal] = {}
    by_day: dict[str, Decimal] = {}
    by_service: dict[str, Decimal] = {}
    gross = ZERO
    for pdate, method, amount, svc_name in tx_rows:
        amt = _money(amount)
        gross += amt
        by_method[method] = by_method.get(method, ZERO) + amt
        dk = str(pdate)
        by_day[dk] = by_day.get(dk, ZERO) + amt
        by_service[svc_name] = by_service.get(svc_name, ZERO) + amt

    refunds = _sum_refunds(db, tenant_id=tenant_id, start_utc=start_utc, end_utc=end_utc)
    expenses = _sum_expenses(db, tenant_id=tenant_id, d_from=d_from, d_to=d_to)
    return {
        "timezone": tz_name,
        "period": {"date_from": str(d_from), "date_to": str(d_to)},
        "gross_collection": _fmt(gross),
        "refunds": _fmt(refunds),
        "net_collection": _fmt(gross - refunds),
        "approved_expenses": _fmt(expenses),
        "by_payment_method": {k: _fmt(v) for k, v in by_method.items()},
        "by_service": {k: _fmt(v) for k, v in by_service.items()},
        "daily_collection_trend": [{"date": k, "amount": _fmt(by_day[k])} for k in sorted(by_day)],
        "disclaimer": (
            "Operational collection management report (not audited financial statements; "
            "profit is not computed from incomplete accounting entries)."
        ),
    }


# ==================== 4. Employee & 5. Service Analytics (Privacy-Safe) ====================
def compute_employee_analytics(
    db: Session,
    *,
    tenant_id: str,
    preset: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
) -> dict[str, Any]:
    d_from, d_to, _, _, tz_name = resolve_date_range(
        db, tenant_id=tenant_id, preset=preset, date_from=date_from, date_to=date_to
    )
    emps = db.execute(
        select(
            CentreEmployee.id,
            CentreEmployee.employee_code,
            CentreEmployee.full_name,
            CentreEmployee.user_id,
            CentreEmployee.status,
        ).where(CentreEmployee.tenant_id == tenant_id)
    ).all()

    items: list[dict[str, Any]] = []
    for eid, ecode, fname, uid, est in emps:
        att_rows = db.execute(
            select(EmployeeAttendance.status, func.count(EmployeeAttendance.id))
            .where(
                EmployeeAttendance.tenant_id == tenant_id,
                EmployeeAttendance.employee_id == eid,
                EmployeeAttendance.attendance_date >= d_from,
                EmployeeAttendance.attendance_date <= d_to,
            )
            .group_by(EmployeeAttendance.status)
        ).all()
        att_map = {str(s): int(c) for s, c in att_rows}
        assigned, completed, pending = 0, 0, 0
        if uid:
            app_rows = db.execute(
                select(Application.status, func.count(Application.id))
                .where(
                    Application.tenant_id == tenant_id,
                    Application.assigned_to_user_id == uid,
                )
                .group_by(Application.status)
            ).all()
            amap = {str(s).upper(): int(c) for s, c in app_rows}
            assigned = sum(amap.values())
            completed = amap.get("COMPLETED", 0)
            pending = assigned - completed - amap.get("REJECTED", 0) - amap.get("CANCELLED", 0)
        items.append(
            {
                "employee_id": eid,
                "employee_code": ecode,
                "full_name": fname,
                "status": est,
                "attendance": att_map,
                "workload_assigned": assigned,
                "workload_completed": completed,
                "workload_pending": pending,
            }
        )
    return {
        "timezone": tz_name,
        "period": {"date_from": str(d_from), "date_to": str(d_to)},
        "employees": items,
        "note": "Operational workload & attendance summary (no salary data; not a ranking).",
    }


def compute_service_analytics(
    db: Session,
    *,
    tenant_id: str,
    preset: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
) -> dict[str, Any]:
    d_from, d_to, start_utc, end_utc, tz_name = resolve_date_range(
        db, tenant_id=tenant_id, preset=preset, date_from=date_from, date_to=date_to
    )
    svc_rows = db.execute(
        select(Application.service_name, func.count(Application.id))
        .where(
            Application.tenant_id == tenant_id,
            Application.created_at >= start_utc,
            Application.created_at < end_utc,
        )
        .group_by(Application.service_name)
        .order_by(func.count(Application.id).desc())
    ).all()
    repeat_sub = (
        select(Application.applicant_id)
        .where(
            Application.tenant_id == tenant_id,
            Application.created_at >= start_utc,
            Application.created_at < end_utc,
        )
        .group_by(Application.applicant_id)
        .having(func.count(Application.id) > 1)
        .subquery()
    )
    repeat_count = int(db.execute(select(func.count()).select_from(repeat_sub)).scalar_one())
    return {
        "timezone": tz_name,
        "period": {"date_from": str(d_from), "date_to": str(d_to)},
        "services": [{"service_name": s, "count": int(c)} for s, c in svc_rows],
        "repeat_applicants_count": repeat_count,
        "privacy_note": "Aggregate counts only; applicant identities are excluded.",
    }


# ==================== 7. Downloadable Report Builder (14 Types) ====================
def build_report_table(
    db: Session,
    *,
    tenant_id: str,
    report_type: str,
    d_from: date,
    d_to: date,
    start_utc: datetime,
    end_utc: datetime,
) -> tuple[str, list[str], list[list[Any]], list[Any] | None]:
    rt = report_type.upper()
    if rt in {"DAILY_APPLICATION", "MONTHLY_APPLICATION", "APPLICATION_STATUS"}:
        rows = db.execute(
            select(
                Application.application_number,
                Application.service_category,
                Application.service_name,
                Application.status,
                Application.priority,
            ).where(
                Application.tenant_id == tenant_id,
                Application.created_at >= start_utc,
                Application.created_at < end_utc,
            )
        ).all()
        return (
            rt.replace("_", " ").title(),
            ["Application No", "Category", "Service", "Status", "Priority"],
            [list(r) for r in rows],
            ["Total", str(len(rows)), "", "", ""],
        )
    if rt == "SERVICE_WISE":
        rows = db.execute(
            select(Application.service_name, func.count(Application.id))
            .where(
                Application.tenant_id == tenant_id,
                Application.created_at >= start_utc,
                Application.created_at < end_utc,
            )
            .group_by(Application.service_name)
        ).all()
        return (
            "Service-Wise Report",
            ["Service Name", "Application Count"],
            [[r[0], int(r[1])] for r in rows],
            ["Total", sum(int(r[1]) for r in rows)],
        )
    if rt == "EMPLOYEE_WORKLOAD":
        ea = compute_employee_analytics(db, tenant_id=tenant_id, date_from=d_from, date_to=d_to)[
            "employees"
        ]
        return (
            "Employee Workload Report",
            ["Code", "Name", "Assigned", "Completed", "Pending"],
            [
                [
                    e["employee_code"],
                    e["full_name"],
                    e["workload_assigned"],
                    e["workload_completed"],
                    e["workload_pending"],
                ]
                for e in ea
            ],
            None,
        )
    if rt == "ATTENDANCE":
        rows = db.execute(
            select(
                CentreEmployee.employee_code,
                EmployeeAttendance.attendance_date,
                EmployeeAttendance.status,
                EmployeeAttendance.working_minutes,
            )
            .join(
                CentreEmployee,
                (CentreEmployee.tenant_id == EmployeeAttendance.tenant_id)
                & (CentreEmployee.id == EmployeeAttendance.employee_id),
            )
            .where(
                EmployeeAttendance.tenant_id == tenant_id,
                EmployeeAttendance.attendance_date >= d_from,
                EmployeeAttendance.attendance_date <= d_to,
            )
        ).all()
        return (
            "Attendance Report",
            ["Employee Code", "Date", "Status", "Working Minutes"],
            [[r[0], str(r[1]), r[2], int(r[3])] for r in rows],
            None,
        )
    if rt in {"DAILY_COLLECTION", "MONTHLY_FINANCIAL", "PAYMENT_METHOD"}:
        rows = db.execute(
            select(
                PaymentTransaction.payment_date,
                PaymentTransaction.payment_ref,
                PaymentTransaction.method,
                PaymentTransaction.status,
                PaymentTransaction.amount,
            ).where(
                PaymentTransaction.tenant_id == tenant_id,
                PaymentTransaction.payment_date >= d_from,
                PaymentTransaction.payment_date <= d_to,
                PaymentTransaction.status.in_(
                    ("SUCCESS", "PARTIALLY_PAID", "PARTIALLY_REFUNDED", "REFUNDED")
                ),
            )
        ).all()
        total_amt = sum((_money(r[4]) for r in rows), ZERO)
        return (
            rt.replace("_", " ").title(),
            ["Date", "Payment Ref", "Method", "Status", "Amount (INR)"],
            [[str(r[0]), r[1], r[2], r[3], _fmt(r[4])] for r in rows],
            ["Total", "", "", "", _fmt(total_amt)],
        )
    if rt == "REFUND":
        rows = db.execute(
            select(
                RefundTransaction.refund_reference,
                RefundTransaction.refund_type,
                RefundTransaction.status,
                RefundTransaction.amount,
            ).where(
                RefundTransaction.tenant_id == tenant_id,
                RefundTransaction.created_at >= start_utc,
                RefundTransaction.created_at < end_utc,
            )
        ).all()
        tot = sum((_money(r[3]) for r in rows), ZERO)
        return (
            "Refund Report",
            ["Refund Ref", "Type", "Status", "Amount (INR)"],
            [[r[0], r[1], r[2], _fmt(r[3])] for r in rows],
            ["Total", "", "", _fmt(tot)],
        )
    if rt == "EXPENSE":
        rows = db.execute(
            select(
                CentreExpense.expense_date,
                CentreExpense.vendor_name,
                CentreExpense.status,
                CentreExpense.amount,
            ).where(
                CentreExpense.tenant_id == tenant_id,
                CentreExpense.expense_date >= d_from,
                CentreExpense.expense_date <= d_to,
            )
        ).all()
        tot = sum((_money(r[3]) for r in rows), ZERO)
        return (
            "Expense Report",
            ["Date", "Vendor", "Status", "Amount (INR)"],
            [[str(r[0]), r[1] or "", r[2], _fmt(r[3])] for r in rows],
            ["Total", "", "", _fmt(tot)],
        )
    if rt == "OUTSTANDING_PAYMENT":
        apps = db.execute(
            select(
                Application.id,
                Application.application_number,
                Application.service_name,
                Application.amount_paise,
            ).where(Application.tenant_id == tenant_id, Application.status != "CANCELLED")
        ).all()
        out_rows: list[list[Any]] = []
        tot_rem = ZERO
        for aid, ano, sname, apaise in apps:
            exp = _money(Decimal(int(apaise or 0)) / Decimal("100"))
            paid = _money(
                db.execute(
                    select(func.coalesce(func.sum(PaymentTransaction.amount), 0)).where(
                        PaymentTransaction.tenant_id == tenant_id,
                        PaymentTransaction.application_id == aid,
                        PaymentTransaction.status.in_(
                            ("SUCCESS", "PARTIALLY_PAID", "PARTIALLY_REFUNDED", "REFUNDED")
                        ),
                    )
                ).scalar_one()
            )
            rem = max(ZERO, exp - paid)
            if rem > ZERO:
                out_rows.append([ano, sname, _fmt(exp), _fmt(paid), _fmt(rem)])
                tot_rem += rem
        return (
            "Outstanding Payment Report",
            ["Application No", "Service", "Expected", "Paid", "Balance (INR)"],
            out_rows,
            ["Total", "", "", "", _fmt(tot_rem)],
        )
    if rt == "DOCUMENT_STORAGE":
        q = db.get(CentreStorageQuota, tenant_id)
        return (
            "Document Storage Report",
            ["Used Bytes", "Quota Bytes", "Document Count"],
            [
                [
                    int(q.used_storage_bytes) if q else 0,
                    int(q.max_storage_bytes) if q else 0,
                    int(q.document_count) if q else 0,
                ]
            ],
            None,
        )
    rows = db.execute(
        select(
            NotificationDelivery.channel,
            NotificationDelivery.status,
            func.count(NotificationDelivery.id),
        )
        .where(
            NotificationDelivery.tenant_id == tenant_id,
            NotificationDelivery.created_at >= start_utc,
            NotificationDelivery.created_at < end_utc,
        )
        .group_by(NotificationDelivery.channel, NotificationDelivery.status)
    ).all()
    return (
        "Notification Delivery Report",
        ["Channel", "Status", "Count"],
        [[r[0], r[1], int(r[2])] for r in rows],
        None,
    )


def render_report_bytes(
    db: Session,
    *,
    tenant_id: str,
    report_type: str,
    export_format: str,
    d_from: date,
    d_to: date,
    start_utc: datetime,
    end_utc: datetime,
    generated_by_name: str,
) -> tuple[bytes, int, str]:
    centre = db.get(Centre, tenant_id)
    cname = centre.centre_name if centre else tenant_id
    title, cols, rows, totals = build_report_table(
        db,
        tenant_id=tenant_id,
        report_type=report_type,
        d_from=d_from,
        d_to=d_to,
        start_utc=start_utc,
        end_utc=end_utc,
    )
    drange = f"{d_from} to {d_to}"
    fmt = export_format.upper()
    if fmt == "CSV":
        data = render_csv_safe(
            title=title,
            centre_name=cname,
            date_range=drange,
            generated_by=generated_by_name,
            columns=cols,
            rows=rows,
            totals=totals,
        )
        mime = "text/csv; charset=utf-8"
    elif fmt == "XLSX":
        data = render_xlsx_safe(
            title=title,
            centre_name=cname,
            date_range=drange,
            generated_by=generated_by_name,
            columns=cols,
            rows=rows,
            totals=totals,
        )
        mime = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    else:
        data = render_pdf_numbered(
            title=title,
            centre_name=cname,
            date_range=drange,
            generated_by=generated_by_name,
            generated_at=_utcnow().strftime("%Y-%m-%d %H:%M UTC"),
            columns=cols,
            rows=rows,
            totals=totals,
        )
        mime = "application/pdf"
    return data, len(rows), mime


def generate_and_record_report(
    db: Session,
    *,
    tenant_id: str,
    actor_user_id: str,
    actor_name: str,
    report_type: str,
    export_format: str,
    preset: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    ip_address: str | None = None,
    request_id: str | None = None,
) -> GeneratedReportMetadata:
    d_from, d_to, start_utc, end_utc, _ = resolve_date_range(
        db, tenant_id=tenant_id, preset=preset, date_from=date_from, date_to=date_to
    )
    data, row_cnt, _ = render_report_bytes(
        db,
        tenant_id=tenant_id,
        report_type=report_type,
        export_format=export_format,
        d_from=d_from,
        d_to=d_to,
        start_utc=start_utc,
        end_utc=end_utc,
        generated_by_name=actor_name,
    )
    rec = GeneratedReportMetadata(
        id=str(uuid.uuid4()),
        tenant_id=tenant_id,
        report_type=report_type,
        export_format=export_format,
        date_from=d_from,
        date_to=d_to,
        object_key=None,
        sha256_checksum=hashlib.sha256(data).hexdigest(),
        row_count=row_cnt,
        byte_size=len(data),
        generated_by=actor_user_id,
        retention_until=_utcnow() + timedelta(days=90),
    )
    db.add(rec)
    db.flush()
    record_report_audit(
        db,
        tenant_id=tenant_id,
        actor_user_id=actor_user_id,
        event_type="REPORT_GENERATED",
        resource_type="generated_report",
        resource_id=rec.id,
        ip_address=ip_address,
        request_id=request_id,
        metadata={"report_type": report_type, "format": export_format, "rows": row_cnt},
    )
    db.commit()
    return rec


# ==================== 8. Scheduled Reports ====================
def create_schedule(
    db: Session,
    *,
    tenant_id: str,
    actor_user_id: str,
    report_type: str,
    export_format: str,
    cadence: str,
    recipients: list[str],
) -> ScheduledReport:
    now = _utcnow()
    delta = {"DAILY": 1, "WEEKLY": 7, "MONTHLY": 30}[cadence]
    row = ScheduledReport(
        tenant_id=tenant_id,
        report_type=report_type,
        export_format=export_format,
        cadence=cadence,
        recipients_json=json.dumps([r.strip().lower() for r in recipients if r.strip()]),
        next_run_at=now + timedelta(days=delta),
        created_by=actor_user_id,
    )
    db.add(row)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise AppError(
            "An identical schedule already exists for this centre.",
            status_code=409,
            code="DUPLICATE_SCHEDULE",
        ) from exc
    return row


# ==================== 9. Rule-Based Business Insights (Zero Fake AI) ====================
def compute_business_insights(db: Session, *, tenant_id: str) -> list[dict[str, Any]]:
    now = _utcnow()
    cur_start = now - timedelta(days=7)
    prev_start = now - timedelta(days=14)
    period_label = f"{cur_start.date()}..{now.date()} vs {prev_start.date()}..{cur_start.date()}"
    insights: list[dict[str, Any]] = []

    cur_pending = int(
        db.execute(
            select(func.count(Application.id)).where(
                Application.tenant_id == tenant_id,
                Application.status.in_(
                    ("DRAFT", "SUBMITTED", "DOCUMENT_REQUIRED", "DOCUMENT_VERIFICATION")
                ),
                Application.created_at >= cur_start,
            )
        ).scalar_one()
    )
    prev_pending = int(
        db.execute(
            select(func.count(Application.id)).where(
                Application.tenant_id == tenant_id,
                Application.status.in_(
                    ("DRAFT", "SUBMITTED", "DOCUMENT_REQUIRED", "DOCUMENT_VERIFICATION")
                ),
                Application.created_at >= prev_start,
                Application.created_at < cur_start,
            )
        ).scalar_one()
    )
    if cur_pending > prev_pending:
        insights.append(
            {
                "insight_code": "PENDING_APPS_INCREASED",
                "severity": "WARNING",
                "title": "Pending applications increased",
                "detail": (
                    f"Pending applications rose from {prev_pending} to {cur_pending} "
                    "compared with the previous 7-day window."
                ),
                "metric_current": str(cur_pending),
                "metric_previous": str(prev_pending),
                "comparison_period": period_label,
            }
        )

    cur_upi = _money(
        db.execute(
            select(func.coalesce(func.sum(PaymentTransaction.amount), 0)).where(
                PaymentTransaction.tenant_id == tenant_id,
                PaymentTransaction.method == "UPI",
                PaymentTransaction.status.in_(("SUCCESS", "PARTIALLY_PAID")),
                PaymentTransaction.payment_date >= cur_start.date(),
            )
        ).scalar_one()
    )
    prev_upi = _money(
        db.execute(
            select(func.coalesce(func.sum(PaymentTransaction.amount), 0)).where(
                PaymentTransaction.tenant_id == tenant_id,
                PaymentTransaction.method == "UPI",
                PaymentTransaction.status.in_(("SUCCESS", "PARTIALLY_PAID")),
                PaymentTransaction.payment_date >= prev_start.date(),
                PaymentTransaction.payment_date < cur_start.date(),
            )
        ).scalar_one()
    )
    if cur_upi > prev_upi:
        insights.append(
            {
                "insight_code": "UPI_COLLECTION_INCREASED",
                "severity": "INFO",
                "title": "UPI collections increased",
                "detail": f"UPI collections rose from INR {_fmt(prev_upi)} to INR {_fmt(cur_upi)}.",
                "metric_current": _fmt(cur_upi),
                "metric_previous": _fmt(prev_upi),
                "comparison_period": period_label,
            }
        )

    cur_nf = int(
        db.execute(
            select(func.count(NotificationDelivery.id)).where(
                NotificationDelivery.tenant_id == tenant_id,
                NotificationDelivery.status.in_(("FAILED", "DEAD_LETTER")),
                NotificationDelivery.created_at >= cur_start,
            )
        ).scalar_one()
    )
    prev_nf = int(
        db.execute(
            select(func.count(NotificationDelivery.id)).where(
                NotificationDelivery.tenant_id == tenant_id,
                NotificationDelivery.status.in_(("FAILED", "DEAD_LETTER")),
                NotificationDelivery.created_at >= prev_start,
                NotificationDelivery.created_at < cur_start,
            )
        ).scalar_one()
    )
    if cur_nf > prev_nf:
        insights.append(
            {
                "insight_code": "NOTIFICATION_FAILURES_INCREASED",
                "severity": "WARNING",
                "title": "Notification delivery failures increased",
                "detail": (f"Failed/dead-letter deliveries rose from {prev_nf} to {cur_nf}."),
                "metric_current": str(cur_nf),
                "metric_previous": str(prev_nf),
                "comparison_period": period_label,
            }
        )

    for ins in insights:
        db.add(BusinessInsightRecord(tenant_id=tenant_id, **ins))
    if insights:
        db.commit()
    return insights
