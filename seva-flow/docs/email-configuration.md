# SevaFlow Phase 2 — Email Delivery Configuration

SevaFlow uses real SMTP TLS delivery (`backend/app/services/email_service.py`) for email verification and password reset messages. **Email delivery is never simulated.**

## Current Verification Status

No SMTP provider credentials are configured in the local development environment (`EMAIL_PROVIDER=disabled`). Live email delivery has **not** been verified end-to-end against an external mail server. When disabled or unconfigured, `EmailService` returns `EmailDeliveryResult(sent=False, reason="provider_not_configured")` and logs a warning without logging tokens or recipient addresses.

## Environment Variables

| Variable | Required in Production (when `smtp`) | Default | Description |
|---|---|---|---|
| `EMAIL_PROVIDER` | Yes | `disabled` | `disabled` or `smtp` |
| `SMTP_HOST` | Yes | `""` | SMTP hostname (e.g. `smtp.sendgrid.net`, `email-smtp.ap-south-1.amazonaws.com`) |
| `SMTP_PORT` | No | `587` | SMTP port (`587` for STARTTLS) |
| `SMTP_USERNAME` | Provider-dependent | `""` | SMTP login username |
| `SMTP_PASSWORD` | Provider-dependent | `""` | SMTP password / API key (keep secret, never commit) |
| `SMTP_USE_TLS` | No | `true` | Enables `STARTTLS` before authentication |
| `SMTP_FROM_EMAIL` | Yes | `""` | Verified sender address |
| `SMTP_FROM_NAME` | No | `SevaFlow` | Sender display name |
| `APP_PUBLIC_URL` | Yes (HTTPS) | `http://127.0.0.1:8000` | Base URL embedded in verification and reset links |

## Security Properties of Outbound Tokens

- Verification and reset links carry 32-byte CSPRNG opaque tokens (`secrets.token_urlsafe(32)`).
- Only the SHA-256 hex hash is saved in `email_verification_tokens` / `password_reset_tokens`.
- Tokens are single-use (`used_at` set upon redemption), expire automatically (`EMAIL_VERIFICATION_EXPIRE_HOURS=24`, `PASSWORD_RESET_EXPIRE_MINUTES=30`), and re-issuing a token invalidates previous unused tokens for the same user.
- HTML templates escape user names and URLs with `html.escape`.
- Delivery failures catch `(smtplib.SMTPException, OSError)` and return `EmailDeliveryResult(sent=False, reason="smtp_delivery_failed")` while preserving non-enumerating API responses.

## Production Checklist

1. Configure SPF, DKIM, and DMARC DNS records for your sender domain.
2. Supply `SMTP_HOST`, `SMTP_PORT=587`, `SMTP_USE_TLS=true`, `SMTP_USERNAME`, `SMTP_PASSWORD`, `SMTP_FROM_EMAIL`, and `APP_PUBLIC_URL=https://...` via your secret manager.
3. Verify real delivery using a staging mailbox before enabling user-facing registration.
4. Keep `API_V1_PREFIX` rate limiting enabled on `/register`, `/resend-verification`, and `/forgot-password`.
