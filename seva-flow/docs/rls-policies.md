# SevaFlow Phase 3 — PostgreSQL Row-Level Security (RLS) Policies

Implemented in [20261228_0004_multi_tenancy_rls.py](file:///d:/sevaflow/seva-flow/backend/migrations/versions/20261228_0004_multi_tenancy_rls.py) (applied automatically when migrating against PostgreSQL).

## Transaction-Local Context GUCs

| GUC Name | Set By | Lifetime |
|---|---|---|
| `app.current_tenant_id` | `apply_pg_tenant_context` | Transaction-local (`is_local = true`) + reset on pool checkin |
| `app.current_user_id` | `apply_pg_tenant_context` | Transaction-local (`is_local = true`) + reset on pool checkin |
| `app.is_platform_admin` | `require_super_admin_mfa` only | Transaction-local (`is_local = true`) + reset on pool checkin |
| `app.current_invite_token_hash` | `respond_to_invitation` only | Transaction-local (`is_local = true`) |

When GUCs are unset (`NULL` / `''`), `NULLIF(..., '')` evaluates to `NULL`, causing tenant equality checks to fail closed (**0 rows returned / writes denied**).

## Policy Matrix

| Tables | `SELECT` | `INSERT` | `UPDATE` | `DELETE` |
|---|---|---|---|---|
| `centre_settings`, `applicants`, `employees`, `applications`, `documents`, `payments`, `receipts`, `expenses`, `reports` | `tenant_id = current_tenant` | `WITH CHECK tenant_id = current_tenant` | `USING & WITH CHECK tenant_id = current_tenant` | `tenant_id = current_tenant` |
| `centre_settings_history` | `tenant_id = current_tenant` or platform admin | `tenant_id = current_tenant` | Denied (`false`) | Denied (`false`) |
| `centre_audit_logs` | `tenant_id = current_tenant` or platform admin | `tenant_id = current_tenant` or platform admin | Denied (`false`) | Denied (`false`) |
| `centres` | Matching tenant, owner, active member, or platform admin | Owner only, `status='pending'`, `verification_status='unverified'` | Matching tenant or platform admin | Denied (`false`) |
| `centre_members` | Matching tenant, own `user_id`, or platform admin | `tenant_id = current_tenant` | `tenant_id = current_tenant` | `tenant_id = current_tenant` |
| `centre_invitations` | Matching tenant, exact `token_hash` GUC, or platform admin | `tenant_id = current_tenant` | Matching tenant or exact `token_hash` GUC | `tenant_id = current_tenant` |

All 14 tables enable both `ENABLE ROW LEVEL SECURITY` and `FORCE ROW LEVEL SECURITY`.

## Restricted Runtime Database Role

Run [setup_postgres_rls_role.sql](file:///d:/sevaflow/seva-flow/backend/scripts/setup_postgres_rls_role.sql) as your PostgreSQL migration/admin role after running `alembic upgrade head`. It creates `sevaflow_app` with:

- `NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOREPLICATION NOBYPASSRLS`
- No `CREATE` privilege on schema `public`
- No `UPDATE`/`DELETE`/`TRUNCATE` on `user_audit_logs`, `centre_audit_logs`, or `centre_settings_history`
- No writes on `alembic_version`

## Verification Status

PostgreSQL and Docker are **not installed** in the local Windows build host where Phase 3 was authored. Therefore, the real PostgreSQL RLS test suite ([test_phase3_postgres_rls.py](file:///d:/sevaflow/seva-flow/backend/tests/integration/test_phase3_postgres_rls.py)) has **not** been executed against a live PostgreSQL server yet. Run it in CI/staging before claiming live RLS verification:

```powershell
$env:TEST_POSTGRES_ADMIN_URL="postgresql+psycopg://<admin>:<pass>@<host>:5432/sevaflow_test"
$env:TEST_POSTGRES_APP_URL="postgresql+psycopg://sevaflow_app:<pass>@<host>:5432/sevaflow_test"
.\.venv\Scripts\pytest.exe tests/integration/test_phase3_postgres_rls.py -v
```
