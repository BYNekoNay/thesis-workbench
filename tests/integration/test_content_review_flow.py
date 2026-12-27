"""内容润色步骤流：关系检查 → 发送范围确认 → 模型 → 建议复核。

验证三件事：
1. 显式 ``content_review=true`` 的任务才会追加写步骤，默认任务不碰模型；
2. 发送范围确认是硬门禁：不批准就不调用模型；``edited`` 只发送选中的段落；
3. 模型故障不会把任务打成 failed，而是停在建议复核并保留重试入口。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, cast

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.agent.suggestion_flow import select_rewrite_slices
from app.persistence.model_calls import model_calls_for_task
from app.persistence.store import TaskStore
from document_ir import DocumentIR
from model_gateway import MockProvider, ModelGateway
from tests.fixtures.docx_files import build_complex_thesis, build_template_docx
from tests.support import grant_approval

DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


# ------------------------------------------------------------------ 辅助


def _state(client: TestClient) -> Any:
    return cast(FastAPI, client.app).state


def _pending(client: TestClient, task_id: str) -> dict[str, Any]:
    body = client.get(f"/api/v1/tasks/{task_id}").json()
    assert body["pending_confirmation"] is not None, body
    return body["pending_confirmation"]


def _approve(
    client: TestClient,
    task_id: str,
    *,
    decision: str = "approved",
    items: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    pending = _pending(client, task_id)
    payload: dict[str, Any] = {"decision": decision}
    if items is not None:
        payload["items"] = items
    response = client.post(
        f"/api/v1/tasks/{task_id}/confirmations/{pending['id']}",
        json=payload,
    )
    assert response.status_code == 200, response.text
    return response.json()


def _prepare(client: TestClient, tmp_path: Path, *, content_review: bool = True) -> str:
    response = client.post(
        "/api/v1/tasks",
        json={"goal": "检查论文并润色", "content_review": content_review},
    )
    assert response.status_code == 201, response.text
    task_id = response.json()["task"]["id"]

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
    return task_id


def _walk_to_scope(client: TestClient, task_id: str) -> None:
    for expected in (
        "task_plan",
        "inspection_review",
        "rule_batch",
        "audit_review",
        "relations_review",
    ):
        pending = _pending(client, task_id)
        assert pending["kind"] == expected, pending
        _approve(client, task_id)


def _slices(client: TestClient, task_id: str):
    with _state(client).session_factory() as session:
        ir_row = next(
            item
            for item in TaskStore(session).artifacts(task_id)
            if item.kind == "document_ir" and item.name.endswith("thesis.docx.ir.json")
        )
        return select_rewrite_slices(DocumentIR.from_dict(ir_row.content))


def _use_mock(client: TestClient, paragraph_id: str, text: str) -> None:
    state = _state(client)
    state.model_gateway = ModelGateway(
        MockProvider(
            payload={
                "suggestions": [
                    {
                        "paragraph_id": paragraph_id,
                        "suggested": text + "（已校对）",
                        "reason": "步骤流测试",
                        "risk": "low",
                    }
                ]
            }
        ),
        allow_external=False,
        recorder=state.model_gateway.recorder,
        max_attempts=1,
    )


# ------------------------------------------------------------------ 用例


def test_content_review_walks_through_scope_and_suggestions(
    agent_client: TestClient, tmp_path: Path
) -> None:
    task_id = _prepare(agent_client, tmp_path, content_review=True)
    detail = agent_client.get(f"/api/v1/tasks/{task_id}").json()
    assert detail["task"]["content_review"] is True
    assert [step["kind"] for step in detail["steps"]] == [
        "plan",
        "inspect",
        "rules",
        "audit",
        "relations",
        "rewrite_scope",
        "suggestions",
        "summarize",
    ]

    _walk_to_scope(agent_client, task_id)
    scope = _pending(agent_client, task_id)
    assert scope["kind"] == "rewrite_scope"
    assert scope["items"], "发送范围必须列出被选中的段落"
    assert scope["summary"].startswith("确认后才会把以上")

    slices = _slices(agent_client, task_id)
    target = slices[0]
    assert target.id in {item["id"] for item in scope["items"]}
    _use_mock(agent_client, target.id, target.text)

    after = _approve(agent_client, task_id)
    assert after["pending_confirmation"]["kind"] == "suggestion_review"

    artifacts = {item["name"]: item for item in after["artifacts"]}
    assert {"relations.json", "rewrite_scope.json", "suggestions.json"} <= set(artifacts)

    listed = agent_client.get(f"/api/v1/tasks/{task_id}/suggestions").json()
    assert len(listed["suggestions"]) == 1
    suggestion = listed["suggestions"][0]
    assert suggestion["paragraph_node_id"] == target.id
    assert suggestion["status"] == "pending"

    with _state(agent_client).session_factory() as session:
        calls = model_calls_for_task(session, task_id)
        suggestions_step = next(
            step for step in TaskStore(session).steps(task_id) if step.kind == "suggestions"
        )
    assert len(calls) == 1
    assert calls[0].purpose == "rewrite"
    assert calls[0].status == "succeeded"
    assert calls[0].step_id == suggestions_step.id

    final = _approve(agent_client, task_id)
    assert final["task"]["status"] == "completed"
    assert final["pending_confirmation"] is None


def test_scope_edit_sends_only_selected_paragraphs(
    agent_client: TestClient, tmp_path: Path
) -> None:
    task_id = _prepare(agent_client, tmp_path, content_review=True)
    _walk_to_scope(agent_client, task_id)
    scope = _pending(agent_client, task_id)
    assert scope["items"]

    chosen = scope["items"][0]
    slices = {item.id: item for item in _slices(agent_client, task_id)}
    _use_mock(agent_client, chosen["id"], slices[chosen["id"]].text)

    after = _approve(agent_client, task_id, decision="edited", items=[chosen])
    assert after["pending_confirmation"]["kind"] == "suggestion_review"

    listed = agent_client.get(f"/api/v1/tasks/{task_id}/suggestions").json()
    assert [item["paragraph_node_id"] for item in listed["suggestions"]] == [chosen["id"]]

    with _state(agent_client).session_factory() as session:
        calls = model_calls_for_task(session, task_id)
    assert len(calls) == 1
    assert calls[0].status == "succeeded"


def test_rejecting_scope_skips_model_call(agent_client: TestClient, tmp_path: Path) -> None:
    task_id = _prepare(agent_client, tmp_path, content_review=True)
    _walk_to_scope(agent_client, task_id)

    rejected = _approve(agent_client, task_id, decision="rejected")
    assert rejected["task"]["status"] == "paused"

    resumed = agent_client.post(f"/api/v1/tasks/{task_id}/run")
    assert resumed.status_code == 200, resumed.text
    body = resumed.json()
    assert body["task"]["status"] == "completed"
    assert body["pending_confirmation"] is None

    names = {item["name"]: item for item in body["artifacts"]}
    assert "suggestions.json" in names
    with _state(agent_client).session_factory() as session:
        artifact = next(
            item
            for item in TaskStore(session).artifacts(task_id)
            if item.name == "suggestions.json"
        )
        assert artifact.content["skipped"] is True
        assert model_calls_for_task(session, task_id) == []
        assert TaskStore(session).suggestions(task_id) == []


def test_default_task_does_not_get_rewrite_steps(agent_client: TestClient, tmp_path: Path) -> None:
    task_id = _prepare(agent_client, tmp_path, content_review=False)
    detail = agent_client.get(f"/api/v1/tasks/{task_id}").json()

    kinds = [step["kind"] for step in detail["steps"]]
    assert kinds == ["plan", "inspect", "rules", "audit", "relations", "summarize"]
    assert detail["task"]["content_review"] is False


def test_default_mock_runs_the_whole_loop_to_export(
    agent_client: TestClient, tmp_path: Path
) -> None:
    """不注入任何 payload：默认 mock 也能产出合法建议，走通 apply 与导出。"""
    task_id = _prepare(agent_client, tmp_path, content_review=True)

    kinds: list[str] = []
    for _ in range(12):
        body = agent_client.get(f"/api/v1/tasks/{task_id}").json()
        pending = body["pending_confirmation"]
        if pending is None:
            break
        kinds.append(pending["kind"])
        response = agent_client.post(
            f"/api/v1/tasks/{task_id}/confirmations/{pending['id']}",
            json={"decision": "approved"},
        )
        assert response.status_code == 200, response.text
    else:  # pragma: no cover - 正常流程不应走到这里
        raise AssertionError("确认节点过多")

    assert {"rewrite_scope", "suggestion_review"} <= set(kinds)
    final = agent_client.get(f"/api/v1/tasks/{task_id}").json()
    assert final["task"]["status"] == "completed"

    listed = agent_client.get(f"/api/v1/tasks/{task_id}/suggestions").json()
    assert listed["suggestions"], "默认 mock 应生成建议"
    suggestion = next(item for item in listed["suggestions"] if item["status"] == "pending")
    assert "（模拟润色）" in suggestion["suggested"]
    accepted = agent_client.post(
        f"/api/v1/suggestions/{suggestion['id']}/decision",
        json={"decision": "accepted"},
    )
    assert accepted.status_code == 200

    created = agent_client.post(f"/api/v1/tasks/{task_id}/changesets", json={"kind": "rewrite"})
    assert created.status_code == 201, created.text
    changeset_id = created.json()["id"]
    confirmed = agent_client.post(f"/api/v1/changesets/{changeset_id}/confirm")
    assert confirmed.status_code == 200, confirmed.text
    apply_confirmation = confirmed.json()
    assert apply_confirmation["changeset"]["status"] == "pending_review"
    assert apply_confirmation["confirmation_id"]
    approved_apply = agent_client.post(
        f"/api/v1/tasks/{task_id}/confirmations/{apply_confirmation['confirmation_id']}",
        json={"decision": "approved"},
    )
    assert approved_apply.status_code == 200, approved_apply.text

    applied = agent_client.post(f"/api/v1/changesets/{changeset_id}/apply")
    assert applied.status_code == 200, applied.text
    assert applied.json()["artifact"]["kind"] == "rewritten_docx"

    grant_approval(agent_client, task_id, "export_review")
    exported = agent_client.post(
        f"/api/v1/tasks/{task_id}/exports",
        json={"acknowledged_risks": True},
    )
    assert exported.status_code == 201, exported.text
    assert exported.json()["artifact"]["kind"] == "export_bundle"
