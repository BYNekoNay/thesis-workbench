"""已接受润色建议 → 派生 DOCX：只写副本、幂等、拒绝不生效。"""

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


# ------------------------------------------------------------------ 辅助


def _state(client: TestClient) -> Any:
    return cast(FastAPI, client.app).state


def _upload_and_parse(client: TestClient, path: Path) -> str:
    task_id = client.post("/api/v1/tasks", json={"goal": "润色并导出副本"}).json()["task"]["id"]
    with path.open("rb") as handle:
        uploaded = client.post(
            f"/api/v1/tasks/{task_id}/artifacts",
            files={"file": (path.name, handle, DOCX_MIME)},
            data={"role": "thesis"},
        )
    assert uploaded.status_code == 201, uploaded.text

    plan = client.get(f"/api/v1/tasks/{task_id}").json()["pending_confirmation"]
    assert plan is not None
    approved = client.post(
        f"/api/v1/tasks/{task_id}/confirmations/{plan['id']}",
        json={"decision": "approved"},
    )
    assert approved.status_code == 200, approved.text
    # 这些用例测的是"应用建议"的业务逻辑，前置授权按人已批准处理。
    grant_approval(client, task_id, "rewrite_scope")
    return task_id


def _create_rewrite(client: TestClient, task_id: str) -> Any:
    return client.post(f"/api/v1/tasks/{task_id}/changesets", json={"kind": "rewrite"})


def _authorize_apply(client: TestClient, task_id: str) -> str:
    """新契约：创建 rewrite ChangeSet → confirm → 批准 changeset_review，返回 changeset_id。"""
    created = _create_rewrite(client, task_id)
    assert created.status_code == 201, created.text
    changeset_id = created.json()["id"]
    confirmed = client.post(f"/api/v1/changesets/{changeset_id}/confirm")
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["confirmation_id"]
    approved = client.post(
        f"/api/v1/tasks/{task_id}/confirmations/{confirmed.json()['confirmation_id']}",
        json={"decision": "approved"},
    )
    assert approved.status_code == 200, approved.text
    return changeset_id


def _slices(client: TestClient, task_id: str) -> list[ParagraphSlice]:
    with _state(client).session_factory() as session:
        ir_row = next(
            item
            for item in TaskStore(session).artifacts(task_id)
            if item.kind == "document_ir" and item.name.endswith(".ir.json")
        )
        ir = DocumentIR.from_dict(ir_row.content)
    return select_paragraphs(ir, max_paragraphs=10)


def _use_mock(client: TestClient, items: list[tuple[ParagraphSlice, str]]) -> None:
    state = _state(client)
    state.model_gateway = ModelGateway(
        MockProvider(
            payload={
                "suggestions": [
                    {
                        "paragraph_id": paragraph.id,
                        "suggested": suggested,
                        "reason": "测试用润色",
                        "risk": "low",
                    }
                    for paragraph, suggested in items
                ]
            }
        ),
        allow_external=False,
        recorder=state.model_gateway.recorder,
        max_attempts=1,
    )


def _generate(client: TestClient, task_id: str) -> list[dict[str, Any]]:
    response = client.post(f"/api/v1/tasks/{task_id}/suggestions", json={})
    assert response.status_code == 201, response.text
    return response.json()["suggestions"]


def _decide(client: TestClient, suggestion_id: str, decision: str) -> dict[str, Any]:
    response = client.post(
        f"/api/v1/suggestions/{suggestion_id}/decision", json={"decision": decision}
    )
    assert response.status_code == 200, response.text
    return response.json()


def _thesis_sha(client: TestClient, task_id: str) -> str:
    detail = client.get(f"/api/v1/tasks/{task_id}").json()
    return next(item["sha256"] for item in detail["artifacts"] if item["role"] == "thesis")


def _artifact_count(client: TestClient, task_id: str) -> int:
    return len(client.get(f"/api/v1/tasks/{task_id}").json()["artifacts"])


def _parse_download(client: TestClient, artifact_id: str, tmp_path: Path):
    response = client.get(f"/api/v1/artifacts/{artifact_id}/download")
    assert response.status_code == 200, response.text
    path = tmp_path / "rewritten.docx"
    path.write_bytes(response.content)
    return parse_docx(
        path, filename="rewritten.docx", sha256="b" * 64, size_bytes=path.stat().st_size
    )


# ------------------------------------------------------------------ 用例


def test_apply_accepted_suggestion_writes_derived_copy(
    agent_client: TestClient, tmp_path: Path
) -> None:
    task_id = _upload_and_parse(agent_client, build_complex_thesis(tmp_path / "thesis.docx"))
    target = _slices(agent_client, task_id)[0]
    suggested = target.text + "（已校对）"
    _use_mock(agent_client, [(target, suggested)])
    suggestion = _generate(agent_client, task_id)[0]
    _decide(agent_client, suggestion["id"], "accepted")
    changeset_id = _authorize_apply(agent_client, task_id)

    thesis_sha = _thesis_sha(agent_client, task_id)
    artifacts_before = _artifact_count(agent_client, task_id)

    response = agent_client.post(f"/api/v1/changesets/{changeset_id}/apply")
    assert response.status_code == 200, response.text
    body = response.json()

    assert body["reused"] is False
    assert body["applied_suggestion_ids"] == [suggestion["id"]]
    assert len(body["changes"]) == 1
    assert body["changes"][0]["locator"] == target.locator
    assert body["changes"][0]["new"] == suggested
    artifact = body["artifact"]
    assert artifact["origin"] == "derived"
    assert artifact["kind"] == "rewritten_docx"
    assert artifact["download_path"]

    assert _thesis_sha(agent_client, task_id) == thesis_sha, "原稿不能被改动"
    assert _artifact_count(agent_client, task_id) == artifacts_before + 1

    derived = _parse_download(agent_client, artifact["id"], tmp_path)
    node = next(item for item in derived.nodes if item.locator.uri == target.locator)
    assert node.text == suggested
    assert node.style == "Normal", "只改文字，不重建段落样式"

    # 同一批建议再次应用：返回同一个 Artifact，不产生递增副本。
    again = agent_client.post(f"/api/v1/changesets/{changeset_id}/apply")
    assert again.status_code == 200
    assert again.json()["reused"] is True
    assert again.json()["artifact"]["id"] == artifact["id"]
    assert _artifact_count(agent_client, task_id) == artifacts_before + 1

    # 审计导出要能追到"哪条建议改了什么"。
    export = agent_client.get(f"/api/v1/tasks/{task_id}/audit-export").json()
    application = export["rewrite_applications"][0]
    assert application["artifact_id"] == artifact["id"]
    assert application["suggestion_ids"] == [suggestion["id"]]
    assert application["changes"][0]["new"] == suggested


def test_only_accepted_suggestions_are_applied(agent_client: TestClient, tmp_path: Path) -> None:
    task_id = _upload_and_parse(agent_client, build_complex_thesis(tmp_path / "thesis.docx"))
    slices = _slices(agent_client, task_id)
    assert len(slices) >= 2, "需要至少两个可润色段落"
    first, second = slices[0], slices[1]
    _use_mock(
        agent_client,
        [(first, first.text + "（甲）"), (second, second.text + "（乙）")],
    )
    suggestions = _generate(agent_client, task_id)
    by_paragraph = {item["paragraph_node_id"]: item for item in suggestions}
    _decide(agent_client, by_paragraph[first.id]["id"], "accepted")
    _decide(agent_client, by_paragraph[second.id]["id"], "rejected")
    changeset_id = _authorize_apply(agent_client, task_id)

    response = agent_client.post(f"/api/v1/changesets/{changeset_id}/apply")
    assert response.status_code == 200, response.text
    body = response.json()

    assert body["applied_suggestion_ids"] == [by_paragraph[first.id]["id"]]
    assert [change["locator"] for change in body["changes"]] == [first.locator]

    derived = _parse_download(agent_client, body["artifact"]["id"], tmp_path)
    nodes = {item.locator.uri: item for item in derived.nodes}
    assert nodes[first.locator].text == first.text + "（甲）"
    assert nodes[second.locator].text == second.text, "被拒绝的建议不能进入派生稿"


def test_apply_without_accepted_suggestions_is_409(
    agent_client: TestClient, tmp_path: Path
) -> None:
    task_id = _upload_and_parse(agent_client, build_complex_thesis(tmp_path / "thesis.docx"))
    target = _slices(agent_client, task_id)[0]
    _use_mock(agent_client, [(target, target.text + "（已校对）")])
    _generate(agent_client, task_id)
    before = _artifact_count(agent_client, task_id)

    response = _create_rewrite(agent_client, task_id)

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "no_accepted_suggestions"
    assert _artifact_count(agent_client, task_id) == before


def test_apply_rechecks_protected_tokens(agent_client: TestClient, tmp_path: Path) -> None:
    task_id = _upload_and_parse(agent_client, build_complex_thesis(tmp_path / "thesis.docx"))
    target = _slices(agent_client, task_id)[0]
    _use_mock(agent_client, [(target, target.text + "（已校对）")])
    suggestion = _generate(agent_client, task_id)[0]
    _decide(agent_client, suggestion["id"], "accepted")

    # 模拟"接受之后建议被篡改"：绕过状态机直接把库里的文本改成丢保护项的内容。
    with _state(agent_client).session_factory() as session:
        row = TaskStore(session).get_suggestion(suggestion["id"])
        row.suggested = "系统结构清晰，前人研究已经证明。"
        session.commit()
    before = _artifact_count(agent_client, task_id)

    response = _create_rewrite(agent_client, task_id)

    assert response.status_code == 409
    error = response.json()["error"]
    assert error["code"] == "no_applicable_suggestions"
    assert error["details"]["skipped"][0]["reason"] == "protected_token_violation"
    assert error["details"]["skipped"][0]["violations"]
    assert _artifact_count(agent_client, task_id) == before
