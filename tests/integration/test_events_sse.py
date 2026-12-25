"""事件流（SSE）：顺序、自动关闭、断点续读。

流在任务进入终态后自行结束，所以测试不会挂住；这也让"刷新后用 Last-Event-ID 续读"
成为可验证的行为，而不是一句承诺。
"""

from __future__ import annotations

import json
import time
from typing import Any

from fastapi.testclient import TestClient

GOAL = "按学校模板检查论文格式"


def _complete(client: TestClient) -> tuple[str, list[dict[str, Any]]]:
    created = client.post("/api/v1/tasks", json={"goal": GOAL})
    assert created.status_code == 201, created.text
    body = created.json()
    task_id = body["task"]["id"]

    while body["pending_confirmation"] is not None:
        response = client.post(
            f"/api/v1/tasks/{task_id}/confirmations/{body['pending_confirmation']['id']}",
            json={"decision": "approved"},
        )
        assert response.status_code == 200, response.text
        body = response.json()

    events = client.get(f"/api/v1/tasks/{task_id}/timeline").json()["events"]
    return task_id, events


def _read_stream(
    client: TestClient,
    task_id: str,
    *,
    params: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    collected: list[dict[str, Any]] = []
    with client.stream(
        "GET",
        f"/api/v1/tasks/{task_id}/events",
        params=params or {},
        headers=headers or {},
    ) as response:
        assert response.status_code == 200, response.read()
        assert response.headers["content-type"].startswith("text/event-stream")
        for line in response.iter_lines():
            if line.startswith("data: "):
                collected.append(json.loads(line[len("data: ") :]))
    return collected


def _read_named_frames(client: TestClient, task_id: str) -> list[tuple[str, dict[str, Any]]]:
    frames: list[tuple[str, dict[str, Any]]] = []
    current_event: str | None = None
    with client.stream("GET", f"/api/v1/tasks/{task_id}/events") as response:
        assert response.status_code == 200, response.read()
        for line in response.iter_lines():
            if line.startswith("event: "):
                current_event = line[len("event: ") :]
            elif line.startswith("data: ") and current_event is not None:
                frames.append((current_event, json.loads(line[len("data: ") :])))
                current_event = None
    return frames


def test_stream_delivers_every_event_in_order(agent_client: TestClient) -> None:
    task_id, expected = _complete(agent_client)
    streamed = _read_stream(agent_client, task_id)

    assert [event["seq"] for event in streamed] == [event["seq"] for event in expected]
    assert [event["type"] for event in streamed] == [event["type"] for event in expected]
    assert streamed[-1]["type"] == "task.completed"


def test_stream_closes_after_terminal_state(agent_client: TestClient) -> None:
    task_id, _ = _complete(agent_client)
    started = time.perf_counter()
    _read_stream(agent_client, task_id)
    assert time.perf_counter() - started < 5.0, "终态任务的事件流必须自己关闭"


def test_stream_resumes_from_after_seq(agent_client: TestClient) -> None:
    task_id, expected = _complete(agent_client)
    assert len(expected) >= 6

    partial = _read_stream(agent_client, task_id, params={"after_seq": 5})
    assert partial[0]["seq"] == 6
    assert [event["seq"] for event in partial] == [event["seq"] for event in expected[5:]]


def test_stream_resumes_from_last_event_id_header(agent_client: TestClient) -> None:
    task_id, expected = _complete(agent_client)
    last_seen = expected[3]["seq"]

    partial = _read_stream(agent_client, task_id, headers={"Last-Event-ID": str(last_seen)})
    assert partial[0]["seq"] == last_seen + 1


def test_stream_ignores_invalid_last_event_id(agent_client: TestClient) -> None:
    task_id, expected = _complete(agent_client)
    partial = _read_stream(agent_client, task_id, headers={"Last-Event-ID": "not-a-number"})
    assert [event["seq"] for event in partial] == [event["seq"] for event in expected]


def test_stream_for_unknown_task_is_404(agent_client: TestClient) -> None:
    response = agent_client.get("/api/v1/tasks/task_missing/events")
    assert response.status_code == 404


def test_stream_frames_use_named_events_matching_payload_type(
    agent_client: TestClient,
) -> None:
    """前端按具名事件订阅，每帧的 event 名必须与 payload.type 一致。"""
    task_id, expected = _complete(agent_client)
    frames = _read_named_frames(agent_client, task_id)
    assert len(frames) == len(expected)
    assert all(event_name == payload["type"] for event_name, payload in frames)


def test_stream_payload_matches_timeline_payload(agent_client: TestClient) -> None:
    task_id, expected = _complete(agent_client)
    streamed = _read_stream(agent_client, task_id)
    assert [event["payload"] for event in streamed] == [event["payload"] for event in expected]
    assert all(event["schema_version"] == "agent-event/v1" for event in streamed)
