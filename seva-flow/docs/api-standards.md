# API Standards & Existing Frontend Compatibility

## Base Path

All Phase 1 endpoints live under `API_V1_PREFIX` (default `/api/v1`).

## Standard Response Envelope

Success:

```json
{
  "success": true,
  "data": { "status": "ok" },
  "error": null,
  "meta": {
    "request_id": "550e8400-e29b-41d4-a716-446655440000",
    "timestamp": "2026-12-28T06:00:00+00:00"
  }
}
```

Error:

```json
{
  "success": false,
  "data": null,
  "error": {
    "code": "VALIDATION_ERROR",
    "message": "Request validation failed.",
    "details": [
      { "field": "query.param", "message": "Field required", "type": "missing" }
    ]
  },
  "meta": {
    "request_id": "550e8400-e29b-41d4-a716-446655440000",
    "timestamp": "2026-12-28T06:00:00+00:00"
  }
}
```

## Phase 1 Endpoints

| Method | Path | Success | Failure | Purpose |
|---|---|---|---|---|
| `GET` | `/api/v1/health` | `200` | — | Liveness check (no secrets, no DB query) |
| `GET` | `/api/v1/ready` | `200` | `503` | Readiness check including database `SELECT 1` |

OpenAPI docs (enabled in `development`/`testing`, disabled by default in `staging`/`production`):
- Swagger UI: `/api/v1/docs`
- ReDoc: `/api/v1/redoc`
- OpenAPI JSON: `/api/v1/openapi.json`

## HTTP Status & Header Conventions

- `200 OK` – Successful read or readiness probe.
- `400 Bad Request` – Malformed request.
- `404 Not Found` – Unknown route or resource.
- `405 Method Not Allowed` – Unsupported HTTP verb.
- `409 Conflict` – Database integrity conflict.
- `413 Payload Too Large` – Body exceeds `MAX_REQUEST_BODY_BYTES`.
- `422 Unprocessable Entity` – Validation error (raw input values intentionally omitted).
- `500 Internal Server Error` – Unexpected error (no stack trace in response).
- `503 Service Unavailable` – Database unavailable / not ready.
- Correlation header: `X-Request-ID` echoed or generated on every response.

---

## Existing Frontend Compatibility Audit (Section 12)

Inspected existing web frontend without modifying any file (`d:\sevaflow\sevaflow\web\public\js\web-bridge.js`, `login.js`, and `web/server/app.js`).

### Observed Frontend API Base & Auth Expectations

- **Base URL:** Same-origin `/api/*` (unversioned).
- **CSRF Header:** Non-GET calls require `X-Requested-With: maiyam`.
- **Session Cookie:** `md_sess` (`HttpOnly`, `SameSite=Strict`, `Secure` over HTTPS).
- **Error Shape:** Expects `{ "error": "<message>" }` on failure.

### Existing Frontend Endpoint Inventory (Not Implemented in Phase 1)

| Group | Existing Endpoints |
|---|---|
| Setup / Auth | `GET /api/setup-status`, `POST /api/login`, `POST /api/logout`, `GET /api/me`, `POST /api/me/password` |
| Staff & Users | `GET /api/staff`, `GET /api/users`, `POST /api/users`, `PATCH /api/users/:id`, `GET /api/lookup-aadhaar` |
| Collection Sync | `GET /api/data`, `GET /api/changes?since=<v>`, `POST /api/sync` |
| Operations | `POST /api/receipt-no`, `GET /api/upi-qr`, `GET /api/leaderboard?week=<iso>` |
| Secrets / Backup | `POST /api/secret/encrypt`, `POST /api/secret/decrypt`, `GET /api/backup`, `POST /api/restore` |

### Integration Mismatches to Resolve in Phase 2+

1. **Versioning:** Existing frontend calls `/api/*`; new backend serves `/api/v1/*`.
2. **Response Envelope:** Existing frontend expects flat JSON payloads and `{ "error": "..." }`; new backend uses `{ success, data, error, meta }`.
3. **Authentication Model:** Existing frontend relies on cookie `md_sess` + fixed `X-Requested-With: maiyam`; Phase 2 will introduce proper SaaS auth (JWT/session rotation, RBAC, tenant scoping).
4. **Sync Architecture:** Existing frontend uses generic collection sync (`/api/data`, `/api/sync`, `/api/changes`); SaaS backend should expose normalized REST domain resources (or an explicit compatibility adapter if the legacy UI must connect directly).
5. **Sensitive Data & Aadhaar:** Existing UI passes base64 photos/signatures and 12-digit Aadhaar in JSON; Phase 2/3 must move files to object storage and encrypt/mask Aadhaar at rest.
