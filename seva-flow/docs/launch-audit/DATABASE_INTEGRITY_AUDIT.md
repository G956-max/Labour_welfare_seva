# Database Integrity Audit

- **Audit Timestamp:** `2026-12-28T18:03:24Z`
- **Inspected Engine:** SQLite (`d:\sevaflow\seva-flow\backend\sevaflow.db`) — **PostgreSQL NOT locally installed (`NOT VERIFIED`)**
- **Alembic Head Revision:** `0011_saas_billing` (11 sequential migrations `0001` through `0011`)
- **Total Database Tables:** `106` (`105` SQLAlchemy model tables + `alembic_version`)

## Schema & Integrity Checks (`PASS` on SQLite; `NOT VERIFIED` on PostgreSQL)
| Check | Actual Result |
|---|---|
| `PRAGMA integrity_check` | `ok` |
| `PRAGMA foreign_key_check` | `0` issues |
| `MODEL_ONLY_TABLES` | `[]` |
| `DB_ONLY_TABLES` | `[]` |
| `MISSING_COLUMNS_DRIFT` | `[]` |
| Alembic upgrade/downgrade cycle (`test_migrations.py`) | `PASS` (`0001` → `0011` → `base` → `0011`) |
| Monetary precision | `NUMERIC(12,2)` Decimal across Phases 6, 8, and 10 |
| Concurrency-safe sequences | `application_number_sequences`, `receipt_number_sequences`, `subscription_invoice_sequences` |
| Local DB row counts | `0` demo/test records across SaaS tables |

## Backup & Restore Verification (Isolated SQLite Copy)
- Online backup via `sqlite3.Connection.backup()`: **`12.22 ms`**, `1,720,320 bytes`
- Restore into isolated temp DB + verification: **`17.83 ms`**, `PRAGMA integrity_check=ok`, `106` tables, `alembic=0011_saas_billing`

## Critical Gap (`D-003`, HIGH)
- SQLite is **not** proof of PostgreSQL behavior (partial/expression indexes, `SELECT ... FOR UPDATE`, `ON CONFLICT ... RETURNING`, `sevaflow_app` role grants, and `ENABLE + FORCE ROW LEVEL SECURITY` policies across migrations `0004`–`0011`). All PostgreSQL checks remain **`NOT VERIFIED`** until run against a real PostgreSQL 16+ instance.
