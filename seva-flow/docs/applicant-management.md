# SevaFlow Phase 4 — Applicant Management

Applicant records live in the tenant-scoped `applicants` table (extended by migration `0005_application_management`).

## Data Model & Privacy Controls

- Mandatory `tenant_id` FK referencing `centres.id` + `UNIQUE(tenant_id, id)` for composite FKs from `applications`.
- Fields: `id`, `tenant_id`, `reference_code` (`APL-...`), `full_name`, `dob`, `gender`, `phone` (normalized mobile), `email`, `address`, `district`, `state`, `pincode`, `status` (`active` | `deactivated`), `created_by`, timestamps.
- **No plaintext Aadhaar storage:** `ApplicantCreateV4Request` and `ApplicantUpdateV4Request` use `ConfigDict(extra="forbid")`, explicitly rejecting `aadhaar` / `aadhar` fields.
- **Duplicate prevention:** Partial unique index `uq_applicants_tenant_phone` prevents duplicate mobile numbers inside the same centre while allowing the same individual to register independently at another centre.

## Operations

- `POST /api/v1/applicants` — Register applicant (`CENTRE_OWNER`, `CENTRE_MANAGER`, `EMPLOYEE`).
- `GET /api/v1/applicants?q=&status=&limit=&offset=` — Paginated tenant-scoped search by name, mobile, or reference code.
- `GET /api/v1/applicants/{applicant_id}` — Detail view (cross-tenant IDs return `404`).
- `PATCH /api/v1/applicants/{applicant_id}` — Update allowed fields.
- `POST /api/v1/applicants/{applicant_id}/deactivate` — Soft-deactivate (`CENTRE_OWNER`, `CENTRE_MANAGER`).
