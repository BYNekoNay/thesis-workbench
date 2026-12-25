"""标题文本与编号规则：空标题、编号层级匹配、重复、缺号、编号后空格。"""

from __future__ import annotations

from typing import Any

from document_ir import DocumentIR, DocumentNode, NodeKind, SectionInfo, SourceInfo, SourceLocator
from rule_engine import (
    PackStatus,
    Rule,
    RulePack,
    RuleSource,
    RuleStatus,
    SourceKind,
    audit_document,
)
from rule_engine.audit import heading_numbers


def _heading(text: str | None, level: int, index: int) -> DocumentNode:
    return DocumentNode.create(
        kind=NodeKind.paragraph,
        locator=SourceLocator("docx", f"body/p[{index}]"),
        text=text,
        level=level,
        style=f"Heading {level}",
    )


def _ir(headings: list[DocumentNode]) -> DocumentIR:
    return DocumentIR(
        source=SourceInfo(
            filename="t.docx",
            sha256="e" * 64,
            size_bytes=1,
            media_type="docx",
            parser="test",
            parser_version="1",
        ),
        sections=[SectionInfo(index=0, locator=SourceLocator("docx", "section[0]"))],
        nodes=headings,
    )


def _pack(**rule_overrides: Any) -> RulePack:
    values = {
        "headings.non_empty": True,
        "headings.numbering": "arabic-multilevel",
        **rule_overrides,
    }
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


def _codes(report) -> list[tuple[str, str]]:
    return [(finding.rule_path, finding.message) for finding in report.findings]


def _rule_paths(report) -> list[str]:
    return [finding.rule_path for finding in report.findings]


# ------------------------------------------------------------- 编号解析


def test_heading_numbers_parses_common_shapes() -> None:
    assert heading_numbers("5.2.1 功能描述") == ([5, 2, 1], True)
    assert heading_numbers("5.4.3功能实现") == ([5, 4, 3], False)
    assert heading_numbers("1 绪论") == ([1], True)
    assert heading_numbers("第 3 章 系统设计") == ([3], True)
    assert heading_numbers("第3章") == ([3], True)


def test_heading_numbers_ignores_non_numbered_titles() -> None:
    assert heading_numbers("摘  要") is None
    assert heading_numbers("ABSTRACT") is None
    assert heading_numbers("参考文献") is None
    assert heading_numbers("") is None
    assert heading_numbers(None) is None
    assert heading_numbers("第一章 绪论") is None, "中文数字章号不猜，交给人工"


# ------------------------------------------------------------- 空标题


def test_empty_heading_is_reported() -> None:
    report = audit_document(
        _ir([_heading("1 绪论", 1, 0), _heading("", 1, 1), _heading("3 需求分析", 1, 2)]),
        _pack(),
    )

    assert ("headings.non_empty", "H1 标题没有文字：可能是空行或分节符被识别成了标题") in _codes(
        report
    )


def test_all_text_headings_produce_no_empty_heading_finding() -> None:
    report = audit_document(
        _ir([_heading("1 绪论", 1, 0), _heading("2 相关技术介绍", 1, 1)]),
        _pack(),
    )

    assert "headings.non_empty" not in _rule_paths(report)


def test_heading_with_body_style_is_checked_by_heading_rules_only() -> None:
    """Normal 样式 + 大纲级别的标题不能同时套用正文规则。

    正文规则要 12pt/宋体、标题规则要 14pt/黑体，两套补丁会互相覆盖，
    审计永远收敛不了。这里断言：符合标题规则时，正文规则不再报错。
    """
    node = DocumentNode.create(
        kind=NodeKind.paragraph,
        locator=SourceLocator("docx", "body/p[0]"),
        text="2.1.2 Runge-Kutta方法",
        level=3,
        style="Normal",
        meta={"typography": {"sizes_pt": [14.0], "fonts_cn": ["黑体"]}},
    )
    pack = _pack(
        **{
            "styles.body.size_pt": 12.0,
            "styles.body.font_cn": "宋体",
            "styles.heading_3.size_pt": 14.0,
            "styles.heading_3.font_cn": "黑体",
        }
    )

    report = audit_document(_ir([node]), pack)

    assert report.findings == ()


# ------------------------------------------------------------- 编号规则


def test_duplicate_heading_numbers_are_reported() -> None:
    """承重：5.2.1 与 5.2.3 都叫"功能描述"不是重复编号；
    真正的编号重复是两个 5.2.1。"""
    report = audit_document(
        _ir(
            [
                _heading("5.2 系统功能设计", 2, 0),
                _heading("5.2.1 功能描述", 3, 1),
                _heading("5.2.1 功能描述", 3, 2),
            ]
        ),
        _pack(),
    )

    duplicates = [message for path, message in _codes(report) if path == "headings.numbering"]
    assert any("5.2.1 已在" in message for message in duplicates)


def test_missing_sibling_numbers_are_reported() -> None:
    report = audit_document(
        _ir(
            [
                _heading("3.1 功能需求", 2, 0),
                _heading("3.3 非功能需求", 2, 1),
            ]
        ),
        _pack(),
    )

    missing = [message for path, message in _codes(report) if path == "headings.numbering"]
    assert any("3.2 未出现" in message for message in missing)


def test_number_depth_mismatch_with_heading_level() -> None:
    report = audit_document(
        _ir([_heading("1.2 概述", 2, 0), _heading("5.2.3 功能实现", 2, 1)]),
        _pack(),
    )

    mismatch = [message for path, message in _codes(report) if path == "headings.numbering"]
    assert any("5.2.3 与标题层级 H2 不匹配" in message for message in mismatch)


def test_missing_space_after_number_is_reported_as_p3() -> None:
    report = audit_document(_ir([_heading("5.4.3功能实现", 3, 0)]), _pack())

    entry = next(item for item in report.findings if item.rule_path == "headings.numbering")
    assert entry.severity.value == "P3"
    assert "缺少空格" in entry.message


def test_unnumbered_titles_do_not_trigger_numbering_rules() -> None:
    """摘要/目录/参考文献本来就不编号，不应被当成缺号。"""
    report = audit_document(
        _ir(
            [
                _heading("摘  要", 1, 0),
                _heading("ABSTRACT", 1, 1),
                _heading("参考文献", 1, 2),
                _heading("1 绪论", 1, 3),
            ]
        ),
        _pack(),
    )

    assert "headings.numbering" not in _rule_paths(report)


def test_numbering_survives_a_chapter_reset() -> None:
    """每章重置编号：2.1 在 1.3 之后出现是正常的，不应报缺号。"""
    report = audit_document(
        _ir(
            [
                _heading("1 绪论", 1, 0),
                _heading("1.1 背景", 2, 1),
                _heading("1.2 内容", 2, 2),
                _heading("2 相关技术", 1, 3),
                _heading("2.1 技术一", 2, 4),
            ]
        ),
        _pack(),
    )

    assert "headings.numbering" not in _rule_paths(report)
