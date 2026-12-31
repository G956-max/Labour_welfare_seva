"""Phase 6 DECIMAL-safe payments, receipts, refunds, expenses, cash & reports service."""

from __future__ import annotations

import hashlib
import json
import threading
import time
import uuid
from datetime import UTC, date, datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session

from app.core.auth_security import mask_ip
from app.core.config import get_settings
from app.core.exceptions import AppError, NotFoundError
from app.models.auth import AuthUser
from app.models.finance import (
    CashMovement,
    CentreExpense,
    DailyCashSession,
    ExpenseApproval,
    FinancialAuditLog,
    PaymentAllocation,
    PaymentReceipt,
    PaymentTransaction,
    PaymentWebhookEvent,
    ReceiptNumberSequence,
    RefundTransaction,
)
from app.models.tenant import Applicant, Application, Centre, CentreSetting
from app.services.notification_service import NotificationService
from app.utils.redaction import redact_value

_notif = NotificationService()

ZERO = Decimal("0.00")
_SQLITE_PAY_LOCK = threading.Lock()
_IST = timezone(timedelta(hours=5, minutes=30))


def _utcnow() -> datetime:
    return datetime.now(tz=UTC)


def _ist_today(dt: datetime | None = None) -> date:
    return (dt or _utcnow()).astimezone(_IST).date()


def _money(val: Decimal | int | str | None) -> Decimal:
    if val is None:
        return ZERO
    if isinstance(val, bool | float):
        raise ValueError("Float/bool forbidden for monetary arithmetic.")
    return Decimal(str(val)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _fmt(val: Decimal | None) -> str:
    return f"{_money(val):.2f}"


def record_financial_audit(
    db: Session,
    *,
    tenant_id: str,
    actor_user_id: str | None,
    event_type: str,
    resource_type: str,
    resource_id: str | None = None,
    outcome: str = "SUCCESS",
    ip_address: str | None = None,
    request_id: str | None = None,
    metadata: dict[str, Any] | None = None,
) -> None:
    safe = json.dumps(redact_value(metadata or {})) if metadata else None
    db.add(
        FinancialAuditLog(
            tenant_id=tenant_id,
            actor_user_id=actor_user_id,
            event_type=event_type,
            resource_type=resource_type,
            resource_id=resource_id,
            outcome=outcome,
            ip_masked=mask_ip(ip_address),
            request_id=request_id,
            metadata_json=safe,
        )
    )


_SQLITE_RCP_LOCK = threading.Lock()


def next_receipt_number(db: Session, *, tenant_id: str, year: int | None = None) -> str:
    """Concurrency-safe per-tenant yearly receipt number sequence (never COUNT(*)+1)."""
    yr = year or _utcnow().year
    settings_row = db.get(CentreSetting, tenant_id)
    prefix = (settings_row.receipt_prefix if settings_row else "RCP").strip().upper() or "RCP"

    if db.get_bind().dialect.name == "postgresql":
        seq = db.execute(
            text(
                "INSERT INTO receipt_number_sequences (tenant_id, year, prefix, last_number) "
                "VALUES (:tid, :yr, :pfx, 1) "
                "ON CONFLICT (tenant_id, year) DO UPDATE "
                "SET last_number = receipt_number_sequences.last_number + 1, "
                "    updated_at = NOW() "
                "RETURNING last_number"
            ),
            {"tid": tenant_id, "yr": yr, "pfx": prefix},
        ).scalar_one()
        return f"{prefix}-{yr}-{int(seq):06d}"

    # SQLite fallback: serialize local test-thread access without rolling back outer transactions.
    with _SQLITE_RCP_LOCK:
        for attempt in range(25):
            try:
                with db.begin_nested():
                    row = db.execute(
                        select(ReceiptNumberSequence).where(
                            ReceiptNumberSequence.tenant_id == tenant_id,
                            ReceiptNumberSequence.year == yr,
                        )
                    ).scalar_one_or_none()
                    if row is None:
                        db.execute(
                            text(
                                "INSERT INTO receipt_number_sequences "
                                "(tenant_id, year, prefix, last_number) "
                                "VALUES (:tid, :yr, :pfx, 1)"
                            ),
                            {"tid": tenant_id, "yr": yr, "pfx": prefix},
                        )
                        return f"{prefix}-{yr}-{1:06d}"
                    val = db.execute(
                        text(
                            "UPDATE receipt_number_sequences SET last_number = last_number + 1 "
                            "WHERE tenant_id = :tid AND year = :yr RETURNING last_number"
                        ),
                        {"tid": tenant_id, "yr": yr},
                    ).scalar_one()
                    return f"{prefix}-{yr}-{int(val):06d}"
            except (IntegrityError, OperationalError):
                if attempt == 24:
                    raise
                time.sleep(0.01 * (attempt + 1))
    raise RuntimeError("Failed to allocate receipt number.")


def _application_net_paid(db: Session, *, tenant_id: str, application_id: str) -> Decimal:
    gross = _money(
        db.execute(
            select(func.coalesce(func.sum(PaymentTransaction.amount), 0)).where(
                PaymentTransaction.tenant_id == tenant_id,
                PaymentTransaction.application_id == application_id,
                PaymentTransaction.status.in_(("SUCCESS", "PARTIALLY_PAID", "PARTIALLY_REFUNDED")),
            )
        ).scalar_one()
    )
    refunded = _money(
        db.execute(
            select(func.coalesce(func.sum(RefundTransaction.amount), 0))
            .join(
                PaymentTransaction,
                (PaymentTransaction.tenant_id == RefundTransaction.tenant_id)
                & (PaymentTransaction.id == RefundTransaction.payment_id),
            )
            .where(
                RefundTransaction.tenant_id == tenant_id,
                PaymentTransaction.application_id == application_id,
                RefundTransaction.status == "COMPLETED",
            )
        ).scalar_one()
    )
    return max(ZERO, gross - refunded)


def _apply_cash_movement_if_open(
    db: Session,
    *,
    tenant_id: str,
    target_date: date,
    movement_type: str,
    amount: Decimal,
    reference_type: str,
    reference_id: str,
    actor_user_id: str,
    note: str = "",
) -> None:
    session = db.execute(
        select(DailyCashSession).where(
            DailyCashSession.tenant_id == tenant_id,
            DailyCashSession.session_date == target_date,
        )
    ).scalar_one_or_none()
    if session is None:
        return
    if session.status == "CLOSED":
        raise AppError(
            "Daily cash session for this date is closed; modifications require adjustment.",
            status_code=409,
            code="CASH_SESSION_CLOSED",
        )
    amt = _money(amount)
    db.add(
        CashMovement(
            tenant_id=tenant_id,
            session_id=session.id,
            movement_type=movement_type,
            amount=amt,
            reference_type=reference_type,
            reference_id=reference_id,
            note=note[:300],
            recorded_by=actor_user_id,
        )
    )
    if movement_type == "COLLECTION":
        session.cash_collections = _money(session.cash_collections) + amt
    elif movement_type == "EXPENSE":
        session.cash_expenses = _money(session.cash_expenses) + amt
    elif movement_type == "REFUND":
        session.cash_refunds = _money(session.cash_refunds) + amt
    elif movement_type == "WITHDRAWAL":
        session.cash_withdrawals = _money(session.cash_withdrawals) + amt
    session.expected_closing_cash = (
        _money(session.opening_cash)
        + _money(session.cash_collections)
        - _money(session.cash_expenses)
        - _money(session.cash_refunds)
        - _money(session.cash_withdrawals)
    )


def _serialize_payment(
    tx: PaymentTransaction,
    *,
    receipt_number: str | None = None,
    remaining_balance: Decimal | None = None,
) -> dict[str, Any]:
    return {
        "id": tx.id,
        "tenant_id": tx.tenant_id,
        "application_id": tx.application_id,
        "applicant_id": tx.applicant_id,
        "payment_ref": tx.payment_ref,
        "receipt_number": receipt_number,
        "amount": _fmt(tx.amount),
        "service_charge_amount": _fmt(tx.service_charge_amount),
        "govt_fee_amount": _fmt(tx.govt_fee_amount),
        "currency": tx.currency,
        "method": tx.method,
        "status": tx.status,
        "is_manual_entry": tx.is_manual_entry,
        "provider": tx.provider,
        "transaction_reference": tx.transaction_reference,
        "payment_date": tx.payment_date,
        "received_by": tx.received_by,
        "notes": tx.notes,
        "remaining_balance": _fmt(remaining_balance) if remaining_balance is not None else None,
        "created_at": tx.created_at if tx.created_at.tzinfo else tx.created_at.replace(tzinfo=UTC),
    }


def record_application_payment(
    db: Session,
    *,
    tenant_id: str,
    application_id: str,
    actor: AuthUser,
    amount: Decimal,
    service_charge_amount: Decimal | None,
    govt_fee_amount: Decimal | None,
    method: str,
    payment_date: date | None,
    transaction_reference: str | None,
    notes: str,
    idempotency_key: str | None,
    ip_address: str | None,
    request_id: str | None,
) -> tuple[dict[str, Any], bool]:
    amt = _money(amount)
    if amt <= ZERO:
        raise AppError(
            "Payment amount must be greater than zero.", status_code=422, code="INVALID_AMOUNT"
        )

    if service_charge_amount is not None or govt_fee_amount is not None:
        svc_amt = _money(service_charge_amount)
        gov_amt = _money(govt_fee_amount)
        if svc_amt + gov_amt != amt:
            raise AppError(
                "service_charge_amount + govt_fee_amount must equal total payment amount.",
                status_code=422,
                code="INVALID_FEE_SPLIT",
            )
    else:
        svc_amt = amt
        gov_amt = ZERO

    clean_idem = (idempotency_key or "").strip() or None
    if clean_idem:
        existing = db.execute(
            select(PaymentTransaction).where(
                PaymentTransaction.tenant_id == tenant_id,
                PaymentTransaction.idempotency_key == clean_idem,
            )
        ).scalar_one_or_none()
        if existing is not None:
            rcpt = db.execute(
                select(PaymentReceipt.receipt_number).where(
                    PaymentReceipt.payment_id == existing.id
                )
            ).scalar_one_or_none()
            return _serialize_payment(existing, receipt_number=rcpt), True

    # Lock application row on PostgreSQL to prevent concurrent overpayments.
    app_stmt = select(Application).where(
        Application.id == application_id, Application.tenant_id == tenant_id
    )
    if db.get_bind().dialect.name == "postgresql":
        app_stmt = app_stmt.with_for_update()
    app_row = db.execute(app_stmt).scalar_one_or_none()
    if app_row is None:
        raise NotFoundError("Application not found.")

    pay_date = payment_date or _ist_today()
    is_sqlite = db.get_bind().dialect.name == "sqlite"
    lock_ctx = _SQLITE_PAY_LOCK if is_sqlite else None
    if lock_ctx is not None:
        lock_ctx.acquire()
    try:
        prior_paid = _application_net_paid(db, tenant_id=tenant_id, application_id=app_row.id)
        expected_total = _money(Decimal(app_row.amount_paise) / Decimal("100"))

        if expected_total > ZERO and prior_paid + amt > expected_total:
            raise AppError(
                f"Payment exceeds remaining balance ({_fmt(expected_total - prior_paid)} INR).",
                status_code=409,
                code="OVERPAYMENT_REJECTED",
            )

        remaining = (
            max(ZERO, expected_total - (prior_paid + amt)) if expected_total > ZERO else ZERO
        )
        status = "PARTIALLY_PAID" if expected_total > ZERO and remaining > ZERO else "SUCCESS"
        now = _utcnow()
        pay_ref = f"PAY-{uuid.uuid4().hex[:10].upper()}"

        tx = PaymentTransaction(
            tenant_id=tenant_id,
            application_id=app_row.id,
            applicant_id=app_row.applicant_id,
            payment_ref=pay_ref,
            amount=amt,
            service_charge_amount=svc_amt,
            govt_fee_amount=gov_amt,
            currency="INR",
            method=method,
            status=status,
            is_manual_entry=True,
            provider="MANUAL",
            transaction_reference=(transaction_reference or "").strip() or None,
            idempotency_key=clean_idem,
            payment_date=pay_date,
            received_by=actor.id,
            verified_by=actor.id,
            verified_at=now,
            notes=notes.strip(),
        )
        db.add(tx)
        db.flush()
        # Post-flush balance invariant check guards against any race before commit.
        if (
            expected_total > ZERO
            and _application_net_paid(db, tenant_id=tenant_id, application_id=app_row.id)
            > expected_total
        ):
            db.rollback()
            raise AppError(
                "Concurrent payment exceeded remaining application balance.",
                status_code=409,
                code="OVERPAYMENT_REJECTED",
            )
        db.add(
            PaymentAllocation(
                tenant_id=tenant_id,
                payment_id=tx.id,
                application_id=app_row.id,
                allocated_amount=amt,
            )
        )

        rcpt_no = next_receipt_number(db, tenant_id=tenant_id, year=pay_date.year)
        db.add(
            PaymentReceipt(
                tenant_id=tenant_id,
                payment_id=tx.id,
                receipt_number=rcpt_no,
                amount_received=amt,
                service_charge_amount=svc_amt,
                govt_fee_amount=gov_amt,
                previous_paid_amount=prior_paid,
                remaining_balance=remaining,
                status="ISSUED",
                issued_by=actor.id,
                issued_at=now,
            )
        )

        if method == "CASH":
            _apply_cash_movement_if_open(
                db,
                tenant_id=tenant_id,
                target_date=pay_date,
                movement_type="COLLECTION",
                amount=amt,
                reference_type="payment_transaction",
                reference_id=tx.id,
                actor_user_id=actor.id,
                note=f"Cash received {pay_ref}",
            )

        record_financial_audit(
            db,
            tenant_id=tenant_id,
            actor_user_id=actor.id,
            event_type="PAYMENT_RECORDED",
            resource_type="payment_transaction",
            resource_id=tx.id,
            ip_address=ip_address,
            request_id=request_id,
            metadata={
                "method": method,
                "status": status,
                "amount": _fmt(amt),
                "receipt_no": rcpt_no,
            },
        )
        record_financial_audit(
            db,
            tenant_id=tenant_id,
            actor_user_id=actor.id,
            event_type="RECEIPT_GENERATED",
            resource_type="payment_receipt",
            resource_id=rcpt_no,
            ip_address=ip_address,
            request_id=request_id,
        )
        db.commit()
    finally:
        if lock_ctx is not None:
            lock_ctx.release()
    result = _serialize_payment(tx, receipt_number=rcpt_no, remaining_balance=remaining)
    pay_evt = "PARTIAL_PAYMENT_RECEIVED" if remaining > ZERO else "PAYMENT_RECEIVED"
    cfg = get_settings()
    _notif.emit_payment_event(
        db,
        settings=cfg,
        tenant_id=tenant_id,
        payment_id=tx.id,
        event_type=pay_evt,
        request_id=request_id,
    )
    _notif.emit_payment_event(
        db,
        settings=cfg,
        tenant_id=tenant_id,
        payment_id=tx.id,
        event_type="RECEIPT_GENERATED",
        request_id=request_id,
    )
    return result, False


def get_receipt_pdf_context(db: Session, *, tenant_id: str, payment_id: str) -> dict[str, Any]:
    row = db.execute(
        select(
            PaymentTransaction, PaymentReceipt, Centre, Application, Applicant, AuthUser.full_name
        )
        .join(
            PaymentReceipt,
            (PaymentReceipt.tenant_id == PaymentTransaction.tenant_id)
            & (PaymentReceipt.payment_id == PaymentTransaction.id),
        )
        .join(Centre, Centre.id == PaymentTransaction.tenant_id)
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
        .join(AuthUser, AuthUser.id == PaymentTransaction.received_by)
        .where(PaymentTransaction.tenant_id == tenant_id, PaymentTransaction.id == payment_id)
    ).one_or_none()
    if row is None:
        raise NotFoundError("Payment receipt not found.")
    tx, rcpt, centre, app_row, applicant, receiver_name = row
    return {
        "receipt_number": rcpt.receipt_number,
        "issued_at": str(rcpt.issued_at),
        "status": rcpt.status,
        "centre_name": centre.centre_name,
        "centre_code": centre.centre_code,
        "centre_address": centre.address,
        "centre_phone": centre.business_phone,
        "centre_email": centre.business_email,
        "applicant_name": applicant.full_name,
        "application_number": app_row.application_number,
        "service_name": app_row.service_name,
        "payment_ref": tx.payment_ref,
        "payment_method": tx.method,
        "received_by_name": receiver_name,
        "amount_received": _fmt(rcpt.amount_received),
        "service_charge_amount": _fmt(rcpt.service_charge_amount),
        "govt_fee_amount": _fmt(rcpt.govt_fee_amount),
        "previous_paid_amount": _fmt(rcpt.previous_paid_amount),
        "remaining_balance": _fmt(rcpt.remaining_balance),
    }


def create_and_complete_manual_refund(
    db: Session,
    *,
    tenant_id: str,
    payment_id: str,
    actor: AuthUser,
    amount: Decimal,
    reason: str,
    idempotency_key: str | None,
    ip_address: str | None,
    request_id: str | None,
) -> tuple[RefundTransaction, bool]:
    amt = _money(amount)
    if amt <= ZERO:
        raise AppError(
            "Refund amount must be greater than zero.", status_code=422, code="INVALID_AMOUNT"
        )

    clean_idem = (idempotency_key or "").strip() or None
    if clean_idem:
        dup = db.execute(
            select(RefundTransaction).where(
                RefundTransaction.tenant_id == tenant_id,
                RefundTransaction.idempotency_key == clean_idem,
            )
        ).scalar_one_or_none()
        if dup is not None:
            return dup, True

    stmt = select(PaymentTransaction).where(
        PaymentTransaction.tenant_id == tenant_id, PaymentTransaction.id == payment_id
    )
    if db.get_bind().dialect.name == "postgresql":
        stmt = stmt.with_for_update()
    tx = db.execute(stmt).scalar_one_or_none()
    if tx is None:
        raise NotFoundError("Payment transaction not found.")
    if tx.status not in {"SUCCESS", "PARTIALLY_PAID", "PARTIALLY_REFUNDED"}:
        raise AppError(
            "Payment is not eligible for refund.", status_code=409, code="REFUND_NOT_ALLOWED"
        )

    already_refunded = _money(
        db.execute(
            select(func.coalesce(func.sum(RefundTransaction.amount), 0)).where(
                RefundTransaction.tenant_id == tenant_id,
                RefundTransaction.payment_id == tx.id,
                RefundTransaction.status == "COMPLETED",
            )
        ).scalar_one()
    )
    max_refundable = _money(tx.amount) - already_refunded
    if amt > max_refundable:
        raise AppError(
            f"Refund exceeds remaining refundable amount ({_fmt(max_refundable)} INR).",
            status_code=409,
            code="REFUND_EXCEEDS_PAYMENT",
        )

    now = _utcnow()
    rtype = "FULL" if amt == max_refundable and already_refunded == ZERO else "PARTIAL"
    ref_tx = RefundTransaction(
        tenant_id=tenant_id,
        payment_id=tx.id,
        refund_reference=f"RFD-{uuid.uuid4().hex[:10].upper()}",
        refund_type=rtype,
        amount=amt,
        status="COMPLETED",
        is_manual_refund=True,
        reason=reason.strip(),
        idempotency_key=clean_idem,
        requested_by=actor.id,
        approved_by=actor.id,
        approved_at=now,
        completed_at=now,
    )
    db.add(ref_tx)
    new_total_ref = already_refunded + amt
    tx.status = "REFUNDED" if new_total_ref == _money(tx.amount) else "PARTIALLY_REFUNDED"

    if tx.method == "CASH":
        _apply_cash_movement_if_open(
            db,
            tenant_id=tenant_id,
            target_date=_ist_today(now),
            movement_type="REFUND",
            amount=amt,
            reference_type="refund_transaction",
            reference_id=ref_tx.refund_reference,
            actor_user_id=actor.id,
            note=f"Manual cash refund: {reason.strip()[:120]}",
        )

    record_financial_audit(
        db,
        tenant_id=tenant_id,
        actor_user_id=actor.id,
        event_type="REFUND_COMPLETED",
        resource_type="refund_transaction",
        resource_id=ref_tx.refund_reference,
        ip_address=ip_address,
        request_id=request_id,
        metadata={"amount": _fmt(amt), "type": rtype, "manual": True},
    )
    db.commit()
    _notif.emit_payment_event(
        db,
        settings=get_settings(),
        tenant_id=tenant_id,
        payment_id=tx.id,
        event_type="REFUND_COMPLETED",
        refund_id=ref_tx.id,
        request_id=request_id,
    )
    return ref_tx, False


# ==================== Expenses ====================
def create_expense(
    db: Session,
    *,
    tenant_id: str,
    actor: AuthUser,
    payload: dict[str, Any],
    ip_address: str | None,
    request_id: str | None,
) -> CentreExpense:
    exp = CentreExpense(
        tenant_id=tenant_id,
        category=payload["category"].strip().upper(),
        description=payload["description"].strip(),
        amount=_money(payload["amount"]),
        expense_date=payload["expense_date"],
        payment_method=payload["payment_method"],
        vendor_name=(payload.get("vendor_name") or "").strip(),
        reference_no=(payload.get("reference_no") or "").strip() or None,
        attachment_document_id=payload.get("attachment_document_id"),
        status="PENDING",
        created_by=actor.id,
    )
    db.add(exp)
    db.flush()
    record_financial_audit(
        db,
        tenant_id=tenant_id,
        actor_user_id=actor.id,
        event_type="EXPENSE_CREATED",
        resource_type="centre_expense",
        resource_id=exp.id,
        ip_address=ip_address,
        request_id=request_id,
        metadata={"amount": _fmt(exp.amount), "category": exp.category},
    )
    db.commit()
    return exp


def decide_expense(
    db: Session,
    *,
    tenant_id: str,
    expense_id: str,
    actor: AuthUser,
    decision: str,
    reason: str,
    ip_address: str | None,
    request_id: str | None,
) -> CentreExpense:
    exp = db.execute(
        select(CentreExpense).where(
            CentreExpense.tenant_id == tenant_id, CentreExpense.id == expense_id
        )
    ).scalar_one_or_none()
    if exp is None:
        raise NotFoundError("Expense not found.")
    if exp.status == "PENDING" and decision in {"APPROVED", "REJECTED"}:
        exp.status = decision
        exp.approved_by = actor.id
        exp.approved_at = _utcnow()
        if decision == "REJECTED":
            exp.rejection_reason = reason.strip()[:400] or "Rejected"
        if decision == "APPROVED" and exp.payment_method == "CASH":
            _apply_cash_movement_if_open(
                db,
                tenant_id=tenant_id,
                target_date=exp.expense_date,
                movement_type="EXPENSE",
                amount=exp.amount,
                reference_type="centre_expense",
                reference_id=exp.id,
                actor_user_id=actor.id,
                note=exp.description[:120],
            )
    elif exp.status == "APPROVED" and decision == "REVERSED":
        exp.status = "REVERSED"
        exp.rejection_reason = reason.strip()[:400] or "Reversed"
        if exp.payment_method == "CASH":
            # Reverse original cash outflow by recording a compensating COLLECTION movement.
            _apply_cash_movement_if_open(
                db,
                tenant_id=tenant_id,
                target_date=exp.expense_date,
                movement_type="COLLECTION",
                amount=exp.amount,
                reference_type="centre_expense_reversal",
                reference_id=exp.id,
                actor_user_id=actor.id,
                note=f"Reversal: {exp.description[:100]}",
            )
    else:
        raise AppError("Invalid expense status transition.", status_code=409, code="INVALID_STATUS")

    db.add(
        ExpenseApproval(
            tenant_id=tenant_id,
            expense_id=exp.id,
            decided_by=actor.id,
            decision=decision,
            reason=reason.strip(),
        )
    )
    record_financial_audit(
        db,
        tenant_id=tenant_id,
        actor_user_id=actor.id,
        event_type=f"EXPENSE_{decision}",
        resource_type="centre_expense",
        resource_id=exp.id,
        ip_address=ip_address,
        request_id=request_id,
    )
    db.commit()
    return exp


# ==================== Daily Cash Sessions ====================
def open_cash_session(
    db: Session,
    *,
    tenant_id: str,
    actor: AuthUser,
    session_date: date,
    opening_cash: Decimal,
    ip_address: str | None,
    request_id: str | None,
) -> DailyCashSession:
    existing = db.execute(
        select(DailyCashSession).where(
            DailyCashSession.tenant_id == tenant_id,
            DailyCashSession.session_date == session_date,
        )
    ).scalar_one_or_none()
    if existing is not None:
        raise AppError(
            "Cash session already exists for this date.", status_code=409, code="CONFLICT"
        )
    opening = _money(opening_cash)
    sess = DailyCashSession(
        tenant_id=tenant_id,
        session_date=session_date,
        opening_cash=opening,
        expected_closing_cash=opening,
        status="OPEN",
        opened_by=actor.id,
    )
    db.add(sess)
    db.flush()
    record_financial_audit(
        db,
        tenant_id=tenant_id,
        actor_user_id=actor.id,
        event_type="CASH_SESSION_OPENED",
        resource_type="daily_cash_session",
        resource_id=sess.id,
        ip_address=ip_address,
        request_id=request_id,
        metadata={"date": str(session_date), "opening_cash": _fmt(opening)},
    )
    db.commit()
    return sess


def close_cash_session(
    db: Session,
    *,
    tenant_id: str,
    actor: AuthUser,
    session_date: date,
    actual_closing_cash: Decimal,
    closing_notes: str,
    ip_address: str | None,
    request_id: str | None,
) -> DailyCashSession:
    sess = db.execute(
        select(DailyCashSession).where(
            DailyCashSession.tenant_id == tenant_id,
            DailyCashSession.session_date == session_date,
        )
    ).scalar_one_or_none()
    if sess is None:
        raise NotFoundError("Cash session not found for this date.")
    if sess.status == "CLOSED":
        raise AppError(
            "Cash session is already closed.", status_code=409, code="CASH_SESSION_CLOSED"
        )

    expected = (
        _money(sess.opening_cash)
        + _money(sess.cash_collections)
        - _money(sess.cash_expenses)
        - _money(sess.cash_refunds)
        - _money(sess.cash_withdrawals)
    )
    actual = _money(actual_closing_cash)
    sess.expected_closing_cash = expected
    sess.actual_closing_cash = actual
    sess.cash_difference = actual - expected
    sess.closing_notes = closing_notes.strip()
    sess.status = "CLOSED"
    sess.closed_by = actor.id
    sess.closed_at = _utcnow()
    record_financial_audit(
        db,
        tenant_id=tenant_id,
        actor_user_id=actor.id,
        event_type="CASH_SESSION_CLOSED",
        resource_type="daily_cash_session",
        resource_id=sess.id,
        ip_address=ip_address,
        request_id=request_id,
        metadata={
            "expected": _fmt(expected),
            "actual": _fmt(actual),
            "diff": _fmt(actual - expected),
        },
    )
    db.commit()
    return sess


def record_cash_withdrawal(
    db: Session,
    *,
    tenant_id: str,
    actor: AuthUser,
    session_date: date,
    amount: Decimal,
    note: str,
) -> DailyCashSession:
    _apply_cash_movement_if_open(
        db,
        tenant_id=tenant_id,
        target_date=session_date,
        movement_type="WITHDRAWAL",
        amount=amount,
        reference_type="cash_withdrawal",
        reference_id=uuid.uuid4().hex[:12],
        actor_user_id=actor.id,
        note=note,
    )
    sess = db.execute(
        select(DailyCashSession).where(
            DailyCashSession.tenant_id == tenant_id,
            DailyCashSession.session_date == session_date,
        )
    ).scalar_one_or_none()
    if sess is None:
        raise NotFoundError("Open cash session not found for this date.")
    db.commit()
    return sess


# ==================== Financial Summary & Reports ====================
def compute_financial_summary(
    db: Session,
    *,
    tenant_id: str,
    date_from: date | None = None,
    date_to: date | None = None,
    method_filter: str | None = None,
) -> dict[str, Any]:
    today = _ist_today()
    week_start = today - timedelta(days=today.weekday())
    month_start = today.replace(day=1)

    stmt = select(PaymentTransaction).where(PaymentTransaction.tenant_id == tenant_id)
    if date_from:
        stmt = stmt.where(PaymentTransaction.payment_date >= date_from)
    if date_to:
        stmt = stmt.where(PaymentTransaction.payment_date <= date_to)
    if method_filter:
        stmt = stmt.where(PaymentTransaction.method == method_filter.upper())

    txs = list(db.execute(stmt).scalars().all())
    valid_statuses = {"SUCCESS", "PARTIALLY_PAID", "PARTIALLY_REFUNDED", "REFUNDED"}

    gross = today_col = week_col = month_col = pending = ZERO
    by_method = {m: ZERO for m in ("CASH", "UPI", "CARD", "BANK_TRANSFER", "OTHER")}
    for tx in txs:
        amt = _money(tx.amount)
        if tx.status in valid_statuses:
            gross += amt
            if tx.method in by_method:
                by_method[tx.method] += amt
            if tx.payment_date == today:
                today_col += amt
            if tx.payment_date >= week_start:
                week_col += amt
            if tx.payment_date >= month_start:
                month_col += amt
        elif tx.status in {"PENDING", "PROCESSING"}:
            pending += amt

    ref_stmt = select(func.coalesce(func.sum(RefundTransaction.amount), 0)).where(
        RefundTransaction.tenant_id == tenant_id, RefundTransaction.status == "COMPLETED"
    )
    if method_filter:
        ref_stmt = ref_stmt.join(
            PaymentTransaction,
            (PaymentTransaction.tenant_id == RefundTransaction.tenant_id)
            & (PaymentTransaction.id == RefundTransaction.payment_id),
        ).where(PaymentTransaction.method == method_filter.upper())
    if date_from:
        start_utc = datetime(
            date_from.year, date_from.month, date_from.day, tzinfo=_IST
        ).astimezone(UTC)
        ref_stmt = ref_stmt.where(
            func.coalesce(RefundTransaction.completed_at, RefundTransaction.created_at) >= start_utc
        )
    if date_to:
        end_utc = datetime(
            date_to.year, date_to.month, date_to.day, 23, 59, 59, 999999, tzinfo=_IST
        ).astimezone(UTC)
        ref_stmt = ref_stmt.where(
            func.coalesce(RefundTransaction.completed_at, RefundTransaction.created_at) <= end_utc
        )
    total_refunds = _money(db.execute(ref_stmt).scalar_one())

    exp_stmt = select(func.coalesce(func.sum(CentreExpense.amount), 0)).where(
        CentreExpense.tenant_id == tenant_id, CentreExpense.status == "APPROVED"
    )
    if date_from:
        exp_stmt = exp_stmt.where(CentreExpense.expense_date >= date_from)
    if date_to:
        exp_stmt = exp_stmt.where(CentreExpense.expense_date <= date_to)
    total_expenses = _money(db.execute(exp_stmt).scalar_one())

    total_expected_paise = db.execute(
        select(func.coalesce(func.sum(Application.amount_paise), 0)).where(
            Application.tenant_id == tenant_id, Application.status != "CANCELLED"
        )
    ).scalar_one()
    net_col = max(ZERO, gross - total_refunds)
    outstanding = max(ZERO, _money(Decimal(total_expected_paise) / Decimal("100")) - net_col)

    return {
        "tenant_id": tenant_id,
        "currency": "INR",
        "today_collection": _fmt(today_col),
        "weekly_collection": _fmt(week_col),
        "monthly_collection": _fmt(month_col),
        "gross_collection": _fmt(gross),
        "total_refunds": _fmt(total_refunds),
        "net_collection": _fmt(net_col),
        "pending_payments": _fmt(pending),
        "outstanding_amount": _fmt(outstanding),
        "cash_collection": _fmt(by_method["CASH"]),
        "upi_collection": _fmt(by_method["UPI"]),
        "card_collection": _fmt(by_method["CARD"]),
        "bank_transfer_collection": _fmt(by_method["BANK_TRANSFER"]),
        "other_collection": _fmt(by_method["OTHER"]),
        "total_approved_expenses": _fmt(total_expenses),
        "net_surplus": _fmt(net_col - total_expenses),
    }


def record_webhook_event(
    db: Session,
    *,
    provider: str,
    event_id: str,
    raw_body: bytes,
    signature_valid: bool,
) -> bool:
    """Persist webhook deduplication row; returns False if duplicate event already recorded."""
    digest = hashlib.sha256(raw_body).hexdigest()
    try:
        db.add(
            PaymentWebhookEvent(
                provider=provider.upper(),
                provider_event_id=event_id,
                signature_valid=signature_valid,
                processed=signature_valid,
                payload_sha256=digest,
            )
        )
        db.commit()
        return True
    except IntegrityError:
        db.rollback()
        return False
