# SevaFlow Phase 3 — Super Admin Security Model

Platform administrators (`SUPER_ADMIN`) manage centres at the platform level without bypassing tenant privacy by default.

## Controls Enforced

- **No public privilege escalation:** Public registration never assigns `SUPER_ADMIN` (`extra="forbid"`, hardcoded default `EMPLOYEE`). Use `backend/scripts/bootstrap_super_admin.py` explicitly.
- **Mandatory MFA:** `require_super_admin_mfa` (`app/api/v1/deps_tenant.py`) rejects any `SUPER_ADMIN` request with `403 MFA_REQUIRED` unless `user_mfa.enabled = true`. `Settings` enforces `REQUIRE_MFA_FOR_SUPER_ADMIN=true` in production.
- **Separate platform endpoints:** `/api/v1/admin/centres`, `/api/v1/admin/centres/{centre_id}/status`, `/api/v1/admin/platform/usage`, and `/api/v1/admin/security-events`.
- **Least-privilege access:** No unrestricted endpoint exposes customer documents or raw tenant business payloads to `SUPER_ADMIN`. Aggregate usage counts (`total_centres`, `active_centres`, `pending_centres`, `suspended_centres`, `total_memberships`, `total_applications`) are returned instead.
- **Audit trail:** Every status/verification change logs `CENTRE_STATUS_*` into append-only `centre_audit_logs` with `actor_user_id`, `ip_masked`, `request_id`, and redacted metadata.
- **Scoped PG context:** `app.is_platform_admin = 'true'` is set transaction-locally only inside `require_super_admin_mfa` and cleared on exit / pool checkin.
