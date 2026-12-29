"""v1.4.0-alpha：图表题注按章重编号、正文引用联动与文本框题注安全替换单测。"""

from __future__ import annotations

from pathlib import Path

import pytest
from docx import Document
from docx.oxml import parse_xml
from docx.oxml.ns import qn

from app.agent.structure_diagnose import (
    HeadingDiagnosis,
    SectionRoleItem,
    StructureDiagnosis,
    build_caption_diagnosis,
    caption_core_title,
)
from document_ir.models import NodeKind
from docx_engine import parse_docx
from docx_engine.patches import PatchError, PatchOperation, apply_patch

_W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"


def _make_caption_docx(path: Path) -> Path:
    document = Document()
    document.add_paragraph("2 系统设计", style="Heading 1")
    document.add_paragraph("2.1 总体设计", style="Heading 2")
    document.add_paragraph("表3.1菜单表")
    document.add_paragraph("菜单表的结构及相关说明如表3.1所示。")
    document.add_paragraph("表3.2用户表")
    document.add_paragraph("用户表的结构及相关说明如表3.2所示。")
    # 两个同号旧图题注（模拟漏点/重号），正文按就近上下文联动到最近的题注。
    document.add_paragraph("图3.5实体联系图")
    document.add_paragraph("图3.5实体联系图")
    document.add_paragraph("如图3.5所示，这是另一张图的旧编号。")
    # 图形文本框题注（w:txbxContent）与承载图形。
    holder = document.add_paragraph()
    run = holder.add_run()
    run.bold = True
    run.font.size = None
    drawing = parse_xml(f'<w:pict xmlns:w="{_W_NS}"/>')
    run._r.append(drawing)
    textbox = parse_xml(
        f'<w:txbxContent xmlns:w="{_W_NS}"><w:p><w:r><w:rPr><w:b/></w:rPr>'
        "<w:t>图3.5实体联系图</w:t></w:r></w:p></w:txbxContent>"
    )
    run._r.append(textbox)
    document.save(str(path))
    return path


def _parse(path: Path):
    return parse_docx(path, filename=path.name, sha256="e" * 64, size_bytes=path.stat().st_size)


def _diagnosis_for(ir) -> StructureDiagnosis:
    paragraphs = list(ir.of_kind(NodeKind.paragraph))
    chapter = next(node for node in paragraphs if node.text == "2 系统设计")
    return StructureDiagnosis(
        sections=[SectionRoleItem(section_index=0, role="body", reason="正文")],
        headings=[
            HeadingDiagnosis(
                locator=chapter.locator.uri,
                level=1,
                current_text="2 系统设计",
                suggested_text="2 系统设计",
                action="keep",
                reason="章标题",
            )
        ],
        non_body_locators=[],
    )


def test_caption_renumber_and_reference_linkage_are_deterministic(tmp_path: Path) -> None:
    ir = _parse(_make_caption_docx(tmp_path / "captions.docx"))
    diagnosis = _diagnosis_for(ir)
    captions, references = build_caption_diagnosis(ir, diagnosis)

    by_current = {(item.kind, item.current_text): item for item in captions}
    table1 = next(item for item in captions if item.current_text == "表3.1菜单表")
    assert table1.suggested_text == "表 2.1 菜单表"
    assert table1.action == "renumber"
    table2 = next(item for item in captions if item.current_text == "表3.2用户表")
    assert table2.suggested_text == "表 2.2 用户表"

    box = next(item for item in captions if item.textbox)
    assert box.locator.endswith("p[9]")
    assert box.textbox_index == 0
    assert box.current_text == "图3.5实体联系图"
    assert box.suggested_text == "图 2.3 实体联系图"

    normal_figures = [item for item in captions if item.kind == "figure" and not item.textbox]
    assert [item.suggested_text for item in normal_figures] == [
        "图 2.1 实体联系图",
        "图 2.2 实体联系图",
    ]
    assert len(references) == 2
    assert any(
        item.current_token == "表3.1"
        and item.suggested_token == "表 2.1"
        and item.suggested_text == "菜单表的结构及相关说明如表 2.1 所示。"
        for item in references
    )
    assert any(
        item.current_token == "表3.2"
        and item.suggested_text == "用户表的结构及相关说明如表 2.2 所示。"
        for item in references
    )
    assert not any(item.current_token == "图3.5" for item in references)
    assert by_current[("table", "表3.1菜单表")].old_number == "3.1"
    assert caption_core_title("表3.1菜单表") == "菜单表"


def test_caption_plan_skips_ambiguous_reference_without_unique_nearest_context(
    tmp_path: Path,
) -> None:
    path = tmp_path / "ambiguous.docx"
    document = Document()
    document.add_paragraph("2 系统设计", style="Heading 1")
    document.add_paragraph("图3.5实体联系图")
    document.add_paragraph("如图3.5所示。")  # 与前后两个题注等距，应保守跳过
    document.add_paragraph("图3.5实体联系图")
    document.save(str(path))
    ir = _parse(path)
    captions, references = build_caption_diagnosis(ir, _diagnosis_for(ir))
    assert len(captions) == 2
    assert references == []


def test_rewrite_caption_and_textbox_preserve_style_and_graphic(tmp_path: Path) -> None:
    source = _make_caption_docx(tmp_path / "src.docx")
    ir = _parse(source)
    paragraphs = list(ir.of_kind(NodeKind.paragraph))
    caption_node = next(node for node in paragraphs if node.text == "表3.1菜单表")
    textbox_node = next(node for node in paragraphs if node.meta.get("textbox_captions"))
    target = tmp_path / "dst.docx"
    apply_patch(
        source=source,
        target=target,
        operations=[
            PatchOperation(
                op="rewrite_caption_text",
                target_locator=caption_node.locator.uri,
                old_value="表3.1菜单表",
                new_value="表 2.1 菜单表",
                rule_id="test.caption",
            ),
            PatchOperation(
                op="rewrite_textbox",
                target_locator=textbox_node.locator.uri,
                old_value="图3.5实体联系图",
                new_value="图 2.1 实体联系图",
                rule_id="test.textbox",
            ),
        ],
    )
    patched = _parse(target)
    patched_paragraphs = list(patched.of_kind(NodeKind.paragraph))
    assert any(node.text == "表 2.1 菜单表" for node in patched_paragraphs)
    box_node = next(node for node in patched_paragraphs if node.meta.get("textbox_captions"))
    assert box_node.meta["textbox_captions"] == ["图 2.1 实体联系图"]

    document = Document(str(target))
    caption_para = next(p for p in document.paragraphs if p.text == "表 2.1 菜单表")
    assert caption_para.runs  # 保留原 run 结构
    holder = next(
        p for p in document.paragraphs if next(p._p.iter(qn("w:txbxContent")), None) is not None
    )
    assert any(True for _ in holder._p.iter(qn("w:pict")))
    box_rpr = next(iter(holder._p.iter(qn("w:txbxContent"))))
    assert any(True for _ in box_rpr.iter(qn("w:b")))
    box_text = "".join(node.text or "" for node in box_rpr.iter(qn("w:t")))
    assert box_text == "图 2.1 实体联系图"


def test_rewrite_caption_rejects_core_title_tampering(tmp_path: Path) -> None:
    source = _make_caption_docx(tmp_path / "src.docx")
    ir = _parse(source)
    caption_node = next(
        node for node in ir.of_kind(NodeKind.paragraph) if node.text == "表3.1菜单表"
    )
    with pytest.raises(PatchError) as exc_info:
        apply_patch(
            source=source,
            target=tmp_path / "bad.docx",
            operations=[
                PatchOperation(
                    op="rewrite_caption_text",
                    target_locator=caption_node.locator.uri,
                    old_value="表3.1菜单表",
                    new_value="表 2.1 被篡改的题名",
                    rule_id="test.caption",
                )
            ],
        )
    assert exc_info.value.code == "caption_core_changed"
    assert not (tmp_path / "bad.docx").exists()
