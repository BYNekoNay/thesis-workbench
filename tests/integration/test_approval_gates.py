"""确认闸门：没有人工授权时，外发正文与写副本必须被拒绝。

这组用例是守卫的"承重"验证——旧测试为了测业务逻辑都补了前置授权，
如果只看它们全绿，是发现不了守卫失效的。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, cast

from fastapi import FastAPI
from fastapi.testclient import TestClient

from model_gateway import MockProvider, ModelGateway
from tests.fixtures.docx_files import build_complex_thesis, build_template_docx
from tests.support import grant_approval

DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def _state(client: TestClient) -> Any:
    return cast(FastAPI, client.app).state


def _prepare(client: TestClient, tmp_path: Path) -> str:
    """上传模板与论文，一路批准到"规则待确认"：IR 与规则包都已生成，
    但**没有任何安全授权**（rule_batch / rewrite_scope / suggestion_review 全是 pending 或不存在）。
    """
    task_id = client.post("/api/v1/tasks", json={"goal": "闸门测试"}).json()["task"]["id"]
    for path, role in (
        (build_template_docx(tmp_path / "template.docx"), "template"),
        (build_complex_thesis(tmp_path / "thesis.docx"), "thesis"),
    ):
        with path.open("rb") as handle:
            uploaded = client.post(
                f"/api/v1/tasks/{task_id}/artifacts",
                files={"file": (path.name, handle, DOCX_MIME)},
                data={"role": role},
            )
        assert uploaded.status_code == 201, uploaded.text

    for expected in ("task_plan", "inspection_review"):
        pending = client.get(f"/api/v1/tasks/{task_id}").json()["pending_confirmation"]
        assert pending["kind"] == expected, pending
        approved = client.post(
            f"/api/v1/tasks/{task_id}/confirmations/{pending['id']}", json={"decision": "approved"}
        )
        assert approved.status_code == 200, approved.text

    # 现在停在 rule_batch（pending），规则包已生成但仍为 draft。
    return task_id


def _use_mock(client: TestClient) -> None:
    state = _state(client)
    state.model_gateway = ModelGateway(
        MockProvider(),
        allow_external=False,
        recorder=state.model_gateway.recorder,
    )


def test_sending_text_requires_rewrite_scope(agent_client: TestClient, tmp_path: Path) -> None:
    """承重：没有发送范围授权时，绝不能把正文发给模型。"""
    task_id = _prepare(agent_client, tmp_path)
    _use_mock(agent_client)

    response = agent_client.post(f"/api/v1/tasks/{task_id}/suggestions", json={})

    assert response.status_code == 409, response.text
    assert response.json()["error"]["code"] == "rewrite_scope_required"


def test_confirming_rules_requires_rule_batch(agent_client: TestClient, tmp_path: Path) -> None:
    """承重：规则包不能不经人确认就被置为 confirmed。"""
    task_id = _prepare(agent_client, tmp_path)

    response = agent_client.post(f"/api/v1/tasks/{task_id}/rules/confirm")

    assert response.status_code == 409, response.text
    assert response.json()["error"]["code"] == "rule_approval_required"
    # 规则包必须仍是 draft：被拒之后不能出现"其实已经确认了"的副作用
    pack = agent_client.get(f"/api/v1/tasks/{task_id}/rules").json()
    assert pack["status"] != "confirmed"


def test_applying_copy_requires_suggestion_review(agent_client: TestClient, tmp_path: Path) -> None:
    """承重：没有审阅授权时，不能写出派生副本。"""
    task_id = _prepare(agent_client, tmp_path)

    response = agent_client.post(f"/api/v1/tasks/{task_id}/suggestions/apply")

    assert response.status_code == 409, response.text
    assert response.json()["error"]["code"] == "suggestion_review_required"


def test_scope_authorization_is_single_use(agent_client: TestClient, tmp_path: Path) -> None:
    """承重：一次发送授权只能支撑一次外发，第二次必须重新授权。"""
    task_id = _prepare(agent_client, tmp_path)
    _use_mock(agent_client)
    grant_approval(agent_client, task_id, "rewrite_scope")

    first = agent_client.post(f"/api/v1/tasks/{task_id}/suggestions", json={})
    assert first.status_code == 201, first.text

    second = agent_client.post(f"/api/v1/tasks/{task_id}/suggestions", json={})
    assert second.status_code == 409, second.text
    assert second.json()["error"]["code"] == "rewrite_scope_required"


def test_rule_confirmation_is_consumed_once(agent_client: TestClient, tmp_path: Path) -> None:
    task_id = _prepare(agent_client, tmp_path)
    grant_approval(agent_client, task_id, "rule_batch")

    first = agent_client.post(f"/api/v1/tasks/{task_id}/rules/confirm")
    assert first.status_code == 200, first.text

    second = agent_client.post(f"/api/v1/tasks/{task_id}/rules/confirm")
    assert second.status_code == 409, second.text
    assert second.json()["error"]["code"] == "rule_approval_required"
