# Rollback and Recovery Plan

## Application Rollback
1. Keep immutable tagged Docker images (`sevaflow-api:<git-sha>`) per release.
2. Roll back API deployment by pointing the orchestrator/reverse proxy to the previous known-good image tag.
3. Verify `/api/v1/health` (`200`) and `/api/v1/ready` (`200`, `database: ok`).

## Database Migration Rollback
- Application startup **never** runs destructive automatic migrations.
- Always take a verified snapshot (`pg_dump -Fc` for PostgreSQL or `sqlite3.backup()` for local dev) **before** running `alembic upgrade head`.
- To roll back one revision cleanly: `alembic downgrade -1` (verified full cycle `0001`–`0011` → `base` → `0011` in `test_migrations.py` on SQLite; test against a staging PostgreSQL clone before production rollback).
- Never drop or truncate append-only audit/financial ledgers (`financial_audit_logs`, `payment_receipts`, `payroll_adjustments`, `subscription_invoices`, `platform_audit_logs`).

## Backup & Restoration Procedure
- **Local Dev (Verified `2026-12-28T18:03:24Z`):** Online SQLite backup (`12.22 ms`, `1,720,320 bytes`) restored cleanly into isolated DB (`17.83 ms`, `PRAGMA integrity_check=ok`, `106` tables, `alembic=0011_saas_billing`).
- **Production PostgreSQL (Required Prior to Launch):**
  - Enable managed automated daily backups + point-in-time recovery (PITR) with `30`-day minimum retention.
  - Perform quarterly isolated `pg_restore` drills verifying row counts, `alembic_version`, and RLS policies under `sevaflow_app`.
- **Cloudflare R2 Documents:** Enable bucket versioning and lifecycle rules aligned with `DOCUMENT_DEFAULT_RETENTION_DAYS` (`2555` days default).
