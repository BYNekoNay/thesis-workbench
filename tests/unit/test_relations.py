"""关系图与一致性检查：编号、引用、参考文献、确定性。"""

from __future__ import annotations

from pathlib import Path

import pytest

from document_ir.relations import build_relations, parse_caption
from docx_engine import parse_docx
from tests.fixtures.docx_files import (
    build_caption_split_thesis,
    build_complex_thesis,
    build_good_thesis,
    build_image_equation_thesis,
    build_long_table_thesis,
)


def _ir(path: Path):
    return parse_docx(path, filename=path.name, sha256="a" * 64, size_bytes=path.stat().st_size)


def test_caption_chapter_mismatch_is_reported(tmp_path: Path) -> None:
    """题注编号里的章号必须与它实际所在的章一致（表 2-5 出现在第 3 章）。"""
    from docx import Document

    path = tmp_path / "misplaced-caption.docx"
    document = Document()
    document.add_heading("3 需求分析", level=1)
    document.add_paragraph("表 2.5 需求图")
    document.save(str(path))

    report = build_relations(_ir(path))
    issue = next(item for item in report.issues if item.code == "caption_chapter_mismatch")

    assert issue.severity == "P2"
    assert issue.details["number"] == "2-5"
    assert issue.details["chapter"] == 2
    assert issue.details["actual_chapter"] == 3
    assert issue.locator.startswith("docx:body/p[")


def test_textbox_caption_is_counted_and_checked(tmp_path: Path) -> None:
    """图题注放进浮动文本框时，也要被编号检查看见（它不是正文段落）。"""
    from docx import Document

    from tests.fixtures.docx_files import add_textbox_caption

    path = tmp_path / "textbox-caption.docx"
    document = Document()
    document.add_heading("4 系统设计", level=1)
    add_textbox_caption(document, "图3.5实体联系图")
    document.save(str(path))

    report = build_relations(_ir(path))
    assert report.counts["captions"] == 1
    assert report.captions[0].kind == "figure"
    issue = next(item for item in report.issues if item.code == "caption_chapter_mismatch")
    assert issue.details["textbox"] is True
    assert issue.details["actual_chapter"] == 4


def test_bare_caption_without_prefix_resolves_citation(tmp_path: Path) -> None:
    """有的文档只写"4.1 新闻资讯"当题注（没有"图"前缀），紧挨着图片才能认。"""
    from docx import Document

    from tests.fixtures.docx_files import _PNG

    image = tmp_path / "px.png"
    image.write_bytes(_PNG)
    path = tmp_path / "bare-caption.docx"
    document = Document()
    document.add_heading("4 系统设计", level=1)
    document.add_picture(str(image))
    document.add_paragraph("4.1 新闻资讯")
    document.add_paragraph("如图4.1所示。")
    document.save(str(path))

    report = build_relations(_ir(path))

    assert [(item.kind, item.number) for item in report.captions] == [("figure", "4-1")]
    assert not [item for item in report.issues if item.code == "dangling_citation"]


def test_equation_citation_without_captions_is_needs_review(tmp_path: Path) -> None:
    """全文没有公式题注时，式引用无法核实，不能武断判成"悬空"。"""
    from docx import Document

    path = tmp_path / "equation-citation.docx"
    document = Document()
    document.add_heading("2 方法", level=1)
    document.add_paragraph("如式（2.1）所示，目标函数可以写成……")
    document.save(str(path))

    report = build_relations(_ir(path))
    issues = [item for item in report.issues if item.code == "equation_citation_unverified"]

    assert issues and issues[0].details["needs_review"] is True
    assert not [item for item in report.issues if item.code == "dangling_citation"]


def test_parse_caption() -> None:
    assert parse_caption("图 1-2 系统结构") == ("figure", "1-2", 1, 2)
    assert parse_caption("表 2-1 参数") == ("table", "2-1", 2, 1)
    assert parse_caption("式（1-3）质能方程") == ("equation", "1-3", 1, 3)
    assert parse_caption("普通正文") is None


def test_report_counts_by_category(tmp_path: Path) -> None:
    report = build_relations(_ir(build_complex_thesis(tmp_path / "complex.docx")))

    assert report.counts["figures"] == 2
    assert report.counts["tables"] == 1
    assert report.counts["equations"] == 2
    assert report.counts["captions"] == 5
    assert report.counts["citations"] == 3  # 只数正文引用，不算题注
    assert report.counts["reference_markers"] == 2
    assert report.counts["reference_entries"] == 2


def test_duplicate_numbering_is_reported(tmp_path: Path) -> None:
    report = build_relations(_ir(build_complex_thesis(tmp_path / "complex.docx")))
    duplicates = [issue for issue in report.issues if issue.code == "duplicate_number"]

    assert duplicates, "图 1-1 出现两次必须被检出"
    assert duplicates[0].severity == "P1"
    assert duplicates[0].locator.startswith("docx:body/p[")


def test_dangling_citations_are_reported(tmp_path: Path) -> None:
    report = build_relations(_ir(build_complex_thesis(tmp_path / "complex.docx")))
    dangling = {
        issue.details.get("number") for issue in report.issues if issue.code == "dangling_citation"
    }

    assert {"2-3", "1-4"} <= dangling


def test_numbering_gap_and_unreferenced(tmp_path: Path) -> None:
    report = build_relations(_ir(build_complex_thesis(tmp_path / "complex.docx")))

    gaps = [issue for issue in report.issues if issue.code == "numbering_gap"]
    assert gaps and gaps[0].details["chapter"] == 1 and 2 in gaps[0].details["missing"]

    unreferenced = {
        issue.details.get("number")
        for issue in report.issues
        if issue.code == "unreferenced_object"
    }
    assert "2-1" in unreferenced
    assert "1-3" in unreferenced


def test_reference_list_mismatch(tmp_path: Path) -> None:
    report = build_relations(_ir(build_complex_thesis(tmp_path / "complex.docx")))

    assert any(issue.code == "dangling_reference_marker" for issue in report.issues)
    assert any(
        issue.code == "unreferenced_reference_entry" and issue.details.get("entry") == 2
        for issue in report.issues
    )
    assert report.reference_markers == (1, 3)
    assert report.reference_entries == (1, 2)


def test_issues_are_located_and_reproducible(tmp_path: Path) -> None:
    ir = _ir(build_complex_thesis(tmp_path / "complex.docx"))
    first = build_relations(ir)
    second = build_relations(ir)

    assert first.checksum == second.checksum
    assert [issue.code for issue in first.issues] == [issue.code for issue in second.issues]
    for issue in first.issues:
        assert issue.locator.startswith("docx:")
        if issue.node_id is not None:
            assert ir.by_id(issue.node_id) is not None


def test_clean_document_has_no_relation_issues(tmp_path: Path) -> None:
    report = build_relations(_ir(build_good_thesis(tmp_path / "good.docx")))
    assert all(issue.code != "duplicate_number" for issue in report.issues)


def test_image_formula_is_flagged_for_manual_review(tmp_path: Path) -> None:
    report = build_relations(_ir(build_image_equation_thesis(tmp_path / "image.docx")))

    equations = [item for item in report.objects if item.kind == "equation"]
    assert len(equations) == 1
    assert equations[0].image_formula is True
    assert equations[0].number == "2-1"
    assert report.counts["figures"] == 0, "图片公式不应再被算作普通插图"
    assert report.counts["image_equations"] == 1

    issue = next(item for item in report.issues if item.code == "image_equation_needs_review")
    assert issue.severity == "P2"
    assert issue.details["needs_review"] is True
    assert issue.locator.startswith("docx:body/p[")
    assert all(item.code != "caption_without_object" for item in report.issues)


def test_long_table_is_a_cross_page_candidate(tmp_path: Path) -> None:
    report = build_relations(_ir(build_long_table_thesis(tmp_path / "long-table.docx")))

    issue = next(item for item in report.issues if item.code == "table_cross_page")
    assert issue.severity == "P2"
    assert issue.details["estimated"] is True
    assert issue.details["needs_review"] is True
    # 这张 30 行表本身不足一页（240 < 247），报警完全来自占页比阈值。
    # 这里不复述 height >= usable * RATIO —— 那是把实现抄进测试，常量改成任何值都不会红；
    # 阈值若被调到 >= 0.9717，上面的 next() 会直接失败；数值口径由 test_layout.py 看住。
    assert issue.details["height_mm"] < issue.details["usable_height_mm"]
    assert report.counts["cross_page_candidates"] >= 1


def test_normal_table_is_not_flagged_as_cross_page(tmp_path: Path) -> None:
    report = build_relations(_ir(build_good_thesis(tmp_path / "good.docx")))
    assert all(item.code != "table_cross_page" for item in report.issues)


def test_caption_split_from_table_is_flagged(tmp_path: Path) -> None:
    report = build_relations(_ir(build_caption_split_thesis(tmp_path / "caption-split.docx")))

    issue = next(item for item in report.issues if item.code == "caption_cross_page")
    assert issue.severity == "P2"
    assert issue.details["needs_review"] is True
    assert issue.details["caption_page"] == 1
    assert issue.details["object_page"] == 2
    assert issue.locator.startswith("docx:body/p[")
    # 隔离性：该表远低于跨页阈值，本用例不应混进 table_cross_page。
    assert [item.code for item in report.issues if item.code == "table_cross_page"] == []
    assert report.counts["cross_page_candidates"] == 1


def test_cross_page_ratio_is_consumed_in_the_right_direction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ratio 越小越容易判跨页：确认这条语义确实被判定分支消费。

    relations.py 用的是 ``from document_ir.layout import CROSS_PAGE_TABLE_RATIO``，
    名字已绑定在 document_ir.relations 命名空间上，所以 patch 必须打在这里。
    """
    ir = _ir(build_long_table_thesis(tmp_path / "long-table.docx"))

    monkeypatch.setattr("document_ir.relations.CROSS_PAGE_TABLE_RATIO", 0.99)
    assert not [item for item in build_relations(ir).issues if item.code == "table_cross_page"]

    monkeypatch.setattr("document_ir.relations.CROSS_PAGE_TABLE_RATIO", 0.5)
    assert [item for item in build_relations(ir).issues if item.code == "table_cross_page"]


def test_toc_page_entry_is_not_treated_as_dangling_citation(tmp_path: Path) -> None:
    """Word 刷新后的目录条目（图名 + 页码）不是正文引用，不应报 dangling_citation。"""
    from docx import Document

    path = tmp_path / "toc-entry.docx"
    document = Document()
    document.add_heading("4 系统设计", level=1)
    document.add_paragraph("4.3.1 E-R关系图\t15")
    document.save(str(path))

    report = build_relations(_ir(path))
    assert not any(issue.code == "dangling_citation" for issue in report.issues)
