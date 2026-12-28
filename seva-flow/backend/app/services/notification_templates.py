"""Multilingual (English & Tamil Unicode) notification template service with safe rendering."""

from __future__ import annotations

import re
from dataclasses import dataclass
from html import escape
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.exceptions import AppError
from app.models.notifications import NotificationTemplate

# Strict allowlist of non-sensitive template placeholders.
ALLOWED_TEMPLATE_VARS: frozenset[str] = frozenset(
    {
        "centre_name",
        "applicant_name",
        "application_number",
        "service_name",
        "status",
        "amount_inr",
        "remaining_balance_inr",
        "receipt_number",
        "refund_reference",
        "document_label",
        "reason",
        "recipient_name",
        "leave_dates",
        "payroll_month",
        "shift_name",
    }
)

_VAR_RE = re.compile(r"\{([a-zA-Z0-9_]+)\}")
_UNSAFE_HTML_RE = re.compile(
    r"(?i)(<\s*script\b|<\s*iframe\b|<\s*object\b|<\s*embed\b|on[a-z]+\s*=|javascript:)"
)

# Accurate Tamil status labels so statuses are never mis-translated.
STATUS_LABELS: dict[str, dict[str, str]] = {
    "en": {
        "DRAFT": "Draft",
        "SUBMITTED": "Submitted",
        "UNDER_REVIEW": "Under Review",
        "DOCUMENT_REQUIRED": "Documents Required",
        "DOCUMENT_VERIFICATION": "Document Verification",
        "APPROVED": "Approved",
        "REJECTED": "Rejected",
        "COMPLETED": "Completed",
        "CANCELLED": "Cancelled",
    },
    "ta": {
        "DRAFT": "வரைவு",
        "SUBMITTED": "சமர்ப்பிக்கப்பட்டது",
        "UNDER_REVIEW": "ஆய்வில் உள்ளது",
        "DOCUMENT_REQUIRED": "ஆவணங்கள் தேவை",
        "DOCUMENT_VERIFICATION": "ஆவணச் சரிபார்ப்பு",
        "APPROVED": "அங்கீகரிக்கப்பட்டது",
        "REJECTED": "நிராகரிக்கப்பட்டது",
        "COMPLETED": "நிறைவடைந்தது",
        "CANCELLED": "ரத்து செய்யப்பட்டது",
    },
}

DEFAULT_TEMPLATES: dict[str, dict[str, tuple[str, str]]] = {
    "APPLICATION_CREATED": {
        "en": (
            "Application {application_number} created",
            "Hello {applicant_name}, your application {application_number} for {service_name} "
            "has been created at {centre_name}.",
        ),
        "ta": (
            "விண்ணப்பம் {application_number} உருவாக்கப்பட்டது",
            "வணக்கம் {applicant_name}, {centre_name} மையத்தில் {service_name} சேவைக்கான "
            "உங்கள் விண்ணப்பம் ({application_number}) உருவாக்கப்பட்டுள்ளது.",
        ),
    },
    "APPLICATION_SUBMITTED": {
        "en": (
            "Application {application_number} submitted",
            "Hello {applicant_name}, your application {application_number} has been submitted "
            "at {centre_name}. Current status: {status}.",
        ),
        "ta": (
            "விண்ணப்பம் {application_number} சமர்ப்பிக்கப்பட்டது",
            "வணக்கம் {applicant_name}, உங்கள் விண்ணப்பம் ({application_number}) "
            "{centre_name} மையத்தில் சமர்ப்பிக்கப்பட்டது. தற்போதைய நிலை: {status}.",
        ),
    },
    "APPLICATION_RECEIVED": {
        "en": (
            "New application received: {application_number}",
            "Application {application_number} ({service_name}) has been received at {centre_name}.",
        ),
        "ta": (
            "புதிய விண்ணப்பம் பெறப்பட்டது: {application_number}",
            "{centre_name} மையத்தில் {service_name} சேவைக்கான புதிய விண்ணப்பம் "
            "({application_number}) பெறப்பட்டுள்ளது.",
        ),
    },
    "APPLICATION_ASSIGNED": {
        "en": (
            "Application {application_number} assigned to you",
            "Application {application_number} ({service_name}) at {centre_name} has been "
            "assigned to {recipient_name}.",
        ),
        "ta": (
            "விண்ணப்பம் {application_number} உங்களுக்கு ஒதுக்கப்பட்டது",
            "{centre_name} மையத்தின் விண்ணப்பம் ({application_number} - {service_name}) "
            "{recipient_name} அவர்களுக்கு ஒதுக்கப்பட்டுள்ளது.",
        ),
    },
    "APPLICATION_UNDER_REVIEW": {
        "en": (
            "Application {application_number} is under review",
            "Hello {applicant_name}, your application {application_number} at {centre_name} "
            "is now under review.",
        ),
        "ta": (
            "விண்ணப்பம் {application_number} ஆய்வில் உள்ளது",
            "வணக்கம் {applicant_name}, {centre_name} மையத்தில் உங்கள் விண்ணப்பம் "
            "({application_number}) தற்போது ஆய்வில் உள்ளது.",
        ),
    },
    "DOCUMENTS_REQUESTED": {
        "en": (
            "Additional documents required: {application_number}",
            "Hello {applicant_name}, please provide additional documents for application "
            "{application_number} at {centre_name}. Reason: {reason}.",
        ),
        "ta": (
            "கூடுதல் ஆவணங்கள் தேவை: {application_number}",
            "வணக்கம் {applicant_name}, {centre_name} மையத்தின் விண்ணப்பம் "
            "({application_number}) தொடர கூடுதல் ஆவணங்கள் தேவை. காரணம்: {reason}.",
        ),
    },
    "DOCUMENT_UPLOADED": {
        "en": (
            "Document uploaded for {application_number}",
            "A document ({document_label}) was uploaded for application {application_number} "
            "at {centre_name}. It is queued for security scanning.",
        ),
        "ta": (
            "{application_number} விண்ணப்பத்திற்கு ஆவணம் பதிவேற்றப்பட்டது",
            "{centre_name} மையத்தின் விண்ணப்பம் ({application_number}) க்கு {document_label} "
            "ஆவணம் பதிவேற்றப்பட்டது. பாதுகாப்புச் சரிபார்ப்பில் உள்ளது.",
        ),
    },
    "DOCUMENTS_VERIFIED": {
        "en": (
            "Document verification update: {application_number}",
            "Hello {applicant_name}, document verification has been completed for application "
            "{application_number} at {centre_name}. Current status: {status}.",
        ),
        "ta": (
            "ஆவணச் சரிபார்ப்பு நிறைவு: {application_number}",
            "வணக்கம் {applicant_name}, {centre_name} மையத்தின் விண்ணப்பம் "
            "({application_number}) ஆவணச் சரிபார்ப்பு முடிந்தது. தற்போதைய நிலை: {status}.",
        ),
    },
    "APPLICATION_APPROVED": {
        "en": (
            "Application {application_number} approved",
            "Hello {applicant_name}, your application {application_number} has been approved "
            "by {centre_name}.",
        ),
        "ta": (
            "விண்ணப்பம் {application_number} அங்கீகரிக்கப்பட்டது",
            "வணக்கம் {applicant_name}, {centre_name} மையத்தால் உங்கள் விண்ணப்பம் "
            "({application_number}) அங்கீகரிக்கப்பட்டுள்ளது.",
        ),
    },
    "APPLICATION_REJECTED": {
        "en": (
            "Application {application_number} rejected",
            "Hello {applicant_name}, your application {application_number} at {centre_name} "
            "was rejected. Reason: {reason}.",
        ),
        "ta": (
            "விண்ணப்பம் {application_number} நிராகரிக்கப்பட்டது",
            "வணக்கம் {applicant_name}, {centre_name} மையத்தில் உங்கள் விண்ணப்பம் "
            "({application_number}) நிராகரிக்கப்பட்டது. காரணம்: {reason}.",
        ),
    },
    "APPLICATION_COMPLETED": {
        "en": (
            "Application {application_number} completed",
            "Hello {applicant_name}, your application {application_number} at {centre_name} "
            "is completed.",
        ),
        "ta": (
            "விண்ணப்பம் {application_number} நிறைவடைந்தது",
            "வணக்கம் {applicant_name}, {centre_name} மையத்தில் உங்கள் விண்ணப்பம் "
            "({application_number}) நிறைவடைந்துள்ளது.",
        ),
    },
    "APPLICATION_CANCELLED": {
        "en": (
            "Application {application_number} cancelled",
            "Hello {applicant_name}, your application {application_number} at {centre_name} "
            "has been cancelled.",
        ),
        "ta": (
            "விண்ணப்பம் {application_number} ரத்து செய்யப்பட்டது",
            "வணக்கம் {applicant_name}, {centre_name} மையத்தில் உங்கள் விண்ணப்பம் "
            "({application_number}) ரத்து செய்யப்பட்டுள்ளது.",
        ),
    },
    "PAYMENT_RECEIVED": {
        "en": (
            "Payment received — Receipt {receipt_number}",
            "Hello {applicant_name}, we received INR {amount_inr} for application "
            "{application_number} at {centre_name}. Receipt: {receipt_number}.",
        ),
        "ta": (
            "கட்டணம் பெறப்பட்டது — ரசீது {receipt_number}",
            "வணக்கம் {applicant_name}, {centre_name} மையத்தில் விண்ணப்பம் "
            "({application_number}) க்காக ₹{amount_inr} பெறப்பட்டது. ரசீது: {receipt_number}.",
        ),
    },
    "PARTIAL_PAYMENT_RECEIVED": {
        "en": (
            "Partial payment received — Receipt {receipt_number}",
            "Hello {applicant_name}, we received INR {amount_inr} for application "
            "{application_number} at {centre_name}. Remaining balance: INR "
            "{remaining_balance_inr}. Receipt: {receipt_number}.",
        ),
        "ta": (
            "பகுதி கட்டணம் பெறப்பட்டது — ரசீது {receipt_number}",
            "வணக்கம் {applicant_name}, விண்ணப்பம் ({application_number}) க்காக ₹{amount_inr} "
            "பெறப்பட்டது. மீதித் தொகை: ₹{remaining_balance_inr}. ரசீது: {receipt_number}.",
        ),
    },
    "PAYMENT_FAILED": {
        "en": (
            "Payment failed for {application_number}",
            "Hello {applicant_name}, your payment attempt of INR {amount_inr} for application "
            "{application_number} at {centre_name} did not succeed.",
        ),
        "ta": (
            "{application_number} கட்டணம் தோல்வியடைந்தது",
            "வணக்கம் {applicant_name}, விண்ணப்பம் ({application_number}) க்கான "
            "₹{amount_inr} கட்டணம் வெற்றியடையவில்லை.",
        ),
    },
    "OUTSTANDING_BALANCE_REMINDER": {
        "en": (
            "Balance reminder for {application_number}",
            "Hello {applicant_name}, an outstanding balance of INR {remaining_balance_inr} "
            "remains for application {application_number} at {centre_name}.",
        ),
        "ta": (
            "மீதித் தொகை நினைவூட்டல்: {application_number}",
            "வணக்கம் {applicant_name}, {centre_name} மையத்தின் விண்ணப்பம் "
            "({application_number}) க்கு ₹{remaining_balance_inr} மீதித் தொகை செலுத்த வேண்டியுள்ளது.",
        ),
    },
    "RECEIPT_GENERATED": {
        "en": (
            "Receipt {receipt_number} generated",
            "Receipt {receipt_number} for INR {amount_inr} (Application {application_number}) "
            "has been issued by {centre_name}. This is a centre payment receipt, not an official "
            "government receipt.",
        ),
        "ta": (
            "ரசீது {receipt_number} உருவாக்கப்பட்டது",
            "{centre_name} மையம் விண்ணப்பம் ({application_number}) க்காக ₹{amount_inr} "
            "ரசீது ({receipt_number}) வழங்கியுள்ளது. இது மையக் கட்டண ரசீது மட்டுமே; அரசு ரசீது அல்ல.",
        ),
    },
    "REFUND_INITIATED": {
        "en": (
            "Refund initiated: {refund_reference}",
            "Hello {applicant_name}, a refund of INR {amount_inr} ({refund_reference}) has been "
            "initiated for application {application_number} at {centre_name}.",
        ),
        "ta": (
            "பணத் திரும்புதல் தொடங்கப்பட்டது: {refund_reference}",
            "வணக்கம் {applicant_name}, விண்ணப்பம் ({application_number}) க்கு ₹{amount_inr} "
            "பணத் திரும்புதல் ({refund_reference}) தொடங்கப்பட்டுள்ளது.",
        ),
    },
    "REFUND_COMPLETED": {
        "en": (
            "Refund recorded: {refund_reference}",
            "Hello {applicant_name}, a refund of INR {amount_inr} ({refund_reference}) has been "
            "completed for application {application_number} at {centre_name}.",
        ),
        "ta": (
            "பணத் திரும்புதல் நிறைவடைந்தது: {refund_reference}",
            "வணக்கம் {applicant_name}, விண்ணப்பம் ({application_number}) க்கு ₹{amount_inr} "
            "பணத் திரும்புதல் ({refund_reference}) நிறைவடைந்துள்ளது.",
        ),
    },
    "WELCOME": {
        "en": (
            "Welcome to {centre_name} on SevaFlow",
            "Hello {recipient_name}, welcome to {centre_name} on SevaFlow.",
        ),
        "ta": (
            "{centre_name} - SevaFlow வரவேற்கிறது",
            "வணக்கம் {recipient_name}, {centre_name} (SevaFlow) உங்களை வரவேற்கிறது.",
        ),
    },
    "EMPLOYEE_INVITED": {
        "en": (
            "Staff invitation sent",
            "An invitation to join {centre_name} has been sent.",
        ),
        "ta": (
            "பணியாளர் அழைப்பு அனுப்பப்பட்டது",
            "{centre_name} மையத்தில் இணைய அழைப்பு அனுப்பப்பட்டுள்ளது.",
        ),
    },
    "EMPLOYEE_INVITATION_ACCEPTED": {
        "en": (
            "New staff member joined {centre_name}",
            "{recipient_name} accepted the invitation to join {centre_name}.",
        ),
        "ta": (
            "புதிய பணியாளர் இணைந்தார்: {centre_name}",
            "{recipient_name} அவர்கள் {centre_name} மையத்தில் இணைந்துள்ளார்.",
        ),
    },
    "LEAVE_REQUEST_SUBMITTED": {
        "en": (
            "Leave request submitted ({leave_dates})",
            "{recipient_name} submitted a leave request for {leave_dates}.",
        ),
        "ta": (
            "விடுப்பு விண்ணப்பம் சமர்ப்பிக்கப்பட்டது ({leave_dates})",
            "{recipient_name} அவர்கள் {leave_dates} நாட்களுக்கு விடுப்பு கோரியுள்ளார்.",
        ),
    },
    "LEAVE_APPROVED": {
        "en": (
            "Leave approved ({leave_dates})",
            "Hello {recipient_name}, your leave request for {leave_dates} at {centre_name} "
            "has been approved.",
        ),
        "ta": (
            "விடுப்பு அங்கீகரிக்கப்பட்டது ({leave_dates})",
            "வணக்கம் {recipient_name}, {centre_name} மையத்தில் {leave_dates} விடுப்பு "
            "அங்கீகரிக்கப்பட்டுள்ளது.",
        ),
    },
    "LEAVE_REJECTED": {
        "en": (
            "Leave rejected ({leave_dates})",
            "Hello {recipient_name}, your leave request for {leave_dates} at {centre_name} "
            "was rejected. Reason: {reason}.",
        ),
        "ta": (
            "விடுப்பு நிராகரிக்கப்பட்டது ({leave_dates})",
            "வணக்கம் {recipient_name}, {leave_dates} விடுப்பு நிராகரிக்கப்பட்டது. காரணம்: {reason}.",
        ),
    },
    "ATTENDANCE_CORRECTED": {
        "en": (
            "Attendance record updated",
            "Hello {recipient_name}, your attendance record at {centre_name} was updated. "
            "Reason: {reason}.",
        ),
        "ta": (
            "வருகைப் பதிவு திருத்தப்பட்டது",
            "வணக்கம் {recipient_name}, {centre_name} மையத்தின் வருகைப் பதிவு "
            "திருத்தப்பட்டது. காரணம்: {reason}.",
        ),
    },
    "PAYROLL_GENERATED": {
        "en": (
            "Payroll draft generated ({payroll_month})",
            "A payroll draft for {payroll_month} has been prepared at {centre_name}.",
        ),
        "ta": (
            "சம்பள வரைவு தயாரானது ({payroll_month})",
            "{centre_name} மையத்தில் {payroll_month} மாத சம்பள வரைவு தயாரிக்கப்பட்டுள்ளது.",
        ),
    },
    "PAYROLL_APPROVED": {
        "en": (
            "Payroll approved ({payroll_month})",
            "Hello {recipient_name}, your payroll for {payroll_month} at {centre_name} "
            "has been approved.",
        ),
        "ta": (
            "சம்பளம் அங்கீகரிக்கப்பட்டது ({payroll_month})",
            "வணக்கம் {recipient_name}, {centre_name} மையத்தின் {payroll_month} மாத "
            "சம்பளம் அங்கீகரிக்கப்பட்டுள்ளது.",
        ),
    },
    "SALARY_PAYMENT_RECORDED": {
        "en": (
            "Salary payment recorded ({payroll_month})",
            "Hello {recipient_name}, a salary payment entry for {payroll_month} has been "
            "recorded at {centre_name}.",
        ),
        "ta": (
            "சம்பளப் பதிவு செய்யப்பட்டது ({payroll_month})",
            "வணக்கம் {recipient_name}, {payroll_month} மாதத்திற்கான சம்பளப் பதிவு "
            "{centre_name} மையத்தில் சேர்க்கப்பட்டுள்ளது.",
        ),
    },
    "SHIFT_CHANGED": {
        "en": (
            "Shift updated: {shift_name}",
            "Hello {recipient_name}, your assigned shift at {centre_name} is now {shift_name}.",
        ),
        "ta": (
            "பணி நேரம் மாற்றப்பட்டது: {shift_name}",
            "வணக்கம் {recipient_name}, {centre_name} மையத்தில் உங்கள் பணி நேரம் "
            "{shift_name} என மாற்றப்பட்டுள்ளது.",
        ),
    },
}


@dataclass(frozen=True)
class RenderedTemplate:
    template_id: str | None
    subject: str
    text_body: str
    html_body: str
    provider_template_id: str | None
    language: str


def validate_template_content(*, subject: str, body: str) -> None:
    """Validate allowed variables and reject unsafe HTML/script patterns."""
    for field_name, text in (("subject", subject), ("body", body)):
        if _UNSAFE_HTML_RE.search(text):
            raise AppError(
                f"Unsafe HTML or script content is forbidden in template {field_name}.",
                status_code=422,
                code="UNSAFE_TEMPLATE_CONTENT",
            )
        unknown = [v for v in _VAR_RE.findall(text) if v not in ALLOWED_TEMPLATE_VARS]
        if unknown:
            bad = ", ".join(sorted(set(unknown)))
            raise AppError(
                f"Unsupported template variable(s) in {field_name}: {bad}",
                status_code=422,
                code="INVALID_TEMPLATE_VARIABLE",
            )


def _render_safe(template: str, vars_map: dict[str, str], *, html_escape: bool = False) -> str:
    def _sub(match: re.Match[str]) -> str:
        key = match.group(1)
        if key not in ALLOWED_TEMPLATE_VARS:
            return ""
        raw = str(vars_map.get(key, ""))
        return escape(raw) if html_escape else raw

    return _VAR_RE.sub(_sub, template)


class NotificationTemplateService:
    """Resolves centre-specific overrides or multilingual platform default templates."""

    def resolve_and_render(
        self,
        db: Session,
        *,
        tenant_id: str,
        event_type: str,
        channel: str,
        language: str,
        variables: dict[str, Any],
    ) -> RenderedTemplate:
        lang = "ta" if language == "ta" else "en"
        clean_vars: dict[str, str] = {}
        for k, v in variables.items():
            if k not in ALLOWED_TEMPLATE_VARS or v is None:
                continue
            val = str(v).strip()
            if k == "status":
                val = STATUS_LABELS.get(lang, STATUS_LABELS["en"]).get(val.upper(), val)
            clean_vars[k] = val[:200]

        # Tenant override takes precedence over global platform default (tenant_id IS NULL).
        tpl = (
            db.execute(
                select(NotificationTemplate)
                .where(
                    NotificationTemplate.tenant_id == tenant_id,
                    NotificationTemplate.event_type == event_type,
                    NotificationTemplate.channel == channel,
                    NotificationTemplate.language == lang,
                    NotificationTemplate.is_active.is_(True),
                )
                .order_by(NotificationTemplate.version.desc())
            )
            .scalars()
            .first()
        )

        if tpl is None:
            tpl = (
                db.execute(
                    select(NotificationTemplate)
                    .where(
                        NotificationTemplate.tenant_id.is_(None),
                        NotificationTemplate.event_type == event_type,
                        NotificationTemplate.channel == channel,
                        NotificationTemplate.language == lang,
                        NotificationTemplate.is_active.is_(True),
                    )
                    .order_by(NotificationTemplate.version.desc())
                )
                .scalars()
                .first()
            )

        if tpl is not None:
            subject_tpl = tpl.subject
            body_tpl = tpl.body
            tpl_id: str | None = tpl.id
            provider_tpl_id = tpl.provider_template_id
        else:
            event_entry = DEFAULT_TEMPLATES.get(event_type)
            if event_entry is None:
                subject_tpl = "SevaFlow Notification"
                body_tpl = (
                    "Update for application {application_number} at {centre_name}."
                    if lang == "en"
                    else "{centre_name} மையத்தின் விண்ணப்பம் ({application_number}) தகவல்."
                )
            else:
                subject_tpl, body_tpl = event_entry.get(lang, event_entry["en"])
            tpl_id = None
            provider_tpl_id = None

        subject = _render_safe(subject_tpl, clean_vars, html_escape=False)[:200]
        text_body = _render_safe(body_tpl, clean_vars, html_escape=False)
        html_body = (
            f"<!DOCTYPE html><html lang='{lang}'><meta charset='utf-8'><body>"
            f"<div style='font-family:sans-serif;max-width:560px;line-height:1.5'>"
            f"<h2 style='color:#0f2b5b'>{escape(subject)}</h2>"
            f"<p>{_render_safe(body_tpl, clean_vars, html_escape=True)}</p>"
            f"<hr style='border:none;border-top:1px solid #cbd5e1'/>"
            f"<p style='font-size:12px;color:#64748b'>SevaFlow</p>"
            f"</div></body></html>"
        )
        return RenderedTemplate(
            template_id=tpl_id,
            subject=subject,
            text_body=text_body,
            html_body=html_body,
            provider_template_id=provider_tpl_id,
            language=lang,
        )
