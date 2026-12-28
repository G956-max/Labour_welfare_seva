-- SevaFlow Phase 3 — Least-Privilege PostgreSQL Application Role Provisioning
-- Run as a PostgreSQL admin/migration role AFTER running `alembic upgrade head`.
-- Replace the password placeholder via secret manager / interactive prompt; NEVER commit real passwords.

-- 1. Create restricted runtime role (explicitly NOT superuser and NOBYPASSRLS).
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'sevaflow_app') THEN
        CREATE ROLE sevaflow_app
            LOGIN
            NOSUPERUSER
            NOCREATEDB
            NOCREATEROLE
            NOINHERIT
            NOREPLICATION
            NOBYPASSRLS
            PASSWORD 'CHANGE_ME_STRONG_DB_APP_PASSWORD';
    END IF;
END
$$;

-- 2. Grant minimal schema usage (no CREATE on public schema).
REVOKE CREATE ON SCHEMA public FROM sevaflow_app;
GRANT USAGE ON SCHEMA public TO sevaflow_app;

-- 3. Standard CRUD only on application tables (RLS restricts rows per tenant).
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO sevaflow_app;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO sevaflow_app;

-- 4. Enforce append-only immutability on audit & history tables.
REVOKE UPDATE, DELETE, TRUNCATE ON TABLE user_audit_logs FROM sevaflow_app;
REVOKE UPDATE, DELETE, TRUNCATE ON TABLE centre_audit_logs FROM sevaflow_app;
REVOKE UPDATE, DELETE, TRUNCATE ON TABLE centre_settings_history FROM sevaflow_app;
REVOKE UPDATE, DELETE, TRUNCATE ON TABLE application_status_history FROM sevaflow_app;
REVOKE UPDATE, DELETE, TRUNCATE ON TABLE application_audit_logs FROM sevaflow_app;
REVOKE UPDATE, DELETE, TRUNCATE ON TABLE document_audit_logs FROM sevaflow_app;
REVOKE UPDATE, DELETE, TRUNCATE ON TABLE financial_audit_logs FROM sevaflow_app;
REVOKE UPDATE, DELETE, TRUNCATE ON TABLE cash_movements FROM sevaflow_app;
REVOKE UPDATE, DELETE, TRUNCATE ON TABLE expense_approvals FROM sevaflow_app;
REVOKE UPDATE, DELETE, TRUNCATE ON TABLE notification_audit_logs FROM sevaflow_app;
REVOKE UPDATE, DELETE, TRUNCATE ON TABLE attendance_corrections FROM sevaflow_app;
REVOKE UPDATE, DELETE, TRUNCATE ON TABLE payroll_adjustments FROM sevaflow_app;
REVOKE UPDATE, DELETE, TRUNCATE ON TABLE employee_audit_logs FROM sevaflow_app;
REVOKE UPDATE, DELETE, TRUNCATE ON TABLE report_access_audit_logs FROM sevaflow_app;
REVOKE UPDATE, DELETE, TRUNCATE ON TABLE subscription_history FROM sevaflow_app;
REVOKE UPDATE, DELETE, TRUNCATE ON TABLE platform_audit_logs FROM sevaflow_app;

-- 5. Never allow runtime app role to drop or truncate tables or alter alembic_version.
REVOKE INSERT, UPDATE, DELETE, TRUNCATE ON TABLE alembic_version FROM sevaflow_app;

-- Verification query (must return rolsuper=false, rolbypassrls=false):
SELECT rolname, rolsuper, rolbypassrls, rolcreatedb, rolcreaterole
FROM pg_roles
WHERE rolname = 'sevaflow_app';
