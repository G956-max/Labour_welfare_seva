# Performance Audit

- **Audit Timestamp:** `2026-12-28T18:03:24Z`
- **Tooling Note:** `k6` is **not installed** locally; measurements below used Python `ThreadPoolExecutor` against **single-process Uvicorn + SQLite on loopback (`127.0.0.1:8000`)**.
- **Important Caveat:** These numbers do **NOT** prove 500 or 1,000 concurrent production users on PostgreSQL. They measure read-only endpoint latency under loopback test conditions only.

## Measured Results (Read-Only Mix: `/api/v1/health`, `/api/v1/ready`, `/api/v1/subscriptions/plans`)
| Concurrency | Total Requests | Errors | RPS | Avg (ms) | P50 (ms) | P95 (ms) | P99 (ms) |
|---:|---:|---:|---:|---:|---:|---:|---:|
| 10 | 40 | 0 | 195.70 | 44.90 | 41.08 | 71.83 | 82.78 |
| 25 | 100 | 0 | 237.65 | 96.59 | 98.27 | 128.62 | 136.13 |
| 50 | 200 | 0 | 199.28 | 223.61 | 197.14 | 428.95 | 451.96 |

## Observations & Scaling Notes
- Zero errors through `50` concurrent loopback clients; throughput plateaus around `~200–238 RPS` due to single-process Python GIL + synchronous SQLAlchemy/SQLite.
- `100`–`1,000` concurrent user testing (including write workloads: login/Argon2id, application create, payment record, report export) requires `k6` against a staging PostgreSQL 16+ deployment with connection pooling and multi-worker Uvicorn/Gunicorn (`--workers`).
- **Status:** `NOT VERIFIED` for production concurrency targets.
