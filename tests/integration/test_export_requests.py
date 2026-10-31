"""导出确认节点：正式 ConfirmationRow、批准后打包、拒绝不产出。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from tests.fixtures.docx_files import build_bad_thesis, build_template_docx

DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def _create(client: TestClient) -> str:
    response = client.post("/api/v1/tasks", json={"goal": "检查并导出论文"})
    assert response.status_code == 201, response.text
    return response.json()["task"]["id"]


def _upload(client: TestClient, task_id: str, path: Path, role: str) -> None:
    with path.open("rb") as handle:
        response = client.post(
            f"/api/v1/tasks/{task_id}/artifacts",
            files={"file": (path.name, handle, DOCX_MIME)},
            data={"role": role},
        )
    assert response.status_code == 201, response.text


def _approve_until_done(client: TestClient, task_id: str) -> dict[str, Any]:
    while True:
        body = client.get(f"/api/v1/tasks/{task_id}").json()
        pending = body["pending_confirmation"]
        if pending is None:
            return body
        assert pending["kind"] != "export_review", "导出确认不能用普通确认接口处理"
        response = client.post(
            f"/api/v1/tasks/{task_id}/confirmations/{pending['id']}",
            json={"decision": "approved"},
        )
        assert response.status_code == 200, response.text


def _prepare_completed(client: TestClient, tmp_path: Path) -> str:
    task_id = _create(client)
    _upload(client, task_id, build_template_docx(tmp_path / "template.docx"), "template")
    _upload(client, task_id, build_bad_thesis(tmp_path / "thesis.docx"), "thesis")
    body = _approve_until_done(client, task_id)
    assert body["task"]["status"] == "completed"
    return task_id


def _artifact_count(client: TestClient, task_id: str) -> int:
    return len(client.get(f"/api/v1/tasks/{task_id}").json()["artifacts"])


def test_export_request_approval_creates_bundle_on_completed_task(
    agent_client: TestClient, tmp_path: Path
) -> None:
    task_id = _prepare_completed(agent_client, tmp_path)
    before = _artifact_count(agent_client, task_id)

    created = agent_client.post(f"/api/v1/tasks/{task_id}/export-requests", json={})
    assert created.status_code == 201, created.text
    request = created.json()
    assert request["kind"] == "export_review"
    assert request["status"] == "pending"
    assert request["include_pdf"] is False
    assert request["preview"]["requires_acknowledgement"] is True
    assert request["preview"]["audit_counts"]["P1"] >= 1

    detail = agent_client.get(f"/api/v1/tasks/{task_id}").json()
    assert detail["task"]["status"] == "completed", "创建导出确认不能改变任务状态"
    assert detail["pending_confirmation"]["id"] == request["id"]
    assert detail["pending_confirmation"]["payload"]["include_pdf"] is False

    resolved = agent_client.post(
        f"/api/v1/tasks/{task_id}/export-requests/{request['id']}/resolve",
        json={"decision": "approved"},
    )
    assert resolved.status_code == 200, resolved.text
    body = resolved.json()
    assert body["request"]["status"] == "approved"
    assert body["request"]["artifact_id"] == body["artifact"]["id"]
    assert body["artifact"]["kind"] == "export_bundle"
    assert body["manifest"]["audit_checksum"]
    assert _artifact_count(agent_client, task_id) == before + 1
    assert agent_client.get(f"/api/v1/tasks/{task_id}").json()["task"]["status"] == "completed"

    # 同一决议重复提交返回已落库的 Artifact，不重新打包。
    again = agent_client.post(
        f"/api/v1/tasks/{task_id}/export-requests/{request['id']}/resolve",
        json={"decision": "approved"},
    )
    assert again.status_code == 200
    assert again.json()["artifact"]["id"] == body["artifact"]["id"]
    assert _artifact_count(agent_client, task_id) == before + 1

    conflicting = agent_client.post(
        f"/api/v1/tasks/{task_id}/export-requests/{request['id']}/resolve",
        json={"decision": "rejected"},
    )
    assert conflicting.status_code == 409
    assert conflicting.json()["error"]["code"] == "confirmation_already_resolved"

    export = agent_client.get(f"/api/v1/tasks/{task_id}/audit-export").json()
    confirmation = next(item for item in export["confirmations"] if item["kind"] == "export_review")
    assert confirmation["status"] == "approved"
    assert confirmation["payload"]["preview"]["task_id"] == task_id
    assert confirmation["result"]["artifact_id"] == body["artifact"]["id"]


def test_rejected_export_request_creates_nothing(agent_client: TestClient, tmp_path: Path) -> None:
    task_id = _prepare_completed(agent_client, tmp_path)
    before = _artifact_count(agent_client, task_id)
    request = agent_client.post(f"/api/v1/tasks/{task_id}/export-requests", json={}).json()

    rejected = agent_client.post(
        f"/api/v1/tasks/{task_id}/export-requests/{request['id']}/resolve",
        json={"decision": "rejected"},
    )
    assert rejected.status_code == 200, rejected.text
    assert rejected.json()["request"]["status"] == "rejected"
    assert rejected.json()["artifact"] is None
    assert _artifact_count(agent_client, task_id) == before

    again = agent_client.post(
        f"/api/v1/tasks/{task_id}/export-requests/{request['id']}/resolve",
        json={"decision": "rejected"},
    )
    assert again.status_code == 200
    conflicting = agent_client.post(
        f"/api/v1/tasks/{task_id}/export-requests/{request['id']}/resolve",
        json={"decision": "approved"},
    )
    assert conflicting.status_code == 409


def test_export_request_render_failure_keeps_request_pending(
    agent_client: TestClient, tmp_path: Path
) -> None:
    task_id = _prepare_completed(agent_client, tmp_path)
    request = agent_client.post(
        f"/api/v1/tasks/{task_id}/export-requests", json={"include_pdf": True}
    ).json()

    from render_engine import find_soffice

    resolved = agent_client.post(
        f"/api/v1/tasks/{task_id}/export-requests/{request['id']}/resolve",
        json={"decision": "approved"},
    )
    if find_soffice() is None:
        assert resolved.status_code == 409
        assert resolved.json()["error"]["code"] == "render_unavailable"
        detail = agent_client.get(f"/api/v1/tasks/{task_id}").json()
        confirmation = next(item for item in detail["confirmations"] if item["id"] == request["id"])
        assert confirmation["status"] == "pending", "渲染失败不能把确认单置为已批准"
    else:  # pragma: no cover - 依赖本机 LibreOffice
        assert resolved.status_code == 200
        assert resolved.json()["artifact"]["kind"] == "export_bundle"
