# Bug and Defect Register

- **Audit Timestamp:** `2026-12-28T18:03:24Z`

| ID | Severity | Module | Issue Summary | Status | Fix / Action Required |
|---|---|---|---|---|---|
| **D-001** | **HIGH** | Frontend / API Integration | `web/public/` calls only legacy `/api/*` (`compat.py`); `0` calls to Phases 2–10 `/api/v1/*` SaaS endpoints. | Open | Plan and build dedicated SaaS frontend integration against `/api/v1/*` (no redesign during audit). |
| **D-002** | **HIGH** | Git / Release Hygiene | `d:\sevaflow\sevaflow` is tracked as a `160000` gitlink without `.gitmodules` in `Labour_welfare_seva.git` (`m sevaflow`). | Open | Convert nested repo into normal tracked folder (preserving backup of nested `.git`) or add `.gitmodules` after user confirmation. |
| **D-003** | **HIGH** | Database / Multi-Tenancy | PostgreSQL 16+ execution & RLS policies (`0004`–`0011`) under restricted `sevaflow_app` role are unverified locally (`psql`/`docker` missing). | Open | Provision staging PostgreSQL, run `alembic upgrade head`, apply `scripts/setup_postgres_rls_role.sql`, run `test_phase3_postgres_rls.py`. |
| **D-004** | **MEDIUM** | Dependencies / Supply Chain | `pip-audit` reports `pillow 13.0.0` (`GHSA-rr9w-vmjp-9cg9`, no fix yet), dev `pytest 8.3.5` (`PYSEC-2026-1845`, fix `9.0.3`), `setuptools 65.5.0` (5 advisories, fix `84.1.0`). | Open | Upgrade `pytest`/`setuptools` in dev/build envs; monitor Pillow patch & isolate image processing in sandboxed worker container. |
| **D-005** | **MEDIUM** | Backend API | Phase 3 `centres.py` retains overlapping CRUD routes alongside Phases 4–9 endpoints. | Open | Document deprecation timeline once frontend migrates to canonical Phase 4–9 endpoints. |
| **D-006** | **MEDIUM** | Background Workers | `document_jobs`, `notification_jobs`, `scheduled_reports`, and trial/renewal sweeps lack running standalone worker daemons. | Open | Deploy dedicated worker & scheduler containers alongside API in staging/production. |
| **D-007** | **MEDIUM** | Deployment Config | Unused legacy `netlify.toml` (Firestore/Node 20) coexists with `web/vercel.json` (Neon/Express) and `seva-flow/backend` (FastAPI). | Open | Archive or remove unused deployment configs so only canonical targets remain. |
| **D-008** | **LOW** | HTTP Security Headers | `Strict-Transport-Security` and `Content-Security-Policy` not emitted at FastAPI layer; `server: uvicorn` shown in local dev. | Open | Enforce HSTS & CSP at TLS reverse proxy; production `Dockerfile` already passes `--no-server-header`. |
| **D-009** | **LOW** | Test Warnings | Benign SQLite `SAWarning` on expression index `ix_auth_users_email_lower` and `StarletteDeprecationWarning` for `httpx` in `TestClient`. | Open | Non-blocking; confirm clean index reflection on PostgreSQL. |

**Critical Defects Found:** `0`
**High Defects Found:** `3` (`D-001`, `D-002`, `D-003`)
**Medium Defects Found:** `4` (`D-004`–`D-007`)
**Low Defects Found:** `2` (`D-008`, `D-009`)
