"""段落格式：对齐、段前段后、标题与下段同页的检查范围与可修性。"""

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
from rule_engine.coverage import rule_has_checker


def _node(
    text: str,
    index: int,
    *,
    level: int | None = None,
    style: str = "Normal",
    typography: dict[str, Any] | None = None,
) -> DocumentNode:
    return DocumentNode.create(
        kind=NodeKind.paragraph,
        locator=SourceLocator("docx", f"body/p[{index}]"),
        text=text,
        level=level,
        style=style,
        meta={"typography": typography} if typography else None,
    )


def _ir(nodes: list[DocumentNode]) -> DocumentIR:
    return DocumentIR(
        source=SourceInfo(
            filename="p.docx",
            sha256="e" * 64,
            size_bytes=1,
            media_type="docx",
            parser="test",
            parser_version="1",
        ),
        sections=[SectionInfo(index=0, locator=SourceLocator("docx", "section[0]"))],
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
    return RulePack(pack_id="p", version=1, status=PackStatus.confirmed, rules=rules)


def test_body_alignment_and_spacing_findings_are_fixable() -> None:
    nodes = [
        _node("1 绪论", 0, level=1, style="Heading 1"),
        _node(
            "本文研究论文格式规范的自动化检查方法。",
            1,
            typography={"alignment": "center", "space_before_pt": 12.0, "space_after_pt": 12.0},
        ),
        _node(
            "1.1 研究背景",
            2,
            level=2,
            style="Heading 2",
            typography={"keep_with_next": False},
        ),
    ]
    pack = _pack(
        {
            "styles.body.alignment": "justify",
            "styles.body.space_before_pt": 0,
            "styles.body.space_after_pt": 0,
            "styles.heading_2.keep_with_next": True,
        }
    )
    report = audit_document(_ir(nodes), pack)
    paths = [finding.rule_path for finding in report.findings]
    assert "styles.body.alignment" in paths
    assert "styles.body.space_before_pt" in paths
    assert "styles.body.space_after_pt" in paths
    assert "styles.heading_2.keep_with_next" in paths
    assert all(finding.fixable for finding in report.findings)


def test_body_rules_skip_references_region() -> None:
    nodes = [
        _node("1 绪论", 0, level=1, style="Heading 1"),
        _node("正文段落。", 1, typography={"alignment": "center"}),
        _node("参考文献", 2),
        _node("[1] 某某．论文［Ｊ］．学报，2020．", 3, typography={"alignment": "center"}),
    ]
    report = audit_document(_ir(nodes), _pack({"styles.body.alignment": "justify"}))
    locators = [finding.locator for finding in report.findings]
    assert locators == ["docx:body/p[1]"]


def test_paragraph_format_rules_have_coverage() -> None:
    for path in (
        "styles.body.alignment",
        "styles.body.space_before_pt",
        "styles.body.space_after_pt",
        "styles.body.first_line_indent_pt",
        "styles.heading_1.keep_with_next",
        "styles.heading_2.keep_with_next",
        "styles.heading_3.keep_with_next",
    ):
        assert rule_has_checker(path), path
