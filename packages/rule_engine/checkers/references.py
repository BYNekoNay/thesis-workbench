"""参考文献检查器：条目排版、悬挂缩进、西文字体与引用格式。"""

from __future__ import annotations

import re

from document_ir import NodeKind
from document_ir.references import extract_reference_entries, normalize_reference_text
from rule_engine.checkers.common import (
    AuditContext,
    _number,
    _typography,
    check_section_typography,
)
from rule_engine.models import Severity
from rule_engine.sections import locate_sections

_REF_YEAR = re.compile(r"\b(?:19|20)\d{2}\b")
_REF_PAGES = re.compile(r"\d+\s*[-–—~]\s*\d+")

SUPPORTED_RULES: frozenset[str] = frozenset(
    {
        "references.entry.size_pt",
        "references.entry.font_cn",
        "references.entry.font_en",
        "references.entry.line_spacing_pt",
        "references.entry.hanging_indent_pt",
        "references.entry.first_line_indent_pt",
        "references.entry.type_markers",
        "references.entry.required_fields",
        "references.entry.end_punctuation",
        "references.entry.sequence",
    }
)


def run(ctx: AuditContext) -> None:
    ir = ctx.ir
    rules = ctx.rules
    add = ctx.add
    sections = locate_sections(ir)
    check_section_typography(
        ctx,
        "references",
        "references.entry.size_pt",
        "references.entry.font_cn",
        "references.entry.line_spacing_pt",
        font_en_path="references.entry.font_en",
        category="references",
    )

    references_section = sections.get("references")
    if references_section is not None:
        for entry in references_section.nodes:
            if entry.kind is not NodeKind.paragraph or not (entry.text or "").strip():
                continue
            style_detail = ir.styles_detail.get(entry.style or "", {})
            hanging_rule = rules.get("references.entry.hanging_indent_pt")
            if hanging_rule is not None:
                expected_hanging = _number(hanging_rule.value)
                typography = _typography(entry)
                actual_hanging = _number(typography.get("hanging_indent_pt"))
                if actual_hanging is None:
                    first_indent = _number(typography.get("first_line_indent_pt"))
                    if first_indent is not None and first_indent < 0:
                        actual_hanging = -first_indent
                if actual_hanging is None:
                    style_hanging = _number(style_detail.get("hanging_indent_pt"))
                    if style_hanging is None:
                        style_first = _number(style_detail.get("first_line_indent_pt"))
                        if style_first is not None and style_first < 0:
                            style_hanging = -style_first
                    actual_hanging = style_hanging
                if expected_hanging is not None and actual_hanging is None:
                    add(
                        severity=Severity.P3,
                        category="references",
                        rule=hanging_rule,
                        message="参考文献条目未设置悬挂缩进",
                        locator=entry.locator.uri,
                        current=None,
                        expected=expected_hanging,
                        node_id=entry.id,
                        fixable=True,
                    )
                elif (
                    expected_hanging is not None
                    and actual_hanging is not None
                    and abs(actual_hanging - expected_hanging) > 0.5
                ):
                    add(
                        severity=Severity.P3,
                        category="references",
                        rule=hanging_rule,
                        message=f"参考文献条目悬挂缩进不符：当前 {actual_hanging}pt",
                        locator=entry.locator.uri,
                        current=actual_hanging,
                        expected=expected_hanging,
                        node_id=entry.id,
                        fixable=True,
                    )
            first_line_rule = rules.get("references.entry.first_line_indent_pt")
            if first_line_rule is not None:
                expected_first = _number(first_line_rule.value)
                typography = _typography(entry)
                actual_first = _number(typography.get("first_line_indent_pt"))
                if actual_first is None:
                    actual_first = _number(style_detail.get("first_line_indent_pt"))
                # “取消首行缩进 + 悬挂缩进 N 磅”在 OOXML 中表现为 firstLine 为负值，
                # 此时不能按 0 再报一次首行缩进不符；悬挂缩进本身由上面的规则负责校验。
                hanging_expected = _number(
                    rules["references.entry.hanging_indent_pt"].value
                    if hanging_rule is not None
                    else None
                )
                hanging_matches = (
                    hanging_expected is not None
                    and actual_first is not None
                    and actual_first < 0
                    and abs((-actual_first) - hanging_expected) <= 0.5
                )
                if expected_first is not None and abs(expected_first) <= 0.5 and hanging_matches:
                    continue
                if expected_first is not None and actual_first is None:
                    add(
                        severity=Severity.P3,
                        category="references",
                        rule=first_line_rule,
                        message="参考文献条目未设置首行缩进",
                        locator=entry.locator.uri,
                        current=None,
                        expected=expected_first,
                        node_id=entry.id,
                        fixable=True,
                    )
                elif (
                    expected_first is not None
                    and actual_first is not None
                    and abs(actual_first - expected_first) > 0.5
                ):
                    add(
                        severity=Severity.P3,
                        category="references",
                        rule=first_line_rule,
                        message=f"参考文献条目首行缩进不符：当前 {actual_first}pt",
                        locator=entry.locator.uri,
                        current=actual_first,
                        expected=expected_first,
                        node_id=entry.id,
                        fixable=True,
                    )
    # ------------------------------------------------------------ 参考文献条目
    reference_entries = extract_reference_entries(ir)
    type_rule = rules.get("references.entry.type_markers")
    if type_rule is not None:
        allowed = [
            normalize_reference_text(str(item)).upper()
            for item in (type_rule.value if isinstance(type_rule.value, list) else [])
        ]
        for entry in reference_entries:
            normal = normalize_reference_text(entry.text).upper()
            if allowed and not any(marker in normal for marker in allowed):
                add(
                    severity=Severity.P3,
                    category="references",
                    rule=type_rule,
                    message="参考文献条目缺少文献类型标识（如 [J]/[M]/[EB/OL]）",
                    locator=entry.locator,
                    current=entry.text[:80],
                    expected="/".join(allowed),
                )

    fields_rule = rules.get("references.entry.required_fields")
    if fields_rule is not None and isinstance(fields_rule.value, list):
        required_fields = {str(item).lower() for item in fields_rule.value}
        for entry in reference_entries:
            normal = normalize_reference_text(entry.text)
            missing: list[str] = []
            if "year" in required_fields and not _REF_YEAR.search(normal):
                missing.append("年份")
            if "pages" in required_fields and not _REF_PAGES.search(normal):
                missing.append("页码范围")
            if missing:
                add(
                    severity=Severity.P3,
                    category="references",
                    rule=fields_rule,
                    message=f"参考文献条目缺少{'/'.join(missing)}",
                    locator=entry.locator,
                    current=entry.text[:80],
                    expected="/".join(missing),
                )

    punctuation_rule = rules.get("references.entry.end_punctuation")
    if punctuation_rule is not None and bool(punctuation_rule.value):
        for entry in reference_entries:
            if not normalize_reference_text(entry.text).rstrip().endswith("."):
                add(
                    severity=Severity.P3,
                    category="references",
                    rule=punctuation_rule,
                    message="参考文献条目未以句点结尾",
                    locator=entry.locator,
                    current=entry.text[-20:],
                    expected=".",
                )

    sequence_rule = rules.get("references.entry.sequence")
    if sequence_rule is not None and bool(sequence_rule.value):
        ordinal = 0
        for entry in reference_entries:
            if entry.number is None:
                continue
            ordinal += 1
            if entry.number != ordinal:
                add(
                    severity=Severity.P2,
                    category="references",
                    rule=sequence_rule,
                    message=f"参考文献编号不连续：当前 [{entry.number}]，应为 [{ordinal}]",
                    locator=entry.locator,
                    current=entry.number,
                    expected=ordinal,
                )
