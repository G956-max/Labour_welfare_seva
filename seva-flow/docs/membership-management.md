# SevaFlow Phase 3 — Membership & Invitation Management

## Centre Roles

| Role | Capabilities |
|---|---|
| `CENTRE_OWNER` | Full centre management, invites any non-owner role, changes member roles, suspends/removes staff, deletes applications/documents, views reports & audit logs. Cannot be suspended/removed via member APIs. |
| `CENTRE_MANAGER` | Updates profile/settings, invites/suspends/reactivates/removes `EMPLOYEE` accounts only, manages applications/documents/payments, views reports & audit logs. |
| `EMPLOYEE` | Creates/views/updates applicants, applications, documents (register + signed access), records payments. |
| `ACCOUNTANT` | Records/lists payments and reads financial summary reports. |

## Invitation Security Flow

1. `POST /api/v1/centres/{centre_id}/invitations` generates a 32-byte CSPRNG opaque token, stores **only** its SHA-256 hash in `centre_invitations`, sets expiry (`CENTRE_INVITATION_EXPIRE_HOURS`, default `72`), and dispatches email via `EmailService.send_centre_invitation_email` (never simulated).
2. `CENTRE_OWNER` cannot be invited via this endpoint (DB `CHECK` constraint enforces `role_code IN ('CENTRE_MANAGER', 'EMPLOYEE', 'ACCOUNTANT')`).
3. `POST /api/v1/invitations/accept` and `/reject`:
   - Scope lookup via transaction-local `app.current_invite_token_hash` GUC on PostgreSQL.
   - Verify invitation is `pending` and unexpired.
   - Verify the authenticated user's email matches the invitation email (`403 FORBIDDEN`).
   - Require `email_verified_at` before accepting (`403 EMAIL_NOT_VERIFIED`).
   - Mark single-use status (`accepted`/`rejected`) and record `INVITATION_ACCEPTED`/`INVITATION_REJECTED` audit events.

## Membership Revocation & History

- Suspended members (`status = 'suspended'`) immediately lose access on the very next request (`403 TENANT_ACCESS_DENIED`).
- Removed members are soft-marked `status = 'removed'` with `removed_at` preserved for audit history.
- Role changes require `CENTRE_OWNER`, forbid reassigning the owner role, and emit `MEMBER_ROLE_CHANGED` with `old_role` and `new_role`.
