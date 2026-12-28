# SevaFlow Phase 4 — Application Management

Builds on Phases 1–3 (`applications`, `applicants`, `centre_members`, `centres`, PostgreSQL RLS).

## Key Features

- **Server-generated concurrency-safe application numbers** (`application_number_sequences`).
- **Configurable service catalog & document checklists** copied onto `application_documents` upon creation.
- **Centralized lifecycle workflow** (`app/services/application_workflow.py`) rejecting arbitrary `status` updates.
- **Employee assignment & reassignment** validated against active membership in the same centre (`application_assignments`).
- **Separate `INTERNAL` vs `APPLICANT` notes** (`application_notes`).
- **Append-only timeline & audit logs** (`application_status_history`, `application_audit_logs`).
- **Idempotency** via `Idempotency-Key` header or `idempotency_key` field (`uq_applications_tenant_idempotency`).
- **Server-side search & pagination** by application number, applicant name, mobile, service name/category/ID, status, priority, assignee, and date range (max `limit=100`).

## Phase 5 Boundary

`application_documents` stores document requirement metadata, verification status (`MISSING`, `PENDING_REVIEW`, `VERIFIED`, `REJECTED`), rejection reasons, reviewer ID, and optional `storage_key`. Live Cloudflare R2 binary file upload/download is deferred to Phase 5 (never simulated).
