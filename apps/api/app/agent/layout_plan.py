"""审计 finding → 排版补丁操作（共享给 HTTP 修复计划与 Agent 排版修复）。

只处理“能确定”的排版项：页边距、正文字号/中文字体/固定行距、H1–H3 字号与中文字体。
其余 finding 一律进 skipped，交人工处理。
"""

from __future__ import annotations

from typing import Any

# 段落级格式规则 → set_paragraph_format 的字段名。
PARAGRAPH_FORMAT_PATHS = {
    "styles.body.alignment": "alignment",
    "styles.body.first_line_indent_pt": "first_line_indent_pt",
    "styles.body.space_before_pt": "space_before_pt",
    "styles.body.space_after_pt": "space_after_pt",
    "styles.heading_1.keep_with_next": "keep_with_next",
    "styles.heading_2.keep_with_next": "keep_with_next",
    "styles.heading_3.keep_with_next": "keep_with_next",
}

FIXABLE_PREFIXES = (
    "page.margins.",
    "styles.body.size_pt",
    "styles.body.font_cn",
    "styles.body.font_en",
    "styles.body.line_spacing_pt",
    "styles.body.alignment",
    "styles.body.first_line_indent_pt",
    "styles.body.space_before_pt",
    "styles.body.space_after_pt",
    "styles.heading_1.keep_with_next",
    "styles.heading_2.keep_with_next",
    "styles.heading_3.keep_with_next",
    "styles.heading_1.size_pt",
    "styles.heading_1.font_cn",
    "styles.heading_2.size_pt",
    "styles.heading_2.font_cn",
    "styles.heading_3.size_pt",
    "styles.heading_3.font_cn",
    # 摘要/关键词/参考文献的字体字号与固定行距是可逆的段落/run 格式，
    # 学校规范明确给出取值时可以直接修；内容不改。
    "abstract.zh.size_pt",
    "abstract.zh.font_cn",
    "abstract.zh.line_spacing_pt",
    "keywords.zh.size_pt",
    "keywords.zh.font_cn",
    "abstract.en.size_pt",
    "abstract.en.font_en",
    "abstract.en.line_spacing_pt",
    "keywords.en.size_pt",
    "keywords.en.font_en",
    "references.entry.size_pt",
    "references.entry.font_cn",
    "references.entry.line_spacing_pt",
    # 表格版式：对齐、跨页重复标题行、三线表都是可逆的表格属性。
    "tables.alignment",
    "tables.header_repeat",
    "tables.style.three_line",
)


def build_layout_operations(
    findings: list[dict[str, Any]], selected: set[str]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    ops: dict[tuple[str, str], dict[str, Any]] = {}
    skipped: list[dict[str, Any]] = []
    for finding in findings:
        path = finding["rule_path"]
        if not finding.get("fixable") or not path.startswith(FIXABLE_PREFIXES):
            skipped.append(
                {
                    "rule_path": path,
                    "locator": finding.get("locator"),
                    "message": finding.get("message"),
                    "reason": "该问题不支持自动修复，需要人工处理",
                }
            )
            continue
        if selected and path not in selected:
            skipped.append(
                {
                    "rule_path": path,
                    "locator": finding.get("locator"),
                    "message": finding.get("message"),
                    "reason": "未在本计划中选择",
                }
            )
            continue

        locator = str(finding["locator"])
        if path.startswith("page.margins."):
            side = path.removeprefix("page.margins.").removesuffix("_mm")
            key = ("set_margins", locator)
            existing = ops.get(key)
            value = dict(existing["new_value"]) if existing else {}
            value[side] = finding["expected"]
            ops[key] = {
                "op": "set_margins",
                "target_locator": locator,
                "old_value": existing["old_value"] if existing else {},
                "new_value": value,
                "rule_id": path,
                "confidence": 1.0,
            }
            continue

        if path == "tables.alignment":
            ops[("set_table_alignment", locator)] = {
                "op": "set_table_alignment",
                "target_locator": locator,
                "old_value": finding.get("current"),
                "new_value": finding["expected"],
                "rule_id": path,
                "confidence": 1.0,
            }
            continue

        if path == "tables.header_repeat":
            ops[("set_table_header_repeat", locator)] = {
                "op": "set_table_header_repeat",
                "target_locator": locator,
                "old_value": finding.get("current"),
                "new_value": bool(finding["expected"]),
                "rule_id": path,
                "confidence": 1.0,
            }
            continue

        if path == "tables.style.three_line":
            if not finding["expected"]:
                # 取消三线表等于重建边框，无法确定该用哪种样式；退回人工。
                skipped.append(
                    {
                        "rule_path": path,
                        "locator": locator,
                        "message": finding.get("message"),
                        "reason": "取消三线表需要人工决定新的边框样式",
                    }
                )
                continue
            ops[("set_table_borders", locator)] = {
                "op": "set_table_borders",
                "target_locator": locator,
                "old_value": finding.get("current"),
                "new_value": {"style": "three_line"},
                "rule_id": path,
                "confidence": 1.0,
            }
            continue

        format_key = PARAGRAPH_FORMAT_PATHS.get(path)
        if format_key is not None:
            key = ("set_paragraph_format", locator)
            existing = ops.get(key)
            value = dict(existing["new_value"]) if existing else {}
            value[format_key] = finding["expected"]
            ops[key] = {
                "op": "set_paragraph_format",
                "target_locator": locator,
                "old_value": existing["old_value"] if existing else finding.get("current"),
                "new_value": value,
                "rule_id": existing["rule_id"] if existing else path,
                "confidence": 1.0,
            }
            continue

        if path.endswith("line_spacing_pt"):
            key = ("set_line_spacing", locator)
            ops[key] = {
                "op": "set_line_spacing",
                "target_locator": locator,
                "old_value": finding.get("current"),
                "new_value": {"exact_pt": finding["expected"]},
                "rule_id": path,
                "confidence": 1.0,
            }
            continue

        if path.endswith("size_pt"):
            spec = {"size_pt": finding["expected"]}
        elif path.endswith("font_en"):
            spec = {"font_en": finding["expected"]}
        else:
            spec = {"font_cn": finding["expected"]}
        key = ("set_run_font", locator)
        existing = ops.get(key)
        merged = {**(existing["new_value"] if existing else {}), **spec}
        ops[key] = {
            "op": "set_run_font",
            "target_locator": locator,
            "old_value": existing["old_value"] if existing else finding.get("current"),
            "new_value": merged,
            "rule_id": existing["rule_id"] if existing else path,
            "confidence": 1.0,
        }
    return list(ops.values()), skipped


__all__ = ["FIXABLE_PREFIXES", "build_layout_operations"]
