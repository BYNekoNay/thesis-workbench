"""v1.4.0-alpha：题注重编号/正文引用联动/文本框题注 API 集成测试（离线 MockProvider）。"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from docx import Document
from docx.oxml import parse_xml
from docx.oxml.ns import qn
from fastapi.testclient import TestClient

from document_ir.models import NodeKind
from docx_engine import parse_docx
from tests.support import build_app

DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
_W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"


def _make_docx(path: Path) -> Path:
    document = Document()
    document.add_paragraph("攀枝花学院本科毕业论文")
    document.add_paragraph("1 绪 论", style="Heading 1")
    document.add_paragraph("1.1 背景", style="Heading 2")
    document.add_paragraph("本文正文保持不变。")
    document.add_paragraph("2 系统设计", style="Heading 1")
    document.add_paragraph("2.1 总体设计", style="Heading 2")
    # 图形文本框题注（第 2 章第 1 张图）
    holder = document.add_paragraph()
    run = holder.add_run()
    run.bold = True
    run._r.append(parse_xml(f'<w:pict xmlns:w="{_W_NS}"/>'))
    run._r.append(
        parse_xml(
            f'<w:txbxContent xmlns:w="{_W_NS}"><w:p><w:r><w:t>图3.5实体联系图</w:t>'
            "</w:r></w:p></w:txbxContent>"
        )
    )
    # 普通图题注（第 2 章第 2 张图）
    document.add_paragraph("图3.5实体联系图")
    document.add_paragraph("如图3.5所示，系统包含多个实体。")
    document.add_paragraph("表3.1菜单表")
    document.add_paragraph("菜单表的结构及相关说明如表3.1所示。")
    document.add_paragraph("表3.2用户表")
    document.add_paragraph("用户表的结构及相关说明如表3.2所示。")
    document.add_paragraph("参考文献", style="Heading 1")
    document.add_paragraph("[1] 张三. 论文格式研究[J]. 2026.")
    document.save(str(path))
    return path


def _setup(client: TestClient, tmp_path: Path) -> tuple[str, Path]:
    source = _make_docx(tmp_path / "source.docx")
    created = client.post("/api/v1/tasks", json={"goal": "v1.4.0 图表题注联动"})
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


def test_structure_diagnose_captions_and_apply_renumber_with_references(
    settings_factory: Callable[..., Any], tmp_path: Path
) -> None:
    _app, client = build_app(settings_factory())
    with client:
        task_id, _source = _setup(client, tmp_path)
        diagnosed = client.post(f"/api/v1/tasks/{task_id}/structure/diagnose")
        assert diagnosed.status_code == 200, diagnosed.text
        diagnosis = diagnosed.json()
        captions = diagnosis["captions"]
        references = diagnosis["caption_references"]
        assert len(captions) == 4
        assert len(references) == 3

        box = next(item for item in captions if item["textbox"])
        assert box["current_text"] == "图3.5实体联系图"
        assert box["suggested_text"] == "图 2.1 实体联系图"
        assert any(
            item["current_text"] == "表3.1菜单表" and item["suggested_text"] == "表 2.1 菜单表"
            for item in captions
        )
        assert any(
            item["current_token"] == "表3.1"
            and item["suggested_text"] == "菜单表的结构及相关说明如表 2.1 所示。"
            for item in references
        )

        applied = client.post(
            f"/api/v1/tasks/{task_id}/structure/apply",
            json={"diagnosis_id": diagnosis["diagnosis_id"]},
        )
        assert applied.status_code == 200, applied.text
        body = applied.json()
        assert len(body["applied_captions"]) == 4
        assert len(body["applied_caption_references"]) == 3
        assert body["relations_summary"]["duplicate_number"] == 0
        assert body["relations_summary"]["caption_chapter_mismatch"] == 0
        assert body["relations_summary"]["numbering_gap"] == 0
        assert body["toc_refreshed"] is False
        assert body["toc_refresh_method"] == "dirty_flag_only"
        assert body["safety"]["media_intact"] is True
        assert body["safety"]["body_deleted_chars"] == 0
        assert body["safety"]["paragraph_count_before"] == body["safety"]["paragraph_count_after"]

        patched_path = _download(client, body["artifact"], tmp_path, "patched.docx")
        patched_ir = parse_docx(
            patched_path,
            filename="patched.docx",
            sha256="f" * 64,
            size_bytes=patched_path.stat().st_size,
        )
        paragraphs = list(patched_ir.of_kind(NodeKind.paragraph))
        texts = [node.text for node in paragraphs]
        assert "表 2.1 菜单表" in texts
        assert "表 2.2 用户表" in texts
        assert "图 2.2 实体联系图" in texts
        assert "菜单表的结构及相关说明如表 2.1 所示。" in texts
        assert "用户表的结构及相关说明如表 2.2 所示。" in texts
        assert "如图 2.2 所示，系统包含多个实体。" in texts
        assert "本文正文保持不变。" in texts
        box_node = next(node for node in paragraphs if node.meta.get("textbox_captions"))
        assert box_node.meta["textbox_captions"] == ["图 2.1 实体联系图"]
        # 文本框承载图形仍在。
        document = Document(str(patched_path))
        holder = next(
            p for p in document.paragraphs if next(p._p.iter(qn("w:txbxContent")), None) is not None
        )
        assert any(True for _ in holder._p.iter(qn("w:pict")))


def test_caption_selection_skips_linked_reference_and_rejects_invalid_ids(
    settings_factory: Callable[..., Any], tmp_path: Path
) -> None:
    _app, client = build_app(settings_factory())
    with client:
        task_id, _source = _setup(client, tmp_path)
        diagnosis = client.post(f"/api/v1/tasks/{task_id}/structure/diagnose").json()

        invalid = client.post(
            f"/api/v1/tasks/{task_id}/structure/apply",
            json={
                "diagnosis_id": diagnosis["diagnosis_id"],
                "captions": [{"id": "cap:docx:body/p[9999]", "accepted": True}],
            },
        )
        assert invalid.status_code == 422
        assert invalid.json()["error"]["code"] == "locator_not_in_diagnosis"

        payload = {
            "diagnosis_id": diagnosis["diagnosis_id"],
            "items": [],
            "captions": [
                {"id": item["id"], "accepted": bool(item["textbox"])}
                for item in diagnosis["captions"]
            ],
            "caption_references": [
                {"id": item["id"], "accepted": True} for item in diagnosis["caption_references"]
            ],
        }
        response = client.post(f"/api/v1/tasks/{task_id}/structure/apply", json=payload)
        assert response.status_code == 200, response.text
        body = response.json()
        assert [item["textbox"] for item in body["applied_captions"]] == [True]
        assert body["applied_caption_references"] == []
        assert any(
            "对应题注未勾选" in item.get("reason", "")
            for item in body["skipped_caption_references"]
        )
        patched_path = _download(client, body["artifact"], tmp_path, "partial-caption.docx")
        patched_ir = parse_docx(
            patched_path,
            filename="partial-caption.docx",
            sha256="1" * 64,
            size_bytes=patched_path.stat().st_size,
        )
        paragraphs = list(patched_ir.of_kind(NodeKind.paragraph))
        box_node = next(node for node in paragraphs if node.meta.get("textbox_captions"))
        assert box_node.meta["textbox_captions"] == ["图 2.1 实体联系图"]
        texts = [node.text for node in paragraphs]
        assert "表3.1菜单表" in texts
        assert "菜单表的结构及相关说明如表3.1所示。" in texts
