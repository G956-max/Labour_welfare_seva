# SevaFlow Phase 4 — Service Category & Requirement Management

All service categories, definitions, fees, maker-checker rules, and mandatory document requirements are database-backed and scoped per centre (`tenant_id`). Nothing is hardcoded to specific government schemes, and SevaFlow does **not** claim official government portal integration.

## Tables

- `service_categories` — `code` (unique per tenant), `name`, `description`, `is_active`.
- `service_definitions` — links to `service_categories` via composite FK `(tenant_id, category_id)`; holds `default_fee_paise`, `require_distinct_approver`, and `is_active`.
- `service_document_requirements` — links to `service_definitions` via composite FK `(tenant_id, service_id)`; holds `document_type`, `label`, `is_mandatory`, `sort_order`.

## Endpoints

- `POST /api/v1/service-categories` / `GET /api/v1/service-categories`
- `POST /api/v1/services` / `GET /api/v1/services?active_only=true` / `PATCH /api/v1/services/{service_id}`

When a new application is created for a service, its configured `service_document_requirements` are copied as `MISSING` checklist rows in `application_documents`.
