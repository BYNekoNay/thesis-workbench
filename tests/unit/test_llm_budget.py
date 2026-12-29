"""M4-B LLM 预算熔断单测：用量聚合、任务级覆盖、全局默认、网关钩子。"""

from __future__ import annotations

from typing import Any, cast

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.models.agent import ModelCallRow, TaskRow
from app.persistence.store import new_id, utcnow
from app.services.llm_budget import check_llm_budget, task_llm_limits, task_llm_usage
from model_gateway import MockProvider, ModelGateway, ModelRequest
from model_gateway.errors import BudgetExceeded


def _state(client: TestClient) -> Any:
    return cast(FastAPI, client.app).state


def _add_call(
    client: TestClient,
    task_id: str,
    *,
    status: str = "succeeded",
    prompt_tokens: int | None = 100,
    completion_tokens: int | None = 50,
) -> None:
    with _state(client).session_factory() as session:
        session.add(
            ModelCallRow(
                id=new_id("mcall"),
                task_id=task_id,
                provider="mock",
                model="mock",
                prompt_template="t",
                purpose="rewrite",
                status=status,
                attempts=1,
                latency_ms=1.0,
                prompt_chars=10,
                response_chars=10,
                prompt_sha256="0" * 64,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                destination="local",
                created_at=utcnow(),
            )
        )
        session.commit()


def _make_task(client: TestClient, **budget: int) -> str:
    with _state(client).session_factory() as session:
        row = TaskRow(
            id=new_id("task"),
            status="created",
            goal="预算测试",
            created_at=utcnow(),
            updated_at=utcnow(),
            **budget,
        )
        session.add(row)
        session.commit()
        return row.id


def test_usage_aggregates_only_successful_calls(agent_client: TestClient) -> None:
    task_id = _make_task(agent_client)
    _add_call(agent_client, task_id, prompt_tokens=100, completion_tokens=50)
    _add_call(agent_client, task_id, status="failed", prompt_tokens=999, completion_tokens=999)
    settings = _state(agent_client).settings
    with _state(agent_client).session_factory() as session:
        used_calls, used_tokens = task_llm_usage(session, task_id)
    assert used_calls == 1
    assert used_tokens == 150
    # 未超限不抛。
    with _state(agent_client).session_factory() as session:
        check_llm_budget(session, task_id, settings)


def test_call_limit_raises_with_details(agent_client: TestClient) -> None:
    task_id = _make_task(agent_client, max_llm_calls=1)
    _add_call(agent_client, task_id)
    settings = _state(agent_client).settings
    with (
        _state(agent_client).session_factory() as session,
        pytest.raises(BudgetExceeded) as exc,
    ):
        check_llm_budget(session, task_id, settings)
    assert exc.value.code == "llm_budget_exceeded"
    assert exc.value.status_code == 409
    assert exc.value.details["used_calls"] == 1
    assert exc.value.details["max_calls"] == 1
    assert exc.value.details["used_tokens"] == 150


def test_token_limit_raises(agent_client: TestClient) -> None:
    task_id = _make_task(agent_client, max_llm_tokens=100)
    _add_call(agent_client, task_id, prompt_tokens=80, completion_tokens=40)
    settings = _state(agent_client).settings
    with (
        _state(agent_client).session_factory() as session,
        pytest.raises(BudgetExceeded) as exc,
    ):
        check_llm_budget(session, task_id, settings)
    assert exc.value.details["used_tokens"] == 120
    assert exc.value.details["max_tokens"] == 100


def test_global_default_fallback(agent_client: TestClient) -> None:
    task_id = _make_task(agent_client)  # 无任务级预算
    settings = _state(agent_client).settings
    with _state(agent_client).session_factory() as session:
        max_calls, max_tokens = task_llm_limits(session, task_id, settings)
    assert max_calls == settings.default_max_llm_calls == 30
    assert max_tokens == settings.default_max_llm_tokens == 240000


def test_gateway_budget_guard_blocks_before_send(agent_client: TestClient) -> None:
    task_id = _make_task(agent_client, max_llm_calls=1)
    _add_call(agent_client, task_id)
    settings = _state(agent_client).settings
    from app.services.llm_budget import make_budget_guard

    gateway = ModelGateway(
        MockProvider(),
        allow_external=False,
        budget_guard=make_budget_guard(_state(agent_client).session_factory, settings),
    )
    with pytest.raises(BudgetExceeded):
        gateway.complete(ModelRequest(messages=[], purpose="rewrite"), task_id=task_id)


def test_gateway_without_task_id_skips_guard(agent_client: TestClient) -> None:
    settings = _state(agent_client).settings
    from app.services.llm_budget import make_budget_guard

    gateway = ModelGateway(
        MockProvider(),
        allow_external=False,
        budget_guard=make_budget_guard(_state(agent_client).session_factory, settings),
    )
    # 无 task_id 不触发预算校验。
    response = gateway.complete(ModelRequest(messages=[], purpose="rewrite"))
    assert response.provider == "mock"
