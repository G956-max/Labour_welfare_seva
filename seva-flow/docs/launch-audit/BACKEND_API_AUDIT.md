# Backend API Audit

- **Audit Timestamp:** `2026-12-28T18:03:24Z`
- **Live Server:** Uvicorn at `http://127.0.0.1:8000` (single process, SQLite)
- **Total Discovered `/api/v1/*` OpenAPI Paths:** `153` (`179` HTTP operations)
- **Total Legacy `/api/*` Operations (`compat.py`):** `21`
- **Combined Backend Operations:** `200`

## Route Family Coverage
| Domain | Endpoint Count / Key Prefixes | Test Evidence |
|---|---|---|
| Health & Readiness | `/api/v1/health`, `/api/v1/ready` | `200` live + `test_health_ready.py` |
| Auth, Sessions & MFA | `/api/v1/auth/*` (21 ops) | `test_auth_phase2.py` |
| Multi-Tenant Centres & Admin | `/api/v1/centres/*`, `/api/v1/admin/*`, `/api/v1/invitations/*` | `test_multi_tenancy.py` |
| Applicants, Services & Applications | `/api/v1/applicants/*`, `/api/v1/services/*`, `/api/v1/applications/*` | `test_phase4_applications.py` |
| Documents & Quotas | `/api/v1/applications/{id}/documents/*`, `/api/v1/documents/*`, storage usage | `test_phase5_documents.py` |
| Finance, Receipts & Cash | `/api/v1/payments/*`, `/centres/{id}/expenses`, `cash-sessions`, `financial-summary` | `test_phase6_finance.py` |
| Notifications & Webhooks | `/api/v1/notifications/*`, `/notification-preferences`, consents, templates | `test_phase7_notifications.py` |
| Workforce & Payroll | `/centres/{id}/employees`, `/attendance/*`, `/leave-requests/*`, `/payroll/*` | `test_phase8_workforce.py` |
| Analytics & Reports | `/centres/{id}/analytics/*`, `/reports/*`, `/business-insights` | `test_phase9_analytics.py` |
| SaaS Billing & Support | `/subscriptions/*`, `/platform/*`, `/support/tickets/*` | `test_phase10_saas_billing.py` |
| Legacy Compat (`web/public/`) | `/api/*` (21 ops) | `test_compat_api.py` |

## Error Handling & Hygiene
- Standardized `ApiResponse` envelope, request correlation IDs (`x-request-id`), strict Pydantic v2 `extra="forbid"`, CSRF double-submit enforcement on cookie-auth writes, and no stack-trace leakage verified by `test_errors_and_middleware.py`.
- **Note (`D-005`, MEDIUM):** Phase 3 `centres.py` retains overlapping CRUD routes (`/centres/{id}/applicants`, `/applications`, `/documents`, `/payments`, `/reports`) alongside Phases 4–9 routes.
