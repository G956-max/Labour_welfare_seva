"""Shared Pytest fixtures using an isolated temporary database (or TEST_DATABASE_URL)."""

from __future__ import annotations

import os
from collections.abc import Generator
from pathlib import Path

import pytest
from app.core.config import Settings
from app.main import create_app
from fastapi.testclient import TestClient


@pytest.fixture()
def isolated_db_url(tmp_path: Path) -> str:
    """Return TEST_DATABASE_URL if set (PostgreSQL CI), else an isolated temp SQLite file."""
    env_url = os.getenv("TEST_DATABASE_URL", "").strip()
    if env_url:
        return env_url
    db_file = tmp_path / "test_sevaflow.db"
    return f"sqlite:///{db_file.as_posix()}"


@pytest.fixture()
def test_settings(isolated_db_url: str) -> Settings:
    return Settings(
        _env_file=None,
        app_name="SevaFlow Test API",
        app_version="0.1.0-test",
        app_env="testing",
        app_debug=False,
        database_url=isolated_db_url,
        api_v1_prefix="/api/v1",
        log_level="INFO",
        cors_allowed_origins=["http://localhost:3000"],
        allowed_hosts=["testserver", "localhost", "127.0.0.1"],
        max_request_body_bytes=4096,
        frontend_dir="",
        jwt_secret_key="test-only-jwt-signing-key-not-for-prod-0123456789abcdef",
        mfa_encryption_key="test-only-mfa-encryption-key-not-for-prod-fedcba987654",
        cookie_secure=False,
        email_provider="disabled",
    )


@pytest.fixture()
def client(test_settings: Settings) -> Generator[TestClient, None, None]:
    app = create_app(test_settings)
    with TestClient(app, raise_server_exceptions=False) as test_client:
        yield test_client
