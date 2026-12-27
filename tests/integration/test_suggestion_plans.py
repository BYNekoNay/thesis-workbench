"""润色应用（rewrite ChangeSet）：draft 不能应用、确认后写入派生稿、重复 apply 幂等。

M4-A：旧 /suggestion-plans 端点已下线，全部经 /changesets（kind=rewrite）契约验证。
"""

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
from tests.support import build_app, grant_approval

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


def _create_rewrite(client: TestClient, task_id: str) -> Any:
    return client.post(f"/api/v1/tasks/{task_id}/changesets", json={"kind": "rewrite"})


def _approve_changeset(client: TestClient, task_id: str, changeset_id: str) -> None:
    confirmed = client.post(f"/api/v1/changesets/{changeset_id}/confirm")
    assert confirmed.status_code == 200, confirmed.text
    approved = client.post(
        f"/api/v1/tasks/{task_id}/confirmations/{confirmed.json()['confirmation_id']}",
        json={"decision": "approved"},
    )
    assert approved.status_code == 200, approved.text


def _artifact_count(client: TestClient, task_id: str) -> int:
    return len(client.get(f"/api/v1/tasks/{task_id}").json()["artifacts"])


def test_rewrite_requires_accepted_suggestions(agent_client: TestClient, tmp_path: Path) -> None:
    task_id = _prepare(agent_client, tmp_path)
    _make_suggestion(agent_client, task_id)

    response = _create_rewrite(agent_client, task_id)

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "no_accepted_suggestions"


def test_draft_changeset_cannot_be_applied_in_prod(settings_factory: Any, tmp_path: Path) -> None:
    settings = settings_factory(app_env="prod", api_token="secret-token")
    _, client = build_app(settings)
    headers = {"Authorization": "Bearer secret-token"}
    client.headers.update(headers)
    with client:
        task_id = client.post("/api/v1/tasks", json={"goal": "润色并导出"}, headers=headers).json()[
            "task"
        ]["id"]
        path = build_complex_thesis(tmp_path / "thesis.docx")
        with path.open("rb") as handle:
            uploaded = client.post(
                f"/api/v1/tasks/{task_id}/artifacts",
                files={"file": (path.name, handle, DOCX_MIME)},
                data={"role": "thesis"},
                headers=headers,
            )
        assert uploaded.status_code == 201, uploaded.text
        pending = client.get(f"/api/v1/tasks/{task_id}", headers=headers).json()[
            "pending_confirmation"
        ]
        client.post(
            f"/api/v1/tasks/{task_id}/confirmations/{pending['id']}",
            json={"decision": "approved"},
            headers=headers,
        )
        grant_approval(client, task_id, "rewrite_scope")
        grant_approval(client, task_id, "suggestion_review")
        suggestion, _target, _suggested = _make_suggestion(client, task_id)
        _accept(client, suggestion["id"])

        created = _create_rewrite(client, task_id)
        assert created.status_code == 201, created.text
        changeset = created.json()
        assert changeset["status"] == "draft"
        assert changeset["source_refs"]["suggestion_ids"] == [suggestion["id"]]
        assert len(changeset["items"]) == 1
        before = _artifact_count(client, task_id)

        refused = client.post(f"/api/v1/changesets/{changeset['id']}/apply", headers=headers)
        assert refused.status_code == 409
        assert refused.json()["error"]["code"] == "changeset_review_required"
        assert _artifact_count(client, task_id) == before


def test_confirmed_changeset_applies_and_is_idempotent(
    agent_client: TestClient, tmp_path: Path
) -> None:
    task_id = _prepare(agent_client, tmp_path)
    suggestion, target, suggested = _make_suggestion(agent_client, task_id)
    _accept(agent_client, suggestion["id"])

    changeset = _create_rewrite(agent_client, task_id).json()
    confirmed = agent_client.post(f"/api/v1/changesets/{changeset['id']}/confirm")
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["changeset"]["status"] == "pending_review"
    _approve_changeset(agent_client, task_id, changeset["id"])

    applied = agent_client.post(f"/api/v1/changesets/{changeset['id']}/apply")
    assert applied.status_code == 200, applied.text
    body = applied.json()
    assert body["changeset"]["status"] == "applied"
    assert body["changeset"]["applied_artifact_id"] == body["artifact"]["id"]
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

    again = agent_client.post(f"/api/v1/changesets/{changeset['id']}/apply")
    assert again.status_code == 200
    assert again.json()["reused"] is True
    assert again.json()["artifact"]["id"] == body["artifact"]["id"]

    export = agent_client.get(f"/api/v1/tasks/{task_id}/audit-export").json()
    assert export["suggestion_plans"][0]["status"] == "applied"
    assert export["summary"]["suggestion_plans"] == {"total": 1, "applied": 1}
    assert export["rewrite_applications"][0]["suggestion_ids"] == [suggestion["id"]]


def test_changeset_creation_rechecks_protected_tokens(
    agent_client: TestClient, tmp_path: Path
) -> None:
    task_id = _prepare(agent_client, tmp_path)
    suggestion, _target, _suggested = _make_suggestion(agent_client, task_id)
    _accept(agent_client, suggestion["id"])

    with _state(agent_client).session_factory() as session:
        row = TaskStore(session).get_suggestion(suggestion["id"])
        row.suggested = "系统结构清晰，前人研究已经证明。"
        session.commit()

    response = _create_rewrite(agent_client, task_id)

    assert response.status_code == 409
    error = response.json()["error"]
    assert error["code"] == "no_applicable_suggestions"
    assert error["details"]["skipped"][0]["reason"] == "protected_token_violation"
