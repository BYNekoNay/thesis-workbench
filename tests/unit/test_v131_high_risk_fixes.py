"""v1.3.1-rc 真实论文高危缺陷回归测试。

覆盖：
1. 多节论文按内容识别正文起始节，正文页码格式不被误判为 front_matter；
2. Normal 伪三级标题不被正文规则误伤，规划层剔除冲突补丁并在执行层写成黑体 14pt；
3. set_font_en 只改西文字体槽位，不丢失 w:eastAsia；
4. 修改共享页眉/页脚前先给后续链接节断链并拷贝原内容；
5. 公式题注只认真公式题注，普通编号列表/文献引用不误报；普通夹带插图降级原因细分。
"""

from __future__ import annotations

import base64
from io import BytesIO
from pathlib import Path
from typing import Any

from docx import Document
from docx.enum.section import WD_SECTION
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Inches, Pt

from app.agent.layout_plan import build_layout_operations
from docx_engine import parse_docx
from docx_engine.patches import PatchOperation, apply_patch
from rule_engine import (
    PackStatus,
    Rule,
    RulePack,
    RuleSource,
    RuleStatus,
    Severity,
    SourceKind,
    audit_document,
)
from rule_engine.checkers.common import _section_roles

_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
)


def _parse(path: Path):
    return parse_docx(path, filename=path.name, sha256="f" * 64, size_bytes=path.stat().st_size)


def _pack(rules: dict[str, Any]) -> RulePack:
    return RulePack(
        pack_id="v131",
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


def _set_run_fonts(run: Any, *, east_asia: str, latin: str) -> None:
    r_pr = run._element.get_or_add_rPr()
    r_fonts = r_pr.find(qn("w:rFonts"))
    if r_fonts is None:
        r_fonts = OxmlElement("w:rFonts")
        r_pr.append(r_fonts)
    r_fonts.set(qn("w:eastAsia"), east_asia)
    r_fonts.set(qn("w:ascii"), latin)
    r_fonts.set(qn("w:hAnsi"), latin)


def _add_page_number_footer(section: Any) -> None:
    footer = section.footer
    footer.is_linked_to_previous = False
    paragraph = footer.paragraphs[0] if footer.paragraphs else footer.add_paragraph()
    run = paragraph.add_run()
    begin = OxmlElement("w:fldChar")
    begin.set(qn("w:fldCharType"), "begin")
    instruction = OxmlElement("w:instrText")
    instruction.set(qn("xml:space"), "preserve")
    instruction.text = " PAGE "
    end = OxmlElement("w:fldChar")
    end.set(qn("w:fldCharType"), "end")
    run._r.append(begin)
    run._r.append(instruction)
    run._r.append(end)


def _set_page_number_format(section: Any, fmt: str, start: int | None = None) -> None:
    sect_pr = section._sectPr
    node = sect_pr.find(qn("w:pgNumType"))
    if node is None:
        node = OxmlElement("w:pgNumType")
        sect_pr.append(node)
    node.set(qn("w:fmt"), fmt)
    if start is not None:
        node.set(qn("w:start"), str(start))


def test_multi_section_body_sections_keep_decimal_page_numbers(tmp_path: Path) -> None:
    path = tmp_path / "multi_section.docx"
    document = Document()
    document.add_paragraph("本科毕业论文")

    for heading, body in (
        ("摘 要", "本文研究论文格式。"),
        ("ABSTRACT", "This paper studies formatting."),
        ("目 录", "1 绪论 ........ 1"),
    ):
        document.add_section(WD_SECTION.NEW_PAGE)
        document.add_paragraph(heading)
        document.add_paragraph(body)

    chapters = [
        "1 绪论",
        "2 相关技术介绍",
        "3 系统分析",
        "4 系统设计",
        "5 系统实现",
        "6 系统测试",
        "结论",
        "参考文献",
    ]
    for index, title in enumerate(chapters):
        document.add_section(WD_SECTION.NEW_PAGE)
        document.add_heading(title, level=1)
        if title == "参考文献":
            document.add_paragraph("[1] 张三. 论文格式研究[J]. 2020.")
        else:
            document.add_paragraph(f"第 {index + 1} 节正文内容。")

    assert len(document.sections) == 12
    for index, section in enumerate(document.sections):
        if index == 0:
            continue
        if index < 4:
            _set_page_number_format(section, "upperRoman", 1 if index == 1 else None)
        else:
            _set_page_number_format(section, "decimal", 1 if index == 4 else None)
        _add_page_number_footer(section)
    document.save(str(path))

    ir = _parse(path)
    assert (
        _section_roles(ir)
        == ["cover", "front_matter", "front_matter", "front_matter"] + ["body"] * 8
    )
    assert all(
        str(ir.sections[index].page_number_format).lower() == "decimal" for index in range(4, 12)
    )
    assert all(ir.sections[index].has_page_number for index in range(1, 12))

    pack = _pack(
        {
            "page.footer.page_number": {"front_matter": True, "body": True},
            "page.footer.number_format": {"front_matter": "upperRoman", "body": "decimal"},
            "page.sections.body_page_number_start": 1,
        }
    )
    report = audit_document(ir, pack)
    assert report.findings == ()
    operations, skipped = build_layout_operations(report.to_dict()["findings"], set())
    assert operations == []
    assert skipped == []


def test_pseudo_heading_excluded_from_body_and_style_switch_resolves_conflict(
    tmp_path: Path,
) -> None:
    path = tmp_path / "pseudo_heading.docx"
    document = Document()
    document.add_heading("1 绪论", level=1)
    body_paragraph = document.add_paragraph()
    body_run = body_paragraph.add_run("正文内容。")
    body_run.font.size = Pt(12)
    _set_run_fonts(body_run, east_asia="宋体", latin="Times New Roman")
    pseudo = document.add_paragraph()
    pseudo_run = pseudo.add_run("2.2.1 JDBC")
    pseudo_run.font.size = Pt(14)
    _set_run_fonts(pseudo_run, east_asia="黑体", latin="黑体")
    document.save(str(path))

    pack = _pack(
        {
            "styles.body.size_pt": 12.0,
            "styles.body.font_cn": "宋体",
            "headings.numbering": "arabic-multilevel",
            "styles.heading_3.size_pt": 14.0,
            "styles.heading_3.font_cn": "黑体",
            "styles.heading_3.font_en": "Times New Roman",
            "styles.heading_3.bold": False,
        }
    )
    ir = _parse(path)
    assert "Heading 3" in ir.styles_detail
    report = audit_document(ir, pack)
    findings = report.to_dict()["findings"]
    pseudo_locator = "docx:body/p[2]"
    pseudo_findings = [item for item in findings if item["locator"] == pseudo_locator]
    assert [item["rule_path"] for item in pseudo_findings] == ["headings.numbering"]
    assert pseudo_findings[0]["expected"] == "Heading 3"
    assert not any(item["rule_path"].startswith("styles.body.") for item in pseudo_findings), (
        "伪标题不能再被正文规则下发 12pt 宋体"
    )

    conflict = {
        "rule_path": "styles.body.size_pt",
        "locator": pseudo_locator,
        "fixable": True,
        "current": 14.0,
        "expected": 12.0,
        "message": "模拟正文检查器误下发的正文补丁",
    }
    operations, skipped = build_layout_operations([*findings, conflict], set(), rules=pack.rules)
    assert any("剔除正文样式补丁" in item["reason"] for item in skipped)
    locator_ops = [item for item in operations if item["target_locator"] == pseudo_locator]
    assert any(item["op"] == "set_paragraph_style" for item in locator_ops)
    font_ops = [item for item in locator_ops if item["op"] == "set_run_font"]
    assert len(font_ops) == 1
    assert font_ops[0]["new_value"] == {
        "size_pt": 14.0,
        "font_cn": "黑体",
        "font_en": "Times New Roman",
        "bold": False,
    }

    target = tmp_path / "pseudo_heading_patched.docx"
    apply_patch(
        source=path,
        target=target,
        operations=[PatchOperation.from_dict(item) for item in operations],
        rules=pack.rules,
    )
    patched_ir = _parse(target)
    node = next(item for item in patched_ir.nodes if item.locator.uri == pseudo_locator)
    assert node.level == 3
    assert node.style == "Heading 3"
    typography = node.meta["typography"]
    assert typography["sizes_pt"] == [14.0]
    assert "黑体" in typography["fonts_cn"]
    assert "Times New Roman" in typography["fonts_latin"]
    assert typography["bold_all"] is False

    patched_document = Document(str(target))
    run_element = patched_document.paragraphs[2].runs[0]._element
    r_pr = run_element.rPr
    assert r_pr is not None
    r_fonts = r_pr.find(qn("w:rFonts"))
    assert r_fonts is not None
    assert r_fonts.get(qn("w:eastAsia")) == "黑体"
    assert r_fonts.get(qn("w:ascii")) == "Times New Roman"
    bold_node = r_pr.find(qn("w:b"))
    assert bold_node is not None and bold_node.get(qn("w:val")) == "0"

    assert audit_document(patched_ir, pack).findings == ()


def test_set_font_en_keeps_existing_east_asia_font(tmp_path: Path) -> None:
    source = tmp_path / "font_en.docx"
    document = Document()
    paragraph = document.add_paragraph()
    run = paragraph.add_run("摘 要")
    run.font.size = Pt(16)
    _set_run_fonts(run, east_asia="黑体", latin="宋体")
    document.save(str(source))

    target = tmp_path / "font_en_patched.docx"
    apply_patch(
        source=source,
        target=target,
        operations=[
            PatchOperation(
                op="set_run_font",
                target_locator="docx:body/p[0]",
                old_value="宋体",
                new_value={"font_en": "Times New Roman"},
                rule_id="styles.heading_1.font_en",
            )
        ],
    )
    patched = Document(str(target))
    r_pr = patched.paragraphs[0].runs[0]._element.rPr
    assert r_pr is not None
    r_fonts = r_pr.find(qn("w:rFonts"))
    assert r_fonts is not None
    assert r_fonts.get(qn("w:eastAsia")) == "黑体"
    assert r_fonts.get(qn("w:ascii")) == "Times New Roman"
    assert r_fonts.get(qn("w:hAnsi")) == "Times New Roman"


def test_modifying_shared_footer_preserves_page_fields_in_linked_sections(tmp_path: Path) -> None:
    source = tmp_path / "shared_footer.docx"
    document = Document()
    document.add_paragraph("本科毕业论文")
    section0 = document.sections[0]
    _add_page_number_footer(section0)
    for title in ("1 绪论", "2 相关技术介绍"):
        document.add_section(WD_SECTION.NEW_PAGE)
        document.add_heading(title, level=1)
        document.add_paragraph("正文内容。")
    document.save(str(source))

    reloaded = Document(str(source))
    assert reloaded.sections[1].footer.is_linked_to_previous is True
    assert reloaded.sections[2].footer.is_linked_to_previous is True
    before = _parse(source)
    assert all(section.has_page_number for section in before.sections)

    target = tmp_path / "shared_footer_patched.docx"
    apply_patch(
        source=source,
        target=target,
        operations=[
            PatchOperation(
                op="set_section_footer",
                target_locator="docx:section[0]",
                old_value=True,
                new_value={"page_number": False},
                rule_id="page.footer.page_number",
            )
        ],
    )
    patched = _parse(target)
    assert patched.sections[0].has_page_number is False
    assert patched.sections[1].has_page_number is True
    assert patched.sections[2].has_page_number is True

    patched_doc = Document(str(target))
    for index in (1, 2):
        instructions = [
            (node.text or "").strip().upper()
            for node in patched_doc.sections[index].footer._element.iter(qn("w:instrText"))
        ]
        assert "PAGE" in instructions

    pack = _pack({"page.footer.page_number": {"cover": False, "body": True}})
    report = audit_document(patched, pack)
    assert [item for item in report.findings if item.severity is Severity.P1] == []
    assert report.findings == ()


def test_equation_caption_ignores_numbered_lists_and_reference_entries(tmp_path: Path) -> None:
    path = tmp_path / "equation_caption.docx"
    document = Document()
    document.add_paragraph("（1）当时我们采用了该方法。")
    document.add_paragraph("（1）王萼芳．高等代数．北京：高等教育出版社．")
    document.add_paragraph("(7.6)的特征多项式用于判断矩阵性质。")
    document.add_paragraph("（1.1）")
    document.add_heading("参考文献", level=1)
    document.add_paragraph("[1] 王萼芳. (7.6)的特征多项式方法[M]. 北京: 高等教育出版社, 2020.")
    document.save(str(path))

    ir = _parse(path)
    pack = _pack({"equations.caption.prefix": "式"})
    findings = [
        item
        for item in audit_document(ir, pack).findings
        if item.rule_path == "equations.caption.prefix"
    ]
    assert len(findings) == 1
    assert findings[0].locator.endswith("p[3]")
    assert findings[0].current == "（1"


def test_embedded_ordinary_figure_fixed_line_spacing_reason_code(tmp_path: Path) -> None:
    source = tmp_path / "embedded_figure.docx"
    document = Document()
    paragraph = document.add_paragraph("如图所示 ")
    paragraph.add_run().add_picture(BytesIO(_PNG), width=Inches(2), height=Inches(1))
    document.save(str(source))

    target = tmp_path / "embedded_figure_patched.docx"
    outcome = apply_patch(
        source=source,
        target=target,
        operations=[
            PatchOperation(
                op="set_line_spacing",
                target_locator="docx:body/p[0]",
                old_value=12.0,
                new_value={"exact_pt": 20.0},
                rule_id="styles.body.line_spacing_pt",
            )
        ],
    )
    change = outcome.changes[0]
    assert change.get("degraded") is True
    assert change.get("degrade_reason") == "embedded_object_fixed_line_spacing"
    assert change.get("line_spacing_rule") == "at_least"
    assert change.get("degraded_paragraphs") == 1
