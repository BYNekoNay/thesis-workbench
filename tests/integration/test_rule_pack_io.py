"""规则包导入导出、确认申请与版本比较。"""

from __future__ import annotations

from typing import Any

from fastapi.testclient import TestClient


def _task(client: TestClient) -> str:
    return client.post("/api/v1/tasks", json={"goal": "规则维护"}).json()["task"]["id"]


def _seed(client: TestClient, task_id: str) -> dict[str, Any]:
    seeded = client.post(
        f"/api/v1/tasks/{task_id}/rules/school", json={"preset": "panzhihua_thesis"}
    )
    assert seeded.status_code == 200, seeded.text
    return seeded.json()


def _rule(path: str, value: Any, quote: str = "测试引文") -> dict[str, Any]:
    return {
        "path": path,
        "value": value,
        "status": "confirmed",
        "scope": "global",
        "exceptions": [],
        "source": {"kind": "user", "quote": quote, "confidence": 1.0},
    }


def _pack(pack_id: str, rules: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "pack_id": pack_id,
        "version": 1,
        "status": "draft",
        "school": "测试大学",
        "document_type": "thesis",
        "rules": rules,
    }


def test_export_import_roundtrip_keeps_checksum(agent_client: TestClient) -> None:
    source_task = _task(agent_client)
    pack = _seed(agent_client, source_task)
    exported = agent_client.get(f"/api/v1/rule-packs/{pack['pack_id']}/export")
    assert exported.status_code == 200, exported.text
    payload = exported.json()
    assert payload["checksum"] == pack["checksum"]

    target_task = _task(agent_client)
    imported = agent_client.post(
        "/api/v1/rule-packs/import",
        json={"task_id": target_task, "pack": payload["pack"]},
    )
    assert imported.status_code == 201, imported.text
    body = imported.json()
    assert body["status"] == "draft"
    assert body["version"] == 1
    assert body["checksum"] == payload["checksum"]
    assert {rule["path"] for rule in body["rules"]} == {rule["path"] for rule in pack["rules"]}

    again = agent_client.post(
        "/api/v1/rule-packs/import",
        json={"task_id": target_task, "pack": payload["pack"]},
    )
    assert again.status_code == 201, again.text
    second = again.json()
    assert second["version"] == 2
    assert second["parent_version"] == 1
    assert second["checksum"] == payload["checksum"]


def test_import_rejects_missing_quote(agent_client: TestClient) -> None:
    task_id = _task(agent_client)
    pack = _pack("bad-quote", [_rule("styles.body.size_pt", 12.0, quote="")])
    response = agent_client.post(
        "/api/v1/rule-packs/import", json={"task_id": task_id, "pack": pack}
    )
    assert response.status_code == 422, response.text
    error = response.json()["error"]
    assert error["code"] == "invalid_rule_pack"
    assert any("缺少原文引文" in item for item in error["details"]["problems"])


def test_import_confirmed_requires_approval(agent_client: TestClient) -> None:
    task_id = _task(agent_client)
    pack = _pack("needs-approval", [_rule("styles.body.size_pt", 12.0)])
    response = agent_client.post(
        "/api/v1/rule-packs/import",
        json={"task_id": task_id, "pack": pack, "status": "confirmed"},
    )
    assert response.status_code == 409, response.text
    assert response.json()["error"]["code"] == "rule_approval_required"


def test_compare_versions_reports_added_removed_modified(agent_client: TestClient) -> None:
    task_id = _task(agent_client)
    first = _pack(
        "compare-pack",
        [
            _rule("styles.body.size_pt", 12.0),
            _rule("styles.body.font_cn", "宋体"),
        ],
    )
    created = agent_client.post(
        "/api/v1/rule-packs/import", json={"task_id": task_id, "pack": first}
    )
    assert created.status_code == 201, created.text

    second = _pack(
        "compare-pack",
        [
            _rule("styles.body.size_pt", 10.5),
            _rule("styles.body.font_en", "Times New Roman"),
        ],
    )
    updated = agent_client.post(
        "/api/v1/rule-packs/import", json={"task_id": task_id, "pack": second}
    )
    assert updated.status_code == 201, updated.text

    versions = agent_client.get("/api/v1/rule-packs/compare-pack/versions").json()
    assert [item["version"] for item in versions["versions"]] == [1, 2]

    diff = agent_client.get(
        "/api/v1/rule-packs/compare-pack/compare",
        params={"from_version": 1, "to_version": 2},
    ).json()["diff"]
    assert diff["added"] == ["styles.body.font_en"]
    assert diff["removed"] == ["styles.body.font_cn"]
    assert [item["path"] for item in diff["modified"]] == ["styles.body.size_pt"]
    assert diff["modified"][0]["old"] == 12.0
    assert diff["modified"][0]["new"] == 10.5


def test_rule_confirmation_flow(agent_client: TestClient) -> None:
    task_id = _task(agent_client)
    _seed(agent_client, task_id)
    updated = agent_client.put(
        f"/api/v1/tasks/{task_id}/rules",
        json={"rules": [{"path": "styles.body.size_pt", "value": 12.0, "status": "confirmed"}]},
    )
    assert updated.status_code == 200, updated.text

    requested = agent_client.post(f"/api/v1/tasks/{task_id}/rules/request-confirmation")
    assert requested.status_code == 200, requested.text
    confirmation = requested.json()
    assert confirmation["kind"] == "rule_batch"
    assert confirmation["status"] == "pending"

    repeated = agent_client.post(f"/api/v1/tasks/{task_id}/rules/request-confirmation").json()
    assert repeated["id"] == confirmation["id"], "重复申请应复用同一张待确认单"

    approved = agent_client.post(
        f"/api/v1/tasks/{task_id}/confirmations/{confirmation['id']}",
        json={"decision": "approved"},
    )
    assert approved.status_code == 200, approved.text

    confirmed = agent_client.post(f"/api/v1/tasks/{task_id}/rules/confirm")
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["status"] == "confirmed"
    assert confirmed.json()["version"] == updated.json()["version"] + 1
    versions = agent_client.get(f"/api/v1/rule-packs/{updated.json()['pack_id']}/versions").json()
    assert any(
        item["version"] == updated.json()["version"] and item["status"] == "draft"
        for item in versions["versions"]
    )
