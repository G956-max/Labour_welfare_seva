"""Integration tests for FastAPI application startup, shutdown, and OpenAPI exposure."""

from __future__ import annotations

from app.core.config import Settings
from app.main import create_app
from fastapi.testclient import TestClient


def test_app_starts_and_exposes_openapi_in_testing(client: TestClient) -> None:
    resp = client.get("/api/v1/openapi.json")
    assert resp.status_code == 200
    schema = resp.json()
    assert schema["info"]["title"] == "SevaFlow Test API"
    assert "/api/v1/health" in schema["paths"]
    assert "/api/v1/ready" in schema["paths"]


def test_app_disables_openapi_when_configured_off(isolated_db_url: str) -> None:
    settings = Settings(
        _env_file=None,
        app_env="testing",
        openapi_enabled=False,
        database_url=isolated_db_url,
        allowed_hosts=["testserver"],
    )
    app = create_app(settings)
    with TestClient(app) as tc:
        assert tc.get("/api/v1/docs").status_code == 404
        assert tc.get("/api/v1/openapi.json").status_code == 404
        assert tc.get("/api/v1/health").status_code == 200


def test_app_disposes_engine_on_shutdown(test_settings: Settings) -> None:
    app = create_app(test_settings)
    with TestClient(app) as tc:
        assert tc.get("/api/v1/ready").status_code == 200
        db_manager = app.state.db_manager
        assert db_manager._engine is not None
    assert db_manager._engine is None
