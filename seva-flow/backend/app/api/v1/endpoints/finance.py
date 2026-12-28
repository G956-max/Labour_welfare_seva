"""Phase 6 REST endpoints: payments, PDF receipts, refunds, expenses, cash sessions & reports."""

from __future__ import annotations

import hashlib
from datetime import UTC, date
from decimal import Decimal
from typing import Literal

from fastapi import APIRouter, Depends, Header, Query, Request, Response, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.v1.deps import client_ip
from app.api.v1.deps_tenant import TenantContext, require_header_tenant, require_tenant
from app.core.config import Settings
from app.core.database import get_db
from app.core.exceptions import AppError, NotFoundError
from app.core.logging import request_id_ctx
from app.models.finance import (
    CentreExpense,
    DailyCashSession,
    PaymentReceipt,
    PaymentTransaction,
    RefundTransaction,
)
from app.models.tenant import Application
from app.schemas.common import ApiResponse, ResponseMeta
from app.schemas.finance import (
    CashSessionCloseRequest,
    CashSessionData,
    CashSessionOpenRequest,
    CashWithdrawalRequest,
    ExpenseCreateRequest,
    ExpenseData,
    ExpenseDecisionRequest,
    ExpenseUpdateRequest,
    FinancialSummaryData,
    PaymentTxCreateRequest,
    PaymentTxData,
    RefundCreateRequest,
    RefundData,
    ReportType,
)
from app.schemas.tenant import PaginatedData
from app.services import finance_service as svc
from app.services.payment_providers import GatewayNotConfiguredError, get_payment_provider
from app.services.pdf_service import render_receipt_pdf, render_report_csv, render_report_pdf

router = APIRouter(tags=["finance"])


def _meta(request: Request) -> ResponseMeta:
    rid = getattr(request.state, "request_id", None) or request_id_ctx.get()
    return ResponseMeta(request_id=rid)


def _req_id(request: Request) -> str:
    return getattr(request.state, "request_id", None) or request_id_ctx.get()


def _utc(dt):
    return dt if dt is None or dt.tzinfo else dt.replace(tzinfo=UTC)


def _exp_data(e: CentreExpense) -> ExpenseData:
    return ExpenseData(
        id=e.id,
        tenant_id=e.tenant_id,
        category=e.category,
        description=e.description,
        amount=f"{Decimal(str(e.amount)):.2f}",
        expense_date=e.expense_date,
        payment_method=e.payment_method,
        vendor_name=e.vendor_name,
        reference_no=e.reference_no,
        attachment_document_id=e.attachment_document_id,
        status=e.status,
        rejection_reason=e.rejection_reason,
        created_by=e.created_by,
        approved_by=e.approved_by,
        created_at=_utc(e.created_at),
    )


def _cash_data(s: DailyCashSession) -> CashSessionData:
    return CashSessionData(
        id=s.id,
        tenant_id=s.tenant_id,
        session_date=s.session_date,
        opening_cash=f"{Decimal(str(s.opening_cash)):.2f}",
        cash_collections=f"{Decimal(str(s.cash_collections)):.2f}",
        cash_expenses=f"{Decimal(str(s.cash_expenses)):.2f}",
        cash_refunds=f"{Decimal(str(s.cash_refunds)):.2f}",
        cash_withdrawals=f"{Decimal(str(s.cash_withdrawals)):.2f}",
        expected_closing_cash=f"{Decimal(str(s.expected_closing_cash)):.2f}",
        actual_closing_cash=f"{Decimal(str(s.actual_closing_cash)):.2f}"
        if s.actual_closing_cash is not None
        else None,
        cash_difference=f"{Decimal(str(s.cash_difference)):.2f}"
        if s.cash_difference is not None
        else None,
        status=s.status,
        closing_notes=s.closing_notes,
    )


# ================= Payments & Receipts =================
@router.post(
    "/applications/{application_id}/payments",
    status_code=status.HTTP_201_CREATED,
    response_model=ApiResponse[PaymentTxData],
)
def record_payment(
    application_id: str,
    payload: PaymentTxCreateRequest,
    request: Request,
    response: Response,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    tctx: TenantContext = Depends(
        require_header_tenant(
            allowed_roles=("CENTRE_OWNER", "CENTRE_MANAGER", "ACCOUNTANT", "EMPLOYEE"),
            require_active_centre=True,
            enforce_csrf=True,
        )
    ),
    db: Session = Depends(get_db),
) -> ApiResponse[PaymentTxData]:
    settings: Settings = request.app.state.settings
    if tctx.role_code == "EMPLOYEE" and not settings.employee_can_record_payments:
        svc.record_financial_audit(
            db,
            tenant_id=tctx.tenant_id,
            actor_user_id=tctx.auth.user.id,
            event_type="UNAUTHORIZED_PAYMENT_ATTEMPT",
            resource_type="application",
            resource_id=application_id,
            outcome="DENIED",
            ip_address=client_ip(request),
            request_id=_req_id(request),
        )
        db.commit()
        raise AppError(
            "Employees are not authorized to record payments for this centre.",
            status_code=403,
            code="FORBIDDEN",
        )

    data, replayed = svc.record_application_payment(
        db,
        tenant_id=tctx.tenant_id,
        application_id=application_id,
        actor=tctx.auth.user,
        amount=payload.amount,
        service_charge_amount=payload.service_charge_amount,
        govt_fee_amount=payload.govt_fee_amount,
        method=payload.method,
        payment_date=payload.payment_date,
        transaction_reference=payload.transaction_reference,
        notes=payload.notes,
        idempotency_key=idempotency_key or payload.idempotency_key,
        ip_address=client_ip(request),
        request_id=_req_id(request),
    )
    if replayed:
        response.status_code = status.HTTP_200_OK
    return ApiResponse(success=True, data=PaymentTxData(**data), meta=_meta(request))


@router.get(
    "/applications/{application_id}/payments",
    response_model=ApiResponse[list[PaymentTxData]],
)
def list_application_payments(
    application_id: str,
    request: Request,
    tctx: TenantContext = Depends(
        require_header_tenant(
            allowed_roles=("CENTRE_OWNER", "CENTRE_MANAGER", "ACCOUNTANT", "EMPLOYEE"),
            require_active_centre=True,
        )
    ),
    db: Session = Depends(get_db),
) -> ApiResponse[list[PaymentTxData]]:
    app_exists = db.execute(
        select(Application.id).where(
            Application.id == application_id, Application.tenant_id == tctx.tenant_id
        )
    ).scalar_one_or_none()
    if app_exists is None:
        raise NotFoundError("Application not found.")
    rows = db.execute(
        select(PaymentTransaction, PaymentReceipt.receipt_number)
        .outerjoin(
            PaymentReceipt,
            (PaymentReceipt.tenant_id == PaymentTransaction.tenant_id)
            & (PaymentReceipt.payment_id == PaymentTransaction.id),
        )
        .where(
            PaymentTransaction.tenant_id == tctx.tenant_id,
            PaymentTransaction.application_id == application_id,
        )
        .order_by(PaymentTransaction.created_at.desc())
    ).all()
    return ApiResponse(
        success=True,
        data=[PaymentTxData(**svc._serialize_payment(tx, receipt_number=rno)) for tx, rno in rows],
        meta=_meta(request),
    )


@router.get("/payments/{payment_id}", response_model=ApiResponse[PaymentTxData])
def get_payment(
    payment_id: str,
    request: Request,
    tctx: TenantContext = Depends(
        require_header_tenant(
            allowed_roles=("CENTRE_OWNER", "CENTRE_MANAGER", "ACCOUNTANT"),
            require_active_centre=True,
        )
    ),
    db: Session = Depends(get_db),
) -> ApiResponse[PaymentTxData]:
    row = db.execute(
        select(PaymentTransaction, PaymentReceipt.receipt_number)
        .outerjoin(
            PaymentReceipt,
            (PaymentReceipt.tenant_id == PaymentTransaction.tenant_id)
            & (PaymentReceipt.payment_id == PaymentTransaction.id),
        )
        .where(
            PaymentTransaction.tenant_id == tctx.tenant_id,
            PaymentTransaction.id == payment_id,
        )
    ).one_or_none()
    if row is None:
        raise NotFoundError("Payment not found.")
    return ApiResponse(
        success=True,
        data=PaymentTxData(**svc._serialize_payment(row[0], receipt_number=row[1])),
        meta=_meta(request),
    )


@router.post(
    "/payments/{payment_id}/refunds",
    status_code=status.HTTP_201_CREATED,
    response_model=ApiResponse[RefundData],
)
def create_refund(
    payment_id: str,
    payload: RefundCreateRequest,
    request: Request,
    response: Response,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    tctx: TenantContext = Depends(
        require_header_tenant(
            allowed_roles=("CENTRE_OWNER", "CENTRE_MANAGER"),
            require_active_centre=True,
            enforce_csrf=True,
        )
    ),
    db: Session = Depends(get_db),
) -> ApiResponse[RefundData]:
    ref_tx, replayed = svc.create_and_complete_manual_refund(
        db,
        tenant_id=tctx.tenant_id,
        payment_id=payment_id,
        actor=tctx.auth.user,
        amount=payload.amount,
        reason=payload.reason,
        idempotency_key=idempotency_key or payload.idempotency_key,
        ip_address=client_ip(request),
        request_id=_req_id(request),
    )
    if replayed:
        response.status_code = status.HTTP_200_OK
    return ApiResponse(
        success=True,
        data=RefundData(
            id=ref_tx.id,
            tenant_id=ref_tx.tenant_id,
            payment_id=ref_tx.payment_id,
            refund_reference=ref_tx.refund_reference,
            refund_type=ref_tx.refund_type,
            amount=f"{Decimal(str(ref_tx.amount)):.2f}",
            status=ref_tx.status,
            is_manual_refund=ref_tx.is_manual_refund,
            reason=ref_tx.reason,
            requested_by=ref_tx.requested_by,
            approved_by=ref_tx.approved_by,
            completed_at=_utc(ref_tx.completed_at),
            created_at=_utc(ref_tx.created_at),
        ),
        meta=_meta(request),
    )


@router.get("/payments/{payment_id}/receipt")
def download_receipt_pdf(
    payment_id: str,
    tctx: TenantContext = Depends(
        require_header_tenant(
            allowed_roles=("CENTRE_OWNER", "CENTRE_MANAGER", "ACCOUNTANT", "EMPLOYEE"),
            require_active_centre=True,
        )
    ),
    db: Session = Depends(get_db),
) -> Response:
    ctx = svc.get_receipt_pdf_context(db, tenant_id=tctx.tenant_id, payment_id=payment_id)
    pdf_bytes = render_receipt_pdf(ctx)
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="receipt-{ctx["receipt_number"]}.pdf"'
        },
    )


# ================= Centre Financial Summary, Expenses, Cash & Reports =================
@router.get(
    "/centres/{centre_id}/financial-summary", response_model=ApiResponse[FinancialSummaryData]
)
def financial_summary(
    request: Request,
    date_from: date | None = None,
    date_to: date | None = None,
    method: str | None = None,
    tctx: TenantContext = Depends(
        require_tenant(
            allowed_roles=("CENTRE_OWNER", "CENTRE_MANAGER", "ACCOUNTANT"),
            require_active_centre=False,
        )
    ),
    db: Session = Depends(get_db),
) -> ApiResponse[FinancialSummaryData]:
    data = svc.compute_financial_summary(
        db,
        tenant_id=tctx.tenant_id,
        date_from=date_from,
        date_to=date_to,
        method_filter=method,
    )
    return ApiResponse(success=True, data=FinancialSummaryData(**data), meta=_meta(request))


@router.post(
    "/centres/{centre_id}/expenses",
    status_code=status.HTTP_201_CREATED,
    response_model=ApiResponse[ExpenseData],
)
def create_expense(
    payload: ExpenseCreateRequest,
    request: Request,
    tctx: TenantContext = Depends(
        require_tenant(
            allowed_roles=("CENTRE_OWNER", "CENTRE_MANAGER", "ACCOUNTANT", "EMPLOYEE"),
            require_active_centre=True,
            enforce_csrf=True,
        )
    ),
    db: Session = Depends(get_db),
) -> ApiResponse[ExpenseData]:
    exp = svc.create_expense(
        db,
        tenant_id=tctx.tenant_id,
        actor=tctx.auth.user,
        payload=payload.model_dump(),
        ip_address=client_ip(request),
        request_id=_req_id(request),
    )
    return ApiResponse(success=True, data=_exp_data(exp), meta=_meta(request))


@router.get("/centres/{centre_id}/expenses", response_model=ApiResponse[PaginatedData])
def list_expenses(
    request: Request,
    category: str | None = None,
    status_filter: str | None = Query(default=None, alias="status"),
    date_from: date | None = None,
    date_to: date | None = None,
    limit: int = 25,
    offset: int = 0,
    tctx: TenantContext = Depends(
        require_tenant(
            allowed_roles=("CENTRE_OWNER", "CENTRE_MANAGER", "ACCOUNTANT"),
            require_active_centre=False,
        )
    ),
    db: Session = Depends(get_db),
) -> ApiResponse[PaginatedData]:
    lim, off = max(1, min(limit, 100)), max(0, offset)
    stmt = select(CentreExpense).where(CentreExpense.tenant_id == tctx.tenant_id)
    cnt = select(func.count(CentreExpense.id)).where(CentreExpense.tenant_id == tctx.tenant_id)
    if category:
        stmt = stmt.where(CentreExpense.category == category.strip().upper())
        cnt = cnt.where(CentreExpense.category == category.strip().upper())
    if status_filter:
        stmt = stmt.where(CentreExpense.status == status_filter.strip().upper())
        cnt = cnt.where(CentreExpense.status == status_filter.strip().upper())
    if date_from:
        stmt = stmt.where(CentreExpense.expense_date >= date_from)
        cnt = cnt.where(CentreExpense.expense_date >= date_from)
    if date_to:
        stmt = stmt.where(CentreExpense.expense_date <= date_to)
        cnt = cnt.where(CentreExpense.expense_date <= date_to)
    total = db.execute(cnt).scalar_one()
    rows = db.execute(
        stmt.order_by(CentreExpense.expense_date.desc()).limit(lim).offset(off)
    ).scalars()
    return ApiResponse(
        success=True,
        data=PaginatedData(
            items=[_exp_data(r).model_dump(mode="json") for r in rows],
            total=int(total),
            limit=lim,
            offset=off,
        ),
        meta=_meta(request),
    )


@router.patch("/centres/{centre_id}/expenses/{expense_id}", response_model=ApiResponse[ExpenseData])
def update_expense(
    expense_id: str,
    payload: ExpenseUpdateRequest,
    tctx: TenantContext = Depends(
        require_tenant(
            allowed_roles=("CENTRE_OWNER", "CENTRE_MANAGER", "ACCOUNTANT"),
            require_active_centre=True,
            enforce_csrf=True,
        )
    ),
    request: Request = None,  # type: ignore[assignment]
    db: Session = Depends(get_db),
) -> ApiResponse[ExpenseData]:
    exp = db.execute(
        select(CentreExpense).where(
            CentreExpense.tenant_id == tctx.tenant_id, CentreExpense.id == expense_id
        )
    ).scalar_one_or_none()
    if exp is None:
        raise NotFoundError("Expense not found.")
    if exp.status != "PENDING":
        raise AppError(
            "Only PENDING expenses may be edited; use reversal for approved records.",
            status_code=409,
            code="EXPENSE_LOCKED",
        )
    for k, v in payload.model_dump(exclude_unset=True).items():
        if v is not None:
            setattr(exp, k, v.strip().upper() if k == "category" else v)
    db.commit()
    return ApiResponse(success=True, data=_exp_data(exp), meta=_meta(request))


@router.post(
    "/centres/{centre_id}/expenses/{expense_id}/decision", response_model=ApiResponse[ExpenseData]
)
def decide_expense(
    expense_id: str,
    payload: ExpenseDecisionRequest,
    request: Request,
    tctx: TenantContext = Depends(
        require_tenant(
            allowed_roles=("CENTRE_OWNER", "CENTRE_MANAGER"),
            require_active_centre=True,
            enforce_csrf=True,
        )
    ),
    db: Session = Depends(get_db),
) -> ApiResponse[ExpenseData]:
    exp = svc.decide_expense(
        db,
        tenant_id=tctx.tenant_id,
        expense_id=expense_id,
        actor=tctx.auth.user,
        decision=payload.decision,
        reason=payload.reason,
        ip_address=client_ip(request),
        request_id=_req_id(request),
    )
    return ApiResponse(success=True, data=_exp_data(exp), meta=_meta(request))


@router.post(
    "/centres/{centre_id}/cash-sessions/open",
    status_code=status.HTTP_201_CREATED,
    response_model=ApiResponse[CashSessionData],
)
def open_cash(
    payload: CashSessionOpenRequest,
    request: Request,
    tctx: TenantContext = Depends(
        require_tenant(
            allowed_roles=("CENTRE_OWNER", "CENTRE_MANAGER", "ACCOUNTANT"),
            require_active_centre=True,
            enforce_csrf=True,
        )
    ),
    db: Session = Depends(get_db),
) -> ApiResponse[CashSessionData]:
    sess = svc.open_cash_session(
        db,
        tenant_id=tctx.tenant_id,
        actor=tctx.auth.user,
        session_date=payload.session_date or svc._utcnow().date(),
        opening_cash=payload.opening_cash,
        ip_address=client_ip(request),
        request_id=_req_id(request),
    )
    return ApiResponse(success=True, data=_cash_data(sess), meta=_meta(request))


@router.post(
    "/centres/{centre_id}/cash-sessions/withdraw", response_model=ApiResponse[CashSessionData]
)
def withdraw_cash(
    payload: CashWithdrawalRequest,
    request: Request,
    tctx: TenantContext = Depends(
        require_tenant(
            allowed_roles=("CENTRE_OWNER", "CENTRE_MANAGER"),
            require_active_centre=True,
            enforce_csrf=True,
        )
    ),
    db: Session = Depends(get_db),
) -> ApiResponse[CashSessionData]:
    sess = svc.record_cash_withdrawal(
        db,
        tenant_id=tctx.tenant_id,
        actor=tctx.auth.user,
        session_date=payload.session_date or svc._utcnow().date(),
        amount=payload.amount,
        note=payload.note,
    )
    return ApiResponse(success=True, data=_cash_data(sess), meta=_meta(request))


@router.post(
    "/centres/{centre_id}/cash-sessions/close", response_model=ApiResponse[CashSessionData]
)
def close_cash(
    payload: CashSessionCloseRequest,
    request: Request,
    tctx: TenantContext = Depends(
        require_tenant(
            allowed_roles=("CENTRE_OWNER", "CENTRE_MANAGER", "ACCOUNTANT"),
            require_active_centre=True,
            enforce_csrf=True,
        )
    ),
    db: Session = Depends(get_db),
) -> ApiResponse[CashSessionData]:
    sess = svc.close_cash_session(
        db,
        tenant_id=tctx.tenant_id,
        actor=tctx.auth.user,
        session_date=payload.session_date or svc._utcnow().date(),
        actual_closing_cash=payload.actual_closing_cash,
        closing_notes=payload.closing_notes,
        ip_address=client_ip(request),
        request_id=_req_id(request),
    )
    return ApiResponse(success=True, data=_cash_data(sess), meta=_meta(request))


@router.get("/centres/{centre_id}/financial-reports")
def financial_reports(
    request: Request,
    report_type: ReportType = "daily_collection",
    export_format: Literal["json", "csv", "pdf"] = "json",
    date_from: date | None = None,
    date_to: date | None = None,
    tctx: TenantContext = Depends(
        require_tenant(
            allowed_roles=("CENTRE_OWNER", "CENTRE_MANAGER", "ACCOUNTANT"),
            require_active_centre=False,
        )
    ),
    db: Session = Depends(get_db),
):
    summary = svc.compute_financial_summary(
        db, tenant_id=tctx.tenant_id, date_from=date_from, date_to=date_to
    )
    cols: list[str]
    rows: list[list[str]]
    if report_type == "refund":
        cols = ["Refund Ref", "Type", "Amount (INR)", "Status", "Manual"]
        r_rows = db.execute(
            select(RefundTransaction).where(RefundTransaction.tenant_id == tctx.tenant_id)
        ).scalars()
        rows = [
            [
                r.refund_reference,
                r.refund_type,
                f"{Decimal(str(r.amount)):.2f}",
                r.status,
                str(r.is_manual_refund),
            ]
            for r in r_rows
        ]
    elif report_type == "expense":
        cols = ["Date", "Category", "Description", "Amount (INR)", "Method", "Status"]
        e_rows = db.execute(
            select(CentreExpense).where(CentreExpense.tenant_id == tctx.tenant_id)
        ).scalars()
        rows = [
            [
                str(e.expense_date),
                e.category,
                e.description,
                f"{Decimal(str(e.amount)):.2f}",
                e.payment_method,
                e.status,
            ]
            for e in e_rows
        ]
    elif report_type == "cash_closing":
        cols = [
            "Date",
            "Opening",
            "Collections",
            "Expenses",
            "Refunds",
            "Withdrawals",
            "Expected",
            "Actual",
            "Diff",
            "Status",
        ]
        c_rows = db.execute(
            select(DailyCashSession).where(DailyCashSession.tenant_id == tctx.tenant_id)
        ).scalars()
        rows = [
            [
                str(s.session_date),
                f"{Decimal(str(s.opening_cash)):.2f}",
                f"{Decimal(str(s.cash_collections)):.2f}",
                f"{Decimal(str(s.cash_expenses)):.2f}",
                f"{Decimal(str(s.cash_refunds)):.2f}",
                f"{Decimal(str(s.cash_withdrawals)):.2f}",
                f"{Decimal(str(s.expected_closing_cash)):.2f}",
                f"{Decimal(str(s.actual_closing_cash)):.2f}"
                if s.actual_closing_cash is not None
                else "",
                f"{Decimal(str(s.cash_difference)):.2f}" if s.cash_difference is not None else "",
                s.status,
            ]
            for s in c_rows
        ]
    else:
        cols = ["Metric", "Amount (INR)"]
        rows = [
            ["Gross Collection", summary["gross_collection"]],
            ["Total Refunds", summary["total_refunds"]],
            ["Net Collection", summary["net_collection"]],
            ["Cash Collection", summary["cash_collection"]],
            ["UPI Collection", summary["upi_collection"]],
            ["Card Collection", summary["card_collection"]],
            ["Bank Transfer Collection", summary["bank_transfer_collection"]],
            ["Outstanding Amount", summary["outstanding_amount"]],
            ["Approved Expenses", summary["total_approved_expenses"]],
            ["Net Surplus", summary["net_surplus"]],
        ]

    svc.record_financial_audit(
        db,
        tenant_id=tctx.tenant_id,
        actor_user_id=tctx.auth.user.id,
        event_type="FINANCIAL_REPORT_GENERATED",
        resource_type="financial_report",
        resource_id=report_type,
        ip_address=client_ip(request),
        request_id=_req_id(request),
        metadata={"format": export_format},
    )
    db.commit()

    if export_format == "csv":
        return Response(
            content=render_report_csv(cols, rows),
            media_type="text/csv",
            headers={"Content-Disposition": f'attachment; filename="{report_type}.csv"'},
        )
    if export_format == "pdf":
        pdf = render_report_pdf(
            report_type.replace("_", " ").title(), tctx.centre.centre_name, cols, rows
        )
        return Response(
            content=pdf,
            media_type="application/pdf",
            headers={"Content-Disposition": f'attachment; filename="{report_type}.pdf"'},
        )
    return ApiResponse(
        success=True,
        data={
            "report_type": report_type,
            "label": "Management report — not an audited financial statement",
            "columns": cols,
            "rows": rows,
            "summary": summary,
        },
        meta=_meta(request),
    )


# ================= Optional Payment Gateway Webhook =================
@router.post("/payments/webhooks/{provider}")
async def payment_webhook(
    provider: str,
    request: Request,
    x_webhook_signature: str = Header(default="", alias="X-Webhook-Signature"),
    x_webhook_event_id: str = Header(default="", alias="X-Webhook-Event-Id"),
    db: Session = Depends(get_db),
):
    settings: Settings = request.app.state.settings
    raw_body = await request.body()
    try:
        adapter = get_payment_provider(provider, settings)
        valid = adapter.verify_webhook_signature(raw_body=raw_body, signature=x_webhook_signature)
    except GatewayNotConfiguredError as exc:
        raise AppError(str(exc), status_code=503, code="GATEWAY_NOT_CONFIGURED") from exc

    if not valid:
        raise AppError("Invalid webhook signature.", status_code=401, code="INVALID_SIGNATURE")

    event_id = x_webhook_event_id.strip() or f"sha256:{hashlib.sha256(raw_body).hexdigest()}"
    is_new = svc.record_webhook_event(
        db, provider=adapter.name, event_id=event_id, raw_body=raw_body, signature_valid=True
    )
    return ApiResponse(
        success=True,
        data={"accepted": True, "duplicate": not is_new, "provider": adapter.name},
        meta=_meta(request),
    )
