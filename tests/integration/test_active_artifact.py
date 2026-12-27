"""版本回退：active artifact、派生稿谱系、导出基线与编辑回退。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, cast

from fastapi import FastAPI
from fastapi.testclient import TestClient

from model_gateway import MockProvider, ModelGateway
from model_gateway.types import ToolCall
from tests.fixtures.docx_files import build_bad_thesis

DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def _upload(client: TestClient, task_id: str, path: Path) -> dict:
    with path.open("rb") as handle:
        response = client.post(
            f"/api/v1/tasks/{task_id}/artifacts",
            files={"file": (path.name, handle, DOCX_MIME)},
            data={"role": "thesis"},
        )
    assert response.status_code == 201, response.text
    return response.json()


def _stub_pack(tmp_path: Path, monkeypatch) -> None:
    root = tmp_path / "packs"
    root.mkdir()
    payload = {
        "school": "测试大学",
        "source_file": "要求.doc",
        "rules": [
            {
                "path": "page.margins.top_mm",
                "value": 30.0,
                "quote": "论文上边距为 3.0 厘米",
            },
            {
                "path": "styles.body.line_spacing_pt",
                "value": 20.0,
                "quote": "正文行距为固定值 20 磅",
            },
        ],
    }
    (root / "stub.json").write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr("rule_engine.school_packs.DATA_DIR", root)


def _setup(client: TestClient, tmp_path: Path, monkeypatch) -> tuple[str, dict]:
    _stub_pack(tmp_path, monkeypatch)
    task_id = client.post("/api/v1/tasks", json={"goal": "版本回退"}).json()["task"]["id"]
    thesis = _upload(client, task_id, build_bad_thesis(tmp_path / "bad.docx"))
    seeded = client.post(f"/api/v1/tasks/{task_id}/rules/school", json={"preset": "stub"})
    assert seeded.status_code == 200, seeded.text
    return task_id, thesis


def _state(client: TestClient) -> Any:
    return cast(FastAPI, client.app).state


def _script(client: TestClient, locator: str, new_text: str) -> None:
    state = _state(client)
    state.model_gateway = ModelGateway(
        MockProvider(
            tool_call_script=[
                [
                    ToolCall(
                        id="c1",
                        name="propose_edits",
                        arguments={
                            "edits": [
                                {
                                    "locator": locator,
                                    "new_text": new_text,
                                    "reason": "统一表述",
                                }
                            ]
                        },
                    )
                ]
            ]
        ),
        allow_external=False,
        recorder=state.model_gateway.recorder,
    )


def _first_locator(client: TestClient, task_id: str, artifact_id: str) -> str:
    preview = client.get(f"/api/v1/tasks/{task_id}/artifacts/{artifact_id}/preview").json()
    return next(
        block["locator"]
        for block in preview["blocks"]
        if block["kind"] == "paragraph" and block.get("text")
    )


def _lineage(detail: dict) -> list[str]:
    rows = {item["id"]: item for item in detail["artifacts"]}
    current = detail["task"]["active_artifact_id"]
    chain: list[str] = []
    while current and current in rows:
        chain.append(current)
        current = rows[current]["parent_artifact_id"]
    return chain


def test_active_artifact_controls_preview_and_export(
    agent_client: TestClient, tmp_path: Path, monkeypatch
) -> None:
    task_id, thesis = _setup(agent_client, tmp_path, monkeypatch)

    created = agent_client.post(f"/api/v1/tasks/{task_id}/changesets", json={"kind": "layout"})
    assert created.status_code == 201, created.text
    fixed = agent_client.post(f"/api/v1/changesets/{created.json()['id']}/apply")
    assert fixed.status_code == 200, fixed.text
    derived_id = fixed.json()["artifact"]["id"]

    detail = agent_client.get(f"/api/v1/tasks/{task_id}").json()
    assert detail["task"]["active_artifact_id"] == derived_id
    assert _lineage(detail)[-1] == thesis["id"], "派生稿谱系必须能回溯到原稿"

    preview = agent_client.get(f"/api/v1/tasks/{task_id}/export-preview").json()
    assert preview["derived"]["artifact_id"] == derived_id

    # 回到原稿：导出预览改以原稿为准，不再声称有派生稿。
    switched = agent_client.post(
        f"/api/v1/tasks/{task_id}/active-artifact", json={"artifact_id": thesis["id"]}
    )
    assert switched.status_code == 200, switched.text
    assert switched.json()["task"]["active_artifact_id"] == thesis["id"]
    reverted_preview = agent_client.get(f"/api/v1/tasks/{task_id}/export-preview").json()
    assert reverted_preview["derived"] is None
    assert reverted_preview["source"]["artifact_id"] == thesis["id"]

    # 再切回派生稿，导出基线恢复。
    back = agent_client.post(
        f"/api/v1/tasks/{task_id}/active-artifact", json={"artifact_id": derived_id}
    )
    assert back.status_code == 200, back.text
    assert back.json()["task"]["active_artifact_id"] == derived_id
    assert (
        agent_client.get(f"/api/v1/tasks/{task_id}/export-preview").json()["derived"]["artifact_id"]
        == derived_id
    )


def test_rollback_reverts_edits_outside_lineage(
    agent_client: TestClient, tmp_path: Path, monkeypatch
) -> None:
    task_id, thesis = _setup(agent_client, tmp_path, monkeypatch)
    agent_client.post(f"/api/v1/tasks/{task_id}/auto-apply", json={"enabled": False})

    locator = _first_locator(agent_client, task_id, thesis["id"])
    _script(agent_client, locator, "本文研究论文格式规范的自动化检查方法（已按建议修改）。")
    body = agent_client.post(
        f"/api/v1/tasks/{task_id}/messages", json={"content": "帮我改这一句"}
    ).json()
    assert body["stopped_reason"] == "needs_confirmation", body
    confirmation_id = body["pending_confirmation_id"]
    assert confirmation_id
    approved = agent_client.post(
        f"/api/v1/tasks/{task_id}/confirmations/{confirmation_id}",
        json={"decision": "approved"},
    )
    assert approved.status_code == 200, approved.text
    resumed = agent_client.post(
        f"/api/v1/tasks/{task_id}/messages/{body['reply']['id']}/resume",
        json={"confirmation_id": confirmation_id},
    )
    assert resumed.status_code == 200, resumed.text
    trace = resumed.json()["reply"]["tool_traces"][0]
    assert trace["name"] == "propose_edits" and trace["status"] == "ok", trace

    edit = agent_client.get(f"/api/v1/tasks/{task_id}/edits").json()["edits"][0]
    agent_client.post(f"/api/v1/edits/{edit['id']}/decision", json={"decision": "accepted"})
    changeset = agent_client.post(f"/api/v1/tasks/{task_id}/changesets", json={"kind": "edit"})
    assert changeset.status_code == 201, changeset.text
    applied = agent_client.post(f"/api/v1/changesets/{changeset.json()['id']}/apply")
    assert applied.status_code == 200, applied.text
    edited = applied.json()["artifact"]
    assert edited["kind"] == "edited_docx"
    assert edited["parent_artifact_id"] == thesis["id"]

    before = agent_client.get(f"/api/v1/tasks/{task_id}/edits").json()
    assert before["counts"]["applied"] == 1

    switched = agent_client.post(
        f"/api/v1/tasks/{task_id}/active-artifact", json={"artifact_id": thesis["id"]}
    )
    assert switched.status_code == 200, switched.text
    assert switched.json()["task"]["active_artifact_id"] == thesis["id"]

    after = agent_client.get(f"/api/v1/tasks/{task_id}/edits").json()
    assert after["counts"]["applied"] == 0, "回退到原稿后，派生稿里的修改不能还算已应用"
    assert after["counts"]["pending"] == before["counts"]["applied"]


def test_activate_rejects_non_versionable_artifact(
    agent_client: TestClient, tmp_path: Path, monkeypatch
) -> None:
    task_id, _thesis = _setup(agent_client, tmp_path, monkeypatch)
    ir_artifact = next(
        item
        for item in agent_client.get(f"/api/v1/tasks/{task_id}").json()["artifacts"]
        if item["kind"] == "document_ir"
    )
    response = agent_client.post(
        f"/api/v1/tasks/{task_id}/active-artifact", json={"artifact_id": ir_artifact["id"]}
    )
    assert response.status_code == 409, response.text
    assert response.json()["error"]["code"] == "artifact_not_versionable"
