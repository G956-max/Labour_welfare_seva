-- SevaFlow — Supabase Post-Migration Security Lockdown
-- Run as the `postgres` migration role AFTER `alembic upgrade head`
-- and AFTER `scripts/setup_postgres_rls_role.sql` (which creates `sevaflow_app`).
--
-- Purpose:
-- 1. Close the Supabase Data API (`anon`, `authenticated`) completely because
--    SevaFlow serves clients exclusively via FastAPI (never direct browser PostgREST).
-- 2. Revoke future default grants to `anon`/`authenticated` in schema `public`.
-- 3. Enable RLS on Phase 1/2/legacy tables and `alembic_version` so every table
--    in schema `public` has RLS enabled while `sevaflow_app` (NOBYPASSRLS) retains
--    least-privilege FastAPI backend access.
--
-- This script is idempotent and contains zero hardcoded passwords.

-- 1. Revoke all Data API privileges on existing objects in `public`.
REVOKE ALL ON ALL TABLES IN SCHEMA public FROM anon, authenticated;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM anon, authenticated;
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA public FROM anon, authenticated;

-- 2. Prevent future Alembic migrations run by `postgres` from exposing new objects.
ALTER DEFAULT PRIVILEGES FOR ROLE postgres IN SCHEMA public
    REVOKE ALL ON TABLES FROM anon, authenticated;
ALTER DEFAULT PRIVILEGES FOR ROLE postgres IN SCHEMA public
    REVOKE ALL ON SEQUENCES FROM anon, authenticated;
ALTER DEFAULT PRIVILEGES FOR ROLE postgres IN SCHEMA public
    REVOKE ALL ON FUNCTIONS FROM anon, authenticated;

-- 3. Enable RLS on `alembic_version` (no FORCE so `postgres` migrations keep working;
--    no policies and zero grants so `anon`, `authenticated`, and `sevaflow_app` are denied).
ALTER TABLE alembic_version ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON TABLE alembic_version FROM sevaflow_app;

-- 4. Enable RLS on Phase 1/2/legacy/platform/webhook tables and grant explicit
--    backend-only policies strictly to `sevaflow_app` (never to `anon` or `authenticated`).
DO $$
DECLARE
    tbl text;
    backend_rw_tables text[] := ARRAY[
        'users',
        'sessions',
        'records',
        'meta',
        'fails',
        'auth_users',
        'user_credentials',
        'roles',
        'permissions',
        'role_permissions',
        'user_roles',
        'user_sessions',
        'refresh_tokens',
        'email_verification_tokens',
        'password_reset_tokens',
        'login_attempts',
        'user_mfa',
        'mfa_recovery_codes',
        'rate_limits',
        'notification_webhook_events',
        'payment_webhook_events',
        'plan_entitlements',
        'platform_settings',
        'subscription_invoice_sequences',
        'subscription_plans',
        'subscription_webhook_events'
    ];
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'sevaflow_app') THEN
        RAISE EXCEPTION 'Role sevaflow_app does not exist. Run setup_postgres_rls_role.sql first.';
    END IF;

    FOREACH tbl IN ARRAY backend_rw_tables LOOP
        EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', tbl);
        EXECUTE format('DROP POLICY IF EXISTS %I ON %I', tbl || '_backend_select', tbl);
        EXECUTE format('DROP POLICY IF EXISTS %I ON %I', tbl || '_backend_insert', tbl);
        EXECUTE format('DROP POLICY IF EXISTS %I ON %I', tbl || '_backend_update', tbl);
        EXECUTE format('DROP POLICY IF EXISTS %I ON %I', tbl || '_backend_delete', tbl);
        EXECUTE format(
            'CREATE POLICY %I ON %I FOR SELECT TO sevaflow_app USING (true)',
            tbl || '_backend_select',
            tbl
        );
        EXECUTE format(
            'CREATE POLICY %I ON %I FOR INSERT TO sevaflow_app WITH CHECK (true)',
            tbl || '_backend_insert',
            tbl
        );
        EXECUTE format(
            'CREATE POLICY %I ON %I FOR UPDATE TO sevaflow_app USING (true) WITH CHECK (true)',
            tbl || '_backend_update',
            tbl
        );
        EXECUTE format(
            'CREATE POLICY %I ON %I FOR DELETE TO sevaflow_app USING (true)',
            tbl || '_backend_delete',
            tbl
        );
    END LOOP;
END
$$;

-- 5. `user_audit_logs` is append-only: allow SELECT + INSERT only for `sevaflow_app`.
ALTER TABLE user_audit_logs ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS user_audit_logs_backend_select ON user_audit_logs;
DROP POLICY IF EXISTS user_audit_logs_backend_insert ON user_audit_logs;
DROP POLICY IF EXISTS user_audit_logs_backend_update ON user_audit_logs;
DROP POLICY IF EXISTS user_audit_logs_backend_delete ON user_audit_logs;
CREATE POLICY user_audit_logs_backend_select
    ON user_audit_logs FOR SELECT TO sevaflow_app USING (true);
CREATE POLICY user_audit_logs_backend_insert
    ON user_audit_logs FOR INSERT TO sevaflow_app WITH CHECK (true);
CREATE POLICY user_audit_logs_backend_update
    ON user_audit_logs FOR UPDATE TO sevaflow_app USING (false);
CREATE POLICY user_audit_logs_backend_delete
    ON user_audit_logs FOR DELETE TO sevaflow_app USING (false);

-- 6. Verification summary: should return ZERO tables in `public` without RLS.
SELECT schemaname, tablename, rowsecurity
FROM pg_tables
WHERE schemaname = 'public' AND rowsecurity = false
ORDER BY tablename;
