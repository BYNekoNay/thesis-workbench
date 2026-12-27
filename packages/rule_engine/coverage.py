"""规则覆盖率：哪些已确认规则真的有检查器。

审计报告只能说明“在现有规则下没有发现问题”，不能说明“学校规范全覆盖”。
这个模块把这件事显式化：规则包里的每条 confirmed 规则，要么映射到
``audit_document`` 的某个检查，要么列进 ``unchecked_confirmed_rules``，
由质量报告和批量门禁决定是否放行。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from rule_engine.models import RulePack, RuleStatus

# 与 ``rule_engine/audit.py`` 的检查项一一对应。新增审计检查时必须同步这里，
# 否则规则会被当成“没有检查器”，质量报告会把它暴露出来。
SUPPORTED_RULE_PATHS: frozenset[str] = frozenset(
    {
        "page.size",
        "page.margins.top_mm",
        "page.margins.bottom_mm",
        "page.margins.left_mm",
        "page.margins.right_mm",
        "page.footer.page_number",
        "page.footer.number_format",
        "page.header.text",
        "page.header.distance_mm",
        "page.footer.distance_mm",
        "page.sections.start_new_page",
        "page.sections.different_first_page",
        "page.sections.even_odd_headers",
        "page.sections.page_number_start",
        "page.sections.body_page_number_start",
        "styles.body.style_name",
        "styles.body.size_pt",
        "styles.body.font_cn",
        "styles.body.font_en",
        "styles.body.line_spacing_pt",
        "styles.body.line_spacing",
        "styles.body.first_line_indent_pt",
        "styles.body.alignment",
        "styles.body.space_before_pt",
        "styles.body.space_after_pt",
        "styles.heading_1.keep_with_next",
        "styles.heading_2.keep_with_next",
        "styles.heading_3.keep_with_next",
        "headings.max_level",
        "headings.non_empty",
        "headings.numbering",
        "styles.heading_1.size_pt",
        "styles.heading_1.font_cn",
        "styles.heading_1.font_en",
        "styles.heading_1.alignment",
        "styles.heading_1.space_before_pt",
        "styles.heading_1.space_after_pt",
        "styles.heading_1.line_spacing_pt",
        "styles.heading_1.bold",
        "styles.heading_1.style_name",
        "styles.heading_2.size_pt",
        "styles.heading_2.font_cn",
        "styles.heading_2.font_en",
        "styles.heading_2.alignment",
        "styles.heading_2.space_before_pt",
        "styles.heading_2.space_after_pt",
        "styles.heading_2.line_spacing_pt",
        "styles.heading_2.bold",
        "styles.heading_2.style_name",
        "styles.heading_3.size_pt",
        "styles.heading_3.font_cn",
        "styles.heading_3.font_en",
        "styles.heading_3.alignment",
        "styles.heading_3.space_before_pt",
        "styles.heading_3.space_after_pt",
        "styles.heading_3.line_spacing_pt",
        "styles.heading_3.bold",
        "styles.heading_3.style_name",
        "figures.caption.position",
        "figures.caption.prefix",
        "figures.caption.font_cn",
        "figures.caption.font_en",
        "figures.caption.size_pt",
        "figures.caption.bold",
        "figures.caption.alignment",
        "figures.caption.space_before_pt",
        "figures.caption.space_after_pt",
        "figures.caption.line_spacing_pt",
        "figures.alignment",
        "figures.fit_content_width",
        "tables.caption.position",
        "tables.caption.prefix",
        "tables.caption.font_cn",
        "tables.caption.font_en",
        "tables.caption.size_pt",
        "tables.caption.bold",
        "tables.caption.alignment",
        "tables.caption.space_before_pt",
        "tables.caption.space_after_pt",
        "tables.caption.line_spacing_pt",
        "tables.cell.font_cn",
        "tables.cell.font_en",
        "tables.cell.size_pt",
        "tables.cell.bold",
        "tables.cell.alignment",
        "tables.cell.line_spacing_pt",
        "tables.alignment",
        "tables.header_repeat",
        "tables.style.three_line",
        "abstract.zh.size_pt",
        "abstract.zh.font_cn",
        "abstract.zh.line_spacing_pt",
        "keywords.zh.size_pt",
        "keywords.zh.font_cn",
        "keywords.zh.count_min",
        "keywords.zh.count_max",
        "keywords.zh.separator",
        "abstract.en.size_pt",
        "abstract.en.font_en",
        "abstract.en.line_spacing_pt",
        "keywords.zh.line_spacing_pt",
        "keywords.en.size_pt",
        "keywords.en.font_en",
        "keywords.en.line_spacing_pt",
        "keywords.en.count_min",
        "keywords.en.count_max",
        "keywords.en.separator",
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
        "structure.required_sections",
        "structure.required_front_matter",
        "structure.section_order",
        "equations.caption.prefix",
    }
)

SUPPORTED_RULE_PREFIXES: tuple[str, ...] = ()


def rule_has_checker(path: str) -> bool:
    """该规则路径是否真的有审计检查器（精确匹配，避免通配虚报）。"""
    return path in SUPPORTED_RULE_PATHS


def _rule_list(rules: Sequence[Mapping[str, object]]) -> list[dict[str, object]]:
    return sorted((dict(item) for item in rules), key=lambda item: str(item.get("path") or ""))


def coverage_report(pack: RulePack) -> dict[str, Any]:
    """返回规则覆盖率；没有 confirmed 规则时指标为 ``None``，不伪造成 0/1。"""
    confirmed: list[dict[str, object]] = []
    needs_review: list[dict[str, object]] = []
    for rule in pack.rules.values():
        entry = {
            "path": rule.path,
            "value": rule.value,
            "status": rule.status.value,
            "source": rule.source.describe(),
        }
        if rule.status is RuleStatus.confirmed and rule.value is not None:
            confirmed.append(entry)
        elif rule.status is RuleStatus.needs_review:
            needs_review.append(entry)

    checked = [item for item in confirmed if rule_has_checker(str(item["path"]))]
    unchecked = [item for item in confirmed if not rule_has_checker(str(item["path"]))]

    total = len(confirmed)
    ratio = (len(checked) / total) if total else None
    return {
        "confirmed_rules": _rule_list(confirmed),
        "checked_rules": _rule_list(checked),
        "unchecked_confirmed_rules": _rule_list(unchecked),
        "needs_review_rules": _rule_list(needs_review),
        "confirmed_count": total,
        "checked_count": len(checked),
        "unchecked_count": len(unchecked),
        "coverage_ratio": ratio,
    }


__all__ = [
    "SUPPORTED_RULE_PATHS",
    "SUPPORTED_RULE_PREFIXES",
    "coverage_report",
    "rule_has_checker",
]
