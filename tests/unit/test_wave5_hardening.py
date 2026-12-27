"""Wave 5 回归：解析保真、论文规范覆盖、分节页眉页码与补丁闭环。"""

from __future__ import annotations

import base64
from pathlib import Path
from typing import Any

import docx
import pytest
from docx.enum.section import WD_SECTION
from docx.oxml import OxmlElement, parse_xml
from docx.oxml.ns import qn

from app.agent.layout_plan import build_layout_operations
from docx_engine import parse_docx
from docx_engine.patches import PatchOperation, apply_patch
from docx_engine.preview import build_preview
from rule_engine import (
    PackStatus,
    Rule,
    RulePack,
    RuleSource,
    RuleStatus,
    SourceKind,
    audit_document,
)

_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
)


def _parse(path: Path):
    return parse_docx(path, filename=path.name, sha256="e" * 64, size_bytes=path.stat().st_size)


def _pack(rules: dict[str, Any]) -> RulePack:
    return RulePack(
        pack_id="wave5",
        version=1,
        status=PackStatus.confirmed,
        rules={
            path: Rule(
                path=path,
                value=value,
                status=RuleStatus.confirmed,
                source=RuleSource(file="规范.docx", quote="规范原文", kind=SourceKind.template),
            )
            for path, value in rules.items()
        },
    )


def test_parser_and_preview_figure_ids_match_with_fallback_and_vml(tmp_path: Path) -> None:
    path = tmp_path / "figures.docx"
    image = tmp_path / "one.png"
    image.write_bytes(_PNG)
    document = docx.Document()
    document.add_picture(str(image))

    # VML 占位图：没有 r:embed，仍应生成 figure[0] 与预览占位块。
    vml_paragraph = document.add_paragraph()
    vml_paragraph._p.append(OxmlElement("w:pict"))

    # AlternateContent 的 Fallback 是同一张图的兼容副本，不能重复计数。
    document.add_picture(str(image))
    picture_paragraph = document.paragraphs[-1]
    drawing = picture_paragraph._p.find(qn("w:r")).find(qn("w:drawing"))
    assert drawing is not None
    picture_paragraph._p.remove(picture_paragraph._p.find(qn("w:r")))
    _MC_NS = 'xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006" '
    _W_NS = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
    fallback = parse_xml(f"<mc:Fallback {_MC_NS}{_W_NS}><w:pict/></mc:Fallback>")
    alternate = parse_xml(
        f'<mc:AlternateContent {_MC_NS}{_W_NS}><mc:Choice Requires="wps"/></mc:AlternateContent>'
    )
    choice = alternate.find("{http://schemas.openxmlformats.org/markup-compatibility/2006}Choice")
    assert choice is not None
    choice.append(drawing)
    alternate.append(fallback)
    run = OxmlElement("w:r")
    run.append(alternate)
    picture_paragraph._p.append(run)
    document.save(str(path))

    ir = _parse(path)
    ir_figures = [node.locator.uri for node in ir.nodes if node.kind.value == "figure"]
    preview = build_preview(path)
    preview_figures = [block for block in preview.blocks if block.kind == "figure"]

    assert ir_figures == [
        "docx:body/p[0]/figure[0]",
        "docx:body/p[1]/figure[0]",
        "docx:body/p[2]/figure[0]",
    ]
    assert len(preview_figures) == len(ir_figures)
    assert preview_figures[1].image_id is None
    assert preview_figures[0].image_id == preview_figures[2].image_id


def test_merged_table_cells_and_typography_rowspan(tmp_path: Path) -> None:
    path = tmp_path / "merged.docx"
    document = docx.Document()
    table = document.add_table(rows=3, cols=3)
    table.cell(0, 0).merge(table.cell(0, 2)).text = "实验结果"
    table.cell(1, 0).merge(table.cell(2, 0)).text = "方法A"
    table.cell(1, 1).text = "1"
    table.cell(1, 2).text = "2"
    table.cell(2, 1).text = "3"
    table.cell(2, 2).text = "4"
    document.save(str(path))

    ir = _parse(path)
    table_node = next(node for node in ir.nodes if node.kind.value == "table")
    assert table_node.text is not None
    assert "实验结果 | 实验结果" not in table_node.text
    assert table_node.text == "实验结果"
    assert table_node.meta["merged_cells"] == 2

    typography = table_node.meta["cell_typography"]
    first = next(cell for cell in typography if cell["row"] == 0 and cell["col"] == 0)
    assert (first["colspan"], first["rowspan"]) == (3, 1)
    merged = next(cell for cell in typography if cell["row"] == 1 and cell["col"] == 0)
    assert (merged["colspan"], merged["rowspan"]) == (1, 2)

    preview = build_preview(path)
    preview_table = next(block for block in preview.blocks if block.kind == "table")
    rows = [
        tuple((cell.text, cell.colspan, cell.rowspan) for cell in row)
        for row in preview_table.cells
    ]
    assert rows[0] == (("实验结果", 3, 1),)
    assert rows[1][0] == ("方法A", 1, 2)
    assert len(rows[2]) == 2


def test_table_equation_and_zero_numid(tmp_path: Path) -> None:
    path = tmp_path / "layout.docx"
    document = docx.Document()
    table = document.add_table(rows=1, cols=2)
    math = parse_xml(
        '<m:oMath xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math">'
        "<m:r><m:t>E=mc2</m:t></m:r></m:oMath>"
    )
    table.cell(0, 0).paragraphs[0]._p.append(math)
    table.cell(0, 1).text = "(1-1)"

    zero = document.add_paragraph("显式取消编号")
    p_pr = zero._p.get_or_add_pPr()
    num_pr = OxmlElement("w:numPr")
    num_id = OxmlElement("w:numId")
    num_id.set(qn("w:val"), "0")
    num_pr.append(num_id)
    p_pr.append(num_pr)
    document.save(str(path))

    ir = _parse(path)
    equations = [node for node in ir.nodes if node.kind.value == "equation"]
    assert [node.locator.uri for node in equations] == ["docx:body/tbl[0]/cell[0,0]/equation[0]"]
    zero_paragraph = next(node for node in ir.nodes if (node.text or "") == "显式取消编号")
    assert zero_paragraph.meta.get("numbered_list") is False


def test_keywords_separator_and_dual_structure_rules(tmp_path: Path) -> None:
    path = tmp_path / "keywords.docx"
    document = docx.Document()
    document.add_paragraph("摘要")
    document.add_paragraph("关键词：甲；乙；丙")
    document.add_paragraph("1 绪论")
    document.add_paragraph("正文内容。")
    document.save(str(path))

    ir = _parse(path)
    pack = _pack(
        {
            "keywords.zh.count_min": 2,
            "keywords.zh.count_max": 5,
            "keywords.zh.separator": "，",
            "structure.required_sections": ["参考文献"],
            "structure.required_front_matter": ["致谢"],
        }
    )
    findings = audit_document(ir, pack).findings
    by_rule = {finding.rule_path: finding for finding in findings}

    assert "keywords.zh.count_min" not in by_rule
    separator = by_rule["keywords.zh.separator"]
    assert separator.current == "；" and separator.expected == "，"
    assert "参考文献" in by_rule["structure.required_sections"].message
    assert "致谢" in by_rule["structure.required_front_matter"].message


def test_equation_caption_ignores_figure_and_flags_bare_number(tmp_path: Path) -> None:
    path = tmp_path / "captions.docx"
    document = docx.Document()
    document.add_paragraph("图1.1 分布式系统架构")
    document.add_paragraph("（1.1）")
    document.save(str(path))

    ir = _parse(path)
    pack = _pack({"equations.caption.prefix": "式"})
    findings = [
        f for f in audit_document(ir, pack).findings if f.rule_path == "equations.caption.prefix"
    ]

    messages = [finding.message for finding in findings]
    assert all("分布式系统架构" not in message for message in messages)
    assert len(findings) == 1
    assert findings[0].locator.endswith("p[1]")


def _sample_expected(path: str) -> Any:
    if path.endswith(".bold") or path.endswith("keep_with_next") or path == "tables.header_repeat":
        return True
    if path == "tables.style.three_line":
        return True
    if path == "page.size":
        return "A4"
    if path == "headings.numbering":
        return "标题2"
    if path == "tables.alignment":
        return "center"
    if path == "page.header.text":
        return "页眉"
    if path == "page.footer.page_number":
        return True
    if path == "page.footer.number_format":
        return "upperroman"
    if path.endswith("page_number_start") or path == "page.sections.body_page_number_start":
        return 1
    if path == "page.sections.start_new_page":
        return True
    if path.startswith("page.margins."):
        return 25.0
    if path.endswith("alignment"):
        return "center" if "heading" in path or "caption" in path else "justify"
    if "hanging_indent_pt" in path:
        return 21.0
    if path.endswith("first_line_indent_pt"):
        return -21.0
    if path.endswith("font_cn"):
        return "宋体" if "body" in path else "黑体"
    if path.endswith("font_en"):
        return "Times New Roman"
    if path.endswith(("size_pt", "_pt")):
        return 12.0 if "size_pt" in path else 16.0
    return "宋体"


def _all_fixable_paths() -> list[str]:
    paths: list[str] = []
    paths.extend(
        [
            "page.margins.top_mm",
            "page.margins.bottom_mm",
            "page.margins.left_mm",
            "page.margins.right_mm",
            "page.size",
            "headings.numbering",
            "page.header.text",
            "page.footer.page_number",
            "page.footer.number_format",
            "page.sections.start_new_page",
            "page.sections.page_number_start",
            "page.sections.body_page_number_start",
            "tables.alignment",
            "tables.header_repeat",
            "tables.style.three_line",
        ]
    )
    for path, suffixes in (
        (
            "styles.body",
            (
                "size_pt",
                "font_cn",
                "font_en",
                "line_spacing_pt",
                "alignment",
                "first_line_indent_pt",
                "space_before_pt",
                "space_after_pt",
            ),
        ),
        ("abstract.zh", ("size_pt", "font_cn", "line_spacing_pt")),
        ("keywords.zh", ("size_pt", "font_cn", "line_spacing_pt")),
        ("abstract.en", ("size_pt", "font_en", "line_spacing_pt")),
        ("keywords.en", ("size_pt", "font_en", "line_spacing_pt")),
        (
            "references.entry",
            (
                "size_pt",
                "font_cn",
                "font_en",
                "line_spacing_pt",
                "hanging_indent_pt",
                "first_line_indent_pt",
            ),
        ),
    ):
        for suffix in suffixes:
            paths.append(f"{path}.{suffix}")
    for level in (1, 2, 3):
        for suffix in (
            "size_pt",
            "font_cn",
            "font_en",
            "bold",
            "alignment",
            "space_before_pt",
            "space_after_pt",
            "line_spacing_pt",
            "keep_with_next",
        ):
            paths.append(f"styles.heading_{level}.{suffix}")
    for caption in ("figures.caption", "tables.caption"):
        for suffix in (
            "font_cn",
            "font_en",
            "size_pt",
            "bold",
            "alignment",
            "space_before_pt",
            "space_after_pt",
            "line_spacing_pt",
        ):
            paths.append(f"{caption}.{suffix}")
    for suffix in (
        "font_cn",
        "font_en",
        "size_pt",
        "bold",
        "alignment",
        "line_spacing_pt",
    ):
        paths.append(f"tables.cell.{suffix}")
    return paths


@pytest.mark.parametrize("rule_path", _all_fixable_paths())
def test_every_fixable_rule_has_executable_layout_operation(rule_path: str) -> None:
    locator = (
        "docx:body/tbl[0].cell[0,0]"
        if rule_path.startswith("tables.cell.")
        else ("docx:section[1]" if rule_path.startswith("page.") else "docx:body/p[0]")
    )
    finding = {
        "rule_path": rule_path,
        "locator": locator,
        "message": "测试问题",
        "current": None,
        "expected": _sample_expected(rule_path),
        "fixable": True,
    }
    ops, skipped = build_layout_operations([finding], set())
    assert ops, f"{rule_path} 声称 fixable 但未生成任何操作"
    assert not skipped, f"{rule_path} 被跳过：{skipped}"


def test_section_header_footer_repair_converges(tmp_path: Path) -> None:
    source = tmp_path / "sections.docx"
    document = docx.Document()
    document.add_paragraph("封面")
    front = document.add_section(WD_SECTION.NEW_PAGE)
    front.header.is_linked_to_previous = False
    front.header.paragraphs[0].text = "旧页眉"
    body = document.add_section(WD_SECTION.NEW_PAGE)
    body.header.is_linked_to_previous = False
    body.header.paragraphs[0].text = "旧页眉2"
    document.add_paragraph("正文")
    document.save(str(source))

    pack = _pack(
        {
            "page.footer.page_number": {"cover": False, "front_matter": True, "body": True},
            "page.footer.number_format": {"front_matter": "upperroman", "body": "decimal"},
            "page.sections.body_page_number_start": 1,
            "page.header.text": {
                "cover": None,
                "front_matter": "摘要页眉",
                "body": "正文页眉",
            },
        }
    )
    ir = _parse(source)
    report = audit_document(ir, pack)
    assert report.findings
    ops, skipped = build_layout_operations(
        [finding.to_dict() for finding in report.findings], set()
    )
    assert ops and not skipped

    target = tmp_path / "sections-fixed.docx"
    apply_patch(
        source=source,
        target=target,
        operations=[PatchOperation(**op) for op in ops],
    )
    repaired = _parse(target)
    assert repaired.sections[0].header_text in (None, "")
    assert repaired.sections[1].header_text == "摘要页眉"
    assert repaired.sections[1].has_page_number is True
    assert repaired.sections[1].page_number_format == "upperroman"
    assert repaired.sections[2].header_text == "正文页眉"
    assert repaired.sections[2].page_number_format == "decimal"
    assert audit_document(repaired, pack).findings == ()


def test_page_size_patch_is_supported(tmp_path: Path) -> None:
    source = tmp_path / "letter.docx"
    document = docx.Document()
    document.add_paragraph("正文")
    document.save(str(source))
    data = {
        "op": "set_page_size",
        "target_locator": "docx:section[0]",
        "old_value": None,
        "new_value": "A4",
        "rule_id": "page.size",
        "confidence": 1.0,
        "reversible": True,
    }
    target = tmp_path / "a4.docx"
    apply_patch(source=source, target=target, operations=[PatchOperation(**data)])
    section = _parse(target).sections[0]
    assert section.page_width_mm == pytest.approx(210.0, abs=0.5)
    assert section.page_height_mm == pytest.approx(297.0, abs=0.5)
