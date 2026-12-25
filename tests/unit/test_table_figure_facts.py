"""表格/图片事实与规则：三线表、表头重复、合并单元格、图片宽度与对齐。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import docx
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Mm

from document_ir import (
    DocumentIR,
    DocumentNode,
    NodeKind,
    SectionInfo,
    SourceInfo,
    SourceLocator,
)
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


def _three_line_borders(table: Any) -> None:
    tbl_pr = table._tbl.tblPr
    borders = OxmlElement("w:tblBorders")
    for edge, value in (
        ("top", "single"),
        ("left", "nil"),
        ("bottom", "single"),
        ("right", "nil"),
        ("insideH", "nil"),
        ("insideV", "nil"),
    ):
        node = OxmlElement(f"w:{edge}")
        node.set(qn("w:val"), value)
        borders.append(node)
    tbl_pr.append(borders)
    for cell in table.rows[0].cells:
        tc_pr = cell._tc.get_or_add_tcPr()
        tc_borders = OxmlElement("w:tcBorders")
        bottom = OxmlElement("w:bottom")
        bottom.set(qn("w:val"), "single")
        tc_borders.append(bottom)
        tc_pr.append(tc_borders)


def test_parser_reads_table_and_figure_facts(tmp_path: Path) -> None:
    image = tmp_path / "pic.png"
    image.write_bytes(_PNG)

    document = docx.Document()
    document.add_heading("1 绪论", level=1)
    table = document.add_table(rows=3, cols=2)
    for row in range(3):
        for col in range(2):
            table.cell(row, col).text = f"单元格 {row}-{col}"
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    tr_pr = table.rows[0]._tr.get_or_add_trPr()
    tr_pr.append(OxmlElement("w:tblHeader"))
    _three_line_borders(table)

    merged = document.add_table(rows=2, cols=2)
    merged.cell(0, 0).merge(merged.cell(0, 1))

    picture_paragraph = document.add_paragraph()
    picture_paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
    picture_paragraph.add_run().add_picture(str(image), width=Mm(170))

    path = tmp_path / "facts.docx"
    document.save(str(path))
    ir = parse_docx(path, filename=path.name, sha256="a" * 64, size_bytes=path.stat().st_size)

    tables = ir.of_kind(NodeKind.table)
    assert len(tables) == 2
    first = tables[0].meta
    assert first["rows"] == 3 and first["cols"] == 2
    assert first["alignment"] == "center"
    assert first["header_repeat"] is True
    assert first["three_line"] is True
    assert first["merged_cells"] == 0

    second = tables[1].meta
    assert second["merged_cells"] >= 1
    assert second["header_repeat"] is False
    assert second["three_line"] is False

    figure = ir.of_kind(NodeKind.figure)[0]
    assert figure.meta["alignment"] == "center"
    assert figure.meta["width_mm"] == 170.0
    assert figure.meta["height_mm"] is not None


def _section() -> SectionInfo:
    return SectionInfo(
        index=0,
        locator=SourceLocator("docx", "section[0]"),
        page_width_mm=210.0,
        page_height_mm=297.0,
        margins_mm={"top": 25.0, "bottom": 25.0, "left": 30.0, "right": 25.0},
        start_type="new_page",
        has_page_number=True,
    )


def _ir(nodes: list[DocumentNode]) -> DocumentIR:
    return DocumentIR(
        source=SourceInfo(
            filename="t.docx",
            sha256="e" * 64,
            size_bytes=1,
            media_type="docx",
            parser="test",
            parser_version="1",
        ),
        sections=[_section()],
        nodes=nodes,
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
    return RulePack(pack_id="t", version=1, status=PackStatus.confirmed, rules=rules)


def _table_node(**meta: Any) -> DocumentNode:
    values = {
        "rows": 3,
        "cols": 2,
        "alignment": "left",
        "header_repeat": False,
        "three_line": False,
    }
    values.update(meta)
    return DocumentNode.create(
        kind=NodeKind.table,
        locator=SourceLocator("docx", "body/tbl[0]"),
        text="参数 | 取值",
        meta=values,
    )


def _figure_node(**meta: Any) -> DocumentNode:
    values = {"alignment": "left", "width_mm": 170.0, "height_mm": 80.0}
    values.update(meta)
    return DocumentNode.create(
        kind=NodeKind.figure,
        locator=SourceLocator("docx", "body/p[1]/figure[0]"),
        text=None,
        meta=values,
    )


def test_table_rules_are_checked_and_fixable() -> None:
    report = audit_document(
        _ir([_table_node()]),
        _pack(
            {
                "tables.alignment": "center",
                "tables.header_repeat": True,
                "tables.style.three_line": True,
            }
        ),
    )
    paths = [finding.rule_path for finding in report.findings]
    assert paths.count("tables.alignment") == 1
    assert paths.count("tables.header_repeat") == 1
    assert paths.count("tables.style.three_line") == 1
    assert all(finding.fixable for finding in report.findings)


def test_figure_width_over_content_area_is_reported_only() -> None:
    # 版心宽 = 210 - 30 - 25 = 155mm；170mm 的图超宽。
    report = audit_document(
        _ir([_figure_node(width_mm=170.0, alignment="center")]),
        _pack({"figures.alignment": "center", "figures.fit_content_width": True}),
    )
    assert [finding.rule_path for finding in report.findings] == ["figures.fit_content_width"]
    assert report.findings[0].fixable is False


_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06"
    b"\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9cc\x00\x01\x00\x00\x05"
    b"\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
)
