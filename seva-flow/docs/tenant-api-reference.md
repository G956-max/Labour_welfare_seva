# SevaFlow Phase 3 — Tenant & Platform API Reference

All endpoints require Phase 2 authentication (`Authorization: Bearer <access_token>` or `sf_access` cookie) and `X-CSRF-Token` for cookie-authenticated mutations.

## Centre Management

| Method | Path | Role | Centre Active Required | Description |
|---|---|---|---|---|
| `POST` | `/api/v1/centres` | Any active user | N/A | Creates pending/unverified centre & assigns creator `CENTRE_OWNER`. |
| `GET` | `/api/v1/centres` | Any active user | N/A | Lists caller's active memberships (paginated). |
| `GET` | `/api/v1/centres/{centre_id}` | Any member | No | Views centre profile. |
| `PATCH` | `/api/v1/centres/{centre_id}` | Owner / Manager | No | Updates contact/address fields (cannot alter `status`/`verification_status`). |

## Membership & Invitations

| Method | Path | Role | Description |
|---|---|---|---|
| `POST` | `/api/v1/centres/{centre_id}/invitations` | Owner / Manager* | Invites `CENTRE_MANAGER`, `EMPLOYEE`, or `ACCOUNTANT` (*manager invites `EMPLOYEE` only). |
| `POST` | `/api/v1/invitations/accept` | Verified invitee | Accepts single-use invitation matching user's email. |
| `POST` | `/api/v1/invitations/reject` | Invitee | Rejects single-use invitation. |
| `GET` | `/api/v1/centres/{centre_id}/members` | Any member | Lists non-removed members (paginated). |
| `PATCH` | `/api/v1/centres/{centre_id}/members/{user_id}/role` | Owner | Changes non-owner member role. |
| `POST` | `/api/v1/centres/{centre_id}/members/{user_id}/suspend` | Owner / Manager* | Suspends member immediately (*cannot suspend owner). |
| `POST` | `/api/v1/centres/{centre_id}/members/{user_id}/reactivate` | Owner / Manager* | Reactivates suspended member. |
| `DELETE` | `/api/v1/centres/{centre_id}/members/{user_id}` | Owner / Manager* | Soft-removes member (*cannot remove owner). |

## Settings & Read-Only Audit Logs

| Method | Path | Role | Description |
|---|---|---|---|
| `GET` | `/api/v1/centres/{centre_id}/settings` | Any member | Reads centre settings. |
| `PATCH` | `/api/v1/centres/{centre_id}/settings` | Owner / Manager | Updates settings & records immutable `centre_settings_history`. |
| `GET` | `/api/v1/centres/{centre_id}/audit-logs` | Owner / Manager | Reads centre audit events (no update/delete routes). |

## Tenant-Scoped Business Resources (Active Centre Required)

| Method | Path | Role |
|---|---|---|
| `POST` / `GET` | `/api/v1/centres/{centre_id}/applicants` | Write: Owner/Mgr/Emp · Read: Any member |
| `POST` / `GET` | `/api/v1/centres/{centre_id}/applications` | Write: Owner/Mgr/Emp · Read: Any member |
| `GET` / `PATCH` / `DELETE` | `/api/v1/centres/{centre_id}/applications/{application_id}` | Read: Member · Patch: Owner/Mgr/Emp · Delete: Owner/Mgr |
| `POST` | `/api/v1/centres/{centre_id}/applications/{application_id}/documents` | Owner/Mgr/Emp (server-generated key only) |
| `GET` | `/api/v1/centres/{centre_id}/documents/{document_id}/access` | Owner/Mgr/Emp (short-lived signed private URL) |
| `DELETE` | `/api/v1/centres/{centre_id}/documents/{document_id}` | Owner/Mgr |
| `POST` / `GET` | `/api/v1/centres/{centre_id}/payments` | Post: Owner/Mgr/Emp/Acc · List: Owner/Mgr/Acc |
| `GET` | `/api/v1/centres/{centre_id}/reports` | Owner/Mgr/Acc |

## Super Admin Platform Endpoints (MFA Required)

| Method | Path | Description |
|---|---|---|
| `GET` | `/api/v1/admin/centres` | Lists registered centres (paginated). |
| `PATCH` | `/api/v1/admin/centres/{centre_id}/status` | Activates, suspends, deactivates, and/or verifies centre. |
| `GET` | `/api/v1/admin/platform/usage` | Aggregate usage counters (no customer documents). |
| `GET` | `/api/v1/admin/security-events` | Recent platform/tenant security audit events. |

## Error Codes

| HTTP | Code | Meaning |
|---|---|---|
| `400` | `INVALID_CENTRE_ID`, `INVALID_INVITATION`, `INVITATION_EXPIRED` | Bad UUID or expired/used invite token |
| `403` | `TENANT_ACCESS_DENIED`, `TENANT_CONTEXT_MISMATCH`, `CENTRE_INACTIVE`, `MFA_REQUIRED`, `EMAIL_NOT_VERIFIED`, `FORBIDDEN` | Isolation, lifecycle, or role refusal |
| `404` | `NOT_FOUND` | Missing resource or cross-tenant IDOR attempt |
| `409` | `DUPLICATE_CENTRE_CODE`, `ALREADY_MEMBER`, `CONFLICT` | Uniqueness conflict within tenant/platform |
| `422` | `VALIDATION_ERROR`, `INVALID_FILENAME` | Invalid input, forbidden extra field, or traversal attempt |
| `503` | `STORAGE_NOT_CONFIGURED` | Live Cloudflare R2 credentials not provisioned |
