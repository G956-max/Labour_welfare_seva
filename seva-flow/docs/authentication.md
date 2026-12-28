# SevaFlow Phase 2 — Authentication Architecture

This document covers the PostgreSQL-backed authentication system introduced in Phase 2 (`alembic` revision `0003_auth_security`). It coexists alongside the Phase 1 foundation (`/api/v1/health`, `/api/v1/ready`) and the legacy Labour Welfare Seva compatibility router (`/api/*`) without modifying the existing frontend.

## Design Principles

- **Database persistence only:** All users, credentials, sessions, refresh tokens, verification/reset tokens, login attempts, MFA enrollments, recovery codes, rate-limit buckets, and audit logs live in SQL tables (`auth_users` and 14 companion tables). Zero in-memory auth stores are used.
- **No automatic privileges:** Public registration (`POST /api/v1/auth/register`) always assigns the lowest-privilege `EMPLOYEE` role and sets `status = 'pending_verification'`. Request schemas use `ConfigDict(extra="forbid")`, rejecting injected fields such as `role`.
- **Non-enumerating responses:** Registration, login, resend verification, and password reset return generic responses and perform constant-time dummy Argon2id verification on unknown accounts.
- **No hardcoded credentials:** Migration `0003_auth_security` seeds canonical RBAC `roles`, `permissions`, and `role_permissions` only. No user accounts or passwords are created by migrations.

## Database Tables (`0003_auth_security`)

| Table | Purpose |
|---|---|
| `auth_users` | Normalized user identity (`email` lower-unique, `phone` unique), status constraint, lockout counters |
| `user_credentials` | Argon2id password hashes (`algorithm = 'argon2id'`) and change timestamp |
| `roles`, `permissions`, `role_permissions` | Canonical RBAC catalog (`SUPER_ADMIN`, `CENTRE_OWNER`, `CENTRE_MANAGER`, `EMPLOYEE`, `ACCOUNTANT`) |
| `user_roles` | Many-to-many role assignment with `assigned_by` audit FK |
| `user_sessions` | Active and revoked persistent sessions with masked IP (`/24` IPv4, `/48` IPv6) |
| `refresh_tokens` | SHA-256 hashed rotating refresh tokens with `family_id` and `replaced_by_id` chain |
| `email_verification_tokens` | SHA-256 hashed single-use expiring verification tokens |
| `password_reset_tokens` | SHA-256 hashed single-use expiring password reset tokens |
| `login_attempts` | Per-attempt authentication telemetry (masked IP, user-agent, outcome) |
| `user_mfa` | AES-256-GCM encrypted TOTP secrets (`mfa1:` prefix) and activation state |
| `mfa_recovery_codes` | SHA-256 hashed single-use backup codes |
| `user_audit_logs` | Append-only security event log with redacted metadata |
| `rate_limits` | DB-backed fixed-window rate-limit buckets keyed by scope and masked IP |

Note: Legacy compatibility tables (`users`, `sessions`, `records`, `meta`, `fails`) from `0002_core_tables` are untouched.

## Password Hashing & Policy

Implemented in `backend/app/core/auth_security.py` using `argon2-cffi`:

- Algorithm: **Argon2id** (`time_cost=3`, `memory_cost=65536` KiB / 64 MiB, `parallelism=1`, `hash_len=32`, `salt_len=16`).
- Transparent rehash on login when parameters change (`check_needs_rehash`).
- Policy rules enforced on registration, password change, and password reset:
  - Length between `PASSWORD_MIN_LENGTH` (default `12`) and `128`.
  - Rejects common weak passwords.
  - Requires at least one lowercase letter, uppercase letter, digit, and special character.
  - Rejects passwords containing the email local-part or any name token (4+ chars).
  - Constant-time confirmation comparison.

## Token Lifecycle

### Access Tokens (JWT)
- Signed with `JWT_SECRET_KEY` (HS256 explicit allowlist; unsigned `none` and mismatched algorithms rejected).
- Short-lived (`ACCESS_TOKEN_EXPIRE_MINUTES`, default `15`).
- Required claims validated on every request: `sub`, `sid`, `jti`, `typ` (`"access"`), `iss`, `aud`, `iat`, `nbf`, `exp`.
- On every authenticated request, `get_auth_context` verifies the `user_sessions` row is active and unrevoked, verifies `auth_users.status == 'active'`, and loads fresh `roles` and `permissions` directly from the database (never trusts JWT role claims alone).

### MFA Challenge Tokens (JWT)
- Single-purpose token (`typ = "mfa_challenge"`, default `5` minutes expiry).
- Strictly rejected by `get_auth_context` on protected API endpoints.

### Refresh Tokens (Opaque)
- Cryptographically random (`secrets.token_urlsafe(32)`), stored exclusively as SHA-256 hex digest.
- Lifetime governed by `REFRESH_TOKEN_EXPIRE_DAYS` (default `14`).
- Rotated on every call to `POST /api/v1/auth/refresh`.
- **Reuse detection:** Presenting any already-rotated or revoked refresh token immediately revokes every token sharing its `family_id` and revokes the parent `user_sessions` row (`401 TOKEN_REUSE_DETECTED`).

## Lockout, Rate Limiting & Account Lifecycle

- Failed password or MFA verification increments `auth_users.failed_login_count`. Reaching `LOGIN_MAX_FAILED_ATTEMPTS` (default `5`) sets `locked_until` for `LOGIN_LOCKOUT_MINUTES` (default `15`) and logs `ACCOUNT_LOCKED`.
- While locked, even the correct password returns generic `401 INVALID_CREDENTIALS`.
- Rate limiting (`rate_limits` table) enforces `RATE_LIMIT_AUTH_REQUESTS` (default `20`) per `RATE_LIMIT_WINDOW_SECONDS` (default `60`) per auth endpoint scope and masked IP prefix (`429 RATE_LIMITED`).
- Password reset revokes **all** active sessions. Password change keeps only the current session and revokes all other sessions.
- Account suspension (`SUPER_ADMIN`) sets `status = 'suspended'` and immediately revokes all active sessions.

## Bootstrapping the First `SUPER_ADMIN`

Because migrations never seed hardcoded user accounts or passwords, provision the initial platform administrator explicitly using the CLI script (passwords are never accepted as CLI flags):

```powershell
cd d:\sevaflow\seva-flow\backend
.\.venv\Scripts\python.exe scripts/bootstrap_super_admin.py
```

For automated provisioning, pass `--from-env` with `BOOTSTRAP_ADMIN_NAME`, `BOOTSTRAP_ADMIN_EMAIL`, `BOOTSTRAP_ADMIN_PHONE`, and `BOOTSTRAP_ADMIN_PASSWORD`. The script validates the full password policy, hashes with Argon2id, refuses to overwrite existing email/phone rows, assigns `SUPER_ADMIN`, marks the account `active` + email-verified, and records a `SUPER_ADMIN_BOOTSTRAPPED` audit event. Immediately sign in and enroll TOTP MFA (`POST /api/v1/auth/mfa/enroll`).

## Multi-Tenant Scope Notice

Phase 2 establishes authentication, sessions, MFA, audit logging, and the RBAC role/permission foundation. Full centre-wise tenant isolation (`centre_id` scoping across business resources) is planned for Phase 3.
