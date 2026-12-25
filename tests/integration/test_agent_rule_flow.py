"""对话里的规则链路：提取模板规则 → 用户授权 → 确认规则包 → 格式审计。

这条链路此前只能在工作台的步骤流里走通，对话式 Agent 遇到 no_rule_pack
只能让用户去别处操作；这里验证它已经能在对话内闭环。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, cast

from fastapi import FastAPI
from fastapi.testclient import TestClient

from model_gateway import MockProvider, ModelGateway
from model_gateway.types import ToolCall
from tests.fixtures.docx_files import build_bad_thesis, build_template_docx

DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def _state(client: TestClient) -> Any:
    return cast(FastAPI, client.app).state


def _script(client: TestClient, script: list[list[ToolCall]]) -> None:
    _state(client).model_gateway = ModelGateway(
        MockProvider(tool_call_script=script),
        allow_external=False,
        recorder=_state(client).model_gateway.recorder,
    )


def _upload(client: TestClient, task_id: str, path: Path, role: str) -> dict[str, Any]:
    with path.open("rb") as handle:
        response = client.post(
            f"/api/v1/tasks/{task_id}/artifacts",
            files={"file": (path.name, handle, DOCX_MIME)},
            data={"role": role},
        )
    assert response.status_code == 201, response.text
    return response.json()


def _send(client: TestClient, task_id: str, content: str) -> dict[str, Any]:
    response = client.post(f"/api/v1/tasks/{task_id}/messages", json={"content": content})
    assert response.status_code == 200, response.text
    return response.json()


def _approve_and_resume(client: TestClient, task_id: str, body: dict[str, Any]) -> dict[str, Any]:
    confirmation_id = body["pending_confirmation_id"]
    assert confirmation_id, body
    approved = client.post(
        f"/api/v1/tasks/{task_id}/confirmations/{confirmation_id}",
        json={"decision": "approved"},
    )
    assert approved.status_code == 200, approved.text
    resumed = client.post(
        f"/api/v1/tasks/{task_id}/messages/{body['reply']['id']}/resume",
        json={"confirmation_id": confirmation_id},
    )
    assert resumed.status_code == 200, resumed.text
    return resumed.json()


def test_chat_can_extract_and_confirm_rules_then_audit(
    agent_client: TestClient, tmp_path: Path
) -> None:
    task_id = agent_client.post("/api/v1/tasks", json={"goal": "规则链路"}).json()["task"]["id"]
    _upload(agent_client, task_id, build_template_docx(tmp_path / "template.docx"), "template")
    _upload(agent_client, task_id, build_bad_thesis(tmp_path / "thesis.docx"), "thesis")

    # 1. 提取规则：写类工具必须停下来等授权，执行前不能有规则包。
    _script(
        agent_client,
        [[ToolCall(id="c1", name="extract_rules_from_template", arguments={})]],
    )
    body = _send(agent_client, task_id, "用我的模板提取格式规则")
    assert body["stopped_reason"] == "needs_confirmation"
    assert body["pending_tool"] == "extract_rules_from_template"
    assert agent_client.get(f"/api/v1/tasks/{task_id}/rules").status_code == 404

    # 2. 批准后工具执行，规则包落成 draft（草稿不参与审计）。
    _approve_and_resume(agent_client, task_id, body)
    pack = agent_client.get(f"/api/v1/tasks/{task_id}/rules").json()
    assert pack["status"] == "draft"
    assert pack["rules"], "模板应能提取出候选规则"

    # 3. 确认规则包：同样要先授权；授权卡里能看见要确认的条目。
    _script(agent_client, [[ToolCall(id="c2", name="confirm_rules", arguments={})]])
    body = _send(agent_client, task_id, "确认这些规则")
    assert body["stopped_reason"] == "needs_confirmation"
    detail = agent_client.get(f"/api/v1/tasks/{task_id}").json()
    pending = next(
        item for item in detail["confirmations"] if item["id"] == body["pending_confirmation_id"]
    )
    labels = [item["label"] for item in pending["items"]]
    assert "page.margins.top_mm" in labels, "授权卡应列出规则条目，而不是只写工具名"

    _approve_and_resume(agent_client, task_id, body)
    assert agent_client.get(f"/api/v1/tasks/{task_id}/rules").json()["status"] == "confirmed"

    # 4. 规则确认后，格式审计才真正可跑。
    _script(agent_client, [[ToolCall(id="c3", name="list_format_findings", arguments={})]])
    body = _send(agent_client, task_id, "现在能审计了吗")
    trace = body["reply"]["tool_traces"][0]
    assert trace["name"] == "list_format_findings"
    assert trace["status"] == "ok", trace


def test_chat_uses_standard_format_when_no_template(
    agent_client: TestClient, tmp_path: Path
) -> None:
    """没有学校模板时，用户说"按标准格式来"就能直接拿到审计结论。"""
    task_id = agent_client.post("/api/v1/tasks", json={"goal": "标准格式"}).json()["task"]["id"]
    _upload(agent_client, task_id, build_bad_thesis(tmp_path / "thesis.docx"), "thesis")

    _script(agent_client, [[ToolCall(id="c1", name="use_standard_rules", arguments={})]])
    body = _send(agent_client, task_id, "没有模板，就按标准格式检查吧")
    assert body["stopped_reason"] == "needs_confirmation"
    assert body["pending_tool"] == "use_standard_rules"

    detail = agent_client.get(f"/api/v1/tasks/{task_id}").json()
    pending = next(
        item for item in detail["confirmations"] if item["id"] == body["pending_confirmation_id"]
    )
    labels = [item["label"] for item in pending["items"]]
    assert "page.size" in labels, "授权卡应列出即将生效的标准取值"

    _approve_and_resume(agent_client, task_id, body)
    pack = agent_client.get(f"/api/v1/tasks/{task_id}/rules").json()
    assert pack["status"] == "confirmed"
    assert {rule["status"] for rule in pack["rules"]} == {"confirmed"}
    assert pack["rules"][0]["source"]["kind"] == "user", "标准格式是用户授权的，不冒充模板/原文"

    _script(agent_client, [[ToolCall(id="c2", name="list_format_findings", arguments={})]])
    body = _send(agent_client, task_id, "现在有什么格式问题")
    trace = body["reply"]["tool_traces"][0]
    assert trace["status"] == "ok", trace
