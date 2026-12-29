# Test Execution Report

- **Audit Timestamp:** `2026-12-28T18:03:24Z` – `2026-12-28T18:04:47Z`
- **Environment:** Windows, Python `3.11.9` (`.venv`), SQLite (`PRAGMA foreign_keys=ON`), single-process Uvicorn at `http://127.0.0.1:8000`

| Test ID | Suite / Check | Environment | Result | Evidence |
|---|---|---|---|---|
| **T-01** | Full Pytest Suite (Phases 1–10 + compat + migrations) | Isolated SQLite DBs | **87 PASSED, 0 FAILED, 1 SKIPPED** (`42 warnings`, `127.06s`) | `task-1360.log` |
| **T-02** | `test_phase3_postgres_rls.py` | Requires live PG + `sevaflow_app` | **SKIPPED / BLOCKED** | Missing `TEST_POSTGRES_ADMIN_URL` / `TEST_POSTGRES_APP_URL` |
| **T-03** | Ruff Lint & Format (`119` files) | Local CLI | **PASS** (`All checks passed!`, `119 files already formatted`) | `task-1359.log` |
| **T-04** | `pip-audit --vulnerability-service osv` | Local `.venv` | **FAIL (Advisories Found)** — `7` advisories across `pillow`, `pytest`, `setuptools` | `task-1359.log` |
| **T-05** | OpenAPI & DB Schema Drift Audit | `sevaflow.db` + live Uvicorn | **PASS** (`153` paths / `179` ops, `106` tables, `0` drift, `PRAGMA integrity_check=ok`, `0` FK issues) | `launch_audit.py` |
| **T-06** | SQLite Online Backup & Restore | Isolated temp DB | **PASS** (backup `12.22 ms`, restore `17.83 ms`, `106` tables, `integrity=ok`) | `launch_audit.py` |
| **T-07** | Production Fail-Closed Config Checks | Local Pydantic validation | **PASS** (`4/4` unsafe prod configs rejected) | `launch_audit.py` |
| **T-08** | HTTP Asset & Legacy API Parity | Live `127.0.0.1:8000` | **PASS** (`23/23` assets `200`, `14/14` literal `/api/*` matched) | Inline script |
| **T-09** | Live Browser Visual/Console/Responsive Audit | Chrome DevTools MCP | **NOT VERIFIED** | Chrome `DevToolsActivePort` missing |
| **T-10** | Progressive Loopback Load Test (`10`/`25`/`50` conc) | Single-process Uvicorn + SQLite | **PASS (local baseline only)** — `0` errors, `195.7–237.65 RPS` | `launch_audit.py` |
| **T-11** | External Live Integrations (PG, Docker, R2, ClamAV, SMTP, SMS, WhatsApp, Razorpay, Cashfree, k6) | Missing local tools/creds | **NOT VERIFIED** | See `KNOWN_LIMITATIONS.md` |
