"""Printable PDF receipt & management financial report generation via ReportLab."""

from __future__ import annotations

import csv
import io
from typing import Any

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.pdfgen import canvas

from app.services.export_service import neutralize_formula
from app.services.pdf_fonts import get_pdf_fonts


def render_receipt_pdf(receipt_ctx: dict[str, Any]) -> bytes:
    """Render an INR payment receipt clearly separated from official government receipts."""
    reg_font, bold_font, ital_font, _ = get_pdf_fonts()
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    width, height = A4
    y = height - 22 * mm

    c.setTitle(f"SevaFlow Receipt {receipt_ctx['receipt_number']}")
    c.setFont(bold_font, 16)
    c.setFillColor(colors.HexColor("#0f2b5b"))
    c.drawString(20 * mm, y, "SevaFlow — Payment Receipt")
    y -= 6 * mm
    c.setFont(reg_font, 9)
    c.setFillColor(colors.HexColor("#475569"))
    c.drawString(20 * mm, y, f"Centre: {receipt_ctx['centre_name']} ({receipt_ctx['centre_code']})")
    y -= 4.5 * mm
    c.drawString(20 * mm, y, f"Address: {receipt_ctx['centre_address'] or '—'}")
    y -= 4.5 * mm
    c.drawString(
        20 * mm,
        y,
        f"Contact: {receipt_ctx['centre_phone']} | {receipt_ctx['centre_email']}",
    )
    y -= 6 * mm
    c.setStrokeColor(colors.HexColor("#cbd5e1"))
    c.line(20 * mm, y, width - 20 * mm, y)
    y -= 8 * mm

    c.setFillColor(colors.black)
    c.setFont(bold_font, 10)
    rows = [
        ("Receipt Number", str(receipt_ctx["receipt_number"])),
        ("Receipt Date", str(receipt_ctx["issued_at"])),
        ("Status", str(receipt_ctx["status"])),
        ("Applicant Name", str(receipt_ctx["applicant_name"])),
        ("Application Reference", str(receipt_ctx["application_number"])),
        ("Service Name", str(receipt_ctx["service_name"])),
        ("Payment Reference", str(receipt_ctx["payment_ref"])),
        ("Payment Method", str(receipt_ctx["payment_method"])),
        ("Received By", str(receipt_ctx["received_by_name"])),
        ("Centre Service Charge (INR)", f"Rs. {receipt_ctx['service_charge_amount']}"),
        ("Government Fee (INR)", f"Rs. {receipt_ctx['govt_fee_amount']}"),
        ("Amount Received (INR)", f"Rs. {receipt_ctx['amount_received']}"),
        ("Previous Paid Amount (INR)", f"Rs. {receipt_ctx['previous_paid_amount']}"),
        ("Remaining Balance (INR)", f"Rs. {receipt_ctx['remaining_balance']}"),
    ]
    for label, val in rows:
        c.setFont(bold_font, 10)
        c.drawString(22 * mm, y, f"{label}:")
        c.setFont(reg_font, 10)
        c.drawString(88 * mm, y, val[:70])
        y -= 7 * mm

    y -= 10 * mm
    c.line(width - 78 * mm, y, width - 20 * mm, y)
    c.setFont(reg_font, 9)
    c.drawString(width - 74 * mm, y - 4.5 * mm, "Authorized Signature")

    y -= 20 * mm
    c.setFont(ital_font, 8)
    c.setFillColor(colors.HexColor("#64748b"))
    c.drawString(
        20 * mm,
        y,
        "Note: This is a centre payment receipt issued via SevaFlow — "
        "NOT an official government receipt.",
    )
    c.showPage()
    c.save()
    return buf.getvalue()


def render_report_pdf(
    title: str, centre_name: str, columns: list[str], rows: list[list[str]]
) -> bytes:
    """Render a tabular management report PDF (explicitly labeled non-audited)."""
    reg_font, bold_font, ital_font, _ = get_pdf_fonts()
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    width, height = A4
    y = height - 20 * mm

    c.setFont(bold_font, 14)
    c.setFillColor(colors.HexColor("#0f2b5b"))
    c.drawString(16 * mm, y, f"SevaFlow — {title}")
    y -= 6 * mm
    c.setFont(reg_font, 9)
    c.setFillColor(colors.HexColor("#475569"))
    c.drawString(16 * mm, y, f"Centre: {centre_name} | Management Report (Not Audited)")
    y -= 8 * mm

    c.setFillColor(colors.black)
    col_w = (width - 32 * mm) / max(len(columns), 1)
    c.setFont(bold_font, 8)
    for i, col in enumerate(columns):
        c.drawString(16 * mm + i * col_w, y, str(col)[:22])
    y -= 5 * mm
    c.line(16 * mm, y + 2 * mm, width - 16 * mm, y + 2 * mm)

    c.setFont(reg_font, 8)
    for r in rows:
        if y < 22 * mm:
            c.showPage()
            y = height - 20 * mm
            c.setFont(reg_font, 8)
        for i, val in enumerate(r):
            c.drawString(16 * mm + i * col_w, y, str(val)[:22])
        y -= 4.8 * mm

    y -= 8 * mm
    c.setFont(ital_font, 7.5)
    c.setFillColor(colors.HexColor("#64748b"))
    c.drawString(
        16 * mm,
        max(12 * mm, y),
        "Management report generated from database records — not an audited financial statement.",
    )
    c.showPage()
    c.save()
    return buf.getvalue()


def render_report_csv(columns: list[str], rows: list[list[Any]]) -> bytes:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["# SevaFlow Management Report — Not an Audited Financial Statement"])
    writer.writerow([neutralize_formula(c) for c in columns])
    for r in rows:
        writer.writerow([neutralize_formula(v) for v in r])
    return buf.getvalue().encode("utf-8")
