# Tenant Isolation Audit

- **Audit Timestamp:** `2026-12-28T18:03:24Z`

## Application-Layer Isolation (`PASS` on SQLite)
Verified via Centre A vs Centre B automated integration tests (`403` / `404` on cross-tenant access, composite FKs enabled with `PRAGMA foreign_keys=ON`):
- Centres, memberships, settings & invitations (`test_multi_tenancy.py`)
- Applicants, services, applications, notes & assignments (`test_phase4_applications.py`)
- Documents, downloads, deletions & quotas (`test_phase5_documents.py`)
- Payments, receipts, refunds, expenses, cash sessions & reports (`test_phase6_finance.py`)
- In-app inbox, preferences, consents, templates & deliveries (`test_phase7_notifications.py`)
- Employees, attendance, leave, shifts, payroll & advances (`test_phase8_workforce.py`)
- Analytics, PDF/CSV/XLSX reports, schedules & insights (`test_phase9_analytics.py`)
- Subscriptions, invoices, support tickets & internal notes (`test_phase10_saas_billing.py`)
- Header override spoofing (`X-Centre-ID` mismatch) rejected `403`.

## Database-Layer RLS (`NOT VERIFIED` — `D-003`, HIGH)
- PostgreSQL `ENABLE + FORCE ROW LEVEL SECURITY` DDL exists across migrations `0004`–`0011`, transaction-local `set_config(..., true)` + pool-checkin `RESET` exists in `app/core/database.py` & `app/core/tenancy.py`, and least-privilege role script exists in `scripts/setup_postgres_rls_role.sql`.
- **However, `tests/integration/test_phase3_postgres_rls.py` was `SKIPPED`** because `TEST_POSTGRES_ADMIN_URL` / `TEST_POSTGRES_APP_URL` and local PostgreSQL are unavailable. Cross-tenant PostgreSQL RLS isolation under `sevaflow_app` (`NOSUPERUSER`/`NOBYPASSRLS`) **must** pass before commercial launch.
