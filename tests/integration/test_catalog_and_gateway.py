"""目录接口、模型审计与错误映射。

证明三件事：
1. 工具与网关状态对界面是可见的（且不含凭据）；
2. 0.1 的演示流程**不产生任何模型调用**（KTD-005：无需模型的任务不得调用模型）；
3. 模型调用的审计落库只留哈希与长度，不含正文。
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, cast

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.config import Settings
from app.models.agent import ModelCallRow
from app.persistence.model_calls import model_calls_for_task
from model_gateway import (
    Message,
    ModelInvalidOutput,
    ModelRequest,
    ModelUnavailable,
)
from tests.support import build_app


def _state(client: TestClient) -> Any:
    """TestClient.app 的类型是 ASGIApp；测试里需要 FastAPI 的 state。"""
    return cast(FastAPI, client.app).state


def _create(client: TestClient) -> dict:
    response = client.post("/api/v1/tasks", json={"goal": "按学校模板检查论文格式"})
    assert response.status_code == 201, response.text
    return response.json()


def _approve(client: TestClient, body: dict) -> dict:
    assert body["pending_confirmation"] is not None
    response = client.post(
        f"/api/v1/tasks/{body['task']['id']}/confirmations/{body['pending_confirmation']['id']}",
        json={"decision": "approved"},
    )
    assert response.status_code == 200, response.text
    return response.json()


def _finish(client: TestClient, body: dict) -> dict:
    while body["pending_confirmation"] is not None:
        body = _approve(client, body)
    return body


# ------------------------------------------------------------------ 目录


def test_tools_catalog_lists_mock_inspect(agent_client: TestClient) -> None:
    response = agent_client.get("/api/v1/tools")
    assert response.status_code == 200

    tools = {tool["name"]: tool for tool in response.json()["tools"]}
    assert "mock.inspect_document" in tools

    spec = tools["mock.inspect_document"]
    assert spec["requires_confirmation"] is True
    assert spec["metadata"]["mock"] is True
    assert spec["metadata"]["reads_document"] is False
    assert spec["input_schema"]["type"] == "object"
    assert spec["description"]


def test_model_info_defaults_to_offline_mock(agent_client: TestClient) -> None:
    body = agent_client.get("/api/v1/model/info").json()

    assert body["provider"] == "mock"
    assert body["external"] is False
    assert body["allow_external"] is False
    assert body["configured"] is True
    assert body["fallback"] is None
    assert body["max_attempts"] >= 1
    assert "api_key" not in body
    assert "sk-" not in str(body)


def test_model_info_reflects_external_configuration(
    settings_factory: Callable[..., Settings],
) -> None:
    settings = settings_factory(
        model_provider="openai_compatible",
        model_base_url="https://example.invalid/v1",
        model_name="demo-model",
        model_allow_external=True,
    )
    _, client = build_app(settings)
    with client:
        body = client.get("/api/v1/model/info").json()

    assert body["provider"] == "openai_compatible"
    assert body["external"] is True
    assert body["allow_external"] is True, "显式配置 model_allow_external=true 才授权外部发送"
    assert body["configured"] is False, "没有 Key 时必须如实显示未配置"
    assert body["fallback"] == "mock"
    assert body["model"] == "demo-model"


# ------------------------------------------------------------------ 审计


def test_demo_flow_makes_no_model_calls(agent_client: TestClient) -> None:
    created = _create(agent_client)
    task_id = created["task"]["id"]
    _finish(agent_client, created)

    with _state(agent_client).session_factory() as session:
        assert model_calls_for_task(session, task_id) == []


def test_model_call_is_persisted_without_content(agent_client: TestClient) -> None:
    task_id = _create(agent_client)["task"]["id"]
    secret = "机密论文正文-ABC"

    gateway = _state(agent_client).model_gateway
    response = gateway.complete(
        ModelRequest(
            messages=[Message(role="user", content=secret)],
            purpose="integration-test",
            prompt_template="test/v1",
        ),
        task_id=task_id,
    )
    assert response.provider == "mock"
    assert response.degraded is False

    with _state(agent_client).session_factory() as session:
        rows = model_calls_for_task(session, task_id)

    assert len(rows) == 1
    row = rows[0]
    assert row.provider == "mock"
    assert row.purpose == "integration-test"
    assert row.status == "succeeded"
    assert row.attempts == 1
    assert row.prompt_chars == len(secret)
    assert row.response_sha256 is not None
    assert row.cost_usd == 0.0
    assert row.destination == "local://mock"
    assert secret not in repr(row.__dict__)


def test_external_gateway_without_key_refuses_before_network(
    settings_factory: Callable[..., Settings],
) -> None:
    settings = settings_factory(
        model_provider="openai_compatible",
        model_base_url="https://example.invalid/v1",
        model_name="demo-model",
        model_allow_external=True,
    )
    app, client = build_app(settings)
    with client:
        gateway = app.state.model_gateway
        try:
            gateway.complete(ModelRequest(messages=[Message(role="user", content="正文")]))
        except ModelUnavailable as exc:
            assert exc.code == "model_unavailable"
            assert "TSW_MODEL_API_KEY" in str(exc)
        else:  # pragma: no cover - 失败才能证明行为
            raise AssertionError("缺少 Key 时必须拒绝调用")

        with app.state.session_factory() as session:
            rows = list(session.execute(select(ModelCallRow)).scalars())
        assert rows, "被拒绝的调用也要留审计记录"
        assert rows[-1].status == "failed"


# ------------------------------------------------------------- 错误映射


def test_model_errors_map_to_http_status(settings_factory: Callable[..., Settings]) -> None:
    app, client = build_app(settings_factory())

    @app.get("/__test/model-error")
    def _raise_model_error() -> None:
        raise ModelInvalidOutput("模型输出了非法 JSON")

    with client:
        response = client.get("/__test/model-error")

    assert response.status_code == 502
    body = response.json()
    assert body["error"]["code"] == "model_invalid_output"
    assert "非法 JSON" in body["error"]["message"]


# ------------------------------------------------------------- 工具事件


def test_tool_event_carries_result_metadata(agent_client: TestClient) -> None:
    created = _create(agent_client)
    task_id = created["task"]["id"]
    _approve(agent_client, created)

    events = agent_client.get(f"/api/v1/tasks/{task_id}/timeline").json()["events"]
    tool_events = [event for event in events if event["type"] == "tool.called"]
    assert len(tool_events) == 1

    payload = tool_events[0]["payload"]
    assert payload["tool"] == "mock.inspect_document"
    assert payload["status"] == "needs_review"
    assert payload["needs_confirmation"] is True
    assert payload["confidence"] is None
    assert payload["evidence_count"] == 1
    assert payload["mock"] is True
