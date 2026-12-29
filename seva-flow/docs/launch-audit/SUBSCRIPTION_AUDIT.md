# Subscription Billing Audit (Phase 10 SaaS)

- **Audit Timestamp:** `2026-12-28T18:03:24Z`

## Verified Locally (`PASS` on SQLite)
Verified via `test_phase10_saas_billing.py`:
- Configurable plans & entitlements managed exclusively by `SUPER_ADMIN` with MFA (`403` otherwise).
- Free trial activation, repeat-trial rejection (`409`), safe `EXPIRED` degradation with zero customer data deletion.
- Server-side price + configurable tax checkout (`1000.00 + 18% = 1180.00`), concurrency-safe `SFINV-YYYY-000001` invoice numbering, idempotency replay, and PDF invoice labeled *Proforma / Non-GST-Verified*.
- Signed HMAC-SHA256 webhook activation (invalid signature `401`, duplicate ignored, amount verified); client responses never activate subscriptions.
- Concurrent quota metering (`monthly_applications_limit=2` with 4 threads -> exactly `2` allowed, `2` denied) and idempotent event replay.
- Upgrade (`IMMEDIATE`, `confirmed=true` required) & Downgrade (`NEXT_CYCLE`, `data_deleted=false`).
- Platform revenue strictly excludes Phase 6 customer payments (`9999.00` excluded; `MRR=2000.00`, `ARR=24000.00`, `verified_collected_cash_inr=1180.00`, `refunds_inr=180.00`, `net_collected_cash_inr=1000.00`).
- Support desk `INTERNAL` messages strictly hidden from centre users.

## Unverified / Pending Requirements
- **Live Razorpay / Cashfree Subscription Webhooks:** `NOT VERIFIED` (`SUBSCRIPTION_GATEWAY_PROVIDER=none`).
- **GST Tax Compliance:** `NOT VERIFIED` (`is_gst_verified_tax_invoice=false`; requires qualified CA/tax review before enabling GST tax invoices).
- **Renewal & Trial-Expiry Daemons:** Not running locally (`D-006`).
