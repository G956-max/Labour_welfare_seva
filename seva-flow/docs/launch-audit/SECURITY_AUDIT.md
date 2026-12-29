# Security Audit

- **Audit Timestamp:** `2026-12-28T18:03:24Z`
- **Disclaimer:** This is a technical code & runtime audit — **not** a formal third-party penetration test or security certification.

## Static & Tooling Results
- **Ruff (`ruff check .` & `ruff format --check .`):** `All checks passed!`, `119 files already formatted`.
- **Git Secret Scan (`git grep` on `seva-flow/`):** `0` matches for private keys, AWS keys, `sk_live_`, `rzp_live_`, or hardcoded `Labour@2026`. Tracked files exclude `.env`, `*.db`, `.venv/`, and caches.
- **`pip-audit --vulnerability-service osv`:** **7 known vulnerabilities in 3 packages:**
  - `pillow 13.0.0` — `GHSA-rr9w-vmjp-9cg9` (**runtime**, no fix version published yet; isolate image parsing in a sandboxed worker container).
  - `pytest 8.3.5` — `PYSEC-2026-1845` (**dev-only**, fix `9.0.3`).
  - `setuptools 65.5.0` — `PYSEC-2022-43012`, `PYSEC-2025-49`, `PYSEC-2026-1918`, `PYSEC-2026-3447`, `GHSA-xmj3-9gf7-h52w` (**build tooling**, fix `84.1.0`).

## Application Controls Verified (`PASS` in SQLite tests)
- Argon2id password hashing, HS256 JWT with explicit algorithm/issuer/audience checks, rotating refresh token families + reuse detection, TOTP MFA (AES-256-GCM encrypted secrets + hashed single-use recovery codes), double-submit CSRF, DB rate limiting, and `SUPER_ADMIN` MFA gating.
- Log redaction scrubs secrets, DSN credentials, JWTs, Aadhaar/PAN patterns, signed URLs, SMS/WhatsApp tokens, webhook secrets, and message bodies.
- CSV/XLSX formula-injection neutralization verified in `test_phase9_analytics.py`.

## Response Headers (`http://127.0.0.1:8000/api/v1/health`)
- Present: `x-content-type-options: nosniff`, `x-frame-options: DENY`, `referrer-policy: strict-origin-when-cross-origin`, `permissions-policy: camera=(), microphone=(), geolocation=()`, `x-request-id`.
- Missing at app layer (`D-008`, LOW): `Strict-Transport-Security` and `Content-Security-Policy` (must be set at TLS reverse proxy); `server: uvicorn` shown in dev (`Dockerfile` disables via `--no-server-header`).

## Production Fail-Closed Config Checks (`PASS`)
All 4 unsafe production configs raised `ValidationError` as expected: `reject_sqlite_prod`, `reject_debug_prod`, `reject_wildcard_cors_prod`, `reject_local_test_storage_prod`.
