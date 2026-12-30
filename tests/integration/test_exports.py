"""导出打包（Flow G）：预览、风险确认、ZIP 内容与可追溯性。"""

from __future__ import annotations

import hashlib
import io
import json
import zipfile
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from render_engine import find_soffice
from tests.fixtures.docx_files import build_bad_thesis, build_template_docx
from tests.support import grant_approval

DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


# ------------------------------------------------------------------ 辅助


def _create(client: TestClient) -> str:
    response = client.post("/api/v1/tasks", json={"goal": "检查并导出论文"})
    assert response.status_code == 201, response.text
    return response.json()["task"]["id"]


def _upload(client: TestClient, task_id: str, path: Path, role: str) -> dict[str, Any]:
    with path.open("rb") as handle:
        response = client.post(
            f"/api/v1/tasks/{task_id}/artifacts",
            files={"file": (path.name, handle, DOCX_MIME)},
            data={"role": role},
        )
    assert response.status_code == 201, response.text
    return response.json()


def _pending(client: TestClient, task_id: str) -> dict[str, Any]:
    body = client.get(f"/api/v1/tasks/{task_id}").json()
    assert body["pending_confirmation"] is not None, body
    return body["pending_confirmation"]


def _approve(client: TestClient, task_id: str) -> dict[str, Any]:
    pending = _pending(client, task_id)
    response = client.post(
        f"/api/v1/tasks/{task_id}/confirmations/{pending['id']}",
        json={"decision": "approved"},
    )
    assert response.status_code == 200, response.text
    return response.json()


def _prepare_rules_task(
    client: TestClient, tmp_path: Path, *, grant_export: bool = True, include_pdf: bool = False
) -> str:
    task_id = _create(client)
    _upload(client, task_id, build_template_docx(tmp_path / "template.docx"), "template")
    _upload(client, task_id, build_bad_thesis(tmp_path / "thesis.docx"), "thesis")
    _approve(client, task_id)  # task_plan
    _approve(client, task_id)  # inspection_review
    assert _pending(client, task_id)["kind"] == "rule_batch"
    _approve(client, task_id)  # rule_batch → audit_review
    if grant_export:
        # 导出必须有人批准过范围；除专门测“无授权被拒”的用例外，其余默认给上。
        grant_approval(client, task_id, "export_review", payload={"include_pdf": include_pdf})
    return task_id


def _download(client: TestClient, artifact_id: str) -> bytes:
    response = client.get(f"/api/v1/artifacts/{artifact_id}/download")
    assert response.status_code == 200, response.text
    return response.content


def _zip_names(data: bytes) -> set[str]:
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        return set(archive.namelist())


# ------------------------------------------------------------------ 用例


def test_export_preview_reports_scope_and_risks(agent_client: TestClient, tmp_path: Path) -> None:
    task_id = _prepare_rules_task(agent_client, tmp_path)
    audit = agent_client.get(f"/api/v1/tasks/{task_id}/audit").json()

    preview = agent_client.get(f"/api/v1/tasks/{task_id}/export-preview")
    assert preview.status_code == 200, preview.text
    body = preview.json()

    assert body["audit_checksum"]
    assert body["audit_counts"] == audit["counts"]
    assert body["source"]["name"] == "thesis.docx"
    assert body["derived"] is None
    assert body["pending_confirmation"]["kind"] == "audit_review"
    assert body["requires_acknowledgement"] is True
    assert any("原稿相同" in warning for warning in body["warnings"])
    assert body["redline_diff"] == {"included": False, "reason": "no_derived"}


def test_export_requires_acknowledgement_then_bundles_audit(
    agent_client: TestClient, tmp_path: Path
) -> None:
    task_id = _prepare_rules_task(agent_client, tmp_path, grant_export=False)

    refused = agent_client.post(f"/api/v1/tasks/{task_id}/exports", json={})
    assert refused.status_code == 409
    # 语义升级：以前靠客户端传 acknowledged_risks=true 放行，现在必须有人批准过导出范围。
    assert refused.json()["error"]["code"] == "export_review_required"

    grant_approval(agent_client, task_id, "export_review")
    created = agent_client.post(
        f"/api/v1/tasks/{task_id}/exports",
        json={"acknowledged_risks": True},
    )
    assert created.status_code == 201, created.text
    body = created.json()
    artifact = body["artifact"]
    assert artifact["kind"] == "export_bundle"
    assert artifact["origin"] == "export"
    assert artifact["media_type"] == "application/zip"
    assert artifact["download_path"]

    data = _download(agent_client, artifact["id"])
    assert _zip_names(data) == {
        "manifest.json",
        "audit.json",
        "changes.json",
        "changes.md",
        "documents/source.docx",
        "documents/result.docx",
        "reports/audit-report.html",
    }

    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        audit_json = json.loads(archive.read("audit.json"))
        changes = json.loads(archive.read("changes.json"))
        markdown = archive.read("changes.md").decode()
        source = archive.read("documents/source.docx")
        result = archive.read("documents/result.docx")
        for entry in manifest["contents"]:
            assert entry["sha256"] == hashlib.sha256(archive.read(entry["name"])).hexdigest()

    assert manifest["audit_checksum"] == audit_json["checksum"]
    assert manifest["acknowledged_risks"] is True
    assert manifest["rule_pack"]["version"] == 2
    assert changes["patch_plans"] == []
    assert "没有修复计划。" in markdown
    assert source == result, "没有派生稿时 result.docx 应与原稿相同"
    assert body["warnings"]


def test_export_includes_derived_document_and_changes(
    agent_client: TestClient, tmp_path: Path
) -> None:
    task_id = _prepare_rules_task(agent_client, tmp_path)
    plan = agent_client.post(f"/api/v1/tasks/{task_id}/changesets", json={"kind": "layout"})
    assert plan.status_code == 201, plan.text
    plan_id = plan.json()["id"]
    applied = agent_client.post(f"/api/v1/changesets/{plan_id}/apply")
    assert applied.status_code == 200, applied.text
    derived = applied.json()["artifact"]

    created = agent_client.post(
        f"/api/v1/tasks/{task_id}/exports",
        json={"acknowledged_risks": True},
    )
    assert created.status_code == 201, created.text
    data = _download(agent_client, created.json()["artifact"]["id"])

    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        result = archive.read("documents/result.docx")
        changes = json.loads(archive.read("changes.json"))
        manifest = json.loads(archive.read("manifest.json"))

    assert result == _download(agent_client, derived["id"]), "导出必须使用最新派生稿"
    result_entry = next(
        item for item in manifest["contents"] if item["name"] == "documents/result.docx"
    )
    assert result_entry["sha256"] == derived["sha256"]
    assert len(changes["patch_plans"]) == 1
    assert changes["patch_plans"][0]["status"] == "applied"
    assert changes["patch_plans"][0]["changes"], "变更日志不能只有计划没有实际变更"


def test_export_without_thesis_still_produces_audit_bundle(
    agent_client: TestClient,
) -> None:
    task_id = _create(agent_client)
    grant_approval(agent_client, task_id, "export_review")

    created = agent_client.post(
        f"/api/v1/tasks/{task_id}/exports",
        json={"acknowledged_risks": True},
    )
    assert created.status_code == 201, created.text
    body = created.json()
    assert any("没有论文原稿" in warning for warning in body["warnings"])

    data = _download(agent_client, body["artifact"]["id"])
    assert _zip_names(data) == {
        "manifest.json",
        "audit.json",
        "changes.json",
        "changes.md",
        "reports/audit-report.html",
    }


def test_export_pdf_reports_render_unavailable(agent_client: TestClient, tmp_path: Path) -> None:
    task_id = _prepare_rules_task(agent_client, tmp_path, include_pdf=True)

    response = agent_client.post(
        f"/api/v1/tasks/{task_id}/exports",
        json={"acknowledged_risks": True, "include_pdf": True},
    )

    if find_soffice() is None:
        assert response.status_code == 409
        assert response.json()["error"]["code"] == "render_unavailable"
    else:  # pragma: no cover - 依赖本机 LibreOffice
        assert response.status_code == 201
        data = _download(agent_client, response.json()["artifact"]["id"])
        assert "documents/result.pdf" in _zip_names(data)


def test_export_packaging_includes_pdf_and_page_images(
    agent_client: TestClient, tmp_path: Path, monkeypatch
) -> None:
    from render_engine import RenderResult

    def fake_render(source: Path, out_dir: Path, **kwargs: Any) -> RenderResult:
        out_dir.mkdir(parents=True, exist_ok=True)
        pdf = out_dir / f"{source.stem}.pdf"
        pdf.write_bytes(b"%PDF-1.4 fake")
        pages = out_dir / "pages"
        pages.mkdir()
        first = pages / "page-001.png"
        second = pages / "page-002.png"
        first.write_bytes(b"\x89PNG\r\n\x1a\npage-1")
        second.write_bytes(b"\x89PNG\r\n\x1a\npage-2")
        return RenderResult(pdf_path=pdf, page_images=(first, second), page_count=2)

    monkeypatch.setattr("app.api.exports.render_docx", fake_render)

    task_id = _prepare_rules_task(agent_client, tmp_path, include_pdf=True)
    created = agent_client.post(
        f"/api/v1/tasks/{task_id}/exports",
        json={"acknowledged_risks": True, "include_pdf": True},
    )
    assert created.status_code == 201, created.text
    data = _download(agent_client, created.json()["artifact"]["id"])

    names = _zip_names(data)
    assert {
        "documents/result.pdf",
        "documents/pages/page-001.png",
        "documents/pages/page-002.png",
    } <= names

    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        for entry in manifest["contents"]:
            assert entry["sha256"] == hashlib.sha256(archive.read(entry["name"])).hexdigest()


def _apply_patch_plan(client: TestClient, task_id: str) -> dict[str, Any]:
    plan = client.post(f"/api/v1/tasks/{task_id}/changesets", json={"kind": "layout"})
    assert plan.status_code == 201, plan.text
    plan_id = plan.json()["id"]
    applied = client.post(f"/api/v1/changesets/{plan_id}/apply")
    assert applied.status_code == 200, applied.text
    return applied.json()["artifact"]


def test_export_includes_redline_diff_docx(agent_client: TestClient, tmp_path: Path) -> None:
    from docx import Document
    from lxml.etree import fromstring

    task_id = _prepare_rules_task(agent_client, tmp_path)
    derived = _apply_patch_plan(agent_client, task_id)
    preview = agent_client.get(f"/api/v1/tasks/{task_id}/export-preview")
    assert preview.status_code == 200, preview.text
    preview_redline = preview.json()["redline_diff"]
    assert preview_redline["included"] is True
    assert preview_redline["path"] == "documents/redline-diff.docx"
    assert isinstance(preview_redline["text_changes"], int)
    assert isinstance(preview_redline["format_changes"], int)
    assert isinstance(preview_redline["skipped_complex"], int)
    assert preview_redline["text_changes"] + preview_redline["format_changes"] > 0
    created = agent_client.post(
        f"/api/v1/tasks/{task_id}/exports", json={"acknowledged_risks": True}
    )
    assert created.status_code == 201, created.text
    data = _download(agent_client, created.json()["artifact"]["id"])

    assert "documents/redline-diff.docx" in _zip_names(data)
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        changes = json.loads(archive.read("changes.json"))
        markdown = archive.read("changes.md").decode()
        redline_bytes = archive.read("documents/redline-diff.docx")
        result_bytes = archive.read("documents/result.docx")

    assert derived["sha256"] == hashlib.sha256(result_bytes).hexdigest()
    assert manifest["redline_diff"]["included"] is True
    assert manifest["redline_diff"]["path"] == "documents/redline-diff.docx"
    assert manifest["redline_diff"]["text_changes"] + manifest["redline_diff"]["format_changes"] > 0
    assert changes["redline_diff"]["included"] is True
    assert changes["redline_diff"]["path"] == "documents/redline-diff.docx"
    assert "## Word 修订对比稿" in markdown
    assert "documents/redline-diff.docx" in markdown
    entry = next(
        item for item in manifest["contents"] if item["name"] == "documents/redline-diff.docx"
    )
    assert entry["sha256"] == hashlib.sha256(redline_bytes).hexdigest()

    # 输出必须是合法 OOXML：python-docx / lxml 可重开，并带修订标记或修订摘要
    redline_path = tmp_path / "exported-redline.docx"
    redline_path.write_bytes(redline_bytes)
    document = Document(str(redline_path))
    assert document.paragraphs
    with zipfile.ZipFile(redline_path) as package:
        xml = package.read("word/document.xml")
    root = fromstring(xml)
    ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
    assert root.findall(".//w:ins", ns)


def test_export_records_redline_not_applicable_without_derived(
    agent_client: TestClient, tmp_path: Path
) -> None:
    task_id = _prepare_rules_task(agent_client, tmp_path)
    created = agent_client.post(
        f"/api/v1/tasks/{task_id}/exports", json={"acknowledged_risks": True}
    )
    assert created.status_code == 201, created.text
    data = _download(agent_client, created.json()["artifact"]["id"])

    assert "documents/redline-diff.docx" not in _zip_names(data)
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        changes = json.loads(archive.read("changes.json"))
        markdown = archive.read("changes.md").decode()
    assert manifest["redline_diff"] == {"included": False, "reason": "no_derived"}
    assert changes["redline_diff"]["included"] is False
    assert changes["redline_diff"]["reason"] == "no_derived"
    assert "未生成修订对比稿（no_derived）" in markdown


def test_redline_generation_failure_degrades_without_blocking_export(
    agent_client: TestClient, tmp_path: Path, monkeypatch
) -> None:
    task_id = _prepare_rules_task(agent_client, tmp_path)
    _apply_patch_plan(agent_client, task_id)

    def explode(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("redline boom")

    monkeypatch.setattr("app.api.exports.build_redline_bytes", explode)
    created = agent_client.post(
        f"/api/v1/tasks/{task_id}/exports", json={"acknowledged_risks": True}
    )
    assert created.status_code == 201, created.text
    body = created.json()
    assert any("Word 修订对比稿生成失败" in warning for warning in body["warnings"])

    data = _download(agent_client, body["artifact"]["id"])
    names = _zip_names(data)
    assert "documents/redline-diff.docx" not in names
    assert {"documents/source.docx", "documents/result.docx", "manifest.json"} <= names
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        changes = json.loads(archive.read("changes.json"))
    assert manifest["redline_diff"]["included"] is False
    assert manifest["redline_diff"]["reason"] == "generation_failed"
    assert manifest["redline_diff"]["error"] == "redline boom"
    assert changes["redline_diff"]["reason"] == "generation_failed"


def test_export_preview_reports_seven_item_preflight_checklist(
    agent_client: TestClient, tmp_path: Path
) -> None:
    task_id = _prepare_rules_task(agent_client, tmp_path)
    preview = agent_client.get(f"/api/v1/tasks/{task_id}/export-preview")
    assert preview.status_code == 200, preview.text
    checks = preview.json()["preflight_checks"]
    assert [item["key"] for item in checks] == [
        "p0_blockers",
        "object_integrity",
        "text_protection",
        "toc_refresh",
        "residual_marks",
        "numbering_closure",
        "layout_risk",
    ]
    for item in checks:
        assert item["label"]
        assert item["status"] in {"pass", "warn", "fail"}
        assert item["detail"]
        assert isinstance(item["count"], int)
        assert "locator" in item
    by_key = {item["key"]: item for item in checks}
    assert by_key["object_integrity"]["status"] == "pass"
    assert by_key["text_protection"]["status"] == "pass"
    assert by_key["text_protection"]["count"] == 0
    assert "删 0 字 / 增 0 字" in by_key["text_protection"]["detail"]


def test_export_preview_and_bundle_include_audit_report(
    agent_client: TestClient, tmp_path: Path
) -> None:
    task_id = _prepare_rules_task(agent_client, tmp_path)
    preview = agent_client.get(f"/api/v1/tasks/{task_id}/export-preview").json()

    report = agent_client.get(f"/api/v1/tasks/{task_id}/export-report")
    assert report.status_code == 200, report.text
    assert report.headers["content-type"].startswith("text/html")
    html = report.text
    assert "<!DOCTYPE html>" in html
    assert "@media print" in html
    assert "论文规范体检与修复审计报告" in html
    assert "交稿前 60 秒终审 Checklist（7 项）" in html
    assert "P0–P3 体检汇总" in html
    assert "对象零丢失凭证" in html
    assert preview["source"]["sha256"] in html
    assert "thesis.docx" in html
    assert "<script" not in html.lower()
    assert '"schema_version"' not in html

    created = agent_client.post(
        f"/api/v1/tasks/{task_id}/exports", json={"acknowledged_risks": True}
    )
    assert created.status_code == 201, created.text
    data = _download(agent_client, created.json()["artifact"]["id"])
    assert "reports/audit-report.html" in _zip_names(data)
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        report_bytes = archive.read("reports/audit-report.html")
    assert manifest["audit_report"] == "reports/audit-report.html"
    assert len(manifest["preflight_checks"]) == 7
    entry = next(
        item for item in manifest["contents"] if item["name"] == "reports/audit-report.html"
    )
    assert entry["sha256"] == hashlib.sha256(report_bytes).hexdigest()
    bundle_html = report_bytes.decode("utf-8")
    assert "论文规范体检与修复审计报告" in bundle_html
    assert "交稿前 60 秒终审 Checklist（7 项）" in bundle_html
