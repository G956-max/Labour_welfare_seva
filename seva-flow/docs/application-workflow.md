# SevaFlow Phase 4 — Application Lifecycle Workflow

Enforced centrally by [application_workflow.py](file:///d:/sevaflow/seva-flow/backend/app/services/application_workflow.py). Direct `status` updates via `PATCH /api/v1/applications/{id}` are forbidden (`extra="forbid"`).

## State Transition Matrix

| Current Status | Allowed Next Statuses |
|---|---|
| `DRAFT` | `SUBMITTED`, `CANCELLED` |
| `SUBMITTED` | `UNDER_REVIEW`, `DOCUMENT_REQUIRED`, `CANCELLED` |
| `UNDER_REVIEW` | `DOCUMENT_REQUIRED`, `DOCUMENT_VERIFICATION`, `APPROVED`, `REJECTED`, `CANCELLED` |
| `DOCUMENT_REQUIRED` | `DOCUMENT_VERIFICATION`, `UNDER_REVIEW`, `CANCELLED` |
| `DOCUMENT_VERIFICATION` | `DOCUMENT_REQUIRED`, `UNDER_REVIEW`, `APPROVED`, `REJECTED` |
| `APPROVED` | `COMPLETED`, `REJECTED` |
| `REJECTED` | *(terminal)* |
| `COMPLETED` | *(terminal)* |
| `CANCELLED` | *(terminal)* |

## Role Gates & Safeguards

- `SUBMITTED`, `UNDER_REVIEW`, `DOCUMENT_REQUIRED`, `DOCUMENT_VERIFICATION`, `CANCELLED`: `CENTRE_OWNER`, `CENTRE_MANAGER`, `EMPLOYEE`.
- `APPROVED`, `REJECTED`, `COMPLETED`: `CENTRE_OWNER`, `CENTRE_MANAGER` only.
- **Reason required:** `DOCUMENT_REQUIRED` and `REJECTED` require `len(reason.strip()) >= 3` (`422 REASON_REQUIRED`).
- **Maker-checker policy:** When `service_definitions.require_distinct_approver = true`, the creator cannot approve their own application (`403 SELF_APPROVAL_FORBIDDEN`).
- **Atomicity:** Every status change updates `applications`, appends `application_status_history`, and appends `application_audit_logs` in a single DB transaction.
