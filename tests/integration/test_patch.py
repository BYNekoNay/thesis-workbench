"""修复计划的验收路径：未确认不可应用、只改计划节点、幂等、复核、渲染不可用。"""

from __future__ import annotations

import hashlib
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.models.agent import ArtifactRow
from tests.fixtures.docx_files import build_bad_thesis, build_template_docx
from tests.support import grant_approval

DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def _upload(client: TestClient, task_id: str, path: Path, role: str) -> dict:
    with path.open("rb") as handle:
        response = client.post(
            f"/api/v1/tasks/{task_id}/artifacts",
            files={"file": (path.name, handle, DOCX_MIME)},
            data={"role": role},
        )
    assert response.status_code == 201, response.text
    return response.json()


def _pending(client: TestClient, task_id: str) -> dict:
    body = client.get(f"/api/v1/tasks/{task_id}").json()
    assert body["pending_confirmation"] is not None, body
    return body["pending_confirmation"]


def _approve(client: TestClient, task_id: str, confirmation_id: str) -> dict:
    response = client.post(
        f"/api/v1/tasks/{task_id}/confirmations/{confirmation_id}",
        json={"decision": "approved"},
    )
    assert response.status_code == 200, response.text
    return response.json()


def _task_with_audit(client: TestClient, tmp_path: Path) -> str:
    task_id = client.post("/api/v1/tasks", json={"goal": "按模板检查并修复论文"}).json()["task"][
        "id"
    ]
    _upload(client, task_id, build_template_docx(tmp_path / "template.docx"), "template")
    _upload(client, task_id, build_bad_thesis(tmp_path / "thesis.docx"), "thesis")
    for _ in range(3):  # plan → inspection → rules
        _approve(client, task_id, _pending(client, task_id)["id"])
    assert client.get(f"/api/v1/tasks/{task_id}/audit").status_code == 200
    return task_id


def _create_plan(client: TestClient, task_id: str, rule_paths: list[str] | None = None) -> dict:
    response = client.post(
        f"/api/v1/tasks/{task_id}/patch-plans",
        json={"rule_paths": rule_paths or []},
    )
    assert response.status_code == 201, response.text
    return response.json()


def test_plan_contains_only_fixable_operations(agent_client: TestClient, tmp_path: Path) -> None:
    task_id = _task_with_audit(agent_client, tmp_path)
    plan = _create_plan(agent_client, task_id)

    assert plan["status"] == "draft"
    assert plan["operations"], "违规论文应生成修复操作"
    assert {op["op"] for op in plan["operations"]} <= {"set_margins", "set_run_font"}
    assert all(op["target_locator"].startswith("docx:") for op in plan["operations"])
    assert any(item["rule_path"].startswith("figures.caption") for item in plan["skipped"])


def test_plan_can_be_filtered_by_rule_path(agent_client: TestClient, tmp_path: Path) -> None:
    task_id = _task_with_audit(agent_client, tmp_path)
    plan = _create_plan(agent_client, task_id, ["page.margins.top_mm"])

    assert {op["rule_id"] for op in plan["operations"]} == {"page.margins.top_mm"}
    assert all(op["op"] == "set_margins" for op in plan["operations"])


def test_unconfirmed_plan_cannot_apply(agent_client: TestClient, tmp_path: Path) -> None:
    task_id = _task_with_audit(agent_client, tmp_path)
    plan = _create_plan(agent_client, task_id)

    before = agent_client.get(f"/api/v1/tasks/{task_id}").json()["artifacts"]
    response = agent_client.post(f"/api/v1/patch-plans/{plan['id']}/apply")

    assert response.status_code == 409
    # 语义升级：原来只查计划状态，现在要求"人对这张计划的具体授权"。
    assert response.json()["error"]["code"] == "patch_plan_approval_required"
    after = agent_client.get(f"/api/v1/tasks/{task_id}").json()["artifacts"]
    assert len(after) == len(before), "未获授权的计划不能产出任何文件"


def test_apply_creates_derived_copy_and_keeps_original(
    agent_client: TestClient, tmp_path: Path
) -> None:
    task_id = _task_with_audit(agent_client, tmp_path)
    base = next(
        item
        for item in agent_client.get(f"/api/v1/tasks/{task_id}").json()["artifacts"]
        if item["role"] == "thesis"
    )
    plan = _create_plan(agent_client, task_id)
    grant_approval(agent_client, task_id, "patch_plan", payload={"plan_id": plan["id"]})

    applied = agent_client.post(f"/api/v1/patch-plans/{plan['id']}/apply")
    assert applied.status_code == 200, applied.text
    body = applied.json()

    artifact = body["artifact"]
    assert artifact["origin"] == "derived"
    assert artifact["kind"] == "patched_docx"
    assert artifact["download_path"]
    assert len(body["changes"]) == len(plan["operations"])
    assert artifact["sha256"] == body["artifact_sha256"]

    # 原稿不变
    with agent_client.app.state.session_factory() as session:  # type: ignore[attr-defined]
        row = session.get(ArtifactRow, base["id"])
        assert row is not None
        original = agent_client.app.state.artifact_store.resolve(row.storage_path)  # type: ignore[attr-defined]
        assert hashlib.sha256(original.read_bytes()).hexdigest() == base["sha256"]

    # 派生文件可下载，且只改了计划内的页边距
    download = agent_client.get(artifact["download_path"])
    assert download.status_code == 200
    derived_path = tmp_path / "derived.docx"
    derived_path.write_bytes(download.content)

    from docx_engine import parse_docx

    ir = parse_docx(
        derived_path,
        filename="derived.docx",
        sha256=artifact["sha256"],
        size_bytes=artifact["size_bytes"],
    )
    assert ir.sections[0].margins_mm["left"] == 30.0
    captions = [
        node
        for node in ir.nodes
        if node.meta.get("caption_candidate") and (node.text or "").startswith("图")
    ]
    assert captions, "未计划的题注不能被删除"


def test_apply_is_idempotent(agent_client: TestClient, tmp_path: Path) -> None:
    task_id = _task_with_audit(agent_client, tmp_path)
    plan = _create_plan(agent_client, task_id)
    grant_approval(agent_client, task_id, "patch_plan", payload={"plan_id": plan["id"]})

    first = agent_client.post(f"/api/v1/patch-plans/{plan['id']}/apply").json()
    second = agent_client.post(f"/api/v1/patch-plans/{plan['id']}/apply").json()

    assert first["artifact"]["id"] == second["artifact"]["id"]
    assert first["artifact"]["sha256"] == second["artifact"]["sha256"]

    with agent_client.app.state.session_factory() as session:  # type: ignore[attr-defined]
        count = len(
            list(
                session.execute(
                    select(ArtifactRow).where(ArtifactRow.kind == "patched_docx")
                ).scalars()
            )
        )
    assert count == 1


def test_verify_reports_resolved_and_remaining(agent_client: TestClient, tmp_path: Path) -> None:
    task_id = _task_with_audit(agent_client, tmp_path)
    plan = _create_plan(agent_client, task_id)
    grant_approval(agent_client, task_id, "patch_plan", payload={"plan_id": plan["id"]})
    agent_client.post(f"/api/v1/patch-plans/{plan['id']}/apply")

    verified = agent_client.post(f"/api/v1/patch-plans/{plan['id']}/verify")
    assert verified.status_code == 200, verified.text
    body = verified.json()

    resolved_paths = {item["rule_path"] for item in body["resolved"]}
    remaining_paths = {item["rule_path"] for item in body["remaining"]}
    assert any(path.startswith("page.margins.") for path in resolved_paths)
    assert "styles.body.size_pt" in resolved_paths
    assert any(path.startswith("figures.caption") for path in remaining_paths), (
        "未修复的题注问题必须留在 remaining"
    )
    assert body["counts"]["resolved"] >= 1
    assert body["needs_review"], "跳过的不可修复项应进入 needs_review"


def test_render_reports_unavailable_without_libreoffice(
    agent_client: TestClient, tmp_path: Path
) -> None:
    task_id = _task_with_audit(agent_client, tmp_path)
    plan = _create_plan(agent_client, task_id)
    grant_approval(agent_client, task_id, "patch_plan", payload={"plan_id": plan["id"]})
    agent_client.post(f"/api/v1/patch-plans/{plan['id']}/apply")

    response = agent_client.post(f"/api/v1/patch-plans/{plan['id']}/render")
    if response.status_code == 200:
        assert response.json()["page_count"] >= 1
        return
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "render_unavailable"


def test_verify_before_apply_is_rejected(agent_client: TestClient, tmp_path: Path) -> None:
    task_id = _task_with_audit(agent_client, tmp_path)
    plan = _create_plan(agent_client, task_id)
    grant_approval(agent_client, task_id, "patch_plan", payload={"plan_id": plan["id"]})

    response = agent_client.post(f"/api/v1/patch-plans/{plan['id']}/verify")
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "plan_not_applied"
