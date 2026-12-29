"""Centralized SQLAlchemy 2.0 synchronous engine, pooling, session lifecycle, and health check."""

from __future__ import annotations

import logging
import time
from collections.abc import Generator, Iterator
from contextlib import contextmanager, suppress
from typing import Any

from sqlalchemy import Engine, create_engine, event, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.config import Settings

logger = logging.getLogger(__name__)


class DatabaseManager:
    """Owns a single pooled SQLAlchemy engine and session factory for the application lifecycle."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._engine: Engine | None = None
        self._session_factory: sessionmaker[Session] | None = None

    @property
    def engine(self) -> Engine:
        if self._engine is None:
            self.init()
        assert self._engine is not None
        return self._engine

    @property
    def session_factory(self) -> sessionmaker[Session]:
        if self._session_factory is None:
            self.init()
        assert self._session_factory is not None
        return self._session_factory

    def init(self) -> None:
        """Create the centralized pooled SQLAlchemy engine once per process."""
        if self._engine is not None:
            return

        url = self._settings.sqlalchemy_database_url
        kwargs: dict[str, Any] = {
            "echo": self._settings.database_echo,
            "future": True,
            "pool_pre_ping": True,
        }

        if self._settings.is_sqlite:
            # SQLite is intended solely for isolated unit/integration tests.
            kwargs["connect_args"] = {"check_same_thread": False}
            if ":memory:" in url or url.endswith("sqlite://"):
                kwargs["poolclass"] = StaticPool
        else:
            kwargs.update(
                {
                    "pool_size": self._settings.database_pool_size,
                    "max_overflow": self._settings.database_max_overflow,
                    "pool_timeout": self._settings.database_pool_timeout,
                    "pool_recycle": self._settings.database_pool_recycle,
                    "connect_args": {"connect_timeout": self._settings.database_connect_timeout},
                }
            )

        self._engine = create_engine(url, **kwargs)
        if self._settings.is_sqlite:
            # Match PostgreSQL FK behavior during isolated SQLite test runs.
            @event.listens_for(self._engine, "connect")
            def _enable_sqlite_fks(dbapi_conn: Any, _conn_record: Any) -> None:
                cur = dbapi_conn.cursor()
                cur.execute("PRAGMA foreign_keys=ON")
                cur.close()
        else:
            # Defense-in-depth: clear transaction/session GUCs on connection pool checkin
            # so PostgreSQL RLS tenant context can never leak between pooled requests.
            @event.listens_for(self._engine, "checkin")
            def _reset_tenant_gucs(dbapi_conn: Any, _conn_record: Any) -> None:
                if dbapi_conn is None or getattr(dbapi_conn, "closed", False):
                    return
                cur = None
                try:
                    # Skip unnecessary rollback when connection is already IDLE (pq status 0),
                    # and batch all three RESET statements into a single WAN round-trip.
                    tx_status = getattr(
                        getattr(dbapi_conn, "info", None), "transaction_status", None
                    )
                    is_autocommit = bool(getattr(dbapi_conn, "autocommit", False))
                    if not is_autocommit and tx_status not in (None, 0):
                        dbapi_conn.rollback()
                    cur = dbapi_conn.cursor()
                    cur.execute(
                        "RESET app.current_tenant_id; "
                        "RESET app.current_user_id; "
                        "RESET app.is_platform_admin"
                    )
                    if not is_autocommit:
                        dbapi_conn.commit()
                except Exception as exc:
                    logger.debug(
                        "Failed to reset tenant GUCs on pool checkin",
                        extra={"error_type": type(exc).__name__},
                    )
                    with suppress(Exception):
                        if not getattr(dbapi_conn, "autocommit", False):
                            dbapi_conn.rollback()
                finally:
                    if cur is not None:
                        with suppress(Exception):
                            cur.close()

        self._session_factory = sessionmaker(
            bind=self._engine,
            class_=Session,
            autoflush=False,
            autocommit=False,
            expire_on_commit=False,
        )
        logger.info("Database engine initialized", extra={"dialect": self._engine.dialect.name})

    def dispose(self) -> None:
        """Gracefully close all pooled connections during shutdown."""
        if self._engine is not None:
            self._engine.dispose()
            logger.info("Database engine disposed")
            self._engine = None
            self._session_factory = None

    def get_session(self) -> Generator[Session, None, None]:
        """Yield a managed session with automatic rollback on failure and guaranteed cleanup."""
        session = self.session_factory()
        try:
            yield session
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    @contextmanager
    def transaction(self) -> Iterator[Session]:
        """Run a block inside an explicit atomic database transaction."""
        session = self.session_factory()
        try:
            with session.begin():
                yield session
        finally:
            session.close()

    def check_connection(self) -> tuple[bool, float]:
        """Execute a lightweight connectivity probe without leaking credentials or stack traces."""
        start = time.perf_counter()
        try:
            with self.engine.connect() as conn:
                conn.execute(text("SELECT 1"))
            latency_ms = round((time.perf_counter() - start) * 1000, 2)
            return True, latency_ms
        except SQLAlchemyError as exc:
            latency_ms = round((time.perf_counter() - start) * 1000, 2)
            logger.warning(
                "Database connectivity check failed",
                extra={"error_type": type(exc).__name__, "latency_ms": latency_ms},
            )
            return False, latency_ms


_default_manager: DatabaseManager | None = None


def configure_database(settings: Settings) -> DatabaseManager:
    """Create and register the process-level DatabaseManager."""
    global _default_manager
    if _default_manager is not None:
        _default_manager.dispose()
    _default_manager = DatabaseManager(settings)
    _default_manager.init()
    return _default_manager


def get_database_manager() -> DatabaseManager:
    """Return the active DatabaseManager."""
    if _default_manager is None:
        raise RuntimeError("DatabaseManager is not initialized.")
    return _default_manager


def get_db() -> Generator[Session, None, None]:
    """FastAPI dependency providing a scoped SQLAlchemy session."""
    yield from get_database_manager().get_session()
