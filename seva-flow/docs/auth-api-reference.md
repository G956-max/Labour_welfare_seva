# SevaFlow Phase 2 — Auth API Reference & Frontend Compatibility

Base prefix: `/api/v1/auth`

All responses use the standard Phase 1 envelope:

```json
{
  "success": true,
  "data": { ... },
  "error": null,
  "meta": { "request_id": "..." }
}
```

Error responses use `"success": false` and `"error": { "code", "message", "details" }`.

## Endpoints

| Method | Path | Auth | CSRF (if cookie) | Success Status | Description |
|---|---|---|---|---|---|
| `POST` | `/api/v1/auth/register` | Public | No | `202` | Creates `EMPLOYEE` (`pending_verification`). Non-enumerating; forbids `role` field. |
| `POST` | `/api/v1/auth/verify-email` | Public | No | `200` | Consumes single-use verification token and activates user. |
| `POST` | `/api/v1/auth/resend-verification` | Public | No | `202` | Invalidates old tokens and sends fresh token if eligible (non-enumerating). |
| `POST` | `/api/v1/auth/login` | Public | No | `200` | Authenticates via email/password; sets cookies + returns Bearer token or `mfa_required` challenge. |
| `POST` | `/api/v1/auth/mfa/verify-login` | Public (challenge JWT) | No | `200` | Completes login with `mfa_challenge_token` + `totp_code` or `recovery_code`. |
| `POST` | `/api/v1/auth/refresh` | Cookie or body `refresh_token` | Yes (cookie) | `200` | Rotates refresh token; detects reuse and revokes entire family (`401 TOKEN_REUSE_DETECTED`). |
| `POST` | `/api/v1/auth/logout` | Access JWT | Yes | `200` | Revokes current session and clears cookies. |
| `POST` | `/api/v1/auth/logout-all` | Access JWT | Yes | `200` | Revokes all active sessions for user and clears cookies. |
| `GET` | `/api/v1/auth/me` | Access JWT | No | `200` | Returns active user profile, DB roles, DB permissions, `mfa_enabled`. |
| `POST` | `/api/v1/auth/change-password` | Access JWT | Yes | `200` | Verifies `current_password`, updates Argon2id hash, revokes other sessions. |
| `POST` | `/api/v1/auth/forgot-password` | Public | No | `202` | Issues single-use expiring reset token (non-enumerating). |
| `POST` | `/api/v1/auth/reset-password` | Public | No | `200` | Consumes reset token, updates password, revokes all sessions. |
| `POST` | `/api/v1/auth/mfa/enroll` | Access JWT | Yes | `200` | Generates encrypted TOTP secret and returns QR PNG data URL (no plaintext secret). |
| `POST` | `/api/v1/auth/mfa/verify` | Access JWT | Yes | `200` | Verifies TOTP code, enables MFA, returns 10 recovery codes once. |
| `POST` | `/api/v1/auth/mfa/disable` | Access JWT | Yes | `200` | Disables MFA after verifying current password and TOTP/recovery code. |
| `GET` | `/api/v1/auth/sessions` | Access JWT | No | `200` | Lists caller's active sessions with masked IPs. |
| `DELETE` | `/api/v1/auth/sessions/{session_id}` | Access JWT | Yes | `200` | Revokes caller's own session (`404` for other users' sessions). |
| `POST` | `/api/v1/auth/admin/users/{user_id}/suspend` | `SUPER_ADMIN` | Yes | `200` | Suspends account and revokes all active sessions. |
| `POST` | `/api/v1/auth/admin/users/{user_id}/activate` | `SUPER_ADMIN` | Yes | `200` | Re-activates account and clears lockout counters. |
| `POST` | `/api/v1/auth/admin/users/{user_id}/roles` | `SUPER_ADMIN` | Yes | `200` | Adds canonical role (`SUPER_ADMIN`, `CENTRE_OWNER`, `CENTRE_MANAGER`, `EMPLOYEE`, `ACCOUNTANT`). |
| `GET` | `/api/v1/auth/admin/audit-logs` | `SUPER_ADMIN` | No | `200` | Returns up to 200 recent security audit events (no raw metadata/PII). |

## Request & Response Examples

### Register (`POST /api/v1/auth/register`)
```json
{
  "full_name": "Priya Raman",
  "email": "priya@example.org",
  "phone": "9876543210",
  "password": "<12+ char strong password>",
  "password_confirmation": "<same password>"
}
```
Response (`202`): `{ "success": true, "data": { "message": "If the details are eligible, a verification email will be sent shortly." }, ... }`

### Login (`POST /api/v1/auth/login`)
```json
{ "email": "priya@example.org", "password": "<password>" }
```
Response (`200`, no MFA): sets `sf_access`, `sf_refresh`, `sf_csrf` cookies and returns `{ mfa_required: false, token_type: "Bearer", access_token, expires_in, user }`.

Response (`200`, MFA enabled): `{ mfa_required: true, mfa_challenge_token, ... }`.

### Common Error Codes

| HTTP | Code | Meaning |
|---|---|---|
| `400` | `INVALID_TOKEN`, `INVALID_PASSWORD`, `INVALID_MFA_CODE`, `MFA_NOT_ENROLLED`, `MFA_NOT_ENABLED` | Invalid/expired one-time token or bad verification code |
| `401` | `UNAUTHORIZED`, `INVALID_CREDENTIALS`, `TOKEN_EXPIRED`, `INVALID_TOKEN`, `SESSION_REVOKED`, `ACCOUNT_INACTIVE`, `TOKEN_REUSE_DETECTED`, `INVALID_MFA_CHALLENGE` | Authentication or session failure |
| `403` | `CSRF_FAILED`, `FORBIDDEN` | Missing/mismatched `X-CSRF-Token` or insufficient DB role |
| `404` | `NOT_FOUND` | Resource/session missing or owned by another user |
| `409` | `MFA_ALREADY_ENABLED` | MFA enrollment/activation attempted while already active |
| `422` | `VALIDATION_ERROR`, `WEAK_PASSWORD` | Request validation, forbidden extra field, or password policy error |
| `429` | `RATE_LIMITED` | Fixed-window auth rate limit exceeded |

## Environment Variables (Phase 2 Additions)

See `backend/.env.example` for placeholder entries: `JWT_SECRET_KEY`, `JWT_ALGORITHM`, `JWT_ISSUER`, `JWT_AUDIENCE`, `ACCESS_TOKEN_EXPIRE_MINUTES`, `REFRESH_TOKEN_EXPIRE_DAYS`, `MFA_CHALLENGE_EXPIRE_MINUTES`, `MFA_ENCRYPTION_KEY`, `MFA_ISSUER_NAME`, `PASSWORD_MIN_LENGTH`, `LOGIN_MAX_FAILED_ATTEMPTS`, `LOGIN_LOCKOUT_MINUTES`, `EMAIL_VERIFICATION_EXPIRE_HOURS`, `PASSWORD_RESET_EXPIRE_MINUTES`, `RATE_LIMIT_AUTH_REQUESTS`, `RATE_LIMIT_WINDOW_SECONDS`, `ACCESS_COOKIE_NAME`, `REFRESH_COOKIE_NAME`, `CSRF_COOKIE_NAME`, `COOKIE_SAMESITE`, `EMAIL_PROVIDER`, `SMTP_*`, `APP_PUBLIC_URL`.

## Existing Frontend Compatibility Audit

The existing unchanged **Labour Welfare Seva** frontend (`d:/sevaflow/sevaflow/web/public/`) was audited without modifying any files:

| Aspect | Existing Frontend Contract (preserved via `app/api/compat.py`) | Phase 2 SaaS Auth Contract (`/api/v1/auth/*`) |
|---|---|---|
| Base URL | Unversioned `/api/*` | Versioned `/api/v1/auth/*` |
| Auth Cookie | `md_sess` (HttpOnly opaque session) | `sf_access` (HttpOnly JWT), `sf_refresh` (HttpOnly, path `/api/v1/auth`) |
| CSRF Header | `X-Requested-With: maiyam` | `X-CSRF-Token` matching readable `sf_csrf` cookie |
| Error Envelope | Flat `{ "error": "..." }` | Standardized `{ "success": false, "error": { "code", "message", "details" }, "meta": { "request_id" } }` |
| Identity Field | `username` + legacy roles (`admin`, `manager`, `employee`) | Normalized `email` + `phone` + SaaS RBAC roles (`SUPER_ADMIN`, `CENTRE_OWNER`, `CENTRE_MANAGER`, `EMPLOYEE`, `ACCOUNTANT`) |
| CORS Credentials | Same-origin served from FastAPI | Cross-origin requires `credentials: "include"` and `X-CSRF-Token` (explicitly allowed in `CORSMiddleware`) |

When a future frontend phase migrates to `/api/v1/auth/*`, the client must:
1. Send `credentials: "include"` on browser `fetch` calls.
2. Read the `sf_csrf` cookie and attach it as the `X-CSRF-Token` header on all state-changing cookie requests (including `/refresh`, `/logout`, `/mfa/*`, `/change-password`, `DELETE /sessions/{id}`).
3. Handle `mfa_required: true` by prompting for a TOTP or recovery code and posting to `/api/v1/auth/mfa/verify-login`.
4. Avoid storing refresh tokens or passwords in `localStorage`.
5. Refresh expired access tokens transparently on `401 TOKEN_EXPIRED` and redirect to login on `TOKEN_REUSE_DETECTED` or `SESSION_REVOKED`.
