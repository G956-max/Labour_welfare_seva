# SevaFlow Phase 4 — Application Security Controls

- **Tenant isolation + RLS:** Every Phase 4 table includes mandatory `tenant_id`, composite FKs referencing `UNIQUE(tenant_id, id)` on parent tables, and PostgreSQL `ENABLE + FORCE ROW LEVEL SECURITY` policies in migration `0005_application_management` (strictly separating `SELECT`, `INSERT`, `UPDATE`, `DELETE`).
- **Immutability:** `application_status_history` and `application_audit_logs` deny `UPDATE` and `DELETE` via RLS (`USING (false)`), have zero edit/delete endpoints, and have `UPDATE`/`DELETE`/`TRUNCATE` revoked from `sevaflow_app` in [setup_postgres_rls_role.sql](file:///d:/sevaflow/seva-flow/backend/scripts/setup_postgres_rls_role.sql).
- **IDOR protection:** Guessing another centre's `applicant_id` or `application_id` yields `404 Not Found`. Cross-tenant `X-Centre-ID` returns `403 TENANT_ACCESS_DENIED`.
- **No plaintext Aadhaar:** Phase 4 schemas use `extra="forbid"` and intentionally reject `aadhaar`/`aadhar` fields.
- **Note privacy:** `INTERNAL` notes are hidden from `ACCOUNTANT` callers and whenever `?visibility=APPLICANT` is specified.
- **RBAC & maker-checker:** Only `CENTRE_OWNER` / `CENTRE_MANAGER` can assign, approve, reject, or complete applications. Services with `require_distinct_approver=true` reject self-approval (`403 SELF_APPROVAL_FORBIDDEN`).
- **Transaction integrity:** Multi-step operations (numbering, document checklist creation, document verification + transition, history + audit writes) commit atomically or roll back completely on error.
- **Idempotency:** `Idempotency-Key` prevents duplicate application submissions.
- **SQL injection & logging safety:** All search/filter queries are parameterized SQLAlchemy statements; audit metadata passes through `redact_value`.

## Verification Status Note

All Phase 1–4 application-layer, workflow, idempotency, note-privacy, composite-FK, and concurrent numbering tests pass on isolated SQLite databases. Live PostgreSQL RLS verification (`test_phase3_postgres_rls.py`) remains pending access to a PostgreSQL database with the restricted `sevaflow_app` role (PostgreSQL/Docker are not installed on this local Windows machine).
