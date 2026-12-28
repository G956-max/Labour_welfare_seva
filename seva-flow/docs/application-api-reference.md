# SevaFlow Phase 4 — Application API Reference & Frontend Integration

All endpoints require Phase 2 authentication (`Authorization: Bearer` or `sf_access` cookie) and `X-CSRF-Token` for cookie-authenticated mutations.

## Tenant Header Resolution (`require_header_tenant`)

Pass `X-Centre-ID: <centre_uuid>` (or `X-Tenant-ID`). If omitted, the server resolves the tenant **only** when the caller has exactly one active membership in `centre_members`; zero or multiple centres fail closed (`403 TENANT_ACCESS_DENIED` / `400 TENANT_CONTEXT_REQUIRED`). Conflicting headers return `403 TENANT_CONTEXT_MISMATCH`.

## Endpoints

| Group | Method & Path | Roles |
|---|---|---|
| Applicants | `POST /api/v1/applicants` | Owner, Manager, Employee |
| Applicants | `GET /api/v1/applicants?q=&status=&limit=&offset=` | Owner, Manager, Employee |
| Applicants | `GET /api/v1/applicants/{applicant_id}` | Owner, Manager, Employee |
| Applicants | `PATCH /api/v1/applicants/{applicant_id}` | Owner, Manager, Employee |
| Applicants | `POST /api/v1/applicants/{applicant_id}/deactivate` | Owner, Manager |
| Services | `POST / GET /api/v1/service-categories` | Post: Owner/Mgr · Get: Member |
| Services | `GET /api/v1/services?active_only=` | Member |
| Services | `POST /api/v1/services`, `PATCH /api/v1/services/{service_id}` | Owner, Manager |
| Applications | `POST /api/v1/applications` (supports `Idempotency-Key`) | Owner, Manager, Employee |
| Applications | `GET /api/v1/applications?q=&status=&service_category=&service_id=&assigned_to_user_id=&priority=&date_from=&date_to=&limit=&offset=` | Member |
| Applications | `GET /api/v1/applications/{application_id}` | Member |
| Applications | `PATCH /api/v1/applications/{application_id}` | Owner, Manager, Employee |
| Workflow | `POST /api/v1/applications/{application_id}/submit` | Owner, Manager, Employee |
| Workflow | `POST /api/v1/applications/{application_id}/assign` | Owner, Manager |
| Workflow | `POST /api/v1/applications/{application_id}/request-documents` | Owner, Manager, Employee |
| Workflow | `POST /api/v1/applications/{application_id}/verify-documents` | Owner, Manager, Employee |
| Workflow | `POST /api/v1/applications/{application_id}/approve` | Owner, Manager |
| Workflow | `POST /api/v1/applications/{application_id}/reject` | Owner, Manager |
| Workflow | `POST /api/v1/applications/{application_id}/complete` | Owner, Manager |
| History | `GET /api/v1/applications/{application_id}/history` | Member |
| Notes | `POST /api/v1/applications/{application_id}/notes` | Owner, Manager, Employee |
| Notes | `GET /api/v1/applications/{application_id}/notes?visibility=` | Member (`INTERNAL` filtered for `ACCOUNTANT`/applicant view) |

## Existing Frontend Integration Mapping (No Redesign Required)

Inspected unchanged frontend views: `d:/sevaflow/sevaflow/web/public/js/views/customers.js` and `applications.js`.

| Existing Frontend Field / Action | Legacy Compat (`/api/sync`) | Phase 4 REST Endpoint Field |
|---|---|---|
| Customer (`name`, `mobile`, `dob`, `gender`, `address`, `district`, `pincode`) | `customers` collection | `POST/PATCH /api/v1/applicants` (`full_name`, `mobile`, `dob`, `gender`, `address`, `district`, `pincode`) — **note:** omit `aadhaar` (rejected by Phase 4 schema) |
| Service (`service`, `category`, `fee`) | `settings.services` | `GET /api/v1/services` (`name`, `category_name`, `default_fee_paise / 100`) |
| Application (`customerId`, `fee`, `remarks`) | `applications` collection | `POST /api/v1/applications` (`applicant_id`, `service_id`, `amount_paise`, `notes_summary`) |
| Search & Filters (`q`, `status`, `range`, `service`) | Client-side array filter | `GET /api/v1/applications?q=&status=&service_id=&date_from=&date_to=&limit=&offset=` |
| Status dropdown | Free-form `status` string | Dedicated lifecycle endpoints (`/submit`, `/request-documents`, `/verify-documents`, `/approve`, `/reject`, `/complete`) |
| Staff (`handledBy`) | String name | `POST /api/v1/applications/{id}/assign` (`assigned_to_user_id`) |
