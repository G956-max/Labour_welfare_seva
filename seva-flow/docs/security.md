# SevaFlow Phase 2 — Security Architecture & Controls

## Standards Alignment

Controls follow OWASP Authentication, Password Storage, Session Management, and API Security Top 10 guidance, plus applicable NIST SP 800-63B practices. This document does not claim independent security certification or formal penetration testing.

## Cryptographic Controls

| Asset | Mechanism | Key / Storage |
|---|---|---|
| Passwords | Argon2id (`m=64 MiB, t=3, p=1`) | `user_credentials.password_hash` (salted per user) |
| Access & MFA challenge JWTs | HS256 (explicit allowlist) | `JWT_SECRET_KEY` (env only, >=32 chars in production) |
| Refresh, verification, reset tokens | `secrets.token_urlsafe(32)` + SHA-256 | Token hash only in DB |
| MFA TOTP secrets | AES-256-GCM (`mfa1:` base64 IV+CT) | SHA-256 derived key from `MFA_ENCRYPTION_KEY` (must differ from `JWT_SECRET_KEY`) |
| MFA recovery codes | `secrets.token_hex(5)` formatted `XXXXX-XXXXX` + SHA-256 | `mfa_recovery_codes.code_hash` only |
| Constant-time checks | `hmac.compare_digest` | Passwords confirmation & CSRF header comparison |

## Browser Cookies & CSRF Protection

- `sf_access` — `HttpOnly`, `SameSite=Lax`, `Path=/`, `Secure` (auto-enabled on HTTPS, staging, and production).
- `sf_refresh` — `HttpOnly`, `SameSite=Strict`, `Path=/api/v1/auth`, `Secure`.
- `sf_csrf` — Readable double-submit cookie (`HttpOnly=False`, `SameSite=Strict`, `Path=/`, `Secure`).
- Every cookie-authenticated state-changing request (`POST`, `PUT`, `PATCH`, `DELETE`), including cookie-based `POST /api/v1/auth/refresh`, must include header `X-CSRF-Token` matching `sf_csrf` (`403 CSRF_FAILED`).
- Bearer-token API clients do not trigger cookie CSRF checks.
- Do **not** store long-lived refresh tokens or credentials in `localStorage`.

## HTTP & Configuration Hardening

- `Settings` rejects production startup when:
  - `DATABASE_URL` is not PostgreSQL, uses placeholder markers, or lacks credentials.
  - `APP_DEBUG=true` or `DATABASE_ECHO=true`.
  - `CORS_ALLOWED_ORIGINS` is empty, contains `*`, or uses non-HTTPS origins.
  - `ALLOWED_HOSTS` is empty or contains `*`.
  - `JWT_SECRET_KEY` or `MFA_ENCRYPTION_KEY` is shorter than 32 characters, uses placeholder markers, or both keys match.
  - `EMAIL_PROVIDER=smtp` without `SMTP_HOST` and `SMTP_FROM_EMAIL`.
- Middleware stack: `RequestIDMiddleware`, `SecurityHeadersMiddleware` (HSTS in staging/production), `AccessLogMiddleware`, `CORSMiddleware` (explicitly allows `X-CSRF-Token`, `Authorization`, `Content-Type`, `X-Request-ID`, `X-Requested-With`), `TrustedHostMiddleware`, and `BodySizeLimitMiddleware`.
- Safe error responses hide stack traces, internal exceptions, and raw validation input values.

## Log Redaction & Audit Integrity

- `app/utils/redaction.py` recursively masks keys containing `password`, `secret`, `token`, `authorization`, `cookie`, `api_key`, `aadhaar`, `pan`, `database_url`, `credential`, `private_key`, `signature`, `totp`, `hotp`, `otp_code`, `recovery_code`, `csrf`, `mfa_challenge`, `mobile`, `phone`, `email`, `address`, `dob`, `bank_account`, and scrubs inline credentials, DSN passwords, Bearer/Basic headers, JWT strings (`eyJ...`), `otpauth://` URIs, `mfa1:` ciphertext blobs, Aadhaar numbers, and PAN identifiers.
- `user_audit_logs` has zero update/delete API endpoints and stores masked IP addresses only (`/24` IPv4, `/48` IPv6).
- **Recommended PostgreSQL hardening for production:** revoke `UPDATE` and `DELETE` on `user_audit_logs` from the application DB role (grant `INSERT` and `SELECT` only).

## RBAC & Deny-by-Default Authorization

Canonical roles: `SUPER_ADMIN`, `CENTRE_OWNER`, `CENTRE_MANAGER`, `EMPLOYEE`, `ACCOUNTANT`.

Permissions: `auth:read_self`, `users:manage`, `audit:read`, `centre:manage`, `finance:read`, `applications:work`.

Admin security routes (`/api/v1/auth/admin/*`) enforce `require_roles("SUPER_ADMIN")` against live DB rows and emit `ROLE_CHANGED`, `ACCOUNT_SUSPENDED`, or `ACCOUNT_ACTIVATED` audit records.

## Known Limitations & Dependency Security Notes

- Run `pip-audit -r backend/requirements.txt` in CI to monitor vulnerabilities.
- As of Phase 2 completion, `pillow==13.0.0` (latest PyPI release, used only internally by `qrcode` to render PNGs from validated internal `upi://pay` and `otpauth://` strings) carries an unpatched upstream advisory (`GHSA-rr9w-vmjp-9cg9`). Never pass untrusted user image uploads through Pillow.
- `argon2-cffi==25.1.0`, `PyJWT==2.15.1` (upgraded from `2.10.1` to resolve 17 CVEs), and `pyotp==2.9.0` reported zero advisories.
