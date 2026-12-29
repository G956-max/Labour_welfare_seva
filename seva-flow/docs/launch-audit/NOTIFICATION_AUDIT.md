# Notification Audit

- **Audit Timestamp:** `2026-12-28T18:03:24Z`

## Verified Locally (`PASS` on SQLite)
Verified via `test_phase7_notifications.py` and `test_phase8_workforce.py`:
- In-app notifications strictly scoped to `(tenant_id, user_id)`, unread counts, mark read/all read, internal notes & salary figures excluded from notification bodies.
- Post-commit emission verified for applications, documents, payments/receipts, refunds, leaves, attendance corrections, shifts, and payroll (unpaid `PENDING` payment emitted `0` notices).
- English (`en`) and Tamil Unicode (`ta`) templates render accurately (verified `"ரசீது"` output).
- Explicit opt-in/opt-out consent enforcement (`MISSING_OPT_IN`, `OPTED_OUT`) with timestamps.
- Template XSS (`<script>`) and disallowed variable (`{aadhaar_number}`) rejection, provider-locked template guard (`409`), and platform-default protection (`404`).
- Exponential backoff retry → `DEAD_LETTER` transition tested with isolated mock providers (labeled mock-only).
- Provider acceptance sets `SENT`; only verified HMAC webhook with valid replay timestamp transitions to `DELIVERED` (spoofed `tenant_id` ignored).
- Monthly per-centre quota + `80%` alert and per-minute rate limit verified.

## External Integrations (`NOT VERIFIED`)
- **SMTP Email:** `NOT VERIFIED` (`EMAIL_PROVIDER=disabled`).
- **India DLT Transactional SMS (`MSG91` / HTTPS):** `NOT VERIFIED` (`SMS_PROVIDER=disabled`; TRAI DLT entity/header/template registration required).
- **Meta WhatsApp Business Cloud API:** `NOT VERIFIED` (`WHATSAPP_PROVIDER=disabled`; Meta approval required).
- **Notification Worker Daemon (`notification_jobs`):** Not running locally (`D-006`).
