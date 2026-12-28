# SevaFlow – Backend Foundation (Phase 1)

Production-grade **FastAPI + PostgreSQL + SQLAlchemy 2.0 + Alembic** backend foundation for **SevaFlow**, a commercial SaaS platform for E-Sevai centres.

The existing web/desktop frontend in `d:\sevaflow\sevaflow\` is **completely untouched**.

## Structure

```text
seva-flow/
├── backend/
│   ├── app/
│   │   ├── main.py              # FastAPI app factory & middleware wiring
│   │   ├── core/                # config, database, logging, exceptions, lifespan
│   │   ├── api/v1/              # versioned router & health/readiness endpoints
│   │   ├── models/              # SQLAlchemy 2.0 declarative base & mixins
│   │   ├── schemas/             # Pydantic v2 response & health envelopes
│   │   ├── repositories/        # BaseRepository extension point
│   │   ├── services/            # Health/readiness service layer
│   │   ├── middleware/          # Request ID, access log, body limit, security headers
│   │   └── utils/               # Sensitive-data log redaction
│   ├── migrations/              # Alembic environment & baseline revision
│   ├── tests/                   # Unit & integration tests (Pytest + HTTPX)
│   ├── scripts/                 # check_db.py, run_migrations.py
│   ├── Dockerfile               # Multi-stage, non-root, minimal runtime image
│   ├── docker-compose.yml       # Local dev stack (API + PostgreSQL)
│   ├── docker-compose.prod.yml  # Production override
│   ├── requirements.txt         # Pinned runtime dependencies
│   ├── requirements-dev.txt     # Pinned test/lint/audit dependencies
│   ├── pyproject.toml           # Ruff & Pytest configuration
│   ├── alembic.ini
│   └── .env.example
├── docs/
│   ├── architecture.md
│   ├── database.md
│   ├── api-standards.md         # Includes existing frontend compatibility audit
│   └── setup.md
└── README.md
```

## Quick Start

See [docs/setup.md](docs/setup.md) for full local, Docker, migration, testing, and production instructions.

```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements-dev.txt
Copy-Item .env.example .env
# Edit .env with PostgreSQL credentials, then:
python scripts/check_db.py
alembic upgrade head
uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```

## Environment Variables

All settings are validated via `pydantic-settings` in `backend/app/core/config.py`:

| Variable | Purpose |
|---|---|
| `APP_NAME` | Service display name |
| `APP_VERSION` | Service version string |
| `APP_ENV` | `development` \| `testing` \| `staging` \| `production` |
| `APP_DEBUG` | Debug flag (must be `false` in production) |
| `DATABASE_URL` | Required PostgreSQL URL (`postgresql+psycopg://...`) |
| `API_V1_PREFIX` | Versioned API prefix (default `/api/v1`) |
| `OPENAPI_ENABLED` | Defaults `true` in dev/test, `false` in staging/prod |
| `LOG_LEVEL` | `DEBUG` \| `INFO` \| `WARNING` \| `ERROR` \| `CRITICAL` |
| `CORS_ALLOWED_ORIGINS` | Explicit origins (HTTPS only, no `*` in production) |
| `ALLOWED_HOSTS` | Explicit Host allowlist (no `*` in production) |
| `MAX_REQUEST_BODY_BYTES` | Request payload cap (default 2 MB) |
| `DATABASE_POOL_SIZE` | SQLAlchemy pool size |
| `DATABASE_MAX_OVERFLOW` | SQLAlchemy max overflow connections |
| `DATABASE_POOL_TIMEOUT` | Seconds to wait for pooled connection |
| `DATABASE_POOL_RECYCLE` | Connection recycle age in seconds |
| `DATABASE_CONNECT_TIMEOUT` | Psycopg connect timeout in seconds |

## Documentation

- [Architecture](docs/architecture.md)
- [Database & Migrations](docs/database.md)
- [API Standards & Frontend Compatibility](docs/api-standards.md)
- [Setup & Deployment Prerequisites](docs/setup.md)
