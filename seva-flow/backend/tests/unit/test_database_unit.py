"""Unit tests for SQLAlchemy DatabaseManager connection, session cleanup, and failures."""

from __future__ import annotations

import pytest
from app.core.config import Settings
from app.core.database import DatabaseManager
from sqlalchemy import text
from sqlalchemy.exc import OperationalError


def test_database_connection_and_engine_reuse(isolated_db_url: str) -> None:
    settings = Settings(_env_file=None, app_env="testing", database_url=isolated_db_url)
    manager = DatabaseManager(settings)
    manager.init()
    try:
        first_engine = manager.engine
        second_engine = manager.engine
        assert first_engine is second_engine

        ok, latency_ms = manager.check_connection()
        assert ok is True
        assert latency_ms >= 0.0
    finally:
        manager.dispose()


def test_session_cleanup_and_rollback_on_exception(isolated_db_url: str) -> None:
    settings = Settings(_env_file=None, app_env="testing", database_url=isolated_db_url)
    manager = DatabaseManager(settings)
    manager.init()
    try:
        with manager.transaction() as tx:
            tx.execute(text("CREATE TABLE session_probe (id INTEGER PRIMARY KEY, label TEXT)"))

        gen = manager.get_session()
        session = next(gen)
        closed = False
        orig_close = session.close
        rollback_called = False
        orig_rollback = session.rollback

        def track_close() -> None:
            nonlocal closed
            closed = True
            orig_close()

        def track_rollback() -> None:
            nonlocal rollback_called
            rollback_called = True
            orig_rollback()

        session.close = track_close  # type: ignore[method-assign]
        session.rollback = track_rollback  # type: ignore[method-assign]

        session.execute(text("INSERT INTO session_probe (id, label) VALUES (1, 'uncommitted')"))
        with pytest.raises(RuntimeError, match="boom"):
            gen.throw(RuntimeError("boom"))

        assert rollback_called is True
        assert closed is True

        with manager.engine.connect() as conn:
            count = conn.execute(text("SELECT COUNT(*) FROM session_probe")).scalar_one()
        assert count == 0
    finally:
        manager.dispose()


def test_database_unavailable_returns_false_without_raising() -> None:
    settings = Settings(
        _env_file=None,
        app_env="testing",
        database_url="postgresql+psycopg://bad:creds@127.0.0.1:1/nonexistent",
        database_connect_timeout=1,
    )
    manager = DatabaseManager(settings)
    manager.init()
    try:
        ok, latency_ms = manager.check_connection()
        assert ok is False
        assert latency_ms >= 0.0

        with pytest.raises(OperationalError), manager.engine.connect() as conn:
            conn.execute(text("SELECT 1"))
    finally:
        manager.dispose()
