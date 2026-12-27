"""摘要/关键词/REFERENCES 区间定位：不靠 Heading 样式也能找到。"""

from __future__ import annotations

from pathlib import Path

from docx import Document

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
from rule_engine.sections import locate_body_region, locate_sections


def _parse(path: Path):
    return parse_docx(path, filename=path.name, sha256="0" * 64, size_bytes=path.stat().st_size)


def test_locates_front_matter_and_references(tmp_path: Path) -> None:
    path = tmp_path / "sections.docx"
    document = Document()
    document.add_paragraph("摘  要")
    document.add_paragraph("本文研究论文格式。")
    document.add_paragraph("关键词  格式，规范，审计")
    document.add_paragraph("ABSTRACT")
    document.add_paragraph("This paper studies thesis formatting.")
    document.add_paragraph("Keywords formatting, audit")
    document.add_heading("1 绪论", level=1)
    document.add_paragraph("正文。")
    document.add_heading("参考文献", level=1)
    document.add_paragraph("[1] 张三. 论文格式研究[J]. 2020.")
    document.save(str(path))

    sections = locate_sections(_parse(path))

    assert {"abstract_zh", "keywords_zh", "abstract_en", "keywords_en", "references"} <= set(
        sections
    )
    assert any(node.text == "本文研究论文格式。" for node in sections["abstract_zh"].nodes)
    assert any(
        node.text and node.text.startswith("关键词") for node in sections["keywords_zh"].nodes
    )
    assert any(
        node.text == "This paper studies thesis formatting."
        for node in sections["abstract_en"].nodes
    )
    assert any(node.text and node.text.startswith("[1]") for node in sections["references"].nodes)


def test_body_region_ends_at_references_even_without_heading_style(tmp_path: Path) -> None:
    path = tmp_path / "body.docx"
    document = Document()
    document.add_heading("1 绪论", level=1)
    document.add_paragraph("正文内容。")
    document.add_paragraph("参考文献")  # 没有 Heading 样式
    document.add_paragraph("[1] 张三. 论文格式研究[J]. 2020.")
    document.save(str(path))

    region = locate_body_region(_parse(path))
    texts = [node.text for node in region.nodes]

    assert "正文内容。" in texts
    assert "参考文献" not in texts


def test_missing_sections_are_not_faked(tmp_path: Path) -> None:
    path = tmp_path / "empty.docx"
    document = Document()
    document.add_paragraph("正文只有内容。")
    document.save(str(path))

    assert locate_sections(_parse(path)) == {}


def _abstract_pack(values: dict[str, int]) -> RulePack:
    rules = {
        path: Rule(
            path=path,
            value=value,
            source=RuleSource(kind=SourceKind.user, quote="测试", confidence=1.0),
            status=RuleStatus.confirmed,
        )
        for path, value in values.items()
    }
    return RulePack(pack_id="abstract", version=1, status=PackStatus.confirmed, rules=rules)


def test_abstract_zh_char_limits_report_too_short_and_too_long(tmp_path: Path) -> None:
    path = tmp_path / "abstract.docx"
    document = Document()
    document.add_paragraph("摘  要")
    document.add_paragraph("本文研究论文格式。")  # 去掉空白后 9 个字符（含句号）
    document.add_paragraph("关键词：格式；规范；审计")
    document.save(str(path))
    ir = _parse(path)

    too_short = audit_document(ir, _abstract_pack({"abstract.zh.min_chars": 270}))
    short_findings = [
        item for item in too_short.findings if item.rule_path == "abstract.zh.min_chars"
    ]
    assert len(short_findings) == 1
    assert short_findings[0].current == 9
    assert short_findings[0].expected == 270
    assert short_findings[0].fixable is False
    assert "字数不足" in short_findings[0].message

    too_long = audit_document(ir, _abstract_pack({"abstract.zh.max_chars": 5}))
    long_findings = [
        item for item in too_long.findings if item.rule_path == "abstract.zh.max_chars"
    ]
    assert len(long_findings) == 1
    assert long_findings[0].current == 9
    assert long_findings[0].expected == 5
    assert "字数超限" in long_findings[0].message

    in_range = audit_document(
        ir, _abstract_pack({"abstract.zh.min_chars": 5, "abstract.zh.max_chars": 20})
    )
    assert not any(item.rule_path.startswith("abstract.zh.") for item in in_range.findings)
