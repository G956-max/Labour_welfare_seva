# SevaFlow Phase 4 — Concurrency-Safe Application Numbering

Format: `{PREFIX}-{YEAR}-{6-digit zero-padded sequence}` (e.g., `APP-2026-000001` or `SF-2026-000001`), configured per centre via `centre_settings.application_prefix`.

## Table: `application_number_sequences`

Composite primary key `(tenant_id, year)` stores `prefix`, `last_number`, and `updated_at`. Unsafe `COUNT(*) + 1` logic is never used.

## Allocation Strategy (`next_application_number`)

- **PostgreSQL:** single atomic statement:
  ```sql
  INSERT INTO application_number_sequences (tenant_id, year, prefix, last_number)
  VALUES (:tid, :yr, :pfx, 1)
  ON CONFLICT (tenant_id, year) DO UPDATE
  SET last_number = application_number_sequences.last_number + 1,
      updated_at = NOW()
  RETURNING last_number
  ```
- **SQLite (isolated tests):** locked `UPDATE ... RETURNING` with `IntegrityError` / `OperationalError` retry backoff.
- Uniqueness is additionally enforced by `UNIQUE(tenant_id, application_number)` on `applications`.
- Verified with multi-threaded concurrent allocations in [test_phase4_applications.py](file:///d:/sevaflow/seva-flow/backend/tests/integration/test_phase4_applications.py).
