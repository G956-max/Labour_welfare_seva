# Phase 10 — SaaS Platform Administration, Subscription & Billing

## Separation of Financial Systems
- **Phase 6 (`payment_transactions`):** Payments collected by individual E-Sevai centres from applicants/customers.
- **Phase 10 (`subscription_payments` / `subscription_invoices`):** SaaS subscription fees collected by SevaFlow from E-Sevai centres.
- These ledgers are completely separated; `/api/v1/platform/revenue` strictly queries `subscription_*` tables and never mixes centre customer payments.

## Platform Administration & Security
- All `/api/v1/platform/*` endpoints enforce `require_super_admin_mfa` (existing `SUPER_ADMIN` RBAC + mandatory MFA in production) and log to append-only `platform_audit_logs`.
- Centre employees are blocked (`403`) from `/api/v1/subscriptions/*` (restricted to `CENTRE_OWNER`).
- Support ticket `INTERNAL` messages are strictly hidden from centre callers.

## Configurable Plans, Trials & Tax Treatment
- No plan prices, limits, or fixed GST rates are hardcoded in business logic. All plans (`STARTER`, `GROWTH`, `BUSINESS`, `ENTERPRISE`, or custom) are created and modified via `/api/v1/platform/plans`.
- `tax_rate_pct` defaults to `0.00` and `is_gst_verified_tax_invoice` defaults to `false` (`SUBSCRIPTION_GST_VERIFIED_BILLING=false`). Invoice PDFs clearly state *Proforma / Non-GST-Verified* until tax configuration is reviewed by a qualified tax professional.
- Trial expiry (`trial_end_at`) degrades status safely to `EXPIRED` without deleting customer data or auto-charging.

## Verified Payment & Webhook Workflow
- `POST /api/v1/subscriptions/checkout` computes prices and taxes strictly on the server from DB plans, generates a concurrency-safe invoice (`SFINV-YYYY-000001`), and leaves the subscription in `PAYMENT_PENDING` / `TRIAL` with `signature_verified=false`.
- Only `POST /api/v1/subscriptions/webhooks/{razorpay|cashfree}` with a valid HMAC-SHA256 signature (`SUBSCRIPTION_RAZORPAY_WEBHOOK_SECRET` / `SUBSCRIPTION_CASHFREE_WEBHOOK_SECRET`), matching amount, and unique `(provider, provider_event_id)` activates a subscription (`ACTIVE`).

## Usage Metering & Revenue Analytics
- `record_usage_and_enforce()` logs idempotent events (`subscription_usage_events`), updates monthly counters (`subscription_usage_counters` keyed by `YYYY-MM` to retain history), and blocks concurrent requests exceeding hard plan limits.
- Platform revenue metrics (`MRR`, `ARR`, `verified_collected_cash_inr`, `refunds_inr`, `net_collected_cash_inr`, `trial_conversion_rate_pct`, `plan_distribution`) come strictly from verified subscription records and are labeled operational / non-audited.

## Known Limitations & Production Blockers
- Live Razorpay/Cashfree subscription checkout & webhook delivery are **unverified locally** (`SUBSCRIPTION_GATEWAY_PROVIDER=none`, no live merchant credentials).
- Live PostgreSQL RLS verification for revision `0011_saas_billing` under `sevaflow_app` remains pending a real PostgreSQL instance.
- GST rate/HSN/SAC/place-of-supply compliance requires professional tax review before enabling `SUBSCRIPTION_GST_VERIFIED_BILLING=true`.
- Automated renewal retry scheduler and billing-event Phase 7 notification cron jobs are not running as separate daemons yet.
