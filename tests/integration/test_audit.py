"""规则确认与审计闭环：模板→候选规则→确认→审计→可定位报告。"""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from tests.fixtures.docx_files import (
    build_bad_thesis,
    build_good_thesis,
    build_template_docx,
)
from tests.support import grant_approval

DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def _create(client: TestClient) -> str:
    response = client.post("/api/v1/tasks", json={"goal": "按模板检查论文格式"})
    assert response.status_code == 201, response.text
    return response.json()["task"]["id"]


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


def _prepare_rules_task(client: TestClient, tmp_path: Path, *, thesis: str = "good") -> str:
    task_id = _create(client)
    _upload(client, task_id, build_template_docx(tmp_path / "template.docx"), "template")
    path = (
        build_good_thesis(tmp_path / "thesis.docx")
        if thesis == "good"
        else build_bad_thesis(tmp_path / "thesis.docx")
    )
    _upload(client, task_id, path, "thesis")

    _approve(client, task_id, _pending(client, task_id)["id"])  # plan
    assert _pending(client, task_id)["kind"] == "inspection_review"
    _approve(client, task_id, _pending(client, task_id)["id"])  # inspection

    rule_confirmation = _pending(client, task_id)
    assert rule_confirmation["kind"] == "rule_batch"
    return task_id


def test_rules_are_proposed_and_await_confirmation(
    agent_client: TestClient, tmp_path: Path
) -> None:
    task_id = _prepare_rules_task(agent_client, tmp_path)

    confirmation = _pending(agent_client, task_id)
    assert len(confirmation["items"]) >= 10
    assert any(item["id"] == "page.margins.top_mm" for item in confirmation["items"])

    pack = agent_client.get(f"/api/v1/tasks/{task_id}/rules").json()
    assert pack["status"] == "draft"
    assert pack["pack_id"] == f"rp_{task_id}"
    assert pack["version"] == 1
    assert len(pack["rules"]) >= 10
    assert {rule["status"] for rule in pack["rules"]} <= {"inferred", "needs_review"}
    assert all(rule["source"]["file"] == "template.docx" for rule in pack["rules"])

    # 规则未确认时没有审计报告（也不允许审计）
    assert agent_client.get(f"/api/v1/tasks/{task_id}/audit").status_code == 404


def test_confirming_rules_enables_audit(agent_client: TestClient, tmp_path: Path) -> None:
    task_id = _prepare_rules_task(agent_client, tmp_path, thesis="bad")

    rules_confirmation = _pending(agent_client, task_id)
    after = _approve(agent_client, task_id, rules_confirmation["id"])

    assert after["pending_confirmation"]["kind"] == "audit_review"
    pack = agent_client.get(f"/api/v1/tasks/{task_id}/rules").json()
    assert pack["status"] == "confirmed"
    assert {rule["status"] for rule in pack["rules"]} <= {"confirmed", "disabled"}

    audit = agent_client.get(f"/api/v1/tasks/{task_id}/audit")
    assert audit.status_code == 200
    body = audit.json()
    assert body["counts"]["P1"] >= 4
    assert body["counts"]["P2"] >= 1
    assert body["rule_pack"]["version"] == pack["version"]

    finding = body["findings"][0]
    assert finding["severity"].startswith("P")
    assert finding["locator"].startswith("docx:")
    assert finding["evidence"]
    if finding["node_id"]:
        detail = agent_client.get(f"/api/v1/tasks/{task_id}").json()
        thesis = next(
            artifact
            for artifact in detail["artifacts"]
            if artifact["kind"] == "source_file" and artifact["filename"] == "thesis.docx"
        )
        assert any(
            artifact["name"] == f"{thesis['sha256'][:8]}:thesis.docx.ir.json"
            for artifact in detail["artifacts"]
        )

    first_checksum = body["checksum"]
    again = agent_client.get(f"/api/v1/tasks/{task_id}/audit").json()
    assert again["checksum"] == first_checksum
    assert again["findings"] == body["findings"]


def test_good_thesis_passes_audit(agent_client: TestClient, tmp_path: Path) -> None:
    task_id = _prepare_rules_task(agent_client, tmp_path, thesis="good")
    _approve(agent_client, task_id, _pending(agent_client, task_id)["id"])

    body = agent_client.get(f"/api/v1/tasks/{task_id}/audit").json()
    assert body["counts"] == {"P0": 0, "P1": 0, "P2": 0, "P3": 0}
    assert body["findings"] == []

    final = _approve(agent_client, task_id, _pending(agent_client, task_id)["id"])
    # 审计确认后还有一次只读的图表/引用关系检查确认。
    assert _pending(agent_client, task_id)["kind"] == "relations_review"
    final = _approve(agent_client, task_id, _pending(agent_client, task_id)["id"])
    assert final["task"]["status"] == "completed"


def test_rejecting_rules_pauses_and_keeps_draft(agent_client: TestClient, tmp_path: Path) -> None:
    task_id = _prepare_rules_task(agent_client, tmp_path)
    confirmation = _pending(agent_client, task_id)

    rejected = agent_client.post(
        f"/api/v1/tasks/{task_id}/confirmations/{confirmation['id']}",
        json={"decision": "rejected", "note": "模板规则不对"},
    ).json()

    assert rejected["task"]["status"] == "paused"
    assert rejected["task"]["pause_reason"].startswith("confirmation_rejected:rule_batch")
    pack = agent_client.get(f"/api/v1/tasks/{task_id}/rules").json()
    assert pack["status"] == "draft"
    assert agent_client.get(f"/api/v1/tasks/{task_id}/audit").status_code == 404


def test_rule_edit_creates_a_new_version_and_diff(agent_client: TestClient, tmp_path: Path) -> None:
    task_id = _prepare_rules_task(agent_client, tmp_path)
    # 把规则置为 confirmed 之前必须有人批准过这批规则。
    grant_approval(agent_client, task_id, "rule_batch")
    original = agent_client.get(f"/api/v1/tasks/{task_id}/rules").json()

    updated = agent_client.put(
        f"/api/v1/tasks/{task_id}/rules",
        json={
            "rules": [
                {"path": "page.margins.top_mm", "value": 30.0, "status": "confirmed"},
                {"path": "styles.body.size_pt", "value": 10.5, "status": "disabled"},
            ]
        },
    )
    assert updated.status_code == 200, updated.text
    new_pack = updated.json()

    assert new_pack["version"] == original["version"] + 1
    assert new_pack["parent_version"] == original["version"]
    assert new_pack["status"] == "draft"
    values = {rule["path"]: rule for rule in new_pack["rules"]}
    assert values["page.margins.top_mm"]["value"] == 30.0
    assert values["styles.body.size_pt"]["status"] == "disabled"

    comparison = agent_client.get(
        f"/api/v1/rule-packs/{new_pack['pack_id']}/compare",
        params={"from_version": original["version"], "to_version": new_pack["version"]},
    )
    assert comparison.status_code == 200
    diff = comparison.json()["diff"]
    assert {change["path"] for change in diff["modified"]} == {
        "page.margins.top_mm",
        "styles.body.size_pt",
    }
    assert diff["added"] == [] and diff["removed"] == []

    versions = agent_client.get(f"/api/v1/rule-packs/{new_pack['pack_id']}/versions").json()
    assert [item["version"] for item in versions["versions"]] == [1, 2]

    confirm = agent_client.post(f"/api/v1/tasks/{task_id}/rules/confirm")
    assert confirm.status_code == 200
    assert confirm.json()["status"] == "confirmed"
    assert confirm.json()["version"] == new_pack["version"] + 1


def test_audit_skipped_without_template(agent_client: TestClient, tmp_path: Path) -> None:
    task_id = _create(agent_client)
    _upload(agent_client, task_id, build_good_thesis(tmp_path / "thesis.docx"), "thesis")
    _approve(agent_client, task_id, _pending(agent_client, task_id)["id"])
    _approve(agent_client, task_id, _pending(agent_client, task_id)["id"])

    # 没有模板就没有规则包：审计步骤应产出 skipped 产物而不是编造报告
    pending = _pending(agent_client, task_id)
    assert pending["kind"] == "relations_review"
    final = _approve(agent_client, task_id, pending["id"])
    assert final["task"]["status"] == "completed"
    assert agent_client.get(f"/api/v1/tasks/{task_id}/rules").status_code == 404

    audit = agent_client.get(f"/api/v1/tasks/{task_id}/audit")
    assert audit.status_code == 409
    assert audit.json()["error"]["code"] == "audit_skipped"
