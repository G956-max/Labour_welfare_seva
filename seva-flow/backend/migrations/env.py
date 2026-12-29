"""Alembic migration environment integrated with centralized Settings and SQLAlchemy metadata."""

from __future__ import annotations

import os
from logging.config import fileConfig

from alembic import context
from app.core.config import get_settings
from app.models import Base
from sqlalchemy import engine_from_config, pool

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def _get_database_url() -> str:
    # Allow explicit sqlalchemy.url override when passed programmatically (e.g. isolated tests).
    override = config.attributes.get("database_url")
    if override:
        return str(override)
    # Use dedicated migration role URL when configured so runtime DATABASE_URL stays NOBYPASSRLS.
    mig_url = os.getenv("MIGRATION_DATABASE_URL", "").strip()
    if not mig_url:
        from pathlib import Path

        env_file = Path(__file__).resolve().parents[1] / ".env"
        if env_file.is_file():
            for raw in env_file.read_text(encoding="utf-8").splitlines():
                if raw.startswith("MIGRATION_DATABASE_URL="):
                    mig_url = raw.split("=", 1)[1].strip()
                    break
    if mig_url:
        if mig_url.startswith("postgresql://"):
            return mig_url.replace("postgresql://", "postgresql+psycopg://", 1)
        return mig_url
    return get_settings().sqlalchemy_database_url


def run_migrations_offline() -> None:
    """Run migrations in offline mode without creating a live DB connection."""
    url = _get_database_url()
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        compare_type=True,
        compare_server_default=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Run migrations in online mode using an explicit, short-lived connection."""
    section = dict(config.get_section(config.config_ini_section, {}))
    section["sqlalchemy.url"] = _get_database_url()

    connectable = engine_from_config(
        section,
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
        future=True,
    )
    with connectable.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            compare_type=True,
            compare_server_default=True,
        )
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
