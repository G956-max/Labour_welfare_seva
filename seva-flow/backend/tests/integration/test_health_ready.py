"""Integration tests for /api/v1/health and /api/v1/ready probes."""

from __future__ import annotations

from app.core.config import Settings
from app.main import create_app
from fastapi.testclient import TestClient


def test_health_endpoint_returns_safe_envelope(client: TestClient) -> None:
    resp = client.get("/api/v1/health")
    assert resp.status_code == 200
    body = resp.json()

    assert body["success"] is True
    assert body["error"] is None
    assert body["data"] == {
        "status": "ok",
        "service": "SevaFlow Test API",
        "environment": "testing",
        "version": "0.1.0-test",
    }
    assert body["meta"]["request_id"] == resp.headers["X-Request-ID"]
    assert resp.headers["X-Content-Type-Options"] == "nosniff"
    assert resp.headers["X-Frame-Options"] == "DENY"

    # Must never expose DB URLs, passwords, or internals.
    raw = resp.text.lower()
    assert "sqlite" not in raw
    assert "postgresql" not in raw
    assert "database_url" not in raw
    assert "traceback" not in raw


def test_ready_endpoint_succeeds_with_live_database(client: TestClient) -> None:
    resp = client.get("/api/v1/ready")
    assert resp.status_code == 200
    body = resp.json()
    assert body["success"] is True
    assert body["data"] == {"status": "ready", "checks": {"database": "ok"}}
    assert body["meta"]["request_id"] == resp.headers["X-Request-ID"]


def test_ready_endpoint_returns_503_when_database_unavailable() -> None:
    settings = Settings(
        _env_file=None,
        app_env="testing",
        database_url="postgresql+psycopg://secret_u:secret_p@127.0.0.1:1/sevaflow",
        database_connect_timeout=1,
        allowed_hosts=["testserver"],
    )
    app = create_app(settings)
    with TestClient(app, raise_server_exceptions=False) as tc:
        # Health stays 200 while readiness reports 503.
        assert tc.get("/api/v1/health").status_code == 200

        resp = tc.get("/api/v1/ready")
        assert resp.status_code == 503
        body = resp.json()
        assert body["success"] is False
        assert body["data"] == {"status": "not_ready", "checks": {"database": "unavailable"}}
        assert body["error"]["code"] == "SERVICE_UNAVAILABLE"
        assert "secret_u" not in resp.text
        assert "secret_p" not in resp.text
        assert "traceback" not in resp.text.lower()
