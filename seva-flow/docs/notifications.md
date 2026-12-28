# Phase 7 — Notifications, SMS, Email, WhatsApp & Customer Communication

## Architecture Overview
SevaFlow Phase 7 adds a provider-independent, tenant-isolated communication layer built on PostgreSQL (with `ENABLE + FORCE ROW LEVEL SECURITY` DDL in revision `0008_notifications_comm`) and a persistent DB-backed queue.

Key components:
- `NotificationService` (`app/services/notification_service.py`) — post-commit event emission for applications, documents, payments, receipts, and refunds.
- `NotificationPreferenceService` — per-user channel/language/category preferences (`SECURITY` cannot be disabled) and explicit opt-in/opt-out consent records (`notification_consents`) with timestamps.
- `NotificationTemplateService` (`app/services/notification_templates.py`) — English (`en`) and Tamil Unicode (`ta`) platform default templates, tenant overrides, variable allowlisting, XSS/HTML escaping, and provider-locked templates.
- `NotificationQueue` — persistent `notification_jobs` queue enforcing idempotency, per-tenant per-minute rate limits, DPDP/TRAI/WhatsApp consent checks, and monthly per-centre quotas with 80% warning alerts.
- `NotificationDispatcher` — executes jobs inside `run_in_tenant_context`, retries transient errors with exponential backoff, transitions exhausted jobs to `DEAD_LETTER`, and records attempts in `notification_deliveries`.
- `NotificationDeliveryTracker` — strictly separates provider acceptance (`SENT`) from webhook-confirmed delivery (`DELIVERED`). Only in-app inbox inserts are marked `DELIVERED` immediately.
- `EmailProvider`, `SMSProvider`, `WhatsAppProvider` (`app/services/notification_providers.py`) — replaceable adapters; never fake delivery when credentials are absent.

## Event Hooks (Strictly Post-Commit)
- **Applications (`application_service.py`):** `APPLICATION_CREATED`, `APPLICATION_SUBMITTED`, `APPLICATION_RECEIVED`, `APPLICATION_ASSIGNED`, `APPLICATION_UNDER_REVIEW`, `DOCUMENTS_REQUESTED`, `DOCUMENTS_VERIFIED`, `APPLICATION_APPROVED`, `APPLICATION_REJECTED`, `APPLICATION_COMPLETED`, `APPLICATION_CANCELLED`.
- **Documents (`document_service.py`):** `DOCUMENT_UPLOADED` (notes document is queued for security scanning).
- **Payments (`finance_service.py`):** `PAYMENT_RECEIVED`, `PARTIAL_PAYMENT_RECEIVED`, `RECEIPT_GENERATED`, `REFUND_COMPLETED` — always re-read and verified against committed DB state before queueing. Internal notes, Aadhaar/PAN, passwords, and auth tokens are never passed to templates.
- **Auth Emails:** Phase 2 SMTP verification and password reset remain in `email_service.py` without storing tokens in notification tables.

## Provider Setup & Regulatory Compliance (India)
### Email (SMTP TLS)
Set `EMAIL_PROVIDER=smtp`, `SMTP_HOST`, `SMTP_PORT`, `SMTP_USERNAME`, `SMTP_PASSWORD`, `SMTP_USE_TLS=true`, `SMTP_FROM_EMAIL`, and optional `EMAIL_WEBHOOK_SECRET` + `EMAIL_UNIT_COST_INR`. UTF-8 plain text + HTML fallback supports Tamil Unicode.

### SMS (TRAI / DLT Transactional Route)
- Register Principal Entity ID (`SMS_DLT_ENTITY_ID`), Header/Sender ID (`SMS_SENDER_ID`), and approved Unicode templates on a TRAI DLT portal.
- Set `SMS_PROVIDER=msg91` or `http_generic`, `SMS_API_KEY`, `SMS_API_BASE_URL` (HTTPS), `SMS_WEBHOOK_SECRET`, and `SMS_UNIT_COST_INR`.
- Transactional route only; jobs without an approved `provider_template_id` fail safely with `DLT_TEMPLATE_ID_REQUIRED`.

### WhatsApp Business Platform (Official Meta Cloud API Only)
- Never use unofficial WhatsApp automation or personal session scraping.
- Configure `WHATSAPP_PROVIDER=meta_cloud`, `WHATSAPP_PHONE_NUMBER_ID`, `WHATSAPP_BUSINESS_ACCOUNT_ID`, `WHATSAPP_ACCESS_TOKEN`, `WHATSAPP_API_VERSION`, `WHATSAPP_APP_SECRET`, and `WHATSAPP_WEBHOOK_VERIFY_TOKEN`.
- Only approved Meta templates (`provider_template_id`) are sent, and only to recipients with explicit `OPTED_IN` consent and no opt-out.

## Webhook Security
- `GET /api/v1/notifications/webhooks/whatsapp` performs constant-time verification of `hub.verify_token`.
- `POST /api/v1/notifications/webhooks/{email|sms|whatsapp}` verifies HMAC-SHA256 (`X-Hub-Signature-256` or `X-Webhook-Signature`), enforces `NOTIFICATION_WEBHOOK_MAX_AGE_SECONDS` replay window on `X-Webhook-Timestamp`, deduplicates via `notification_webhook_events(provider, provider_event_id)`, and matches rows strictly by server-stored `provider_message_id` (never trusts `tenant_id` from webhook JSON).

## Language Support & Templates
Initial languages: English (`en`) and Tamil (`ta`, UTF-8 Unicode). Status codes map to accurate localized labels (`STATUS_LABELS`). Custom centre templates allow only `ALLOWED_TEMPLATE_VARS`, reject `<script>`/`javascript:`/`on*=`, support versioning, cannot modify platform defaults (`tenant_id IS NULL`), and cannot alter templates flagged `provider_template_locked=true`.

## Queue Worker, Retries & Retention
- Exponential backoff: `NOTIFICATION_RETRY_BASE_SECONDS * 2^(attempts - 1)`.
- Exhausted transient retries enter `DEAD_LETTER`.
- In-app notifications store `expires_at` (`NOTIFICATION_RETENTION_DAYS`, default 365 days).
- Run a dedicated worker calling `NotificationDispatcher().process_job(...)` per queued row; do not block API requests with bulk external dispatches.

## Cost Controls & Quotas
- Per-centre monthly quotas live in `centre_notification_quotas` (`CENTRE_DEFAULT_MONTHLY_NOTIFICATION_QUOTA`), with `alert_active=true` at >= `80%`.
- `estimated_cost_inr` is computed strictly from explicitly configured `*_UNIT_COST_INR` values (default `0.00`) and is labeled as an estimate, not a billing invoice.
- SaaS subscription billing is out of scope for Phase 7.

## Current Limitations & Production Blockers
- Live SMTP, India DLT SMS (`MSG91`/generic HTTPS), and Meta WhatsApp Cloud API delivery are **unverified locally** because provider credentials/DLT approvals/Meta Business approval are absent.
- PostgreSQL RLS execution for revision `0008_notifications_comm` requires running against PostgreSQL with `sevaflow_app` (`scripts/setup_postgres_rls_role.sql`).
- No separate long-running notification worker daemon is currently deployed alongside Uvicorn.
