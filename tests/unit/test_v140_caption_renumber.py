"""v1.4.0-alpha：图表题注按章重编号、正文引用联动与文本框题注安全替换单测。"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import parse_xml
from docx.oxml.ns import qn
from docx.shared import Pt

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


def test_rewrite_space_padded_left_caption_centers_and_clears_indent(
    tmp_path: Path,
) -> None:
    source = tmp_path / "left_caption.docx"
    document = Document()
    paragraph = document.add_paragraph()
    paragraph.alignment = WD_ALIGN_PARAGRAPH.LEFT
    paragraph.paragraph_format.first_line_indent = Pt(24)
    paragraph.paragraph_format.left_indent = Pt(12)
    paragraph.add_run("                          ")
    paragraph.add_run("表3.1菜单表")
    assert paragraph._p.pPr is not None
    ind = paragraph._p.pPr.find(qn("w:ind"))
    assert ind is not None
    ind.set(qn("w:firstLineChars"), "200")
    ind.set(qn("w:leftChars"), "100")
    document.save(str(source))

    ir = _parse(source)
    caption_node = next(
        node
        for node in ir.of_kind(NodeKind.paragraph)
        if (node.text or "").strip() == "表3.1菜单表"
    )
    target = tmp_path / "centered.docx"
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
            )
        ],
    )

    patched_doc = Document(str(target))
    patched = next(p for p in patched_doc.paragraphs if p.text.strip() == "表 2.1 菜单表")
    assert patched.alignment == WD_ALIGN_PARAGRAPH.CENTER
    assert patched.paragraph_format.first_line_indent == Pt(0)
    assert patched.paragraph_format.left_indent == Pt(0)
    assert patched._p.pPr is not None
    jc = patched._p.pPr.find(qn("w:jc"))
    assert jc is not None
    assert jc.get(qn("w:val")) == "center"
    patched_ind = patched._p.pPr.find(qn("w:ind"))
    assert patched_ind is not None
    assert patched_ind.get(qn("w:firstLineChars")) is None
    assert patched_ind.get(qn("w:leftChars")) is None
    assert patched_ind.get(qn("w:firstLine")) == "0"
    assert patched_ind.get(qn("w:left")) == "0"


def test_rewrite_textbox_widens_vml_and_drawingml_to_avoid_clipping(
    tmp_path: Path,
) -> None:
    source = tmp_path / "narrow_textbox.docx"
    document = Document()
    holder = document.add_paragraph()
    namespaces = (
        'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
        'xmlns:v="urn:schemas-microsoft-com:vml" '
        'xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing" '
        'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
        'xmlns:wps="http://schemas.microsoft.com/office/word/2010/wordprocessingShape"'
    )
    vml_run = parse_xml(
        f"<w:r {namespaces}><w:pict>"
        '<v:shape id="tb-vml" style="position:absolute;left:0;width:41.4pt;height:27.85pt">'
        "<v:textbox><w:txbxContent><w:p><w:r><w:rPr><w:b/></w:rPr>"
        "<w:t>图3.5实体联系图</w:t></w:r></w:p></w:txbxContent></v:textbox>"
        "</v:shape></w:pict></w:r>"
    )
    drawing_run = parse_xml(
        f"<w:r {namespaces}><w:drawing><wp:inline>"
        '<wp:extent cx="525780" cy="353695"/>'
        '<a:graphic><a:graphicData uri="http://schemas.microsoft.com/office/word/2010/wordprocessingShape">'
        '<wps:wsp><wps:cNvSpPr txBox="1"/>'
        '<wps:spPr><a:xfrm><a:off x="100" y="200"/>'
        '<a:ext cx="525780" cy="353695"/></a:xfrm></wps:spPr>'
        "<wps:txbx><w:txbxContent><w:p><w:r><w:rPr><w:b/></w:rPr>"
        "<w:t>图3.5实体联系图</w:t></w:r></w:p></w:txbxContent></wps:txbx>"
        "<wps:bodyPr><a:noAutofit/></wps:bodyPr>"
        "</wps:wsp></a:graphicData></a:graphic></wp:inline></w:drawing></w:r>"
    )
    holder._p.append(vml_run)
    holder._p.append(drawing_run)
    document.save(str(source))

    ir = _parse(source)
    textbox_node = next(
        node for node in ir.of_kind(NodeKind.paragraph) if node.meta.get("textbox_captions")
    )
    target = tmp_path / "wide_textbox.docx"
    apply_patch(
        source=source,
        target=target,
        operations=[
            PatchOperation(
                op="rewrite_textbox",
                target_locator=textbox_node.locator.uri,
                old_value="图3.5实体联系图",
                new_value="图 4.1 实体联系图",
                rule_id="test.textbox",
            )
        ],
    )

    patched_doc = Document(str(target))
    patched_holder = next(
        p for p in patched_doc.paragraphs if next(p._p.iter(qn("w:txbxContent")), None) is not None
    )
    vml_ns = "urn:schemas-microsoft-com:vml"
    vml_shape = next(patched_holder._p.iter(f"{{{vml_ns}}}shape"))
    style = vml_shape.get("style")
    assert style is not None
    width_match = re.search(r"width:([0-9.]+)pt", style)
    assert width_match is not None
    new_vml_width = float(width_match.group(1))
    assert new_vml_width > 41.4
    assert new_vml_width >= 41.4 * 1.2

    wp_ns = "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"
    a_ns = "http://schemas.openxmlformats.org/drawingml/2006/main"
    wp_extent = next(patched_holder._p.iter(f"{{{wp_ns}}}extent"))
    a_extents = list(patched_holder._p.iter(f"{{{a_ns}}}ext"))
    assert len(a_extents) == 1
    a_ext = a_extents[0]
    new_anchor_cx = int(wp_extent.get("cx") or "0")
    new_shape_cx = int(a_ext.get("cx") or "0")
    assert new_anchor_cx == new_shape_cx
    assert new_shape_cx > 525780
    assert new_shape_cx >= int(525780 * 1.2)
    assert wp_extent.get("cy") == "353695"
    assert a_ext.get("cy") == "353695"

    off = next(patched_holder._p.iter(f"{{{a_ns}}}off"))
    assert off.get("x") == "100"
    assert off.get("y") == "200"
    assert len(list(patched_holder._p.iter(f"{{{a_ns}}}spAutoFit"))) == 1
    assert len(list(patched_holder._p.iter(f"{{{a_ns}}}noAutofit"))) == 0
    assert len(list(patched_holder._p.iter(qn("w:drawing")))) == 1
    assert len(list(patched_holder._p.iter(qn("w:pict")))) == 1

    box_texts = [
        "".join(t.text or "" for t in box.iter(qn("w:t")))
        for box in patched_holder._p.iter(qn("w:txbxContent"))
    ]
    assert box_texts == ["图 4.1 实体联系图", "图 4.1 实体联系图"]
    assert len(list(patched_holder._p.iter(qn("w:b")))) >= 2


def test_bare_figure_caption_number_is_reserved_without_duplicate(tmp_path: Path) -> None:
    path = _make_caption_docx(tmp_path / "bare.docx")
    document = Document(str(path))
    document.add_paragraph("5 系统实现", style="Heading 1")
    object_paragraph = document.add_paragraph()
    object_paragraph.add_run()._r.append(parse_xml(f'<w:pict xmlns:w="{_W_NS}"/>'))
    document.add_paragraph("5.1 已审核的资源管理界面")
    document.add_paragraph("图 5.2 资源管理界面")
    document.save(str(path))

    ir = _parse(path)
    heading = next(
        node for node in ir.of_kind(NodeKind.paragraph) if (node.text or "").strip() == "5 系统实现"
    )
    diagnosis = StructureDiagnosis(
        sections=[SectionRoleItem(section_index=0, role="body", reason="正文")],
        headings=[
            HeadingDiagnosis(
                locator=heading.locator.uri,
                level=1,
                current_text="5 系统实现",
                suggested_text="5 系统实现",
                action="keep",
                reason="无需修改",
            )
        ],
        non_body_locators=[],
    )
    captions, _references = build_caption_diagnosis(ir, diagnosis)
    target = next(c for c in captions if c.current_text == "图 5.2 资源管理界面")
    assert target.new_number == "5.2"
    assert target.action == "keep"
