"""解析器与上传闭环：真实 DOCX/PDF 进任务、坏文件可恢复、原稿只读。

验收点（0.2）：
- 能识别节数、页边距、命名样式、段落/表格/图片/公式/页眉页脚；
- 同一文件重复解析节点 ID 稳定；
- 损坏/加密/超大/不支持格式都返回可读错误，worker 不崩；
- PDF 页码证据可定位；扫描页明确标记需人工复核；
- 原稿哈希在任务生命周期内不变。
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.persistence.store import TaskStore
from document_ir import DocumentParseError
from docx_engine import parse_docx
from pdf_engine import parse_pdf
from tests.fixtures.docx_files import build_broken_zip_docx, build_ole_docx, build_thesis_docx
from tests.fixtures.pdf_files import build_scanned_pdf, build_text_pdf
from tests.support import build_app

DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
PDF_MIME = "application/pdf"


# ---------------------------------------------------------------- 解析器


def _parse(path: Path, *, filename: str) -> Any:
    data = path.read_bytes()
    if path.suffix == ".docx":
        return parse_docx(
            path, filename=filename, sha256=hashlib.sha256(data).hexdigest(), size_bytes=len(data)
        )
    return parse_pdf(
        path, filename=filename, sha256=hashlib.sha256(data).hexdigest(), size_bytes=len(data)
    )


def test_docx_structure_is_recognized(tmp_path: Path) -> None:
    path = build_thesis_docx(tmp_path / "thesis.docx")
    ir = _parse(path, filename="thesis.docx")

    counts = ir.counts
    assert counts["sections"] == 1
    assert counts["paragraph"] >= 6
    assert counts["table"] == 1
    assert counts["figure"] == 1
    assert counts["equation"] == 1
    assert counts["header"] == 1
    assert counts["footer"] == 1

    section = ir.sections[0]
    assert section.margins_mm["top"] == pytest.approx(25.0, abs=0.1)
    assert section.margins_mm["left"] == pytest.approx(30.0, abs=0.1)
    assert section.header_text == "示例大学硕士学位论文"
    assert section.footer_text == "第 1 页"

    headings = [node for node in ir.of_kind("paragraph") if node.level is not None]
    assert [node.level for node in headings] == [1, 2]
    assert "Heading 1" in ir.styles

    captions = [node for node in ir.of_kind("paragraph") if node.meta.get("caption_candidate")]
    assert any((node.text or "").startswith("图 1-1") for node in captions)

    assert ir.warnings == []


def test_node_ids_are_stable_across_parses(tmp_path: Path) -> None:
    path = build_thesis_docx(tmp_path / "thesis.docx")
    first = _parse(path, filename="thesis.docx")
    second = _parse(path, filename="thesis.docx")

    assert [node.id for node in first.nodes] == [node.id for node in second.nodes]
    assert [node.locator.uri for node in first.nodes] == [node.locator.uri for node in second.nodes]


def test_pdf_pages_and_blocks_are_located(tmp_path: Path) -> None:
    path = build_text_pdf(tmp_path / "guideline.pdf", pages=3)
    ir = _parse(path, filename="guideline.pdf")

    assert ir.source.page_count == 3
    assert ir.counts["page"] == 3
    assert ir.counts["text_block"] >= 3

    page_nodes = ir.of_kind("page")
    assert [node.locator.page for node in page_nodes] == [1, 2, 3]
    assert all(node.locator.uri.startswith("pdf:page[") for node in page_nodes)

    blocks = ir.of_kind("text_block")
    assert all(block.locator.page is not None for block in blocks)
    assert all("/block[" in block.locator.uri for block in blocks)


def test_scanned_pdf_is_flagged_for_review(tmp_path: Path) -> None:
    path = build_scanned_pdf(tmp_path / "scan.pdf")
    ir = _parse(path, filename="scan.pdf")

    assert ir.warnings, "扫描页必须产生警告"
    assert any("扫描页" in warning for warning in ir.warnings)
    page = ir.of_kind("page")[0]
    assert page.meta["images"] >= 1
    assert page.text is None


@pytest.mark.parametrize("builder", [build_broken_zip_docx, build_ole_docx])
def test_corrupted_docx_returns_readable_error(
    tmp_path: Path, builder: Callable[[Path], Path]
) -> None:
    path = builder(tmp_path / "broken.docx")
    with pytest.raises(DocumentParseError) as excinfo:
        _parse(path, filename="broken.docx")

    assert excinfo.value.code == "corrupted_file"
    assert excinfo.value.message


def test_unknown_extension_is_rejected(tmp_path: Path) -> None:
    from app.tools.inspect_document import parse_document_file

    path = tmp_path / "thesis.txt"
    path.write_text("x", encoding="utf-8")

    from app.domain.artifacts import ArtifactFile

    ref = ArtifactFile(
        artifact_id="art_x",
        path=path,
        filename="thesis.txt",
        media_type="text/plain",
        sha256="a" * 64,
        size_bytes=1,
    )
    with pytest.raises(DocumentParseError) as excinfo:
        parse_document_file(ref)
    assert excinfo.value.code == "unsupported_format"


# ---------------------------------------------------------------- 上传 API


def _create(client: TestClient) -> str:
    response = client.post("/api/v1/tasks", json={"goal": "按模板检查论文格式"})
    assert response.status_code == 201, response.text
    return response.json()["task"]["id"]


def _upload(
    client: TestClient,
    task_id: str,
    *,
    filename: str,
    data: bytes,
    role: str = "thesis",
    mime: str = DOCX_MIME,
) -> Any:
    return client.post(
        f"/api/v1/tasks/{task_id}/artifacts",
        files={"file": (filename, data, mime)},
        data={"role": role},
    )


def test_upload_registers_readonly_artifact(agent_client: TestClient, tmp_path: Path) -> None:
    task_id = _create(agent_client)
    data = build_thesis_docx(tmp_path / "thesis.docx").read_bytes()

    response = _upload(agent_client, task_id, filename="thesis.docx", data=data)
    assert response.status_code == 201, response.text
    artifact = response.json()

    assert artifact["role"] == "thesis"
    assert artifact["filename"] == "thesis.docx"
    assert artifact["origin"] == "upload"
    assert artifact["sha256"] == hashlib.sha256(data).hexdigest()
    assert artifact["size_bytes"] == len(data)
    assert artifact["download_path"] == f"/api/v1/artifacts/{artifact['id']}/download"

    detail = agent_client.get(f"/api/v1/tasks/{task_id}").json()
    assert detail["task"]["source_artifact_ids"] == [artifact["id"]]
    uploaded_row = next(item for item in detail["artifacts"] if item["id"] == artifact["id"])
    assert uploaded_row["origin"] == "upload"

    download = agent_client.get(artifact["download_path"])
    assert download.status_code == 200
    assert download.content == data
    assert download.headers["content-type"].startswith(DOCX_MIME)


def test_reupload_same_content_is_idempotent(agent_client: TestClient, tmp_path: Path) -> None:
    task_id = _create(agent_client)
    data = build_thesis_docx(tmp_path / "thesis.docx").read_bytes()

    first = _upload(agent_client, task_id, filename="thesis.docx", data=data)
    second = _upload(agent_client, task_id, filename="thesis.docx", data=data)

    assert first.status_code == 201
    assert second.status_code == 200
    assert first.json()["id"] == second.json()["id"]

    detail = agent_client.get(f"/api/v1/tasks/{task_id}").json()
    assert len(detail["task"]["source_artifact_ids"]) == 1


def test_role_can_be_corrected(agent_client: TestClient, tmp_path: Path) -> None:
    task_id = _create(agent_client)
    data = build_text_pdf(tmp_path / "guide.pdf").read_bytes()
    artifact = _upload(
        agent_client, task_id, filename="guide.pdf", data=data, role="other", mime=PDF_MIME
    ).json()

    patched = agent_client.patch(
        f"/api/v1/tasks/{task_id}/artifacts/{artifact['id']}", json={"role": "guideline"}
    )
    assert patched.status_code == 200
    assert patched.json()["role"] == "guideline"

    invalid = agent_client.patch(
        f"/api/v1/tasks/{task_id}/artifacts/{artifact['id']}", json={"role": "thesis-final"}
    )
    assert invalid.status_code == 422
    assert invalid.json()["error"]["code"] == "invalid_role"


def test_upload_rejects_unsupported_extension(agent_client: TestClient) -> None:
    task_id = _create(agent_client)
    response = _upload(
        agent_client, task_id, filename="notes.txt", data=b"hello", mime="text/plain"
    )

    assert response.status_code == 415
    assert response.json()["error"]["code"] == "unsupported_file_type"


def test_upload_rejects_signature_mismatch(agent_client: TestClient) -> None:
    task_id = _create(agent_client)
    response = _upload(agent_client, task_id, filename="fake.docx", data=b"not a zip at all")

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_file_signature"


def test_upload_rejects_oversized_file(
    settings_factory: Callable[..., Settings], tmp_path: Path
) -> None:
    _app, client = build_app(settings_factory(max_upload_mb=1))
    with client:
        task_id = _create(client)
        payload = b"PK\x03\x04" + b"x" * (1024 * 1024 + 10)
        response = _upload(client, task_id, filename="huge.docx", data=payload)

    assert response.status_code == 413
    assert response.json()["error"]["code"] == "file_too_large"
    assert (
        not list((tmp_path / "artifacts").rglob("*.docx"))
        if (tmp_path / "artifacts").exists()
        else True
    )


# ---------------------------------------------------------------- 真实闭环


def test_uploaded_thesis_is_parsed_inside_the_task(
    agent_client: TestClient, tmp_path: Path
) -> None:
    task_id = _create(agent_client)
    data = build_thesis_docx(tmp_path / "thesis.docx").read_bytes()
    artifact = _upload(agent_client, task_id, filename="thesis.docx", data=data).json()

    plan = agent_client.get(f"/api/v1/tasks/{task_id}").json()
    approved = agent_client.post(
        f"/api/v1/tasks/{task_id}/confirmations/{plan['pending_confirmation']['id']}",
        json={"decision": "approved"},
    )
    assert approved.status_code == 200, approved.text
    body = approved.json()

    assert body["pending_confirmation"]["kind"] == "inspection_review"
    by_name = {item["name"]: item for item in body["artifacts"]}
    assert "inspection.json" in by_name
    expected_ir_name = f"{artifact['sha256'][:8]}:thesis.docx.ir.json"
    assert expected_ir_name in by_name
    assert "thesis.docx.ir.json" not in by_name

    inspection = by_name["inspection.json"]
    assert inspection["kind"] == "inspection"

    events = agent_client.get(f"/api/v1/tasks/{task_id}/timeline").json()["events"]
    tool_events = [event for event in events if event["type"] == "tool.called"]
    assert tool_events[-1]["payload"]["tool"] == "inspect_document"
    assert tool_events[-1]["payload"]["mock"] is False
    assert tool_events[-1]["payload"]["files"] == 1

    # 原稿哈希在整个流程里不变。
    detail = agent_client.get(f"/api/v1/tasks/{task_id}").json()
    uploaded = next(item for item in detail["artifacts"] if item["id"] == artifact["id"])
    assert uploaded["sha256"] == artifact["sha256"]
    assert uploaded["size_bytes"] == artifact["size_bytes"]


def test_inspection_artifact_reports_real_counts(agent_client: TestClient, tmp_path: Path) -> None:
    task_id = _create(agent_client)
    data = build_thesis_docx(tmp_path / "thesis.docx").read_bytes()
    _upload(agent_client, task_id, filename="thesis.docx", data=data)

    plan = agent_client.get(f"/api/v1/tasks/{task_id}").json()
    agent_client.post(
        f"/api/v1/tasks/{task_id}/confirmations/{plan['pending_confirmation']['id']}",
        json={"decision": "approved"},
    )

    # inspection.json 的内容直接读库校验，避免依赖响应裁剪。
    app = agent_client.app
    with app.state.session_factory() as session:  # type: ignore[attr-defined]
        store = TaskStore(session)
        inspection = next(row for row in store.artifacts(task_id) if row.name == "inspection.json")
        content = inspection.content

    assert content["mock"] is False
    assert content["totals"] == {"files": 1, "failed": 0}
    file_entry = content["files"][0]
    assert file_entry["format"] == "python-docx"
    assert file_entry["counts"]["table"] == 1
    assert file_entry["counts"]["figure"] == 1
    assert content["evidence"], "必须带证据片段"


def test_pdf_guideline_flow_has_page_evidence(agent_client: TestClient, tmp_path: Path) -> None:
    task_id = _create(agent_client)
    data = build_text_pdf(tmp_path / "guideline.pdf", pages=2).read_bytes()
    _upload(
        agent_client, task_id, filename="guideline.pdf", data=data, role="guideline", mime=PDF_MIME
    )

    plan = agent_client.get(f"/api/v1/tasks/{task_id}").json()
    approved = agent_client.post(
        f"/api/v1/tasks/{task_id}/confirmations/{plan['pending_confirmation']['id']}",
        json={"decision": "approved"},
    )
    assert approved.status_code == 200

    uploaded = agent_client.get(f"/api/v1/tasks/{task_id}").json()
    guideline = next(
        item
        for item in uploaded["artifacts"]
        if item["kind"] == "source_file" and item["filename"] == "guideline.pdf"
    )
    app = agent_client.app
    with app.state.session_factory() as session:  # type: ignore[attr-defined]
        store = TaskStore(session)
        ir_row = next(
            row
            for row in store.artifacts(task_id)
            if row.name == f"{guideline['sha256'][:8]}:guideline.pdf.ir.json"
        )
        ir = ir_row.content

    assert ir["source"]["page_count"] == 2
    pages = [node for node in ir["nodes"] if node["kind"] == "page"]
    assert [node["locator"]["page"] for node in pages] == [1, 2]


def test_broken_document_fails_task_with_readable_reason(
    agent_client: TestClient, tmp_path: Path
) -> None:
    task_id = _create(agent_client)
    data = build_broken_zip_docx(tmp_path / "broken.docx").read_bytes()
    _upload(agent_client, task_id, filename="broken.docx", data=data)

    plan = agent_client.get(f"/api/v1/tasks/{task_id}").json()
    resolved = agent_client.post(
        f"/api/v1/tasks/{task_id}/confirmations/{plan['pending_confirmation']['id']}",
        json={"decision": "approved"},
    )

    assert resolved.status_code == 200, resolved.text
    body = resolved.json()
    assert body["task"]["status"] == "failed"
    assert "corrupted_file" in (body["task"]["failure_reason"] or "")
    assert body["pending_confirmation"] is None
