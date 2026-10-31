"""任务/事件的契约：枚举字符串、事件字段、真实响应。

状态字符串是前端要 switch 的东西，事件类型是持久化数据的一部分，
所以它们必须被测试钉住，而不是靠"大家都知道别改"。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator

from app.api.tasks import EventOut
from app.domain.confirmation import ConfirmationStatus, Decision
from app.domain.events import EVENT_SCHEMA_VERSION, Actor, EventType
from app.domain.task import StepStatus, TaskStatus

EVENT_SCHEMA_PATH = (
    Path(__file__).resolve().parents[2]
    / "packages"
    / "contracts"
    / "schemas"
    / "agent-event.schema.json"
)


@pytest.fixture(scope="module")
def event_schema() -> dict[str, Any]:
    return json.loads(EVENT_SCHEMA_PATH.read_text(encoding="utf-8"))


def test_event_fields_match_schema(event_schema: dict[str, Any]) -> None:
    assert set(event_schema["properties"]) == set(EventOut.model_fields)
    assert set(event_schema["required"]) == set(EventOut.model_fields)


def test_event_type_enum_matches_domain(event_schema: dict[str, Any]) -> None:
    declared = set(event_schema["properties"]["type"]["enum"])
    assert declared == {event.value for event in EventType}


def test_actor_enum_and_schema_version_match(event_schema: dict[str, Any]) -> None:
    assert set(event_schema["properties"]["actor"]["enum"]) == {actor.value for actor in Actor}
    assert event_schema["properties"]["schema_version"]["const"] == EVENT_SCHEMA_VERSION


def test_task_status_strings_are_stable() -> None:
    assert {status.value for status in TaskStatus} == {
        "created",
        "collecting",
        "planned",
        "awaiting_confirmation",
        "running",
        "paused",
        "completed",
        "failed",
    }


def test_step_status_strings_are_stable() -> None:
    assert {status.value for status in StepStatus} == {
        "pending",
        "running",
        "completed",
        "failed",
    }


def test_confirmation_strings_are_stable() -> None:
    assert {status.value for status in ConfirmationStatus} == {
        "pending",
        "approved",
        "rejected",
        "edited",
    }
    assert {decision.value for decision in Decision} == {"approved", "rejected", "edited"}


def test_real_events_validate_against_schema(
    agent_client: TestClient, event_schema: dict[str, Any]
) -> None:
    created = agent_client.post("/api/v1/tasks", json={"goal": "检查格式"})
    assert created.status_code == 201
    task_id = created.json()["task"]["id"]

    events = agent_client.get(f"/api/v1/tasks/{task_id}/timeline").json()["events"]
    assert events, "创建任务至少要产生一条事件"

    validator = Draft202012Validator(event_schema)
    for event in events:
        validator.validate(event)


def test_task_detail_shape_is_documented(agent_client: TestClient) -> None:
    body = agent_client.post("/api/v1/tasks", json={"goal": "检查格式"}).json()

    assert set(body) == {"task", "steps", "artifacts", "confirmations", "pending_confirmation"}
    assert set(body["task"]) >= {
        "id",
        "status",
        "goal",
        "created_at",
        "updated_at",
        "current_step_id",
        "pause_reason",
        "failure_reason",
    }
    assert set(body["steps"][0]) >= {"id", "seq", "name", "kind", "status"}
    assert set(body["artifacts"][0]) >= {"id", "kind", "name", "sha256", "size_bytes", "created_at"}
    assert set(body["pending_confirmation"]) >= {
        "id",
        "kind",
        "status",
        "title",
        "items",
        "requested_at",
    }
