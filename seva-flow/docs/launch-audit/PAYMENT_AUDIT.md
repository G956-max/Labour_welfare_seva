# Payment Audit (Phase 6 Centre Customer Payments)

- **Audit Timestamp:** `2026-12-28T18:03:24Z`

## Verified Locally (`PASS` on SQLite)
Verified via `test_phase6_finance.py` and `test_phase9_analytics.py`:
- `NUMERIC(12,2)` Decimal-only monetary arithmetic (rejects `float`/`bool`).
- Partial & multiple payments, concurrent overpayment guard (`4 × ₹200` on `₹500` app -> exactly `2` succeed).
- Concurrency-safe yearly receipt numbering (`receipt_number_sequences`).
- ReportLab PDF receipts explicitly separated from official government receipts.
- Refund bounds check (`refund <= paid`), duplicate refund block, and idempotency key replay.
- Expense approval workflow and daily cash closing formula (excluding `UPI`/`CARD`/`BANK_TRANSFER` from physical cash).
- Deterministic SHA-256 webhook dedup & HMAC signature verification tests.
- Strict separation from Phase 10 SaaS billing (`payment_transactions` excluded from `/api/v1/platform/revenue`).

## External Integrations (`NOT VERIFIED`)
- **Live Razorpay / Cashfree Merchant Gateways:** `NOT VERIFIED` (`PAYMENT_GATEWAY_PROVIDER=none` locally; no live sandbox/production merchant keys tested).
