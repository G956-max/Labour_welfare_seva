"""Unit tests for centralized configuration validation and production safety guards."""

from __future__ import annotations

import pytest
from app.core.config import Settings
from pydantic import ValidationError


def _prod_kwargs(**overrides: object) -> dict[str, object]:
    base: dict[str, object] = {
        "app_env": "production",
        "app_debug": False,
        "database_url": "postgresql+psycopg://svc_app:S3cur3_RealP4ss!@db.internal:5432/sevaflow",
        "cors_allowed_origins": "https://app.sevaflow.in",
        "allowed_hosts": "api.sevaflow.in",
        "log_level": "INFO",
        "jwt_secret_key": "k9Q!x2Lm#8vR4pN7zW1cB5tY6hJ3dF0gA2sE8uI9oP",
        "mfa_encryption_key": "m4Z$y7Kp@3wT9qL2nX6vC1bN8rM5jH0fD4gS7aE2uV",
    }
    base.update(overrides)
    return base


def test_missing_database_url_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)
    with pytest.raises(ValidationError):
        Settings(_env_file=None)  # type: ignore[call-arg]


def test_valid_development_settings_and_psycopg_normalization() -> None:
    cfg = Settings(
        _env_file=None,
        app_env="development",
        database_url="postgresql://devuser:devpass@127.0.0.1:5432/sevaflow",
        cors_allowed_origins="http://localhost:3000, http://127.0.0.1:3000",
        allowed_hosts='["localhost", "127.0.0.1"]',
    )
    assert cfg.openapi_enabled is True
    assert cfg.sqlalchemy_database_url.startswith("postgresql+psycopg://")
    assert cfg.cors_allowed_origins == ["http://localhost:3000", "http://127.0.0.1:3000"]
    assert cfg.allowed_hosts == ["localhost", "127.0.0.1"]


def test_valid_production_settings_disable_openapi_by_default() -> None:
    cfg = Settings(_env_file=None, **_prod_kwargs())
    assert cfg.is_production is True
    assert cfg.openapi_enabled is False


@pytest.mark.parametrize(
    "override",
    [
        {"app_debug": True},
        {"database_echo": True},
        {"database_url": "sqlite:///./prod.db"},
        {"database_url": "postgresql+psycopg://CHANGE_ME_USER:CHANGE_ME_PASSWORD@db:5432/sevaflow"},
        {"database_url": "postgresql+psycopg://db.internal:5432/sevaflow"},
        {"cors_allowed_origins": ""},
        {"cors_allowed_origins": "*"},
        {"cors_allowed_origins": "http://insecure.sevaflow.in"},
        {"allowed_hosts": "*"},
        {"allowed_hosts": ""},
        {"jwt_secret_key": ""},
        {"jwt_secret_key": "short-key"},
        {"jwt_secret_key": "CHANGE_ME_123456789012345678901234567890"},
        {"mfa_encryption_key": ""},
        {"mfa_encryption_key": "short-key"},
        {"mfa_encryption_key": "placeholder_1234567890123456789012345678"},
        {"mfa_encryption_key": "k9Q!x2Lm#8vR4pN7zW1cB5tY6hJ3dF0gA2sE8uI9oP"},
        {"email_provider": "smtp", "smtp_host": "", "smtp_from_email": ""},
        {"email_provider": "smtp", "smtp_host": "smtp.realhost.in", "smtp_from_email": ""},
        {"require_mfa_for_super_admin": False},
        {"storage_backend": "local_test"},
        {"storage_backend": "r2", "r2_bucket_name": ""},
    ],
)
def test_production_rejects_unsafe_settings(override: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, **_prod_kwargs(**override))


def test_invalid_log_level_and_prefix_rejected() -> None:
    with pytest.raises(ValidationError):
        Settings(
            _env_file=None,
            app_env="testing",
            database_url="sqlite:///:memory:",
            log_level="VERBOSE",
        )
    with pytest.raises(ValidationError):
        Settings(
            _env_file=None,
            app_env="testing",
            database_url="sqlite:///:memory:",
            api_v1_prefix="api/v1",
        )
