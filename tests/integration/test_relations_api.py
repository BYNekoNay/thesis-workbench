"""关系接口：上传复杂论文后可直接得到问题清单，且只读。"""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from tests.fixtures.docx_files import build_complex_thesis, build_good_thesis

DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def _upload_and_parse(client: TestClient, path: Path) -> str:
    task_id = client.post("/api/v1/tasks", json={"goal": "检查图表与引用"}).json()["task"]["id"]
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
    assert approved.status_code == 200
    return task_id


def test_relations_endpoint_reports_issues(agent_client: TestClient, tmp_path: Path) -> None:
    task_id = _upload_and_parse(agent_client, build_complex_thesis(tmp_path / "complex.docx"))
    before = len(agent_client.get(f"/api/v1/tasks/{task_id}").json()["artifacts"])

    response = agent_client.post(f"/api/v1/tasks/{task_id}/relations")
    assert response.status_code == 200, response.text
    body = response.json()

    assert body["counts"]["figures"] == 2
    assert len(body["captions"]) == 5
    assert {item["kind"] for item in body["captions"]} == {"figure", "table", "equation"}
    codes = {issue["code"] for issue in body["issues"]}
    assert {"duplicate_number", "dangling_citation", "numbering_gap"} <= codes
    assert all(issue["locator"].startswith("docx:") for issue in body["issues"])

    after = len(agent_client.get(f"/api/v1/tasks/{task_id}").json()["artifacts"])
    assert after == before, "关系分析是只读的，不应新增 Artifact"


def test_relations_endpoint_without_thesis_is_409(agent_client: TestClient) -> None:
    task_id = agent_client.post("/api/v1/tasks", json={"goal": "检查图表"}).json()["task"]["id"]
    response = agent_client.post(f"/api/v1/tasks/{task_id}/relations")
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "no_thesis_artifact"


def test_good_thesis_has_no_duplicates(agent_client: TestClient, tmp_path: Path) -> None:
    task_id = _upload_and_parse(agent_client, build_good_thesis(tmp_path / "good.docx"))
    body = agent_client.post(f"/api/v1/tasks/{task_id}/relations").json()
    assert all(issue["code"] != "duplicate_number" for issue in body["issues"])
