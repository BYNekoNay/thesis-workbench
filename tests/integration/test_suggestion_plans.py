"""润色应用计划：draft 不能应用、确认后写入派生稿、重复 apply 幂等。"""

from __future__ import annotations

from pathlib import Path
from typing import Any, cast

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.persistence.store import TaskStore
from document_ir import DocumentIR
from docx_engine import parse_docx
from model_gateway import MockProvider, ModelGateway
from rule_engine.rewrite import ParagraphSlice, select_paragraphs
from tests.fixtures.docx_files import build_complex_thesis
from tests.support import grant_approval

DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def _state(client: TestClient) -> Any:
    return cast(FastAPI, client.app).state


def _prepare(client: TestClient, tmp_path: Path) -> str:
    task_id = client.post("/api/v1/tasks", json={"goal": "润色并导出"}).json()["task"]["id"]
    path = build_complex_thesis(tmp_path / "thesis.docx")
    with path.open("rb") as handle:
        uploaded = client.post(
            f"/api/v1/tasks/{task_id}/artifacts",
            files={"file": (path.name, handle, DOCX_MIME)},
            data={"role": "thesis"},
        )
    assert uploaded.status_code == 201, uploaded.text
    plan = client.get(f"/api/v1/tasks/{task_id}").json()["pending_confirmation"]
    approved = client.post(
        f"/api/v1/tasks/{task_id}/confirmations/{plan['id']}",
        json={"decision": "approved"},
    )
    assert approved.status_code == 200, approved.text
    # 这些用例测的是"计划"的生命周期，前置授权按人已批准处理。
    grant_approval(client, task_id, "rewrite_scope")
    grant_approval(client, task_id, "suggestion_review")
    return task_id


def _slices(client: TestClient, task_id: str) -> list[ParagraphSlice]:
    with _state(client).session_factory() as session:
        ir_row = next(
            item
            for item in TaskStore(session).artifacts(task_id)
            if item.kind == "document_ir" and item.name.endswith(".ir.json")
        )
        ir = DocumentIR.from_dict(ir_row.content)
    return select_paragraphs(ir, max_paragraphs=10)


def _make_suggestion(
    client: TestClient, task_id: str
) -> tuple[dict[str, Any], ParagraphSlice, str]:
    target = _slices(client, task_id)[0]
    suggested = target.text + "（计划测试）"
    state = _state(client)
    state.model_gateway = ModelGateway(
        MockProvider(
            payload={
                "suggestions": [
                    {
                        "paragraph_id": target.id,
                        "suggested": suggested,
                        "reason": "测试",
                        "risk": "low",
                    }
                ]
            }
        ),
        allow_external=False,
        recorder=state.model_gateway.recorder,
        max_attempts=1,
    )
    response = client.post(f"/api/v1/tasks/{task_id}/suggestions", json={})
    assert response.status_code == 201, response.text
    return response.json()["suggestions"][0], target, suggested


def _accept(client: TestClient, suggestion_id: str) -> None:
    response = client.post(
        f"/api/v1/suggestions/{suggestion_id}/decision", json={"decision": "accepted"}
    )
    assert response.status_code == 200, response.text


def _artifact_count(client: TestClient, task_id: str) -> int:
    return len(client.get(f"/api/v1/tasks/{task_id}").json()["artifacts"])


def test_plan_requires_accepted_suggestions(agent_client: TestClient, tmp_path: Path) -> None:
    task_id = _prepare(agent_client, tmp_path)
    _make_suggestion(agent_client, task_id)

    response = agent_client.post(f"/api/v1/tasks/{task_id}/suggestion-plans")

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "no_accepted_suggestions"


def test_draft_plan_cannot_be_applied(agent_client: TestClient, tmp_path: Path) -> None:
    task_id = _prepare(agent_client, tmp_path)
    suggestion, _target, _suggested = _make_suggestion(agent_client, task_id)
    _accept(agent_client, suggestion["id"])

    created = agent_client.post(f"/api/v1/tasks/{task_id}/suggestion-plans")
    assert created.status_code == 201, created.text
    plan = created.json()
    assert plan["status"] == "draft"
    assert plan["suggestion_ids"] == [suggestion["id"]]
    assert len(plan["operations"]) == 1
    before = _artifact_count(agent_client, task_id)

    refused = agent_client.post(f"/api/v1/suggestion-plans/{plan['id']}/apply")
    assert refused.status_code == 409
    assert refused.json()["error"]["code"] == "plan_not_confirmed"
    assert _artifact_count(agent_client, task_id) == before


def test_confirmed_plan_applies_and_is_idempotent(agent_client: TestClient, tmp_path: Path) -> None:
    task_id = _prepare(agent_client, tmp_path)
    suggestion, target, suggested = _make_suggestion(agent_client, task_id)
    _accept(agent_client, suggestion["id"])

    plan = agent_client.post(f"/api/v1/tasks/{task_id}/suggestion-plans").json()
    confirmed = agent_client.post(f"/api/v1/suggestion-plans/{plan['id']}/confirm")
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["status"] == "confirmed"

    applied = agent_client.post(f"/api/v1/suggestion-plans/{plan['id']}/apply")
    assert applied.status_code == 200, applied.text
    body = applied.json()
    assert body["plan"]["status"] == "applied"
    assert body["plan"]["applied_artifact_id"] == body["artifact"]["id"]
    assert body["artifact"]["kind"] == "rewritten_docx"
    assert body["artifact"]["origin"] == "derived"
    assert body["changes"][0]["new"] == suggested
    assert body["reused"] is False

    download = agent_client.get(f"/api/v1/artifacts/{body['artifact']['id']}/download")
    assert download.status_code == 200
    path = tmp_path / "result.docx"
    path.write_bytes(download.content)
    derived = parse_docx(
        path, filename="result.docx", sha256="b" * 64, size_bytes=path.stat().st_size
    )
    node = next(item for item in derived.nodes if item.locator.uri == target.locator)
    assert node.text == suggested

    again = agent_client.post(f"/api/v1/suggestion-plans/{plan['id']}/apply")
    assert again.status_code == 200
    assert again.json()["reused"] is True
    assert again.json()["artifact"]["id"] == body["artifact"]["id"]

    export = agent_client.get(f"/api/v1/tasks/{task_id}/audit-export").json()
    assert export["suggestion_plans"][0]["status"] == "applied"
    assert export["summary"]["suggestion_plans"] == {"total": 1, "applied": 1}
    assert export["rewrite_applications"][0]["suggestion_ids"] == [suggestion["id"]]


def test_plan_creation_rechecks_protected_tokens(agent_client: TestClient, tmp_path: Path) -> None:
    task_id = _prepare(agent_client, tmp_path)
    suggestion, _target, _suggested = _make_suggestion(agent_client, task_id)
    _accept(agent_client, suggestion["id"])

    with _state(agent_client).session_factory() as session:
        row = TaskStore(session).get_suggestion(suggestion["id"])
        row.suggested = "系统结构清晰，前人研究已经证明。"
        session.commit()

    response = agent_client.post(f"/api/v1/tasks/{task_id}/suggestion-plans")

    assert response.status_code == 409
    error = response.json()["error"]
    assert error["code"] == "no_applicable_suggestions"
    assert error["details"]["skipped"][0]["reason"] == "protected_token_violation"
