# SevaFlow Phase 3 — Tenant Isolation & Defense in Depth

SevaFlow enforces four independent layers of tenant isolation so no single bug can expose cross-tenant data:

1. **Server-Side Authorization (`app/api/v1/deps_tenant.py`)**
   - Authenticates user via Phase 2 `get_auth_context` (DB-verified active session & user).
   - Validates `centre_id` path parameter format (UUID regex).
   - Rejects conflicting `X-Tenant-ID` / `X-Centre-ID` headers (`403 TENANT_CONTEXT_MISMATCH`) and records `UNAUTHORIZED_TENANT_OVERRIDE_ATTEMPT`.
   - Verifies the `Centre` exists and the caller holds an **active** `centre_members` row (`403 TENANT_ACCESS_DENIED` on missing/suspended/removed membership).
   - Blocks operational routes on non-active centres (`pending`, `suspended`, `deactivated`) with `403 CENTRE_INACTIVE`.
   - Enforces explicit per-endpoint role allowlists (`CENTRE_OWNER`, `CENTRE_MANAGER`, `EMPLOYEE`, `ACCOUNTANT`).

2. **Application Query Scoping**
   - Every tenant query filters explicitly on `tenant_id == tctx.tenant_id`.
   - Accessing Centre A's resource ID via Centre B's URL returns `404 Not Found` (IDOR blocked).

3. **Database Composite Foreign Keys**
   - Parent tenant tables define `UNIQUE(tenant_id, id)`.
   - Child tables bind composite FKs:
     - `applications(tenant_id, applicant_id)` -> `applicants(tenant_id, id)`
     - `applications(tenant_id, assigned_employee_id)` -> `employees(tenant_id, id)`
     - `documents(tenant_id, application_id)` -> `applications(tenant_id, id)`
     - `payments(tenant_id, application_id)` -> `applications(tenant_id, id)`
     - `receipts(tenant_id, payment_id)` -> `payments(tenant_id, id)`
   - Even direct SQL bugs cannot link records across different tenants.

4. **PostgreSQL Row-Level Security (RLS) + Pool Hygiene**
   - `ENABLE ROW LEVEL SECURITY` and `FORCE ROW LEVEL SECURITY` on all 14 tenant tables when migrated on PostgreSQL.
   - Separate `SELECT`, `INSERT`, `UPDATE`, and `DELETE` policies tied to transaction-local `app.current_tenant_id`.
   - Pool `checkin` event listener in `app/core/database.py` resets `app.current_tenant_id`, `app.current_user_id`, and `app.is_platform_admin` on connection return.
   - Background jobs execute inside `run_in_tenant_context(...)`, failing closed if the centre is missing or not `active`.

## Document Storage Isolation (Cloudflare R2 Prep)

- Object keys are server-generated only: `centres/{centre_id}/applications/{application_id}/documents/{document_id}`.
- `DocumentCreateRequest` uses `extra="forbid"`, rejecting client-supplied `storage_key` fields.
- `sanitize_filename` rejects `..`, `/`, `\`, null bytes, and disallowed characters.
- `TenantStorageService.create_signed_download_descriptor` verifies the stored key strictly matches the authorized `centre_id` and issues short-lived signed descriptors (default `300s`, max `900s`). No public bucket URLs are generated. Live R2 bucket I/O is deferred to Phase 5.
