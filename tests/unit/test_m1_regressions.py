"""M1 止血回归：合并冲突、DOCX 域/三线表/预览/润色保护、审计与 PDF、排版计划、票据。"""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import docx
import pymupdf
import pytest
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Pt

from app.agent.layout_plan import build_layout_operations
from app.api.exports import _source_artifact, _warnings_for
from app.core.tickets import authorize_ticket, issue_ticket, verify_ticket
from docx_engine import parse_docx
from docx_engine.patches import PatchError, PatchOperation, apply_patch
from docx_engine.preview import build_preview
from pdf_engine import parse_pdf
from rule_engine import (
    PackStatus,
    Rule,
    RulePack,
    RuleSource,
    RuleStatus,
    SourceKind,
    audit_document,
    merge_layers,
)
from rule_engine.coverage import SUPPORTED_RULE_PATHS
from rule_engine.school_packs import load_school_pack


def _parse(path: Path):
    return parse_docx(path, filename=path.name, sha256="e" * 64, size_bytes=path.stat().st_size)


def _pack(rules: dict[str, Any]) -> RulePack:
    return RulePack(
        pack_id="m1",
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


# ------------------------------------------------------------------ 6. merge_layers


@pytest.mark.parametrize(
    "values",
    (
        [12, 12, 10.5],
        [12, 12, 10.5, 10.5],
        [True, 1],
    ),
)
def test_merge_layers_keeps_all_conflicting_candidates(values: list[Any]) -> None:
    layers = [
        RulePack(
            pack_id=f"layer-{index}",
            version=1,
            status=PackStatus.confirmed,
            rules={
                "styles.body.size_pt": Rule(
                    path="styles.body.size_pt",
                    value=value,
                    status=RuleStatus.confirmed,
                    source=RuleSource(file=f"L{index}", quote="q", kind=SourceKind.user),
                )
            },
        )
        for index, value in enumerate(values)
    ]

    merged, conflicts = merge_layers(layers)

    assert "styles.body.size_pt" in conflicts
    candidates = conflicts["styles.body.size_pt"]
    assert len(candidates) == len(values), "参与冲突的全部候选项都要保留"
    assert [type(item.value) for item in candidates] == [type(value) for value in values]
    assert [item.value for item in candidates] == values
    assert merged["styles.body.size_pt"].value == values[-1]


# ------------------------------------------------------------------ 7. 页码域删除


def _append_complex_field(paragraph: Any, instruction: str, result: str = "1") -> None:
    def add_run(child: Any) -> None:
        run = OxmlElement("w:r")
        run.append(child)
        paragraph._p.append(run)

    begin = OxmlElement("w:fldChar")
    begin.set(qn("w:fldCharType"), "begin")
    add_run(begin)
    instr = OxmlElement("w:instrText")
    instr.set(qn("xml:space"), "preserve")
    instr.text = f" {instruction} "
    add_run(instr)
    separate = OxmlElement("w:fldChar")
    separate.set(qn("w:fldCharType"), "separate")
    add_run(separate)
    text = OxmlElement("w:t")
    text.text = result
    add_run(text)
    end = OxmlElement("w:fldChar")
    end.set(qn("w:fldCharType"), "end")
    add_run(end)


def _append_simple_field(paragraph: Any, instruction: str, result: str = "1") -> None:
    simple = OxmlElement("w:fldSimple")
    simple.set(qn("w:instr"), f" {instruction} ")
    run = OxmlElement("w:r")
    text = OxmlElement("w:t")
    text.text = result
    run.append(text)
    simple.append(run)
    paragraph._p.append(simple)


def test_remove_page_fields_deletes_complex_page_field_and_keeps_others(tmp_path: Path) -> None:
    source = tmp_path / "footer-fields.docx"
    document = docx.Document()
    footer = document.sections[0].footer
    footer.is_linked_to_previous = False
    paragraph = footer.paragraphs[0]
    paragraph.add_run("页脚")
    _append_complex_field(paragraph, "PAGE \\* MERGEFORMAT", "1")
    _append_complex_field(paragraph, "NUMPAGES \\* MERGEFORMAT", "9")
    _append_simple_field(paragraph, "PAGEREF _Toc1 \\h", "2")
    _append_simple_field(paragraph, "PAGE", "7")
    document.save(str(source))

    target = tmp_path / "footer-fields-fixed.docx"
    apply_patch(
        source=source,
        target=target,
        operations=[
            PatchOperation(
                op="set_section_footer",
                target_locator="docx:section[0]",
                old_value=None,
                new_value={"page_number": False},
                rule_id="page.footer.page_number",
            )
        ],
    )

    fixed = docx.Document(str(target))
    fixed_footer = fixed.sections[0].footer
    instructions = [node.text or "" for node in fixed_footer._element.iter(qn("w:instrText"))]
    simple_instructions = [
        node.get(qn("w:instr")) or "" for node in fixed_footer._element.iter(qn("w:fldSimple"))
    ]
    all_instructions = instructions + simple_instructions
    assert not any(re.match(r"^\s*PAGE\b", text, re.IGNORECASE) for text in all_instructions)
    assert any("NUMPAGES" in text for text in instructions)
    assert any("PAGEREF" in text for text in simple_instructions)
    assert "页脚" in fixed_footer.paragraphs[0].text
    # 复合域被整组摘除，不能留下孤儿 begin/end
    chars = [node.get(qn("w:fldCharType")) for node in fixed_footer._element.iter(qn("w:fldChar"))]
    assert chars.count("begin") == chars.count("end")
    assert len(instructions) > 0, "NUMPAGES 复合域应完整保留"


# ------------------------------------------------------------------ 8. 三线表 tcBorders


def test_three_line_borders_writes_single_tc_borders_for_merged_header(tmp_path: Path) -> None:
    source = tmp_path / "merged-header.docx"
    document = docx.Document()
    table = document.add_table(rows=2, cols=2)
    table.cell(0, 0).merge(table.cell(0, 1)).text = "合并表头"
    table.cell(1, 0).text = "A"
    table.cell(1, 1).text = "B"
    header_tc_pr = table.rows[0].cells[0]._tc.get_or_add_tcPr()
    stale = OxmlElement("w:tcBorders")
    header_tc_pr.append(stale)
    document.save(str(source))
    original_texts = [
        [cell.text for cell in row.cells] for row in docx.Document(str(source)).tables[0].rows
    ]

    target = tmp_path / "merged-header-fixed.docx"
    apply_patch(
        source=source,
        target=target,
        operations=[
            PatchOperation(
                op="set_table_borders",
                target_locator="docx:body/tbl[0]",
                old_value=None,
                new_value={"style": "three_line"},
                rule_id="tables.style.three_line",
            )
        ],
    )

    fixed = docx.Document(str(target))
    fixed_table = fixed.tables[0]
    assert [[cell.text for cell in row.cells] for row in fixed_table.rows] == original_texts

    tbl = fixed_table._tbl
    tbl_pr = tbl.tblPr
    borders = tbl_pr.find(qn("w:tblBorders"))
    assert borders is not None
    edge_expectations = {
        "top": ("single", "12"),
        "bottom": ("single", "12"),
        "left": ("nil", None),
        "right": ("nil", None),
        "insideH": ("nil", None),
        "insideV": ("nil", None),
    }
    for edge, (expected_val, expected_sz) in edge_expectations.items():
        node = borders.find(qn(f"w:{edge}"))
        assert node is not None, edge
        assert node.get(qn("w:val")) == expected_val
        assert node.get(qn("w:sz")) == expected_sz
        if expected_sz is not None:
            assert node.get(qn("w:color")) == "000000"

    jc_nodes = tbl_pr.findall(qn("w:jc"))
    assert len(jc_nodes) == 1
    assert jc_nodes[0].get(qn("w:val")) == "center"
    child_tags = [child.tag for child in list(tbl_pr)]
    assert child_tags.index(qn("w:jc")) < child_tags.index(qn("w:tblBorders"))

    first_tr_pr = fixed_table.rows[0]._tr.get_or_add_trPr()
    second_tr_pr = fixed_table.rows[1]._tr.get_or_add_trPr()
    assert len(first_tr_pr.findall(qn("w:tblHeader"))) == 1
    assert len(first_tr_pr.findall(qn("w:cantSplit"))) == 1
    assert len(second_tr_pr.findall(qn("w:cantSplit"))) == 1
    assert not second_tr_pr.findall(qn("w:tblHeader"))

    header_row = fixed_table.rows[0]
    tc_prs = {id(cell._tc): cell._tc.get_or_add_tcPr() for cell in header_row.cells}
    assert len(tc_prs) == 1, "合并表头是同一个 tc"
    for tc_pr in tc_prs.values():
        tc_borders_list = tc_pr.findall(qn("w:tcBorders"))
        assert len(tc_borders_list) == 1
        bottom = tc_borders_list[0].find(qn("w:bottom"))
        assert bottom is not None
        assert bottom.get(qn("w:val")) == "single"
        assert bottom.get(qn("w:sz")) == "6"
        assert bottom.get(qn("w:color")) == "000000"
    for cell in fixed_table.rows[1].cells:
        assert not cell._tc.get_or_add_tcPr().findall(qn("w:tcBorders"))


# ------------------------------------------------------------------ 9. preview rowspan


def _set_vmerge(cell: Any, value: str) -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    node = OxmlElement("w:vMerge")
    if value == "restart":
        node.set(qn("w:val"), "restart")
    tc_pr.append(node)


def test_preview_rowspan_matches_logical_column_with_staggered_merge(tmp_path: Path) -> None:
    path = tmp_path / "staggered-merge.docx"
    document = docx.Document()
    table = document.add_table(rows=3, cols=2)
    table.cell(0, 0).text = "A"
    table.cell(0, 1).text = "B"
    table.cell(1, 0).text = ""
    table.cell(1, 1).text = "C"
    table.cell(2, 0).text = "D"
    table.cell(2, 1).text = ""
    _set_vmerge(table.cell(0, 0), "restart")
    _set_vmerge(table.cell(1, 0), "continue")
    _set_vmerge(table.cell(1, 1), "restart")
    _set_vmerge(table.cell(2, 1), "continue")
    document.save(str(path))

    preview = build_preview(path)
    preview_table = next(block for block in preview.blocks if block.kind == "table")
    rows = [
        tuple((cell.text, cell.colspan, cell.rowspan) for cell in row)
        for row in preview_table.cells
    ]
    assert rows == [
        (("A", 1, 2), ("B", 1, 1)),
        (("C", 1, 2),),
        (("D", 1, 1),),
    ]


# ------------------------------------------------------------------ 10a. rewrite 保护


def test_rewrite_paragraph_rejects_drawing_and_comment_anchors(tmp_path: Path) -> None:
    png = tmp_path / "pixel.png"
    png.write_bytes(
        b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
        b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9cc\x00\x01"
        b"\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
    )
    source = tmp_path / "protected.docx"
    document = docx.Document()
    document.add_paragraph("正文段落。", style="Normal")
    document.add_picture(str(png))
    comment_paragraph = document.add_paragraph("带批注的段落。", style="Normal")
    comment_paragraph._p.append(OxmlElement("w:commentRangeStart"))
    comment_paragraph._p.append(OxmlElement("w:commentRangeEnd"))
    comment_paragraph._p.append(OxmlElement("w:commentReference"))
    document.save(str(source))
    saved = docx.Document(str(source))
    drawing_index = next(
        index
        for index, paragraph in enumerate(saved.paragraphs)
        if any(True for _ in paragraph._p.iter(qn("w:drawing")))
    )
    comment_index = next(
        index for index, paragraph in enumerate(saved.paragraphs) if "批注" in paragraph.text
    )

    target = tmp_path / "protected-fixed.docx"
    with pytest.raises(PatchError) as drawing_error:
        apply_patch(
            source=source,
            target=target,
            operations=[
                PatchOperation(
                    op="rewrite_paragraph",
                    target_locator=f"docx:body/p[{drawing_index}]",
                    old_value="",
                    new_value="改写后的文字",
                    rule_id="content.rewrite",
                )
            ],
        )
    assert drawing_error.value.code == "unsafe_rewrite_drawing"

    with pytest.raises(PatchError) as comment_error:
        apply_patch(
            source=source,
            target=target,
            operations=[
                PatchOperation(
                    op="rewrite_paragraph",
                    target_locator=f"docx:body/p[{comment_index}]",
                    old_value="带批注的段落。",
                    new_value="改写后的文字",
                    rule_id="content.rewrite",
                )
            ],
        )
    assert comment_error.value.code == "unsafe_rewrite_comment"


# ------------------------------------------------------------------ 10b. 审计/覆盖率/规则包


def test_panzhihua_pack_and_coverage_include_references_font_en() -> None:
    pack = load_school_pack("panzhihua_thesis")
    assert pack.rules["references.entry.font_en"].value == "Times New Roman"
    assert "references.entry.font_en" in SUPPORTED_RULE_PATHS


def test_audit_reports_references_font_en_missing_indent_and_default_spacing(
    tmp_path: Path,
) -> None:
    path = tmp_path / "refs-audit.docx"
    document = docx.Document()
    normal = cast(Any, document.styles["Normal"])
    normal.font.name = "Arial"
    normal.font.size = Pt(12)
    normal.paragraph_format.line_spacing = None
    heading_style = cast(Any, document.styles["Heading 1"])
    heading_style.paragraph_format.line_spacing = None
    document.add_heading("第一章 绪论", level=1)
    document.add_paragraph("表 1-1 示例表")
    document.add_table(rows=2, cols=2)
    document.add_heading("参考文献", level=1)
    document.add_paragraph("[1] 张三. 论文格式规范研究[J]. 计算机学报, 2020, 43(1): 1-10.")
    document.save(str(path))
    # 清掉模板自带的 1.15 倍行距，模拟完全未设置行距的默认状态。
    cleared = docx.Document(str(path))
    for spacing in list(cleared.styles.element.iter(qn("w:spacing"))):
        parent = spacing.getparent()
        if parent is not None:
            parent.remove(spacing)
    cleared.save(str(path))

    ir = _parse(path)
    pack = _pack(
        {
            "references.entry.font_en": "Times New Roman",
            "references.entry.hanging_indent_pt": 24.0,
            "references.entry.line_spacing_pt": 20.0,
            "styles.heading_1.line_spacing_pt": 20.0,
            "tables.caption.line_spacing_pt": 20.0,
        }
    )
    findings = audit_document(ir, pack).findings
    by_rule: dict[str, list[Any]] = {}
    for finding in findings:
        by_rule.setdefault(finding.rule_path, []).append(finding)

    font_en = by_rule["references.entry.font_en"][0]
    assert font_en.fixable is True
    assert font_en.current == "Arial"
    assert font_en.expected == "Times New Roman"

    hanging = by_rule["references.entry.hanging_indent_pt"][0]
    assert hanging.fixable is True
    assert hanging.current is None
    assert "未设置悬挂缩进" in hanging.message

    ref_spacing = by_rule["references.entry.line_spacing_pt"][0]
    assert ref_spacing.fixable is True
    assert "未显式设置固定行距" in ref_spacing.message

    heading_spacing = by_rule["styles.heading_1.line_spacing_pt"]
    assert heading_spacing and all(item.fixable for item in heading_spacing)
    assert any("未显式设置固定行距" in item.message for item in heading_spacing)

    caption_spacing = by_rule["tables.caption.line_spacing_pt"][0]
    assert caption_spacing.fixable is True
    assert "未显式设置固定行距" in caption_spacing.message


# ------------------------------------------------------------------ 10c. PDF 扫描页


def test_pdf_parser_marks_scanned_page_and_keeps_text_blocks(tmp_path: Path) -> None:
    path = tmp_path / "short-text-with-image.pdf"
    document = pymupdf.open()
    page = document.new_page()
    pixmap = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 16, 16), 0)
    pixmap.set_rect(pixmap.irect, (180, 180, 180))
    page.insert_image(pymupdf.Rect(72, 72, 500, 700), pixmap=pixmap)
    page.insert_text((72, 60), "short", fontsize=10)
    document.save(str(path))
    document.close()

    ir = parse_pdf(path, filename=path.name, sha256="f" * 64, size_bytes=path.stat().st_size)
    assert any("疑似扫描页" in warning for warning in ir.warnings)
    text_blocks = [
        node
        for node in ir.nodes
        if node.kind.value == "text_block" and "short" in (node.text or "")
    ]
    assert text_blocks, "被标记为疑似扫描页时也不能丢掉已提取的文本块"


# ------------------------------------------------------------------ 11b. layout_plan 防 500


def test_build_layout_operations_degrades_malformed_findings_without_raising() -> None:
    findings: list[dict[str, Any]] = [
        {
            "rule_path": "styles.body.size_pt",
            "locator": "docx:body/p[0]",
            "current": 10.5,
            "fixable": True,
            # 缺少 expected
        },
        {
            "rule_path": "styles.body.size_pt",
            "locator": "docx:body/p[0]",
            "current": 10.5,
            "expected": "not-a-number",
            "fixable": True,
        },
        {
            "rule_path": "page.margins.top_mm",
            "locator": "docx:section[0]",
            "current": 20,
            "expected": {"bad": "value"},
            "fixable": True,
        },
        {
            "rule_path": "page.sections.page_number_start",
            "locator": "docx:section[0]",
            "current": None,
            "expected": "abc",
            "fixable": True,
        },
        {
            "rule_path": "page.footer.page_number",
            "locator": "docx:section[0]",
            "current": False,
            "expected": "yes",
            "fixable": True,
        },
        {"rule_path": "styles.body.alignment", "fixable": True, "expected": "justify"},
        "not-a-dict",  # type: ignore[list-item]
    ]

    ops, skipped = build_layout_operations(findings, set())

    assert ops == []
    assert len(skipped) == len(findings)
    assert all("降级为人工处理" in item["reason"] or "缺少" in item["reason"] for item in skipped)


# ------------------------------------------------------------------ 11d. 导出基准稿与 PDF 文案


def test_exports_prefers_latest_pdf_thesis_and_uses_pdf_warning_text() -> None:
    now = datetime(2026, 12, 27, tzinfo=UTC)
    old_docx = SimpleNamespace(
        id="old",
        role="thesis",
        filename="thesis.docx",
        storage_path="old.docx",
        created_at=now - timedelta(hours=1),
    )
    new_pdf = SimpleNamespace(
        id="new",
        role="thesis",
        filename="thesis.pdf",
        storage_path="new.pdf",
        created_at=now,
    )
    other = SimpleNamespace(
        id="template",
        role="template",
        filename="template.docx",
        storage_path="t.docx",
        created_at=now + timedelta(hours=1),
    )

    source = _source_artifact(cast(Any, [other, new_pdf, old_docx]))
    assert source is new_pdf
    assert _warnings_for(cast(Any, new_pdf), None) == [
        "没有派生稿，documents/result.pdf 与原稿相同"
    ]


# ------------------------------------------------------------------ 4. 票据单元校验


def test_ticket_signature_scope_and_expiry() -> None:
    secret = "unit-secret"
    ticket, ttl = issue_ticket(secret, scope="task_events", task_id="task-1", ttl=5, now=1_000)
    assert ttl == 5
    assert verify_ticket(secret, ticket, scope="task_events", task_id="task-1", now=1_002)
    assert not verify_ticket(secret, ticket, scope="task_events", task_id="task-2", now=1_002)
    assert not verify_ticket(secret, ticket, scope="artifact_download", artifact_id="a", now=1_002)
    assert not verify_ticket(secret, ticket, scope="task_events", task_id="task-1", now=1_006)
    assert not verify_ticket(
        "other-secret", ticket, scope="task_events", task_id="task-1", now=1_002
    )
    tampered = ticket[:-1] + ("A" if ticket[-1] != "A" else "B")
    assert not verify_ticket(secret, tampered, scope="task_events", task_id="task-1", now=1_002)
    assert authorize_ticket(secret, "/api/v1/tasks/task-1/events", ticket, now=1_002)
    assert not authorize_ticket(secret, "/api/v1/artifacts/a/download", ticket, now=1_002)
