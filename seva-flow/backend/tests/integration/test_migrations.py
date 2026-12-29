"""Integration tests verifying Alembic upgrade, revision tracking, downgrade, and re-upgrade."""

from __future__ import annotations

from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect, text

EXPECTED_TABLES = {
    "users",
    "sessions",
    "records",
    "meta",
    "fails",
    "auth_users",
    "user_credentials",
    "roles",
    "permissions",
    "role_permissions",
    "user_roles",
    "user_sessions",
    "refresh_tokens",
    "email_verification_tokens",
    "password_reset_tokens",
    "login_attempts",
    "user_mfa",
    "mfa_recovery_codes",
    "user_audit_logs",
    "rate_limits",
    "centres",
    "centre_members",
    "centre_invitations",
    "centre_settings",
    "centre_settings_history",
    "centre_audit_logs",
    "applicants",
    "employees",
    "applications",
    "documents",
    "payments",
    "receipts",
    "expenses",
    "reports",
    "service_categories",
    "service_definitions",
    "service_document_requirements",
    "application_number_sequences",
    "application_assignments",
    "application_status_history",
    "application_documents",
    "application_notes",
    "application_audit_logs",
    "centre_storage_quotas",
    "document_audit_logs",
    "document_jobs",
    "receipt_number_sequences",
    "payment_transactions",
    "payment_allocations",
    "payment_receipts",
    "refund_transactions",
    "expense_categories",
    "centre_expenses",
    "expense_approvals",
    "daily_cash_sessions",
    "cash_movements",
    "financial_audit_logs",
    "payment_webhook_events",
    "notifications",
    "notification_preferences",
    "notification_consents",
    "notification_templates",
    "notification_jobs",
    "notification_deliveries",
    "centre_notification_quotas",
    "notification_webhook_events",
    "notification_audit_logs",
    "centre_working_schedules",
    "employee_shifts",
    "centre_employees",
    "employee_permissions",
    "employee_attendance",
    "attendance_corrections",
    "leave_types",
    "employee_leave_balances",
    "employee_leave_requests",
    "payroll_records",
    "payroll_components",
    "payroll_adjustments",
    "salary_payments",
    "employee_advances",
    "advance_recoveries",
    "employee_documents",
    "employee_audit_logs",
    "generated_report_metadata",
    "scheduled_reports",
    "report_generation_jobs",
    "business_insight_records",
    "report_access_audit_logs",
    "subscription_plans",
    "plan_entitlements",
    "centre_subscriptions",
    "subscription_history",
    "subscription_invoice_sequences",
    "subscription_invoices",
    "subscription_payments",
    "subscription_refunds",
    "subscription_usage_events",
    "subscription_usage_counters",
    "subscription_plan_changes",
    "subscription_webhook_events",
    "platform_settings",
    "support_tickets",
    "support_ticket_messages",
    "platform_audit_logs",
}


def test_alembic_migrations_upgrade_downgrade_cycle(isolated_db_url: str) -> None:
    backend_dir = Path(__file__).resolve().parents[2]
    alembic_cfg = Config(str(backend_dir / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(backend_dir / "migrations"))
    alembic_cfg.attributes["database_url"] = isolated_db_url

    engine = create_engine(isolated_db_url, future=True)
    try:
        command.upgrade(alembic_cfg, "head")
        with engine.connect() as conn:
            rev = conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
            role_count = conn.execute(text("SELECT count(*) FROM roles")).scalar_one()
            perm_count = conn.execute(text("SELECT count(*) FROM permissions")).scalar_one()
            user_count = conn.execute(text("SELECT count(*) FROM auth_users")).scalar_one()
            centre_count = conn.execute(text("SELECT count(*) FROM centres")).scalar_one()
        assert rev == "0012_drop_dup_phone_index"
        assert EXPECTED_TABLES.issubset(set(inspect(engine).get_table_names()))
        assert role_count == 5
        assert perm_count == 6
        assert user_count == 0
        assert centre_count == 0

        command.downgrade(alembic_cfg, "base")
        inspector = inspect(engine)
        assert EXPECTED_TABLES.isdisjoint(set(inspector.get_table_names()))

        command.upgrade(alembic_cfg, "head")
        with engine.connect() as conn:
            rev_after = conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
        assert rev_after == "0012_drop_dup_phone_index"
    finally:
        engine.dispose()
