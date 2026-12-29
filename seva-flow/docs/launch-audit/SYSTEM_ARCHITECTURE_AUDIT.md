# System Architecture Audit

- **Audit Timestamp:** `2026-12-28T18:03:24Z`
- **Repository:** `d:\sevaflow` (`main` at `ea251e8`, remote `https://github.com/G956-max/Labour_welfare_seva.git`)
- **Backend Path:** `d:\sevaflow\seva-flow\backend` (Python `3.11.9` locally; `Dockerfile` targets `python:3.12-slim`)
- **Frontend Path:** `d:\sevaflow\sevaflow\web\public` (23 static files; Express server in `web/server/`)

## High-Level Architecture Map
1. **Unchanged Labour Welfare Seva Frontend (`web/public/`):** Talks strictly to legacy `/api/*` (`web-bridge.js` + `login.js` + `X-Requested-With: maiyam` + `md_sess` cookie).
2. **Legacy Compatibility Layer (`app/api/compat.py`):** 21 `/api/*` endpoints persisting into `users`, `sessions`, `records`, `meta`, `fails`.
3. **Commercial SaaS API (`app/api/v1/`):** `153` OpenAPI paths (`179` HTTP operations) across Phases 1–10 (health, auth/MFA, multi-tenant centres/RBAC, applications/workflows, private R2/ClamAV document storage, Decimal financial ledger/PDF receipts/cash closing, notifications/SMS/Email/WhatsApp, workforce/attendance/leave/payroll, SQL analytics/exports/insights, SaaS subscriptions/platform admin/support desk).
4. **Database:** `106` SQLite tables locally (`105` ORM tables + `alembic_version` at `0011_saas_billing`); zero model-to-schema drift. PostgreSQL RLS DDL is defined for Phases 3–10 but unexecuted locally (`psql`/`docker` missing).

## Key Architectural Findings
- **D-001 (HIGH):** Zero `/api/v1/*` calls exist in `web/public/`; Phases 2–10 SaaS endpoints are backend-only today.
- **D-002 (HIGH):** `d:\sevaflow\sevaflow` is committed as a `160000` gitlink without `.gitmodules`.
- **D-005 (MEDIUM):** Phase 3 `centres.py` retains overlapping CRUD paths alongside Phase 4/5/6/9 endpoints for backward compatibility.
- **D-007 (MEDIUM):** Three deployment definitions coexist (`netlify.toml`, `web/vercel.json`, `backend/Dockerfile`).
