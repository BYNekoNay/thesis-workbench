"""阅读视图接口：上传后能拿到全文、图片按需取、非 DOCX 明确拒绝。"""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from tests.fixtures.docx_files import build_bad_thesis

DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def _task_with_thesis(agent_client: TestClient, path: Path) -> tuple[str, dict]:
    created = agent_client.post("/api/v1/tasks", json={"goal": "阅读视图"})
    assert created.status_code == 201, created.text
    task_id = created.json()["task"]["id"]

    with path.open("rb") as handle:
        uploaded = agent_client.post(
            f"/api/v1/tasks/{task_id}/artifacts",
            files={"file": (path.name, handle, DOCX_MIME)},
            data={"role": "thesis"},
        )
    assert uploaded.status_code == 201, uploaded.text
    return task_id, uploaded.json()


def test_preview_exposes_the_whole_table(agent_client: TestClient, tmp_path: Path) -> None:
    task_id, artifact = _task_with_thesis(agent_client, build_bad_thesis(tmp_path / "bad.docx"))

    response = agent_client.get(f"/api/v1/tasks/{task_id}/artifacts/{artifact['id']}/preview")

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["artifact_id"] == artifact["id"]
    assert body["format"] == "docx"

    table = next(block for block in body["blocks"] if block["kind"] == "table")
    assert table["rows"][1] == ["页边距", "25mm"], "接口必须给出全部数据行"

    figure = next(block for block in body["blocks"] if block["kind"] == "figure")
    assert figure["image_id"] == "media/image1.png"


def test_image_endpoint_serves_the_embedded_picture(
    agent_client: TestClient, tmp_path: Path
) -> None:
    task_id, artifact = _task_with_thesis(agent_client, build_bad_thesis(tmp_path / "bad.docx"))

    response = agent_client.get(
        f"/api/v1/tasks/{task_id}/artifacts/{artifact['id']}/images/media/image1.png"
    )

    assert response.status_code == 200, response.text
    assert response.headers["content-type"] == "image/png"
    assert response.content


def test_image_endpoint_rejects_paths_outside_media(
    agent_client: TestClient, tmp_path: Path
) -> None:
    task_id, artifact = _task_with_thesis(agent_client, build_bad_thesis(tmp_path / "bad.docx"))

    response = agent_client.get(
        f"/api/v1/tasks/{task_id}/artifacts/{artifact['id']}/images/word/document.xml"
    )

    assert response.status_code == 400, response.text
    assert response.json()["error"]["code"] == "invalid_image_path"
