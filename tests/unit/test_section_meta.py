"""分节元数据：起始方式、页眉页脚距离、页码域，以及页码/页眉审计。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import docx
import pytest
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Mm

from document_ir import DocumentIR, SectionInfo, SourceInfo, SourceLocator
from docx_engine import parse_docx
from rule_engine import (
    PackStatus,
    Rule,
    RulePack,
    RuleSource,
    RuleStatus,
    SourceKind,
    audit_document,
)


def _add_page_field(footer: Any) -> None:
    run = footer.paragraphs[0].add_run()
    begin = OxmlElement("w:fldChar")
    begin.set(qn("w:fldCharType"), "begin")
    instr = OxmlElement("w:instrText")
    instr.set(qn("xml:space"), "preserve")
    instr.text = " PAGE "
    end = OxmlElement("w:fldChar")
    end.set(qn("w:fldCharType"), "end")
    run._r.append(begin)
    run._r.append(instr)
    run._r.append(end)


def test_parser_reads_section_start_and_page_number(tmp_path: Path) -> None:
    document = docx.Document()
    document.add_paragraph("正文")
    section = document.sections[0]
    section.header_distance = Mm(15)
    section.footer_distance = Mm(10)
    _add_page_field(section.footer)
    page_number = OxmlElement("w:pgNumType")
    page_number.set(qn("w:fmt"), "upperRoman")
    section._sectPr.append(page_number)
    path = tmp_path / "sections.docx"
    document.save(str(path))

    ir = parse_docx(path, filename=path.name, sha256="a" * 64, size_bytes=path.stat().st_size)
    info = ir.sections[0]
    assert info.start_type == "new_page"
    assert info.header_distance_mm == pytest.approx(15.0, abs=0.2)
    assert info.footer_distance_mm == pytest.approx(10.0, abs=0.2)
    assert info.has_page_number is True
    assert info.page_number_format == "upperroman"


def test_parser_detects_toc_field(tmp_path: Path) -> None:
    document = docx.Document()
    document.add_paragraph("正文")
    paragraph = document.add_paragraph()
    field = OxmlElement("w:fldSimple")
    field.set(qn("w:instr"), 'TOC \\o "1-3" \\h \\z \\u')
    paragraph._p.append(field)
    path = tmp_path / "toc.docx"
    document.save(str(path))

    ir = parse_docx(path, filename=path.name, sha256="a" * 64, size_bytes=path.stat().st_size)
    assert ir.source.has_toc is True


def _section(index: int, **overrides: Any) -> SectionInfo:
    values: dict[str, Any] = {
        "index": index,
        "locator": SourceLocator("docx", f"section[{index}]"),
        "page_width_mm": 210.0,
        "page_height_mm": 297.0,
        "margins_mm": {"top": 25.0, "bottom": 25.0, "left": 30.0, "right": 25.0},
    }
    values.update(overrides)
    return SectionInfo(**values)


def _ir(sections: list[SectionInfo]) -> DocumentIR:
    return DocumentIR(
        source=SourceInfo(
            filename="s.docx",
            sha256="e" * 64,
            size_bytes=1,
            media_type="docx",
            parser="test",
            parser_version="1",
        ),
        sections=sections,
    )


def _pack(values: dict[str, Any]) -> RulePack:
    rules = {
        path: Rule(
            path=path,
            value=value,
            source=RuleSource(kind=SourceKind.user, quote="测试", confidence=1.0),
            status=RuleStatus.confirmed,
        )
        for path, value in values.items()
    }
    return RulePack(pack_id="s", version=1, status=PackStatus.confirmed, rules=rules)


def test_page_number_and_header_rules_report_only() -> None:
    sections = [
        _section(
            0,
            header_text=None,
            has_page_number=False,
            start_type="new_page",
            page_number_format="lowerroman",
        ),
        _section(1, header_text="测试大学", has_page_number=False, start_type="continuous"),
    ]
    report = audit_document(
        _ir(sections),
        _pack(
            {
                "page.footer.page_number": True,
                "page.footer.number_format": "decimal",
                "page.header.text": "测试大学",
                "page.sections.start_new_page": True,
            }
        ),
    )
    paths = [finding.rule_path for finding in report.findings]
    assert paths.count("page.footer.page_number") == 2
    assert paths.count("page.footer.number_format") == 1
    assert paths.count("page.header.text") == 1
    assert paths.count("page.sections.start_new_page") == 1
    assert all(finding.fixable is True for finding in report.findings), (
        "已确认规则包中的页码/页眉/分节项应支持自动修复闭环"
    )
