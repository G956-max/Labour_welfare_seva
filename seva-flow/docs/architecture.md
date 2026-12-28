# SevaFlow Architecture (Phase 1)

## Overview

Phase 1 establishes a clean, modular, synchronous **FastAPI + PostgreSQL + SQLAlchemy 2.0 + Alembic** monolith foundation for SevaFlow without premature microservices.

## Layering

```text
Request
  │
  ▼
RequestIDMiddleware      (validates/generates X-Request-ID, binds contextvar)
  │
  ▼
SecurityHeadersMiddleware (nosniff, DENY, Referrer-Policy, Permissions-Policy, HSTS in staging/prod)
  │
  ▼
AccessLogMiddleware      (structured JSON log: method, path, status, duration_ms, request_id, env)
  │
  ▼
CORSMiddleware           (strict allowlist from CORS_ALLOWED_ORIGINS)
  │
  ▼
TrustedHostMiddleware    (explicit host allowlist from ALLOWED_HOSTS)
  │
  ▼
BodySizeLimitMiddleware  (hard byte limit -> 413 JSON envelope)
  │
  ▼
API Router (/api/v1) ──► Endpoint ──► Service ──► Repository ──► DatabaseManager (SQLAlchemy 2.0 Pool)
                                                                       │
                                                                       ▼
                                                                  PostgreSQL (Psycopg 3)
```

## Module Responsibilities

- `app/core/config.py`: Centralized `pydantic-settings` configuration with fail-fast safety rules for `staging` and `production`.
- `app/core/database.py`: Single pooled SQLAlchemy 2.0 engine (`pool_pre_ping=True`), scoped `get_db()` dependency with rollback & close guarantees, `transaction()` helper, connectivity check, and graceful shutdown disposal.
- `app/core/logging.py` & `app/utils/redaction.py`: Structured JSON logging with recursive key/regex redaction for secrets, DSN credentials, tokens, Aadhaar, PAN, and PII fields.
- `app/core/exceptions.py`: Typed `AppError` hierarchy and handlers for HTTP, validation (omitting raw input values), database integrity/operational errors, and catch-all exceptions (never leaking stack traces).
- `app/core/lifespan.py`: Initializes DB pool on startup, probes DB connectivity safely (without crashing liveness), and disposes pool on shutdown.
- `app/models/`, `app/repositories/`, `app/services/`, `app/schemas/`: Clean separation prepared for Phase 2 domain expansion.

## Phase 1 Scope Boundaries

Intentionally deferred to later phases:
- Authentication & RBAC (Phase 2)
- Multi-tenancy & centre isolation (Phase 2)
- Domain models (customers, applications, payments, reminders, leaderboard)
- Document storage & encryption
- Rate limiting & audit trail persistence
