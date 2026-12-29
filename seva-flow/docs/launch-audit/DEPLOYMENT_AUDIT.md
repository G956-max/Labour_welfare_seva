# Deployment & Configuration Audit

- **Audit Timestamp:** `2026-12-28T18:03:24Z`

## Inspected Artifacts
- `d:\sevaflow\seva-flow\backend\Dockerfile` — Multi-stage `python:3.12-slim`, non-root user `sevaflow` (`UID 10001`), `--proxy-headers --no-server-header`, container `HEALTHCHECK` on `/api/v1/health`. (**Build/run `NOT VERIFIED` locally**: `docker` missing.)
- `d:\sevaflow\seva-flow\backend\docker-compose.yml` — PostgreSQL 16-alpine bound strictly to `127.0.0.1`, persistent volume `sevaflow_pgdata`, required env vars (no hardcoded passwords).
- `d:\sevaflow\seva-flow\backend\docker-compose.prod.yml` — Resets Postgres port exposure, `read_only: true`, `tmpfs: /tmp`, `no-new-privileges:true`, `--workers 2`, `APP_ENV=production`, `APP_DEBUG=false`, `OPENAPI_ENABLED=false`.
- `d:\sevaflow\sevaflow\web\vercel.json` — Live Express/Neon deployment (`labour-welfare-seva.vercel.app`) with security headers (`X-Frame-Options: DENY`, `nosniff`, `Referrer-Policy: same-origin`).
- `d:\sevaflow\sevaflow\netlify.toml` — Unused legacy Netlify/Firestore config (`D-007`).

## Findings
- **PASS:** Production startup rejects SQLite, debug mode, wildcard CORS, placeholder secrets, and `local_test` storage.
- **PASS:** No `.env`, `*.db`, `.venv/`, or secret keys tracked in `seva-flow/`.
- **FAIL / HIGH (`D-002`):** `d:\sevaflow\sevaflow` is committed as a `160000` gitlink without `.gitmodules` in `Labour_welfare_seva.git` (shows empty folder on GitHub; recent frontend changes unpushed to `origin/main`).
- **MEDIUM (`D-007`):** Archive or remove unused `netlify.toml` to eliminate deployment confusion.
- **LOW (`D-008`):** Configure HSTS (`Strict-Transport-Security`) and CSP headers at the production TLS reverse proxy / CDN edge.
