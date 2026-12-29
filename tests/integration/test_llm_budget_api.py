"""M4-B LLM 预算熔断集成测试：经 suggestions 端点端到端触发 409 llm_budget_exceeded。"""

from __future__ import annotations

from pathlib import Path
from typing import Any, cast

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.models.agent import ModelCallRow
from app.persistence.store import new_id, utcnow
from tests.fixtures.docx_files import build_complex_thesis
from tests.support import grant_approval

DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def _state(client: TestClient) -> Any:
    return cast(FastAPI, client.app).state


def test_suggestions_blocked_by_task_budget(agent_client: TestClient, tmp_path: Path) -> None:
    created = agent_client.post("/api/v1/tasks", json={"goal": "预算熔断", "max_llm_calls": 1})
    assert created.status_code == 201, created.text
    task_id = created.json()["task"]["id"]
    assert created.json()["task"]["max_llm_calls"] == 1

    path = build_complex_thesis(tmp_path / "complex.docx")
    with path.open("rb") as handle:
        uploaded = agent_client.post(
            f"/api/v1/tasks/{task_id}/artifacts",
            files={"file": (path.name, handle, DOCX_MIME)},
            data={"role": "thesis"},
        )
    assert uploaded.status_code == 201, uploaded.text

    # 预置一次已成功的模型调用，使任务用量达到上限 1。
    with _state(agent_client).session_factory() as session:
        session.add(
            ModelCallRow(
                id=new_id("mcall"),
                task_id=task_id,
                provider="mock",
                model="mock",
                prompt_template="rewrite/paragraphs/v1",
                purpose="rewrite",
                status="succeeded",
                attempts=1,
                latency_ms=1.0,
                prompt_chars=10,
                response_chars=10,
                prompt_sha256="0" * 64,
                prompt_tokens=100,
                completion_tokens=50,
                destination="local",
                created_at=utcnow(),
            )
        )
        session.commit()

    grant_approval(agent_client, task_id, "rewrite_scope")
    blocked = agent_client.post(f"/api/v1/tasks/{task_id}/suggestions", json={})
    assert blocked.status_code == 409, blocked.text
    error = blocked.json()["error"]
    assert error["code"] == "llm_budget_exceeded"
    assert error["details"]["used_calls"] == 1
    assert error["details"]["max_calls"] == 1
    assert error["details"]["used_tokens"] == 150
    assert error["details"]["max_tokens"] == 240000
