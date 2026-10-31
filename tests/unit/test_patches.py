"""补丁引擎与渲染：只写副本、失败可回滚、渲染缺失必须报不可用。"""

from __future__ import annotations

import hashlib
from pathlib import Path

import pymupdf
import pytest

from document_ir import NodeKind
from docx_engine import parse_docx
from docx_engine.patches import (
    PatchError,
    PatchOperation,
    apply_patch,
    parse_locator,
)
from render_engine import RenderUnavailable, convert_to_pdf, pdf_to_pngs
from tests.fixtures.docx_files import build_bad_thesis

MARGIN_OP = PatchOperation(
    op="set_margins",
    target_locator="docx:section[0]",
    old_value={"top": 20, "left": 20},
    new_value={"top": 25, "left": 30, "bottom": 25, "right": 25},
    rule_id="page.margins.top_mm",
)
FONT_OP = PatchOperation(
    op="set_run_font",
    target_locator="docx:body/p[1]",
    old_value=10.5,
    new_value={"size_pt": 12.0, "font_cn": "宋体"},
    rule_id="styles.body.size_pt",
)


def _parse(path: Path):
    return parse_docx(path, filename=path.name, sha256="a" * 64, size_bytes=path.stat().st_size)


def test_locator_parsing() -> None:
    assert parse_locator("docx:body/p[12]") == ("paragraph", 12)
    assert parse_locator("docx:body/tbl[2]") == ("table", 2)
    assert parse_locator("docx:section[0]") == ("section", 0)
    with pytest.raises(PatchError) as excinfo:
        parse_locator("pdf:page[1]")
    assert excinfo.value.code == "invalid_locator"


def test_patch_only_changes_planned_nodes(tmp_path: Path) -> None:
    source = build_bad_thesis(tmp_path / "source.docx")
    target = tmp_path / "patched.docx"
    before = hashlib.sha256(source.read_bytes()).hexdigest()

    outcome = apply_patch(source=source, target=target, operations=[MARGIN_OP, FONT_OP])

    assert hashlib.sha256(source.read_bytes()).hexdigest() == before, "原稿不能变"
    assert len(outcome.changes) == 2
    assert {change["locator"] for change in outcome.changes} == {
        "docx:section[0]",
        "docx:body/p[1]",
    }

    patched = _parse(target)
    section = patched.sections[0]
    assert section.margins_mm["top"] == pytest.approx(25.0, abs=0.2)
    assert section.margins_mm["left"] == pytest.approx(30.0, abs=0.2)

    body = next(
        node for node in patched.of_kind(NodeKind.paragraph) if node.locator.uri == "docx:body/p[1]"
    )
    assert body.meta["typography"]["sizes_pt"] == [12.0]

    # 计划外的问题仍然存在（题注位置没被顺手改掉）
    captions = [
        node
        for node in patched.nodes
        if node.meta.get("caption_candidate") and (node.text or "").startswith("图")
    ]
    assert captions, "题注不应被删除"


def test_same_plan_is_byte_identical(tmp_path: Path) -> None:
    source = build_bad_thesis(tmp_path / "source.docx")
    first = apply_patch(source=source, target=tmp_path / "a.docx", operations=[MARGIN_OP])
    second = apply_patch(source=source, target=tmp_path / "b.docx", operations=[MARGIN_OP])

    assert first.sha256 == second.sha256
    assert (tmp_path / "a.docx").read_bytes() == (tmp_path / "b.docx").read_bytes()


def test_rewrite_paragraph_changes_text_and_keeps_style(tmp_path: Path) -> None:
    source = build_bad_thesis(tmp_path / "source.docx")
    target = tmp_path / "rewritten.docx"
    before = hashlib.sha256(source.read_bytes()).hexdigest()
    operation = PatchOperation(
        op="rewrite_paragraph",
        target_locator="docx:body/p[1]",
        old_value="本文研究论文格式规范的自动化检查方法。",
        new_value="本文深入研究了论文格式规范的自动化检查方法。",
        rule_id="suggestion:sug_1",
    )

    outcome = apply_patch(source=source, target=target, operations=[operation])

    assert hashlib.sha256(source.read_bytes()).hexdigest() == before, "原稿不能变"
    assert outcome.changes[0]["new"] == "本文深入研究了论文格式规范的自动化检查方法。"
    patched = _parse(target)
    node = next(
        item for item in patched.of_kind(NodeKind.paragraph) if item.locator.uri == "docx:body/p[1]"
    )
    assert node.text == "本文深入研究了论文格式规范的自动化检查方法。"
    assert node.style == "Normal", "段落样式必须保留"
    original = next(
        item
        for item in _parse(source).of_kind(NodeKind.paragraph)
        if item.locator.uri == "docx:body/p[1]"
    )
    assert node.meta["typography"] == original.meta["typography"], "字符格式不应被段落重写顺手改掉"

    again = apply_patch(source=source, target=tmp_path / "again.docx", operations=[operation])
    assert again.sha256 == outcome.sha256, "同一份重写必须字节稳定"


def test_rewrite_paragraph_rejects_tables(tmp_path: Path) -> None:
    source = build_bad_thesis(tmp_path / "source.docx")
    operation = PatchOperation(
        op="rewrite_paragraph",
        target_locator="docx:body/tbl[0]",
        old_value="参数",
        new_value="参数表",
        rule_id="suggestion:sug_1",
    )
    with pytest.raises(PatchError) as excinfo:
        apply_patch(source=source, target=tmp_path / "bad.docx", operations=[operation])
    assert excinfo.value.code == "invalid_target"
    assert not (tmp_path / "bad.docx").exists(), "失败不能留下半成品"


def test_invalid_locator_leaves_no_target(tmp_path: Path) -> None:
    source = build_bad_thesis(tmp_path / "source.docx")
    target = tmp_path / "should-not-exist.docx"
    bad = PatchOperation(
        op="set_run_font",
        target_locator="docx:body/p[999]",
        old_value=None,
        new_value={"size_pt": 12.0},
        rule_id="styles.body.size_pt",
    )

    with pytest.raises(PatchError) as excinfo:
        apply_patch(source=source, target=target, operations=[bad])

    assert excinfo.value.code == "invalid_locator"
    assert not target.exists(), "失败不能留下半写入文件"


def test_unknown_style_leaves_no_target(tmp_path: Path) -> None:
    source = build_bad_thesis(tmp_path / "source.docx")
    target = tmp_path / "should-not-exist.docx"
    bad = PatchOperation(
        op="set_paragraph_style",
        target_locator="docx:body/p[1]",
        old_value="Normal",
        new_value="不存在的样式",
        rule_id="styles.body.style_name",
    )

    with pytest.raises(PatchError) as excinfo:
        apply_patch(source=source, target=target, operations=[bad])
    assert excinfo.value.code == "unknown_style"
    assert not target.exists()


def test_empty_plan_and_unsupported_op_are_rejected(tmp_path: Path) -> None:
    source = build_bad_thesis(tmp_path / "source.docx")
    with pytest.raises(PatchError) as excinfo:
        apply_patch(source=source, target=tmp_path / "x.docx", operations=[])
    assert excinfo.value.code == "empty_plan"

    with pytest.raises(PatchError) as excinfo:
        PatchOperation.from_dict({"op": "delete_paragraph", "target_locator": "docx:body/p[1]"})
    assert excinfo.value.code == "unsupported_operation"


def test_render_reports_unavailable_without_libreoffice(tmp_path: Path) -> None:
    source = build_bad_thesis(tmp_path / "source.docx")
    with pytest.raises(RenderUnavailable) as excinfo:
        convert_to_pdf(source, tmp_path / "out", soffice=tmp_path / "missing-soffice.exe")
    assert "LibreOffice" in str(excinfo.value)


def test_pdf_pages_are_rasterized(tmp_path: Path) -> None:
    pdf_path = tmp_path / "sample.pdf"
    document = pymupdf.open()
    for index in range(2):
        page = document.new_page()
        page.insert_text((72, 72), f"Page {index + 1}", fontsize=14)
    document.save(str(pdf_path))
    document.close()

    images = pdf_to_pngs(pdf_path, tmp_path / "pages")
    assert len(images) == 2
    assert all(image.exists() and image.stat().st_size > 0 for image in images)
