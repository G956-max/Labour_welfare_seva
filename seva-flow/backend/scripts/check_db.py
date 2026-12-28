"""Standalone database connectivity validation script."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.core.config import get_settings
from app.core.database import configure_database
from app.core.logging import configure_logging


def main() -> int:
    settings = get_settings()
    configure_logging(level=settings.log_level, environment=settings.app_env)
    db_manager = configure_database(settings)
    try:
        ok, latency_ms = db_manager.check_connection()
        if ok:
            dialect = db_manager.engine.dialect.name
            print(f"Database connection OK (dialect={dialect}, latency_ms={latency_ms})")
            return 0
        print(
            "Database connection FAILED (check configuration and service health).", file=sys.stderr
        )
        return 1
    finally:
        db_manager.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
