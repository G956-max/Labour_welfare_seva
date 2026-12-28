# SevaFlow Phase 3 — Multi-Tenant Architecture

SevaFlow uses a **shared application, shared PostgreSQL database** multi-tenant modular monolith architecture with strict `tenant_id` ownership across all tenant-owned tables (`alembic` revision `0004_multi_tenancy_rls`).

## Hierarchy

```text
SevaFlow Platform
├── Centre A (tenant_id = UUID-A)
│   ├── Members (CENTRE_OWNER, CENTRE_MANAGER, EMPLOYEE, ACCOUNTANT)
│   ├── Settings & immutable change history
│   ├── Applicants, Employees, Applications
│   ├── Documents (private R2 key prefix: centres/{id}/applications/{app_id}/documents/{doc_id})
│   ├── Payments, Receipts, Expenses, Reports
│   └── Centre audit logs (append-only)
└── Centre B (tenant_id = UUID-B)
    └── Completely isolated from Centre A
```

## Multi-Centre Membership

A single `auth_users` account may hold memberships in multiple centres via `centre_members` (`UNIQUE(tenant_id, user_id)`). Authorization is membership-based per requested centre — never derived from a single global user column.

## Core Modules

| File | Responsibility |
|---|---|
| `backend/app/models/tenant.py` | 14 normalized tenant/business SQLAlchemy 2.0 models with composite FKs |
| `backend/app/core/tenancy.py` | Transaction-local PostgreSQL RLS GUC helpers & `run_in_tenant_context` |
| `backend/app/services/storage_service.py` | Server-generated private R2 object keys & short-lived signed access descriptors |
| `backend/app/services/tenant_service.py` | Centre, invitation, membership, settings, business & Super Admin logic |
| `backend/app/api/v1/deps_tenant.py` | Centralized tenant resolution, header-override blocking & Super Admin MFA check |
| `backend/app/api/v1/endpoints/centres.py` | Tenant-scoped `/api/v1/centres/*` & invitation endpoints |
| `backend/app/api/v1/endpoints/admin_centres.py` | Platform-level `/api/v1/admin/*` endpoints |
| `backend/migrations/versions/20261228_0004_multi_tenancy_rls.py` | Schema + PostgreSQL RLS policies |
| `backend/scripts/setup_postgres_rls_role.sql` | Restricted `sevaflow_app` (`NOSUPERUSER`, `NOBYPASSRLS`) role provisioning |

## Non-Destructive Compatibility

Phase 1 (`/api/v1/health`, `/api/v1/ready`), Phase 2 (`/api/v1/auth/*`), and legacy Labour Welfare Seva routes (`/api/*`) remain intact. Migration `0004_multi_tenancy_rls` adds new tables only and never alters or assigns existing rows to arbitrary centres.
