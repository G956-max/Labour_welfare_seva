# Production Launch Checklist

## Final Decision
**`NOT READY – High-priority issues remain.`**

## Pre-Launch Scorecard
| Category | Result |
|---|---|
| Frontend Functionality | NOT VERIFIED (live browser unavailable; `23/23` static assets `200`, `0` `/api/v1/*` calls) |
| Backend Functionality | PASS (Phases 1–10 implemented & tested on SQLite) |
| API Testing | PASS (`153` `/api/v1/*` paths + `21` `/api/*` routes; `87` Pytest tests passed) |
| Database Persistence | PASS (SQLite verified; PostgreSQL NOT VERIFIED) |
| Database Integrity | PASS (SQLite `integrity=ok`, `0` FK errors, `0` drift; PG NOT VERIFIED) |
| Authentication | PASS (Argon2id, HS256 JWT rotation, MFA, lockout, CSRF on SQLite) |
| Authorization | PASS (RBAC, granular perms, owner-only billing, MFA `SUPER_ADMIN` on SQLite) |
| Tenant Isolation | NOT VERIFIED (App-layer PASS on SQLite; PG RLS under `sevaflow_app` unexecuted) |
| File Storage | NOT VERIFIED (`local_test` PASS; live R2 & ClamAV unverified) |
| Application Workflow | PASS (transitions, maker-checker, history, notes, numbering on SQLite) |
| Financial Operations | NOT VERIFIED (Decimal ledger/cash/PDF PASS on SQLite; live gateway unverified) |
| Subscription Billing | NOT VERIFIED (lifecycle/quotas/MRR PASS on SQLite; live gateway & GST review pending) |
| Notifications | NOT VERIFIED (in-app/Tamil/consent/webhook logic PASS; live SMTP/SMS/WA unverified) |
| Employee Management | PASS (CRUD, invites, attendance, leave, Decimal payroll, advances on SQLite) |
| Reports & Analytics | PASS (SQL math, PDF/CSV/XLSX formula-safe exports, BI insights on SQLite) |
| Background Jobs | NOT VERIFIED (queue logic PASS; standalone worker/scheduler daemons not running) |
| Performance | NOT VERIFIED (`10`–`50` conc loopback PASS; `k6` PG staging load test not run) |
| Reliability | PASS (fail-closed errors & config checks; PG failure drills pending) |
| Backup & Recovery | NOT VERIFIED (SQLite backup/restore PASS; PG `pg_dump`/PITR not executed) |
| Deployment Security | NOT VERIFIED (Dockerfile/Compose hardened; Docker build & edge HSTS/CSP pending) |

## Mandatory Gates Before Commercial Launch
1. Wire the frontend UI to canonical `/api/v1/*` SaaS endpoints (`D-001`) and run full Playwright/Chrome E2E tests.
2. Fix `d:\sevaflow\sevaflow` nested git repo tracking in `Labour_welfare_seva.git` (`D-002`).
3. Provision PostgreSQL 16+, run migrations `0001`–`0011`, apply `setup_postgres_rls_role.sql`, and pass `test_phase3_postgres_rls.py` under `sevaflow_app` (`D-003`).
4. Configure and live-test Cloudflare R2, ClamAV (`clamd`), SMTP, TRAI/DLT SMS, official Meta WhatsApp Cloud API, and Razorpay/Cashfree merchant webhooks.
5. Complete qualified CA/tax review before enabling `SUBSCRIPTION_GST_VERIFIED_BILLING=true`.
6. Deploy standalone worker/scheduler daemons (`document_jobs`, `notification_jobs`, `scheduled_reports`, renewal/trial sweeps) and isolate Pillow image processing (`D-004`).
7. Run `k6` load testing (`100`–`1,000` users) against staging PostgreSQL and execute a real `pg_dump` / `pg_restore` drill.
8. Add edge TLS HSTS & CSP headers (`D-008`) and remove unused `netlify.toml` (`D-007`).
