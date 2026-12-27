"""契约测试：JSON Schema 与 Pydantic 模型不得漂移，真实响应必须通过 Schema 校验。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, get_args

import pytest
from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator
from jsonschema.exceptions import ValidationError

from app.api.health import CheckOut, HealthOut, OverallStatus
from app.capabilities import CheckStatus

SCHEMA_PATH = (
    Path(__file__).resolve().parents[2]
    / "packages"
    / "contracts"
    / "schemas"
    / "health.schema.json"
)


@pytest.fixture(scope="module")
def schema() -> dict[str, Any]:
    return json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))


def test_model_fields_match_schema(schema: dict[str, Any]) -> None:
    properties = schema["properties"]
    assert isinstance(properties, dict)
    assert set(properties) == set(HealthOut.model_fields)

    check_schema = schema["$defs"]["check"]
    assert set(check_schema["properties"]) == set(CheckOut.model_fields)
    assert set(check_schema["required"]) == set(CheckOut.model_fields)


def test_enums_match(schema: dict[str, Any]) -> None:
    assert set(schema["properties"]["status"]["enum"]) == set(get_args(OverallStatus))

    check_schema = schema["$defs"]["check"]
    assert set(check_schema["properties"]["status"]["enum"]) == set(get_args(CheckStatus))


def test_live_response_validates_against_schema(client: TestClient, schema: dict[str, Any]) -> None:
    payload = client.get("/api/v1/health").json()
    Draft202012Validator(schema).validate(payload)


def test_schema_rejects_unknown_field(schema: dict[str, Any]) -> None:
    validator = Draft202012Validator(schema)
    minimal = {
        "status": "ok",
        "version": "0.1.0",
        "app_env": "test",
        "checked_at": "2026-10-25T00:00:00Z",
        "checks": {
            "api": {
                "status": "ok",
                "detail": "alive",
                "required": True,
                "latency_ms": 0.0,
            }
        },
        "capabilities": {"render_pdf": False},
    }
    validator.validate(minimal)

    with pytest.raises(ValidationError):
        validator.validate({**minimal, "unexpected": 1})

    with pytest.raises(ValidationError):
        validator.validate({**minimal, "status": "fine"})


def test_schema_requires_capabilities(schema: dict[str, Any]) -> None:
    assert "capabilities" in schema["required"]
    validator = Draft202012Validator(schema)
    without_capabilities = {
        "status": "ok",
        "version": "0.1.0",
        "app_env": "test",
        "checked_at": "2026-10-25T00:00:00Z",
        "checks": {"api": {"status": "ok", "detail": "alive", "required": True, "latency_ms": 0.0}},
    }
    with pytest.raises(ValidationError):
        validator.validate(without_capabilities)
