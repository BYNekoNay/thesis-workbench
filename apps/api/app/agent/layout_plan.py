"""审计 finding → 排版补丁操作（共享给 HTTP 修复计划与 Agent 排版修复）。

只处理“能确定”的排版项：页边距、正文字号/中文字体/固定行距、H1–H3 字号与中文字体。
其余 finding 一律进 skipped，交人工处理。
"""

from __future__ import annotations

import re
from collections.abc import Mapping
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

_DYNAMIC_FORMAT_SUFFIXES = {
    "alignment": "alignment",
    "space_before_pt": "space_before_pt",
    "space_after_pt": "space_after_pt",
    "hanging_indent_pt": "hanging_indent_pt",
    "first_line_indent_pt": "first_line_indent_pt",
}


def _dynamic_format_key(path: str) -> str | None:
    if path.startswith(
        (
            "styles.heading_",
            "figures.caption.",
            "tables.caption.",
            "tables.cell.",
            "references.entry.",
        )
    ):
        for suffix, key in _DYNAMIC_FORMAT_SUFFIXES.items():
            if path.endswith(f".{suffix}"):
                return key
    return None


FIXABLE_PREFIXES = (
    "page.margins.",
    "page.size",
    "headings.numbering",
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
    "styles.heading_1.font_en",
    "styles.heading_1.bold",
    "styles.heading_1.alignment",
    "styles.heading_1.space_before_pt",
    "styles.heading_1.space_after_pt",
    "styles.heading_1.line_spacing_pt",
    "styles.heading_2.size_pt",
    "styles.heading_2.font_cn",
    "styles.heading_2.font_en",
    "styles.heading_2.bold",
    "styles.heading_2.alignment",
    "styles.heading_2.space_before_pt",
    "styles.heading_2.space_after_pt",
    "styles.heading_2.line_spacing_pt",
    "styles.heading_3.size_pt",
    "styles.heading_3.font_cn",
    "styles.heading_3.font_en",
    "styles.heading_3.bold",
    "styles.heading_3.alignment",
    "styles.heading_3.space_before_pt",
    "styles.heading_3.space_after_pt",
    "styles.heading_3.line_spacing_pt",
    "figures.caption.font_cn",
    "figures.caption.font_en",
    "figures.caption.size_pt",
    "figures.caption.bold",
    "figures.caption.alignment",
    "figures.caption.space_before_pt",
    "figures.caption.space_after_pt",
    "figures.caption.line_spacing_pt",
    "tables.caption.font_cn",
    "tables.caption.font_en",
    "tables.caption.size_pt",
    "tables.caption.bold",
    "tables.caption.alignment",
    "tables.caption.space_before_pt",
    "tables.caption.space_after_pt",
    "tables.caption.line_spacing_pt",
    "tables.cell.",
    "page.header.",
    "page.footer.",
    "page.sections.start_new_page",
    "page.sections.page_number_start",
    "page.sections.body_page_number_start",
    # 摘要/关键词/参考文献的字体字号与固定行距是可逆的段落/run 格式，
    # 学校规范明确给出取值时可以直接修；内容不改。
    "abstract.zh.size_pt",
    "abstract.zh.font_cn",
    "abstract.zh.line_spacing_pt",
    "keywords.zh.size_pt",
    "keywords.zh.font_cn",
    "keywords.zh.line_spacing_pt",
    "abstract.en.size_pt",
    "abstract.en.font_en",
    "abstract.en.line_spacing_pt",
    "keywords.en.size_pt",
    "keywords.en.font_en",
    "keywords.en.line_spacing_pt",
    "references.entry.size_pt",
    "references.entry.font_cn",
    "references.entry.font_en",
    "references.entry.line_spacing_pt",
    "references.entry.hanging_indent_pt",
    "references.entry.first_line_indent_pt",
    # 表格版式：对齐、跨页重复标题行、三线表都是可逆的表格属性。
    "tables.alignment",
    "tables.header_repeat",
    "tables.style.three_line",
)

_MISSING = object()


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _as_int(value: Any) -> int | None:
    """把期望值安全转成整数；非法值返回 None（调用方降级为人工项）。"""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if value.is_integer() else None
    if isinstance(value, str):
        try:
            return int(value.strip())
        except ValueError:
            return None
    return None


_HEADING_STYLE_RE = re.compile(r"^(?:标题|heading)\s*([1-9]\d*)$", re.IGNORECASE)


def _rule_value(rules: Mapping[str, Any] | None, path: str) -> Any:
    if not rules or path not in rules:
        return _MISSING
    rule = rules[path]
    value = getattr(rule, "value", rule)
    return _MISSING if value is None else value


def _merge_dict_op(
    ops: dict[tuple[str, str], dict[str, Any]],
    op_name: str,
    locator: str,
    patch: dict[str, Any],
    rule_path: str,
    *,
    old_value: Any = None,
) -> None:
    key = (op_name, locator)
    existing = ops.get(key)
    existing_value = existing["new_value"] if existing else None
    base = dict(existing_value) if isinstance(existing_value, dict) else {}
    base.update(patch)
    ops[key] = {
        "op": op_name,
        "target_locator": locator,
        "old_value": existing["old_value"] if existing else old_value,
        "new_value": base,
        "rule_id": existing["rule_id"] if existing else rule_path,
        "confidence": 1.0,
    }


def _ensure_heading_rule_ops(
    ops: dict[tuple[str, str], dict[str, Any]],
    locator: str,
    level: int,
    rule_path: str,
    rules: Mapping[str, Any] | None,
    *,
    old_value: Any = None,
) -> None:
    """把规则包该级标题的完整要求合并进操作，避免只改样式却留下旧正文 run 覆盖。"""
    if not rules:
        return
    prefix = f"styles.heading_{level}."

    def merge(op_name: str, patch: dict[str, Any]) -> None:
        _merge_dict_op(ops, op_name, locator, patch, rule_path, old_value=old_value)

    size_pt = _rule_value(rules, prefix + "size_pt")
    if _is_number(size_pt):
        merge("set_run_font", {"size_pt": size_pt})
    font_cn = _rule_value(rules, prefix + "font_cn")
    if isinstance(font_cn, str) and font_cn.strip():
        merge("set_run_font", {"font_cn": font_cn.strip()})
    font_en = _rule_value(rules, prefix + "font_en")
    if isinstance(font_en, str) and font_en.strip():
        merge("set_run_font", {"font_en": font_en.strip()})
    bold = _rule_value(rules, prefix + "bold")
    if isinstance(bold, (bool, int)):
        merge("set_run_font", {"bold": bool(bold)})
    alignment = _rule_value(rules, prefix + "alignment")
    if isinstance(alignment, str) and alignment.strip():
        merge("set_paragraph_format", {"alignment": alignment.strip().lower()})
    for suffix in ("space_before_pt", "space_after_pt"):
        spacing = _rule_value(rules, prefix + suffix)
        if _is_number(spacing):
            merge("set_paragraph_format", {suffix: spacing})
    keep = _rule_value(rules, prefix + "keep_with_next")
    if isinstance(keep, (bool, int)):
        merge("set_paragraph_format", {"keep_with_next": bool(keep)})
    line_spacing = _rule_value(rules, prefix + "line_spacing_pt")
    if _is_number(line_spacing):
        merge("set_line_spacing", {"exact_pt": line_spacing})


def build_layout_operations(
    findings: list[dict[str, Any]],
    selected: set[str],
    *,
    rules: Mapping[str, Any] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    ops: dict[tuple[str, str], dict[str, Any]] = {}
    skipped: list[dict[str, Any]] = []

    # 预扫描：同一段落若要从正文样式切换为标题样式，先记下来，后续正文补丁一律剔除。
    heading_switch_locators: set[str] = set()
    if not selected or "headings.numbering" in selected:
        for finding in findings:
            if not isinstance(finding, dict):
                continue
            if finding.get("rule_path") != "headings.numbering" or not finding.get("fixable"):
                continue
            locator = str(finding.get("locator") or "")
            expected_style = finding.get("expected")
            if (
                locator
                and isinstance(expected_style, str)
                and _HEADING_STYLE_RE.match(expected_style.strip())
            ):
                heading_switch_locators.add(locator)

    def skip(path: str, locator: str | None, finding: dict[str, Any], reason: str) -> None:
        skipped.append(
            {
                "rule_path": path,
                "locator": locator,
                "message": finding.get("message"),
                "reason": reason,
            }
        )

    for finding in findings:
        if not isinstance(finding, dict):
            skip("", None, {}, "非法的问题条目，已降级为人工处理")
            continue
        path = finding.get("rule_path")
        if not isinstance(path, str) or not path:
            skip("", finding.get("locator"), finding, "缺少规则路径，已降级为人工处理")
            continue
        if not finding.get("fixable") or not path.startswith(FIXABLE_PREFIXES):
            skip(path, finding.get("locator"), finding, "该问题不支持自动修复，需要人工处理")
            continue
        if selected and path not in selected:
            skip(path, finding.get("locator"), finding, "未在本计划中选择")
            continue

        locator = str(finding.get("locator") or "")
        if not locator:
            skip(path, None, finding, "缺少定位信息，已降级为人工处理")
            continue
        if path.startswith("styles.body.") and locator in heading_switch_locators:
            skip(path, locator, finding, "同一段落将切换为标题样式，已剔除正文样式补丁")
            continue
        expected = finding.get("expected", _MISSING)
        if expected is _MISSING:
            skip(path, locator, finding, "缺少期望值，已降级为人工处理")
            continue
        heading_path = re.match(r"^styles\.heading_(\d+)\.", path)
        if heading_path is not None and rules:
            _ensure_heading_rule_ops(
                ops,
                locator,
                int(heading_path.group(1)),
                path,
                rules,
                old_value=finding.get("current"),
            )

        if path.startswith("page.margins."):
            side = path.removeprefix("page.margins.").removesuffix("_mm")
            if side not in {"top", "bottom", "left", "right"} or not _is_number(expected):
                skip(path, locator, finding, "页边距期望值非法，已降级为人工处理")
                continue
            key = ("set_margins", locator)
            existing = ops.get(key)
            value = dict(existing["new_value"]) if existing else {}
            value[side] = expected
            ops[key] = {
                "op": "set_margins",
                "target_locator": locator,
                "old_value": existing["old_value"] if existing else {},
                "new_value": value,
                "rule_id": path,
                "confidence": 1.0,
            }
            continue

        if path == "page.size":
            if expected in (None, "") or not isinstance(expected, (str, dict, list, tuple)):
                skip(path, locator, finding, "纸张尺寸期望值非法，已降级为人工处理")
                continue
            ops[("set_page_size", locator)] = {
                "op": "set_page_size",
                "target_locator": locator,
                "old_value": finding.get("current"),
                "new_value": expected,
                "rule_id": path,
                "confidence": 1.0,
            }
            continue

        if path == "headings.numbering":
            expected_style = expected
            if expected_style in (None, "", "对应标题样式") or not isinstance(expected_style, str):
                skip(path, locator, finding, "缺少目标标题样式，无法自动切换段落样式")
                continue
            ops[("set_paragraph_style", locator)] = {
                "op": "set_paragraph_style",
                "target_locator": locator,
                "old_value": finding.get("current"),
                "new_value": expected_style,
                "rule_id": path,
                "confidence": 1.0,
            }
            heading_match = _HEADING_STYLE_RE.match(expected_style.strip())
            if heading_match is not None and rules:
                _ensure_heading_rule_ops(
                    ops,
                    locator,
                    int(heading_match.group(1)),
                    path,
                    rules,
                    old_value=finding.get("current"),
                )
            continue

        if path == "page.header.text":
            if isinstance(expected, dict):
                skip(path, locator, finding, "按角色变化的页眉期望无法自动映射为单节补丁")
                continue
            ops[("set_section_header", locator)] = {
                "op": "set_section_header",
                "target_locator": locator,
                "old_value": finding.get("current"),
                "new_value": {"text": "" if expected is None else str(expected)},
                "rule_id": path,
                "confidence": 1.0,
            }
            continue

        if path == "page.footer.page_number":
            if isinstance(expected, dict):
                skip(path, locator, finding, "按角色变化的页码期望无法自动映射为单节补丁")
                continue
            if not isinstance(expected, (bool, int)):
                skip(path, locator, finding, "页码开关期望值非法，已降级为人工处理")
                continue
            ops[("set_section_footer", locator)] = {
                "op": "set_section_footer",
                "target_locator": locator,
                "old_value": finding.get("current"),
                "new_value": {"page_number": bool(expected)},
                "rule_id": path,
                "confidence": 1.0,
            }
            continue

        if path == "page.footer.number_format":
            if isinstance(expected, dict):
                skip(path, locator, finding, "按角色变化的页码格式无法自动映射为单节补丁")
                continue
            if not isinstance(expected, str) or not expected.strip():
                skip(path, locator, finding, "页码格式期望值非法，已降级为人工处理")
                continue
            key = ("set_page_number_format", locator)
            existing = ops.get(key)
            ops[key] = {
                "op": "set_page_number_format",
                "target_locator": locator,
                "old_value": existing["old_value"] if existing else finding.get("current"),
                "new_value": {
                    **(existing["new_value"] if existing else {}),
                    "format": expected,
                },
                "rule_id": existing["rule_id"] if existing else path,
                "confidence": 1.0,
            }
            continue

        if path in {"page.sections.page_number_start", "page.sections.body_page_number_start"}:
            start = _as_int(expected)
            if start is None:
                skip(path, locator, finding, "起始页码期望值非法，已降级为人工处理")
                continue
            key = ("set_page_number_format", locator)
            existing = ops.get(key)
            ops[key] = {
                "op": "set_page_number_format",
                "target_locator": locator,
                "old_value": existing["old_value"] if existing else finding.get("current"),
                "new_value": {
                    **(existing["new_value"] if existing else {}),
                    "start": start,
                },
                "rule_id": existing["rule_id"] if existing else path,
                "confidence": 1.0,
            }
            continue

        if path == "page.sections.start_new_page":
            if not isinstance(expected, (bool, int)):
                skip(path, locator, finding, "分节起始格式期望值非法，已降级为人工处理")
                continue
            ops[("set_section_start_type", locator)] = {
                "op": "set_section_start_type",
                "target_locator": locator,
                "old_value": finding.get("current"),
                "new_value": "new_page" if expected else "continuous",
                "rule_id": path,
                "confidence": 1.0,
            }
            continue

        if path == "tables.alignment":
            if not isinstance(expected, str) or not expected:
                skip(path, locator, finding, "表格对齐期望值非法，已降级为人工处理")
                continue
            ops[("set_table_alignment", locator)] = {
                "op": "set_table_alignment",
                "target_locator": locator,
                "old_value": finding.get("current"),
                "new_value": expected,
                "rule_id": path,
                "confidence": 1.0,
            }
            continue

        if path == "tables.header_repeat":
            if not isinstance(expected, (bool, int)):
                skip(path, locator, finding, "重复标题行期望值非法，已降级为人工处理")
                continue
            ops[("set_table_header_repeat", locator)] = {
                "op": "set_table_header_repeat",
                "target_locator": locator,
                "old_value": finding.get("current"),
                "new_value": bool(expected),
                "rule_id": path,
                "confidence": 1.0,
            }
            continue

        if path == "tables.style.three_line":
            if not expected:
                # 取消三线表等于重建边框，无法确定该用哪种样式；退回人工。
                skip(path, locator, finding, "取消三线表需要人工决定新的边框样式")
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

        format_key = PARAGRAPH_FORMAT_PATHS.get(path) or _dynamic_format_key(path)
        if format_key is not None:
            if format_key == "alignment":
                if not isinstance(expected, str) or not expected:
                    skip(path, locator, finding, "对齐方式期望值非法，已降级为人工处理")
                    continue
            elif format_key == "keep_with_next":
                if not isinstance(expected, (bool, int)):
                    skip(path, locator, finding, "keep_with_next 期望值非法，已降级为人工处理")
                    continue
                expected = bool(expected)
            elif format_key in {
                "first_line_indent_pt",
                "hanging_indent_pt",
                "space_before_pt",
                "space_after_pt",
            } and not _is_number(expected):
                skip(path, locator, finding, "段落格式期望值非法，已降级为人工处理")
                continue
            key = ("set_paragraph_format", locator)
            existing = ops.get(key)
            value = dict(existing["new_value"]) if existing else {}
            value[format_key] = expected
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
            if not _is_number(expected):
                skip(path, locator, finding, "行距期望值非法，已降级为人工处理")
                continue
            key = ("set_line_spacing", locator)
            ops[key] = {
                "op": "set_line_spacing",
                "target_locator": locator,
                "old_value": finding.get("current"),
                "new_value": {"exact_pt": expected},
                "rule_id": path,
                "confidence": 1.0,
            }
            continue

        if path.endswith("size_pt"):
            if not _is_number(expected):
                skip(path, locator, finding, "字号期望值非法，已降级为人工处理")
                continue
            spec = {"size_pt": expected}
        elif path.endswith("font_en"):
            if not isinstance(expected, str) or not expected.strip():
                skip(path, locator, finding, "西文字体期望值非法，已降级为人工处理")
                continue
            spec = {"font_en": expected}
        elif path.endswith("font_cn"):
            if not isinstance(expected, str) or not expected.strip():
                skip(path, locator, finding, "中文字体期望值非法，已降级为人工处理")
                continue
            spec = {"font_cn": expected}
        elif path.endswith(".bold"):
            if not isinstance(expected, (bool, int)):
                skip(path, locator, finding, "加粗期望值非法，已降级为人工处理")
                continue
            spec = {"bold": bool(expected)}
        else:
            skip(path, locator, finding, "该问题不支持自动修复，需要人工处理")
            continue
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
