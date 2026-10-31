"""对话端点：消息落库、增量读取、工具调用留痕、非法输入拒绝。"""

from __future__ import annotations

from typing import Any, cast

from fastapi import FastAPI
from fastapi.testclient import TestClient

from model_gateway.gateway import ModelGateway
from model_gateway.providers.mock import MockProvider
from model_gateway.types import ToolCall


def _state(client: TestClient) -> Any:
    return cast(FastAPI, client.app).state


def _task(client: TestClient) -> str:
    response = client.post("/api/v1/tasks", json={"goal": "对话测试"})
    assert response.status_code == 201, response.text
    return response.json()["task"]["id"]


def _script(client: TestClient, script: list[list[ToolCall]]) -> None:
    _state(client).model_gateway = ModelGateway(
        MockProvider(tool_call_script=script), allow_external=False
    )


def _send(client: TestClient, task_id: str, content: str) -> dict[str, Any]:
    response = client.post(f"/api/v1/tasks/{task_id}/messages", json={"content": content})
    assert response.status_code == 200, response.text
    return response.json()


def test_send_message_persists_both_sides(agent_client: TestClient) -> None:
    task_id = _task(agent_client)

    body = _send(agent_client, task_id, "你好")

    assert body["user_message"]["content"] == "你好"
    assert body["reply"]["role"] == "assistant"
    assert body["reply"]["content"]
    assert body["stopped_reason"] == "answered"

    listed = agent_client.get(f"/api/v1/tasks/{task_id}/messages").json()
    assert [item["role"] for item in listed["messages"]] == ["user", "assistant"]
    assert [item["seq"] for item in listed["messages"]] == [1, 2]


def test_history_can_be_read_incrementally(agent_client: TestClient) -> None:
    task_id = _task(agent_client)
    first = _send(agent_client, task_id, "第一句")
    last_seq = first["reply"]["seq"]

    _send(agent_client, task_id, "第二句")

    tail = agent_client.get(f"/api/v1/tasks/{task_id}/messages?after_seq={last_seq}").json()
    assert [item["content"] for item in tail["messages"] if item["role"] == "user"] == ["第二句"]


def test_blank_message_is_rejected(agent_client: TestClient) -> None:
    task_id = _task(agent_client)

    response = agent_client.post(f"/api/v1/tasks/{task_id}/messages", json={"content": ""})

    assert response.status_code == 422


def test_unknown_task_is_404(agent_client: TestClient) -> None:
    response = agent_client.post("/api/v1/tasks/task_missing/messages", json={"content": "你好"})

    assert response.status_code == 404


def test_tool_calls_are_traced_even_when_the_tool_fails(agent_client: TestClient) -> None:
    """任务还没有论文时工具会报错，但调用本身必须留痕，且整轮不能被它打断。"""
    _script(agent_client, [[ToolCall(id="c1", name="get_document_overview", arguments={})]])
    task_id = _task(agent_client)

    body = _send(agent_client, task_id, "这篇论文结构如何")

    traces = body["reply"]["tool_traces"]
    assert traces is not None and len(traces) == 1
    assert traces[0]["name"] == "get_document_overview"
    assert traces[0]["status"] == "error"
    assert body["stopped_reason"] == "answered", "工具报错不能让整轮对话失败"

    # 留痕要能持久化：重新读一次仍能看到
    listed = agent_client.get(f"/api/v1/tasks/{task_id}/messages").json()
    reply = next(item for item in listed["messages"] if item["role"] == "assistant")
    assert reply["tool_traces"][0]["name"] == "get_document_overview"
