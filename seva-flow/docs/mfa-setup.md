# SevaFlow Phase 2 — TOTP Multi-Factor Authentication (MFA)

SevaFlow implements optional standards-compliant **RFC 6238 TOTP** multi-factor authentication (`pyotp` + `qrcode` PNG generation) compatible with Google Authenticator, Microsoft Authenticator, Authy, 1Password, and similar apps.

SMS/email OTPs are **not** used as a substitute for TOTP MFA.

## Secret Protection

- Secrets are generated via `pyotp.random_base32()`.
- Stored in `user_mfa.encrypted_secret` encrypted with **AES-256-GCM** using a key derived from `MFA_ENCRYPTION_KEY` (versioned prefix `mfa1:`).
- `MFA_ENCRYPTION_KEY` must be at least 32 characters in production and distinct from `JWT_SECRET_KEY`.
- The plaintext secret is never returned as a JSON field and never logged. `otpauth://` URIs and `mfa1:` blobs are automatically redacted by `app/utils/redaction.py`.
- Backup recovery codes (10 per activation, formatted `XXXXX-XXXXX`) are shown **once** on activation; only normalized SHA-256 hashes are stored in `mfa_recovery_codes`. Each code is single-use (`used_at` marked on use).

## Lifecycle Workflows

### 1. Enroll (`POST /api/v1/auth/mfa/enroll`)
- Requires authenticated session (+ `X-CSRF-Token` if using cookies).
- Fails with `409 MFA_ALREADY_ENABLED` if MFA is already active.
- Stores encrypted secret with `enabled = false` and returns `{ issuer, account, qr_data_url, message }` where `qr_data_url` is a PNG data URL (`data:image/png;base64,...`).

### 2. Activate (`POST /api/v1/auth/mfa/verify`)
- Body: `{ "totp_code": "123456" }` (validated with `valid_window=1` for +/-30s clock skew).
- Marks `enabled = true`, records `verified_at`, replaces any prior recovery codes, logs `MFA_ACTIVATED`, and returns 10 single-use recovery codes.

### 3. Login with MFA
- Call `POST /api/v1/auth/login` with `email` and `password`.
- If MFA is enabled and no code was supplied, the API returns `200` with:
  `{ "mfa_required": true, "mfa_challenge_token": "<short-lived-jwt>" }`
- Complete authentication via `POST /api/v1/auth/mfa/verify-login` with `{ "mfa_challenge_token": "...", "totp_code": "123456" }` **or** `{ "mfa_challenge_token": "...", "recovery_code": "XXXXX-XXXXX" }`.
- Alternatively, callers may pass `totp_code` or `recovery_code` directly in the initial `POST /api/v1/auth/login` payload.
- Failed MFA challenge attempts increment `failed_login_count` and trigger temporary account lockout once `LOGIN_MAX_FAILED_ATTEMPTS` is reached.
- `mfa_challenge_token` cannot access protected endpoints (`typ != "access"`).

### 4. Disable (`POST /api/v1/auth/mfa/disable`)
- Body: `{ "current_password": "...", "totp_code": "123456" }` (or `recovery_code`).
- Deletes `user_mfa` and all `mfa_recovery_codes` rows and records `MFA_DEACTIVATED`.

## Key Rotation Considerations

If `MFA_ENCRYPTION_KEY` must be rotated in production, decrypt existing `mfa1:` rows with the previous key and re-encrypt under the new key in a controlled offline migration script before cutting over.
