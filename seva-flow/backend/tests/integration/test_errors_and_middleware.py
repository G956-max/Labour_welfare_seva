"""Integration tests for error envelopes, stack-trace hiding, request IDs, and middleware."""

from __future__ import annotations

from app.core.config import Settings
from app.main import create_app
from fastapi.testclient import TestClient
from pydantic import BaseModel


def test_unknown_route_returns_standard_404(client: TestClient) -> None:
    resp = client.get("/api/v1/does-not-exist")
    assert resp.status_code == 404
    body = resp.json()
    assert body["success"] is False
    assert body["error"]["code"] == "NOT_FOUND"
    assert body["meta"]["request_id"] == resp.headers["X-Request-ID"]


def test_method_not_allowed_returns_standard_405(client: TestClient) -> None:
    resp = client.post("/api/v1/health")
    assert resp.status_code == 405
    body = resp.json()
    assert body["success"] is False
    assert body["error"]["code"] == "METHOD_NOT_ALLOWED"


def test_request_id_propagation_and_sanitization(client: TestClient) -> None:
    resp = client.get("/api/v1/health", headers={"X-Request-ID": "trace-abc_123.xyz"})
    assert resp.status_code == 200
    assert resp.headers["X-Request-ID"] == "trace-abc_123.xyz"
    assert resp.json()["meta"]["request_id"] == "trace-abc_123.xyz"

    # Malicious or malformed request IDs must be replaced with a fresh safe ID.
    bad = client.get("/api/v1/health", headers={"X-Request-ID": "bad header value\r\n<script>"})
    assert bad.status_code == 200
    rid = bad.headers["X-Request-ID"]
    assert "<script>" not in rid
    assert " " not in rid
    assert len(rid) == 36


def test_validation_error_omits_raw_input_values(test_settings: Settings) -> None:
    app = create_app(test_settings)

    class ProbePayload(BaseModel):
        age: int

    @app.post("/api/v1/_probe-validate")
    def probe(payload: ProbePayload) -> dict[str, int]:
        return {"age": payload.age}

    with TestClient(app, raise_server_exceptions=False) as tc:
        resp = tc.post("/api/v1/_probe-validate", json={"age": "234567890123-secret"})
    assert resp.status_code == 422
    body = resp.json()
    assert body["success"] is False
    assert body["error"]["code"] == "VALIDATION_ERROR"
    assert "234567890123-secret" not in resp.text


def test_unexpected_exception_hides_stack_trace(test_settings: Settings) -> None:
    app = create_app(test_settings)

    @app.get("/api/v1/_probe-crash")
    def crash() -> dict[str, str]:
        raise RuntimeError("sensitive internal detail postgresql://u:p@host/db")

    with TestClient(app, raise_server_exceptions=False) as tc:
        resp = tc.get("/api/v1/_probe-crash", headers={"X-Request-ID": "err-corr-01"})

    assert resp.status_code == 500
    body = resp.json()
    assert body["success"] is False
    assert body["error"]["code"] == "INTERNAL_SERVER_ERROR"
    assert body["meta"]["request_id"] == "err-corr-01"
    assert resp.headers["X-Request-ID"] == "err-corr-01"
    assert "sensitive internal detail" not in resp.text
    assert "Traceback" not in resp.text
    assert "RuntimeError" not in resp.text


def test_body_size_limit_returns_413(client: TestClient) -> None:
    oversized = b"x" * 5000  # test_settings caps body at 4096 bytes
    resp = client.post(
        "/api/v1/health",
        content=oversized,
        headers={"Content-Type": "application/octet-stream"},
    )
    assert resp.status_code == 413
    body = resp.json()
    assert body["success"] is False
    assert body["error"]["code"] == "PAYLOAD_TOO_LARGE"
    assert resp.headers.get("X-Request-ID")


def test_untrusted_host_rejected(client: TestClient) -> None:
    resp = client.get("/api/v1/health", headers={"Host": "evil.example.org"})
    assert resp.status_code == 400


def test_cors_allowlist_only_permits_configured_origin(client: TestClient) -> None:
    allowed = client.options(
        "/api/v1/health",
        headers={
            "Origin": "http://localhost:3000",
            "Access-Control-Request-Method": "GET",
        },
    )
    assert allowed.headers.get("access-control-allow-origin") == "http://localhost:3000"

    blocked = client.options(
        "/api/v1/health",
        headers={
            "Origin": "https://attacker.example.org",
            "Access-Control-Request-Method": "GET",
        },
    )
    assert blocked.headers.get("access-control-allow-origin") is None
