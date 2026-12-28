# SevaFlow Phase 6 — Payments, Receipts & Financial Management

Commercial-grade financial ledger using **`NUMERIC(12,2)` / Python `Decimal` only** (zero floating-point money arithmetic), INR currency, immutable receipts, daily physical cash control, manual refund tracking, management reports (PDF + CSV), and extensible Razorpay/Cashfree webhook abstraction.

## Key Design Decisions

- **Legacy compatibility preserved:** Phase 3 `payments`, `receipts`, and `expenses` tables remain intact. Phase 6 uses normalized ledger tables introduced in migration `0007_financial_management`: `receipt_number_sequences`, `payment_transactions`, `payment_allocations`, `payment_receipts`, `refund_transactions`, `expense_categories`, `centre_expenses`, `expense_approvals`, `daily_cash_sessions`, `cash_movements`, `financial_audit_logs`, and `payment_webhook_events`.
- **Service charge vs government fee split:** Receipts and payment records store `service_charge_amount` and `govt_fee_amount` separately. PDF receipts explicitly state *"NOT an official government receipt."*
- **Decimal precision & overpayment protection:** All amounts validate non-float `Decimal` quantized to `0.01`. Payment recording locks the `Application` row (`SELECT ... FOR UPDATE` on PostgreSQL) and rejects overpayments (`409 OVERPAYMENT_REJECTED`).
- **Concurrency-safe receipt numbering:** `receipt_number_sequences` allocates `RCP-{YEAR}-{6-digit}` atomically (no `COUNT(*)+1`).
- **Physical cash isolation:** `CASH` payments, approved `CASH` expenses, `CASH` refunds, and withdrawals update `daily_cash_sessions` and append-only `cash_movements` when a session is `OPEN`. `UPI`, `CARD`, and `BANK_TRANSFER` never enter physical cash totals. Closed days block further cash modifications (`409 CASH_SESSION_CLOSED`).
- **Payment gateways:** `RazorpayProvider` and `CashfreeProvider` implement real constant-time HMAC-SHA256 webhook signature verification and `payment_webhook_events` deduplication. Live gateway order/capture API calls are **not** implemented or faked until real provider credentials are provisioned (`PAYMENT_GATEWAY_PROVIDER=none`). Manual cash/UPI recording works independently.

## Role Permissions

| Action | `CENTRE_OWNER` | `CENTRE_MANAGER` | `ACCOUNTANT` | `EMPLOYEE` |
|---|---|---|---|---|
| Record payment | Yes | Yes | Yes | Only if `EMPLOYEE_CAN_RECORD_PAYMENTS=true` |
| Download PDF receipt | Yes | Yes | Yes | Yes |
| Record manual refund | Yes | Yes | No (`403`) | No (`403`) |
| Create expense | Yes | Yes | Yes | Yes |
| Approve / reject / reverse expense | Yes | Yes | No (`403`) | No (`403`) |
| Open / close daily cash session | Yes | Yes | Yes | No (`403`) |
| Cash withdrawal | Yes | Yes | No (`403`) | No (`403`) |
| Financial summary & reports (JSON/CSV/PDF) | Yes | Yes | Yes | No (`403`) |

## API Endpoints

- `POST /api/v1/applications/{application_id}/payments` (supports `Idempotency-Key`)
- `GET /api/v1/applications/{application_id}/payments`
- `GET /api/v1/payments/{payment_id}`
- `POST /api/v1/payments/{payment_id}/refunds` (supports `Idempotency-Key`, manual refunds clearly flagged `is_manual_refund: true`)
- `GET /api/v1/payments/{payment_id}/receipt` (`application/pdf` via ReportLab)
- `GET /api/v1/centres/{centre_id}/financial-summary`
- `POST / GET /api/v1/centres/{centre_id}/expenses`
- `PATCH /api/v1/centres/{centre_id}/expenses/{expense_id}` (`PENDING` only)
- `POST /api/v1/centres/{centre_id}/expenses/{expense_id}/decision`
- `POST /api/v1/centres/{centre_id}/cash-sessions/open`, `/withdraw`, `/close`
- `GET /api/v1/centres/{centre_id}/financial-reports?report_type=&export_format=json|csv|pdf`
- `POST /api/v1/payments/webhooks/{provider}`

All reports are explicitly labeled **"Management report — not an audited financial statement."**

## Honest Verification Status

- Live **Razorpay / Cashfree** gateway orders & webhooks against provider sandboxes are **pending** real credentials.
- Live **PostgreSQL RLS** verification under `sevaflow_app` remains **pending** access to a PostgreSQL server (no Postgres/Docker installed locally).
- All payment/refund/cash/expense/receipt/webhook/concurrency logic is verified via automated integration tests in [test_phase6_finance.py](file:///d:/sevaflow/seva-flow/backend/tests/integration/test_phase6_finance.py).
