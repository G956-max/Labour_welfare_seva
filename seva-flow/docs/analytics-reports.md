# Phase 9 — Reports, Analytics & Business Intelligence Dashboard

## Overview
Phase 9 transforms real operational records from Phases 1–8 into SQL-aggregated dashboards, privacy-safe analytics, downloadable PDF/CSV/XLSX reports, recurring schedules, and rule-based business insights (`0010_analytics_bi`). Existing Phase 3 (`GET /centres/{centre_id}/reports`) and Phase 6 (`GET /centres/{centre_id}/financial-reports`) routes remain unchanged.

## Metric Definitions & Calculation Rules
- **Timezone & Date Ranges:** Inputs are interpreted in the centre's configured timezone (`Asia/Kolkata` default) and converted to UTC half-open bounds `[start_utc, end_utc)`. Supported presets: `today`, `yesterday`, `last_7_days`, `last_30_days`, `this_month`, `previous_month`, `this_year`, or custom `date_from`/`date_to` (max 366 days).
- **Applications:** Grouped directly in SQL by `status`; pending includes `DRAFT`, `SUBMITTED`, `DOCUMENT_REQUIRED`, `DOCUMENT_VERIFICATION`. Approval, rejection, and completion rates divide by non-cancelled applications (`total - CANCELLED`). Average processing duration measures `(completed_at - created_at)` in hours across `COMPLETED` records.
- **Financial (DECIMAL-safe, Management Report Only):**
  - Gross collection sums `payment_transactions.amount` where status is in `SUCCESS`, `PARTIALLY_PAID`, `PARTIALLY_REFUNDED`, or `REFUNDED` (failed/pending/cancelled excluded).
  - Refunds sum completed `refund_transactions.amount`.
  - Net collection = `Gross - Completed Refunds`.
  - Approved expenses sum `centre_expenses.amount` where `status = 'APPROVED'`.
  - **Profit is intentionally omitted** because complete statutory/accrual accounting data may not exist.
- **Employees:** Attendance and application workload counts only; salary data is excluded and workload is clearly separated from performance evaluation.
- **Services:** Aggregate counts and `repeat_applicants_count` only; applicant names, emails, and phones are never included.

## Report Exports & Formula Injection Protection
- **Formats:** Landscape A4 **PDF** (page numbers, centre branding, totals, disclaimer via ReportLab), **CSV**, and standards-compliant **XLSX** (built using Python stdlib `zipfile` + escaped OOXML XML — zero extra dependencies).
- **Formula Injection Defense:** Every CSV and XLSX cell starting with `=`, `+`, `-`, `@`, `\t`, or `\r` is prefixed with a single quote (`'`) via `neutralize_formula()` so spreadsheet clients render it strictly as literal text.
- **Supported Report Types (14):** `DAILY_APPLICATION`, `MONTHLY_APPLICATION`, `APPLICATION_STATUS`, `SERVICE_WISE`, `EMPLOYEE_WORKLOAD`, `ATTENDANCE`, `DAILY_COLLECTION`, `MONTHLY_FINANCIAL`, `PAYMENT_METHOD`, `REFUND`, `EXPENSE`, `OUTSTANDING_PAYMENT`, `DOCUMENT_STORAGE`, `NOTIFICATION_DELIVERY`.
- **Storage Honesty:** Locally (`STORAGE_BACKEND=disabled`), `/reports/{report_id}/download` streams freshly rendered database bytes with `X-Report-Source: database-live` and logs `REPORT_DOWNLOADED` in append-only `report_access_audit_logs`. Private R2 upload persistence activates when Cloudflare R2 credentials are configured.

## Rule-Based Business Insights
Compares the latest 7-day window against the preceding 7-day window directly from DB counts/sums (no LLM/fake AI advice): `PENDING_APPS_INCREASED`, `UPI_COLLECTION_INCREASED`, and `NOTIFICATION_FAILURES_INCREASED`.

## Known Limitations & Production Blockers
- Live PostgreSQL RLS verification for revision `0010_analytics_bi` under `sevaflow_app` remains pending a real PostgreSQL instance.
- Scheduled report cron runner daemon and R2 report artifact archival are not running locally; schedules persist in `scheduled_reports` with deduplication (`UNIQUE (tenant_id, report_type, export_format, cadence)`).
- Application queries currently use live SQL aggregations without a Redis/in-memory cache layer to prevent stale cross-tenant cache risk; add tenant-prefixed cache keys only after benchmarking real PostgreSQL load.
