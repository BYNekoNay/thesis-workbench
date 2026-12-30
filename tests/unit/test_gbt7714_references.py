"""GB/T 7714 参考文献只读深度体检与正文首次引用递增核验。"""

from __future__ import annotations

from pathlib import Path

from docx import Document

from document_ir.relations import build_relations
from docx_engine import parse_docx


def _parse(path: Path):
    return parse_docx(path, filename=path.name, sha256="b" * 64, size_bytes=path.stat().st_size)


def test_gbt7714_reference_checks_report_without_rewriting_text(tmp_path: Path) -> None:
    path = tmp_path / "references-format.docx"
    document = Document()
    document.add_heading("1 引言", level=1)
    document.add_paragraph("已有研究[1]与[2]讨论了格式规范，另见[3]、[4]与[5]。")
    document.add_paragraph("参考文献")
    document.add_paragraph("[1] 张三. 论文格式研究[J]. 计算机学报, 2024, 47(1): 1-10.")
    document.add_paragraph("[2] 李四. 排版规范研究. 2024.")
    document.add_paragraph("[3] 王五. 文档标准［J］. 2023.")
    document.add_paragraph("[4] 赵六. 软件工程[M]. 北京: 高等教育出版社.")
    document.add_paragraph("[5] 教育部. 规范[EB/OL]. https://example.org/spec.")
    document.save(str(path))

    ir = _parse(path)
    before_texts = [node.text for node in ir.nodes]
    report = build_relations(ir)
    after_texts = [node.text for node in ir.nodes]

    assert after_texts == before_texts, "只读体检不得改写任何正文文字"
    codes = [issue.code for issue in report.issues]
    assert codes.count("reference_missing_type_marker") == 1
    assert codes.count("reference_fullwidth_punctuation") == 1
    assert codes.count("reference_missing_year") == 1

    by_code = {issue.code: issue for issue in report.issues if issue.code.startswith("reference_")}
    assert by_code["reference_missing_type_marker"].details["number"] == 2
    assert by_code["reference_fullwidth_punctuation"].details["number"] == 3
    assert by_code["reference_missing_year"].details["number"] == 4
    for issue in (
        by_code["reference_missing_type_marker"],
        by_code["reference_fullwidth_punctuation"],
        by_code["reference_missing_year"],
    ):
        assert issue.severity == "P2"
        assert issue.locator.startswith("docx:body/p[")
        assert issue.auto_fixable is False
        assert issue.details["auto_fixable"] is False


def test_reference_citation_first_seen_order_must_increase(tmp_path: Path) -> None:
    path = tmp_path / "citation-order.docx"
    document = Document()
    document.add_heading("1 引言", level=1)
    document.add_paragraph("首次引用[1]，随后引用[3]，最后才首次引用[2]，属于乱序。")
    document.add_paragraph("参考文献")
    document.add_paragraph("[1] 张三. 论文格式研究[J]. 计算机学报, 2024, 47(1): 1-10.")
    document.add_paragraph("[2] 李四. 排版规范研究[M]. 北京: 高等教育出版社, 2023.")
    document.add_paragraph("[3] 王五. 文档标准[C]. 北京: 标准出版社, 2022.")
    document.save(str(path))

    ir = _parse(path)
    report = build_relations(ir)
    issues = [issue for issue in report.issues if issue.code == "reference_citation_out_of_order"]

    assert len(issues) == 1
    issue = issues[0]
    assert issue.severity == "P2"
    assert issue.auto_fixable is False
    assert issue.details["auto_fixable"] is False
    assert issue.details["marker"] == 2
    assert issue.details["previous_max"] == 3
    assert issue.details["first_seen_order"] == [1, 3, 2]
    body_node = next(node for node in ir.nodes if "最后才首次引用" in (node.text or ""))
    assert issue.locator == body_node.locator.uri
