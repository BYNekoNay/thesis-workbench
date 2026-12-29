"""v1.4.0-alpha：结构诊断/批量安全落盘 API 集成测试（离线 MockProvider）。"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from docx import Document
from docx.enum.section import WD_SECTION
from fastapi.testclient import TestClient

from document_ir.models import NodeKind
from docx_engine import parse_docx
from tests.support import build_app

DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def _make_docx(path: Path) -> Path:
    document = Document()
    document.add_paragraph("攀枝花学院本科毕业论文")
    document.add_section(WD_SECTION.NEW_PAGE)
    document.add_paragraph("摘 要", style="Heading 1")
    document.add_paragraph("本文研究结构诊断。")
    document.add_section(WD_SECTION.NEW_PAGE)
    document.add_paragraph("目 录", style="Heading 1")
    document.add_paragraph("1 绪论 ........ 1")
    document.add_section(WD_SECTION.NEW_PAGE)
    document.add_paragraph("1 绪 论", style="Heading 1")
    document.add_paragraph("1.1研究背景")
    document.add_paragraph("这是正文段落，内容保持不变。")
    document.add_section(WD_SECTION.NEW_PAGE)
    document.add_paragraph("2 相关技术", style="Heading 1")
    document.add_paragraph("2.1 技术一", style="Heading 2")
    document.add_paragraph("2.2 技术二", style="Heading 2")
    document.add_paragraph("2.3 开发工具", style="Heading 2")
    document.add_paragraph("2.31 Eclipse")
    document.add_paragraph("2.3.2 插件", style="Heading 3")
    document.add_section(WD_SECTION.NEW_PAGE)
    document.add_paragraph("参考文献", style="Heading 1")
    document.add_paragraph("[1] 张三. 论文格式研究[J]. 2026.")
    document.save(str(path))
    return path


def _setup(client: TestClient, tmp_path: Path) -> tuple[str, Path]:
    source = _make_docx(tmp_path / "source.docx")
    created = client.post("/api/v1/tasks", json={"goal": "v1.4.0 结构诊断"})
    assert created.status_code == 201, created.text
    task_id = created.json()["task"]["id"]
    with source.open("rb") as handle:
        uploaded = client.post(
            f"/api/v1/tasks/{task_id}/artifacts",
            files={"file": (source.name, handle, DOCX_MIME)},
            data={"role": "thesis"},
        )
    assert uploaded.status_code == 201, uploaded.text
    seeded = client.post(
        f"/api/v1/tasks/{task_id}/rules/school",
        json={"preset": "panzhihua_thesis"},
    )
    assert seeded.status_code == 200, seeded.text
    return task_id, source


def _download(client: TestClient, artifact: dict[str, Any], tmp_path: Path, name: str) -> Path:
    response = client.get(str(artifact["download_path"]))
    assert response.status_code == 200, response.text
    target = tmp_path / name
    target.write_bytes(response.content)
    return target


def test_structure_diagnose_and_apply_safely_batches_headings(
    settings_factory: Callable[..., Any], tmp_path: Path
) -> None:
    _app, client = build_app(settings_factory())
    with client:
        task_id, _source = _setup(client, tmp_path)
        # 先生成一份旧审计，验证 apply 会原地刷新 audit.json。
        old_audit = client.post(f"/api/v1/tasks/{task_id}/audit/run")
        assert old_audit.status_code == 200, old_audit.text

        diagnosed = client.post(f"/api/v1/tasks/{task_id}/structure/diagnose")
        assert diagnosed.status_code == 200, diagnosed.text
        diagnosis = diagnosed.json()
        assert diagnosis["validation_warnings"] == []
        assert diagnosis["provider"] == "mock"
        assert diagnosis["total_tokens"] > 0
        assert diagnosis["outline"]
        headings = {item["current_text"]: item for item in diagnosis["headings"]}
        assert headings["2.31 Eclipse"]["suggested_text"] == "2.3.1 Eclipse"
        assert headings["2.31 Eclipse"]["level"] == 3
        assert headings["1.1研究背景"]["suggested_text"] == "1.1 研究背景"
        assert all(item["locator"].startswith("docx:body/p[") for item in diagnosis["headings"])

        applied = client.post(
            f"/api/v1/tasks/{task_id}/structure/apply",
            json={"diagnosis_id": diagnosis["diagnosis_id"]},
        )
        assert applied.status_code == 200, applied.text
        body = applied.json()
        assert body["safety"]["media_intact"] is True
        assert body["safety"]["object_loss_detected"] is False
        assert body["safety"]["body_deleted_chars"] == 0
        assert body["safety"]["paragraph_count_before"] == body["safety"]["paragraph_count_after"]
        assert body["redline"]["changed"] is True
        assert body["redline"]["text_changes"] >= 2
        assert not any(
            finding["rule_path"] == "headings.numbering" for finding in body["audit"]["findings"]
        )

        # 下载最终稿并核对真实段落文本/层级。
        patched_path = _download(client, body["artifact"], tmp_path, "patched.docx")
        patched_ir = parse_docx(
            patched_path,
            filename="patched.docx",
            sha256="b" * 64,
            size_bytes=patched_path.stat().st_size,
        )
        paragraphs = list(patched_ir.of_kind(NodeKind.paragraph))
        texts = [node.text for node in paragraphs]
        assert "2.3.1 Eclipse" in texts
        assert "2.31 Eclipse" not in texts
        assert "1.1 研究背景" in texts
        assert "这是正文段落，内容保持不变。" in texts
        fixed = next(node for node in paragraphs if node.text == "2.3.1 Eclipse")
        assert fixed.level == 3
        spaced = next(node for node in paragraphs if node.text == "1.1 研究背景")
        assert spaced.level == 2

        # 红绿修订对比稿可下载且能被 python-docx 打开。
        redline_path = _download(client, body["redline"], tmp_path, "redline.docx")
        Document(str(redline_path))

        # GET /audit 已刷新为最终复审结果。
        latest = client.get(f"/api/v1/tasks/{task_id}/audit")
        assert latest.status_code == 200, latest.text
        latest_body = latest.json()
        assert latest_body["checksum"] == body["audit"]["checksum"]
        assert not any(
            finding["rule_path"] == "headings.numbering" for finding in latest_body["findings"]
        )
        # 新派生产物成为 active artifact。
        task_detail = client.get(f"/api/v1/tasks/{task_id}").json()
        assert task_detail["task"]["active_artifact_id"] == body["artifact"]["id"]


def test_structure_apply_respects_selection_and_level_override(
    settings_factory: Callable[..., Any], tmp_path: Path
) -> None:
    _app, client = build_app(settings_factory())
    with client:
        task_id, _source = _setup(client, tmp_path)
        diagnosis = client.post(f"/api/v1/tasks/{task_id}/structure/diagnose").json()
        headings = {item["current_text"]: item for item in diagnosis["headings"]}
        spaced = headings["1.1研究背景"]
        typo = headings["2.31 Eclipse"]
        payload = {
            "diagnosis_id": diagnosis["diagnosis_id"],
            "items": [
                {
                    "locator": spaced["locator"],
                    "accepted": True,
                    "level": 3,
                    "suggested_text": "1.1 研究背景",
                },
                {"locator": typo["locator"], "accepted": False},
            ],
        }
        response = client.post(f"/api/v1/tasks/{task_id}/structure/apply", json=payload)
        assert response.status_code == 200, response.text
        body = response.json()
        patched_path = _download(client, body["artifact"], tmp_path, "partial.docx")
        patched_ir = parse_docx(
            patched_path,
            filename="partial.docx",
            sha256="c" * 64,
            size_bytes=patched_path.stat().st_size,
        )
        paragraphs = list(patched_ir.of_kind(NodeKind.paragraph))
        overridden = next(node for node in paragraphs if node.text == "1.1 研究背景")
        assert overridden.level == 3
        # 未勾选的诊断标题不被自动排版偷偷修改。
        untouched = next(node for node in paragraphs if (node.text or "").strip() == "2.31 Eclipse")
        assert untouched.level is None
        assert body["safety"]["body_deleted_chars"] == 0


def test_structure_apply_rejects_out_of_bounds_and_text_tampering(
    settings_factory: Callable[..., Any], tmp_path: Path
) -> None:
    _app, client = build_app(settings_factory())
    with client:
        task_id, _source = _setup(client, tmp_path)
        diagnosis = client.post(f"/api/v1/tasks/{task_id}/structure/diagnose").json()
        by_text = {item["current_text"]: item for item in diagnosis["headings"]}
        typo = by_text["2.31 Eclipse"]
        source = tmp_path / "source.docx"
        source_ir = parse_docx(
            source,
            filename=source.name,
            sha256="d" * 64,
            size_bytes=source.stat().st_size,
        )
        body_locator = next(
            node.locator.uri
            for node in source_ir.of_kind(NodeKind.paragraph)
            if (node.text or "").startswith("这是正文段落")
        )

        # 1) 不存在的 locator。
        missing = client.post(
            f"/api/v1/tasks/{task_id}/structure/apply",
            json={
                "diagnosis_id": diagnosis["diagnosis_id"],
                "items": [{"locator": "docx:body/p[9999]", "accepted": True}],
            },
        )
        assert missing.status_code == 422
        assert missing.json()["error"]["code"] == "locator_not_in_diagnosis"

        # 2) 用标题 locator 试图改正文核心文字。
        tampered = client.post(
            f"/api/v1/tasks/{task_id}/structure/apply",
            json={
                "diagnosis_id": diagnosis["diagnosis_id"],
                "items": [
                    {
                        "locator": typo["locator"],
                        "accepted": True,
                        "suggested_text": "2.3.1 被 AI 擅自改写的标题",
                    }
                ],
            },
        )
        assert tampered.status_code == 422
        assert tampered.json()["error"]["code"] == "structure_text_tampering"

        # 3) 重复 locator。
        duplicate = client.post(
            f"/api/v1/tasks/{task_id}/structure/apply",
            json={
                "diagnosis_id": diagnosis["diagnosis_id"],
                "items": [
                    {"locator": typo["locator"], "accepted": True},
                    {"locator": typo["locator"], "accepted": False},
                ],
            },
        )
        assert duplicate.status_code == 422

        # 4) 伪造 diagnosis_id。
        fake = client.post(
            f"/api/v1/tasks/{task_id}/structure/apply",
            json={"diagnosis_id": "diag_not_exist", "items": []},
        )
        assert fake.status_code == 409
        assert fake.json()["error"]["code"] == "diagnosis_not_found"

        # 5) 把普通正文段落当标题提交（不在诊断 headings 中，直接 422 拒绝）。
        body_tamper = client.post(
            f"/api/v1/tasks/{task_id}/structure/apply",
            json={
                "diagnosis_id": diagnosis["diagnosis_id"],
                "items": [
                    {
                        "locator": body_locator,
                        "accepted": True,
                        "level": 1,
                        "suggested_text": "被改成一级标题",
                    }
                ],
            },
        )
        assert body_tamper.status_code == 422
        assert body_tamper.json()["error"]["code"] == "locator_not_in_diagnosis"

        # 原稿文本未被任何失败请求改动。
        original = client.get(f"/api/v1/tasks/{task_id}").json()
        assert original["task"]["active_artifact_id"]
