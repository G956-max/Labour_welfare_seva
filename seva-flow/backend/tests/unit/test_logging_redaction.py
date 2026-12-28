"""Unit tests verifying structured JSON logs never emit secrets or customer PII."""

from __future__ import annotations

import json
import logging

from app.core.logging import StructuredJSONFormatter, request_id_ctx
from app.utils.redaction import REDACTED, redact_value, scrub_text


def test_scrub_text_redacts_secrets_and_pii() -> None:
    sample = (
        "connect postgresql+psycopg://admin:SuperSecret99@db.host:5432/sevaflow "
        "Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.abcdef "
        "aadhaar=2345 6789 0123 pan=ABCDE1234F password=myPassword123"
    )
    cleaned = scrub_text(sample)
    assert "SuperSecret99" not in cleaned
    assert "eyJhbGciOiJIUzI1NiJ9" not in cleaned
    assert "2345 6789 0123" not in cleaned
    assert "ABCDE1234F" not in cleaned
    assert "myPassword123" not in cleaned
    assert REDACTED in cleaned


def test_redact_value_masks_sensitive_keys_recursively() -> None:
    payload = {
        "method": "POST",
        "password": "plain-password",
        "nested": {
            "aadhaar_number": "987654321098",
            "access_token": "tok_live_12345",
            "database_url": "postgresql+psycopg://u:p@h/db",
            "safe_field": "ok",
        },
    }
    redacted = redact_value(payload)
    assert redacted["method"] == "POST"
    assert redacted["password"] == REDACTED
    assert redacted["nested"]["aadhaar_number"] == REDACTED
    assert redacted["nested"]["access_token"] == REDACTED
    assert redacted["nested"]["database_url"] == REDACTED
    assert redacted["nested"]["safe_field"] == "ok"


def test_structured_formatter_emits_required_json_fields() -> None:
    formatter = StructuredJSONFormatter(environment="testing")
    token = request_id_ctx.set("req-test-123")
    try:
        record = logging.LogRecord(
            name="app.access",
            level=logging.INFO,
            pathname=__file__,
            lineno=1,
            msg="HTTP request completed token=secretvalue",
            args=(),
            exc_info=None,
        )
        record.method = "GET"
        record.path = "/api/v1/health"
        record.status_code = 200
        record.duration_ms = 4.25
        record.aadhaar = "234567890123"
        rendered = json.loads(formatter.format(record))
    finally:
        request_id_ctx.reset(token)

    assert rendered["timestamp"]
    assert rendered["level"] == "INFO"
    assert rendered["environment"] == "testing"
    assert rendered["request_id"] == "req-test-123"
    assert rendered["method"] == "GET"
    assert rendered["path"] == "/api/v1/health"
    assert rendered["status_code"] == 200
    assert rendered["duration_ms"] == 4.25
    assert "secretvalue" not in rendered["message"]
    assert rendered["aadhaar"] == REDACTED
