# Local Setup & Deployment Prerequisites

## Prerequisites

- **Python:** 3.12+ recommended (code is also compatible with Python 3.11+).
- **PostgreSQL:** 16+ (local service or Docker Compose).
- **Docker & Docker Compose:** Required for containerized local/production startup.

## 1. Local Environment Setup (PowerShell)

```powershell
cd d:\sevaflow\seva-flow\backend

# Create virtual environment and install dependencies
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements-dev.txt

# Copy environment template and configure real local PostgreSQL credentials
Copy-Item .env.example .env
# Edit .env and replace all CHANGE_ME_* values
```

## 2. Database & Migrations

```powershell
# Verify PostgreSQL connectivity
python scripts/check_db.py

# Run migrations
alembic upgrade head
```

## 3. Start API Server

```powershell
uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```

Verify endpoints:

```powershell
curl http://127.0.0.1:8000/api/v1/health
curl http://127.0.0.1:8000/api/v1/ready
```

OpenAPI docs (development/testing only):
- http://127.0.0.1:8000/api/v1/docs

## 4. Docker Compose Startup

```powershell
cd d:\sevaflow\seva-flow\backend
Copy-Item .env.example .env
# Edit .env with strong POSTGRES_USER, POSTGRES_PASSWORD, POSTGRES_DB values

# Local development (PostgreSQL bound only to 127.0.0.1)
docker compose up -d --build
docker compose exec api alembic upgrade head
docker compose logs -f api

# Production-oriented override (no exposed PostgreSQL port, read-only container)
docker compose -f docker-compose.yml -f docker-compose.prod.yml up -d --build
```

## 5. Testing, Linting & Security Scanning

```powershell
cd d:\sevaflow\seva-flow\backend
pytest -v
ruff check .
ruff format --check .
pip-audit -r requirements.txt
```

To run integration tests against a dedicated **PostgreSQL** test database:

```powershell
$env:TEST_DATABASE_URL="postgresql+psycopg://USER:PASSWORD@127.0.0.1:5432/sevaflow_test"
pytest -v
```

## 6. Production Deployment Prerequisites

- Managed PostgreSQL 16+ with TLS enabled (`?sslmode=require` or `verify-full`).
- Secrets injected through a secret manager / orchestrator (never committed `.env` or baked into Docker images).
- `APP_ENV=production`, `APP_DEBUG=false`, `OPENAPI_ENABLED=false`, `DATABASE_ECHO=false`.
- Explicit HTTPS origins in `CORS_ALLOWED_ORIGINS` (no `*`).
- Explicit hostnames in `ALLOWED_HOSTS` (no `*`).
- Reverse proxy / TLS terminator forwarding `X-Forwarded-Proto` and `X-Forwarded-For`.
- Run `alembic upgrade head` as an explicit release step before traffic cutover.
- Centralized log aggregation, alerting on `/api/v1/ready` failures, and automated DB backups.
