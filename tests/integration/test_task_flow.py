"""任务 API 的端到端行为：确认闸门、幂等、暂停恢复、时间线。"""

from __future__ import annotations

import time
from typing import Any

from fastapi.testclient import TestClient

GOAL = "按学校模板检查论文格式"


def create_task(client: TestClient, *, goal: str = GOAL, key: str | None = None) -> dict[str, Any]:
    headers = {"Idempotency-Key": key} if key else {}
    response = client.post("/api/v1/tasks", json={"goal": goal}, headers=headers)
    assert response.status_code == 201, response.text
    return response.json()


def resolve(
    client: TestClient,
    task_id: str,
    confirmation_id: str,
    decision: str,
    **extra: Any,
) -> Any:
    return client.post(
        f"/api/v1/tasks/{task_id}/confirmations/{confirmation_id}",
        json={"decision": decision, **extra},
    )


def timeline(client: TestClient, task_id: str, *, after_seq: int = 0) -> list[dict[str, Any]]:
    response = client.get(f"/api/v1/tasks/{task_id}/timeline", params={"after_seq": after_seq})
    assert response.status_code == 200, response.text
    return response.json()["events"]


def event_types(client: TestClient, task_id: str) -> list[str]:
    return [event["type"] for event in timeline(client, task_id)]


def complete_task(client: TestClient) -> dict[str, Any]:
    body = create_task(client)
    task_id = body["task"]["id"]
    while body["pending_confirmation"] is not None:
        response = resolve(client, task_id, body["pending_confirmation"]["id"], "approved")
        assert response.status_code == 200, response.text
        body = response.json()
    return body


# ------------------------------------------------------------------ 创建


def test_create_task_stops_at_plan_confirmation(agent_client: TestClient) -> None:
    started = time.perf_counter()
    body = create_task(agent_client)
    elapsed = time.perf_counter() - started

    assert elapsed < 2.0, f"创建任务耗时 {elapsed:.2f}s，0.1 要求 2 秒内出现首个确认"

    assert body["task"]["status"] == "awaiting_confirmation"
    assert [step["seq"] for step in body["steps"]] == [1, 2, 3, 4, 5, 6]
    assert {step["seq"]: step["status"] for step in body["steps"]}[1] == "completed"

    assert [artifact["name"] for artifact in body["artifacts"]] == ["plan.json"]
    artifact = body["artifacts"][0]
    assert artifact["sha256"] and len(artifact["sha256"]) == 64
    assert artifact["size_bytes"] > 0
    assert artifact["confirmed"] is False

    pending = body["pending_confirmation"]
    assert pending["kind"] == "task_plan"
    assert pending["status"] == "pending"
    assert pending["items"]


def test_mock_tool_call_is_marked(agent_client: TestClient) -> None:
    """0.1 没有文档解析能力，产物与工具调用必须自证是占位内容。"""
    body = create_task(agent_client)
    task_id = body["task"]["id"]
    assert body["pending_confirmation"]["kind"] == "task_plan"

    approved = resolve(agent_client, task_id, body["pending_confirmation"]["id"], "approved")
    assert approved.status_code == 200
    assert "inspection.json" in {artifact["name"] for artifact in approved.json()["artifacts"]}

    tool_events = [
        event for event in timeline(agent_client, task_id) if event["type"] == "tool.called"
    ]
    assert len(tool_events) == 1
    payload = tool_events[0]["payload"]
    assert payload["tool"] == "mock.inspect_document"
    assert payload["mock"] is True
    assert payload["reads_document"] is False


def test_events_start_with_task_created_and_increase_monotonically(
    agent_client: TestClient,
) -> None:
    body = create_task(agent_client)
    task_id = body["task"]["id"]
    events = timeline(agent_client, task_id)

    assert events[0]["type"] == "task.created"
    assert events[0]["payload"]["goal"] == GOAL
    # 顺序是有语义的：先产生确认单，再把任务切到"等确认"。
    assert events[-1]["type"] == "task.status_changed"
    assert events[-1]["payload"]["to"] == "awaiting_confirmation"
    assert events[-2]["type"] == "confirmation.requested"
    assert [event["seq"] for event in events] == list(range(1, len(events) + 1))

    for event in events:
        assert event["schema_version"] == "agent-event/v1"
        assert event["occurred_at"].endswith("Z")
        assert event["actor"] in {"user", "agent", "system"}


# ------------------------------------------------------------------ 确认


def test_approve_walks_to_completion(agent_client: TestClient) -> None:
    body = create_task(agent_client)
    task_id = body["task"]["id"]

    first = resolve(agent_client, task_id, body["pending_confirmation"]["id"], "approved")
    assert first.status_code == 200
    first_body = first.json()
    assert first_body["task"]["status"] == "awaiting_confirmation"
    assert first_body["pending_confirmation"]["kind"] == "inspection_review"
    assert {artifact["name"] for artifact in first_body["artifacts"]} == {
        "plan.json",
        "inspection.json",
    }

    second = resolve(
        agent_client,
        task_id,
        first_body["pending_confirmation"]["id"],
        "approved",
    )
    assert second.status_code == 200
    final = second.json()

    assert final["task"]["status"] == "completed"
    assert final["pending_confirmation"] is None
    names = {artifact["name"] for artifact in final["artifacts"]}
    assert {"plan.json", "inspection.json", "delivery.json"} <= names
    # 没有模板/论文时，规则与审计步骤如实产出 skipped 标记，而不是编造结论。
    assert "rules.json" in names and "audit.json" in names
    assert all(step["status"] == "completed" for step in final["steps"])

    types = event_types(agent_client, task_id)
    assert types.count("confirmation.resolved") == 2
    assert "task.completed" in types

    # 重放校验：事件流推出来的状态必须等于磁盘快照。
    from app.domain.task import rebuild_status

    replayed = rebuild_status(
        (event["type"], event["payload"]) for event in timeline(agent_client, task_id)
    )
    assert replayed.value == final["task"]["status"]


def test_reject_pauses_and_keeps_artifacts(agent_client: TestClient) -> None:
    body = create_task(agent_client)
    task_id = body["task"]["id"]
    confirmation_id = body["pending_confirmation"]["id"]

    rejected = resolve(agent_client, task_id, confirmation_id, "rejected", note="计划不对")
    assert rejected.status_code == 200
    rejected_body = rejected.json()

    assert rejected_body["task"]["status"] == "paused"
    assert rejected_body["task"]["pause_reason"].startswith("confirmation_rejected:")
    assert rejected_body["pending_confirmation"] is None
    assert [artifact["name"] for artifact in rejected_body["artifacts"]] == ["plan.json"]

    confirmed = [item for item in rejected_body["confirmations"] if item["status"] == "rejected"]
    assert len(confirmed) == 1
    assert confirmed[0]["decision_note"] == "计划不对"

    # 拒绝不是回滚：任务可以继续，已有产物保留。
    resumed = agent_client.post(f"/api/v1/tasks/{task_id}/run")
    assert resumed.status_code == 200
    assert resumed.json()["task"]["status"] == "awaiting_confirmation"
    assert resumed.json()["pending_confirmation"]["kind"] == "inspection_review"
    assert "plan.json" in {artifact["name"] for artifact in resumed.json()["artifacts"]}


def test_duplicate_same_decision_is_idempotent(agent_client: TestClient) -> None:
    body = create_task(agent_client)
    task_id = body["task"]["id"]
    confirmation_id = body["pending_confirmation"]["id"]

    first = resolve(agent_client, task_id, confirmation_id, "approved")
    assert first.status_code == 200
    events_after_first = len(timeline(agent_client, task_id))

    second = resolve(agent_client, task_id, confirmation_id, "approved")
    assert second.status_code == 200
    assert second.json()["task"] == first.json()["task"]
    assert len(timeline(agent_client, task_id)) == events_after_first


def test_conflicting_decision_returns_409(agent_client: TestClient) -> None:
    body = create_task(agent_client)
    task_id = body["task"]["id"]
    confirmation_id = body["pending_confirmation"]["id"]

    assert resolve(agent_client, task_id, confirmation_id, "approved").status_code == 200
    conflict = resolve(agent_client, task_id, confirmation_id, "rejected")

    assert conflict.status_code == 409
    assert conflict.json()["error"]["code"] == "confirmation_already_resolved"


def test_run_while_awaiting_confirmation_is_rejected(agent_client: TestClient) -> None:
    body = create_task(agent_client)
    response = agent_client.post(f"/api/v1/tasks/{body['task']['id']}/run")
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "confirmation_pending"


def test_unknown_confirmation_returns_404(agent_client: TestClient) -> None:
    body = create_task(agent_client)
    response = resolve(agent_client, body["task"]["id"], "cfm_missing", "approved")
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"


# -------------------------------------------------------------- 暂停 / 恢复


def test_pause_then_resume_returns_to_the_same_confirmation(agent_client: TestClient) -> None:
    body = create_task(agent_client)
    task_id = body["task"]["id"]
    confirmation_id = body["pending_confirmation"]["id"]

    paused = agent_client.post(f"/api/v1/tasks/{task_id}/pause")
    assert paused.status_code == 200
    assert paused.json()["task"]["status"] == "paused"
    assert paused.json()["pending_confirmation"]["id"] == confirmation_id

    events_after_pause = len(timeline(agent_client, task_id))
    paused_again = agent_client.post(f"/api/v1/tasks/{task_id}/pause")
    assert paused_again.status_code == 200
    assert len(timeline(agent_client, task_id)) == events_after_pause

    resumed = agent_client.post(f"/api/v1/tasks/{task_id}/run")
    assert resumed.status_code == 200
    assert resumed.json()["task"]["status"] == "awaiting_confirmation"
    assert resumed.json()["pending_confirmation"]["id"] == confirmation_id
    assert "task.resumed" in event_types(agent_client, task_id)


def test_terminal_task_refuses_run_and_pause(agent_client: TestClient) -> None:
    body = complete_task(agent_client)
    task_id = body["task"]["id"]
    assert body["task"]["status"] == "completed"

    run = agent_client.post(f"/api/v1/tasks/{task_id}/run")
    assert run.status_code == 409
    assert run.json()["error"]["code"] == "invalid_transition"

    pause = agent_client.post(f"/api/v1/tasks/{task_id}/pause")
    assert pause.status_code == 409
    assert pause.json()["error"]["code"] == "invalid_transition"


# ------------------------------------------------------------------ 幂等


def test_idempotent_create_returns_the_same_task(agent_client: TestClient) -> None:
    first = create_task(agent_client, key="create-1")
    second = create_task(agent_client, key="create-1")

    assert first["task"]["id"] == second["task"]["id"]
    listed = agent_client.get("/api/v1/tasks").json()["tasks"]
    assert len(listed) == 1


def test_idempotency_key_reuse_with_different_body_conflicts(agent_client: TestClient) -> None:
    create_task(agent_client, goal="目标 A", key="create-2")
    response = agent_client.post(
        "/api/v1/tasks",
        json={"goal": "目标 B"},
        headers={"Idempotency-Key": "create-2"},
    )
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "idempotency_conflict"


def test_idempotent_run_does_not_create_extra_artifacts(agent_client: TestClient) -> None:
    body = create_task(agent_client)
    task_id = body["task"]["id"]
    approved = resolve(agent_client, task_id, body["pending_confirmation"]["id"], "approved")
    assert approved.status_code == 200
    agent_client.post(f"/api/v1/tasks/{task_id}/pause")

    first = agent_client.post(f"/api/v1/tasks/{task_id}/run", headers={"Idempotency-Key": "run-1"})
    second = agent_client.post(f"/api/v1/tasks/{task_id}/run", headers={"Idempotency-Key": "run-1"})

    assert first.status_code == second.status_code == 200
    assert first.json() == second.json()
    assert len(second.json()["artifacts"]) == 2


def test_missing_idempotency_key_still_works(agent_client: TestClient) -> None:
    body = create_task(agent_client)
    again = create_task(agent_client)
    assert body["task"]["id"] != again["task"]["id"]


def test_blank_idempotency_key_is_rejected(agent_client: TestClient) -> None:
    response = agent_client.post(
        "/api/v1/tasks", json={"goal": GOAL}, headers={"Idempotency-Key": "   "}
    )
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_idempotency_key"


# ---------------------------------------------------------------- 读与刷新


def test_task_detail_is_stable_across_reads(agent_client: TestClient) -> None:
    """浏览器刷新 = 再取一次详情；两次结果必须一致，不能一边读一边改状态。"""
    task_id = create_task(agent_client)["task"]["id"]
    first = agent_client.get(f"/api/v1/tasks/{task_id}")
    second = agent_client.get(f"/api/v1/tasks/{task_id}")
    assert first.status_code == second.status_code == 200
    assert first.json() == second.json()


def test_timeline_supports_after_seq(agent_client: TestClient) -> None:
    task_id = create_task(agent_client)["task"]["id"]
    events = timeline(agent_client, task_id)
    assert len(events) >= 4
    partial = timeline(agent_client, task_id, after_seq=3)
    assert partial[0]["seq"] == 4
    assert [event["seq"] for event in partial] == list(range(4, len(events) + 1))


def test_unknown_task_returns_404(agent_client: TestClient) -> None:
    assert agent_client.get("/api/v1/tasks/task_missing").status_code == 404
    assert agent_client.get("/api/v1/tasks/task_missing/timeline").status_code == 404


def test_list_returns_newest_first(agent_client: TestClient) -> None:
    first = create_task(agent_client, goal="第一个")["task"]["id"]
    second = create_task(agent_client, goal="第二个")["task"]["id"]
    listed = agent_client.get("/api/v1/tasks").json()["tasks"]
    assert [task["id"] for task in listed][:2] == [second, first]
