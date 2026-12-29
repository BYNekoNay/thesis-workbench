"""页面版式检查器：纸张、页边距、页码、页眉页脚与分节。"""

from __future__ import annotations

from typing import Any

from rule_engine.checkers.common import AuditContext, _number, _parse_page_size, _section_roles
from rule_engine.models import Severity

SUPPORTED_RULES: frozenset[str] = frozenset(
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
    }
)


def run(ctx: AuditContext) -> None:
    ir = ctx.ir
    rules = ctx.rules
    add = ctx.add

    # ---------------------------------------------------------------- 页面
    size_rule = rules.get("page.size")
    for section in ir.sections:
        if size_rule is not None:
            expected = _parse_page_size(size_rule.value)
            actual = (
                (section.page_width_mm, section.page_height_mm)
                if section.page_width_mm and section.page_height_mm
                else None
            )
            if (
                expected
                and actual
                and any(abs(a - e) > 1.5 for a, e in zip(actual, expected, strict=True))
            ):
                add(
                    severity=Severity.P1,
                    category="page",
                    rule=size_rule,
                    message=f"纸张尺寸不符：当前 {actual[0]}x{actual[1]}mm",
                    locator=section.locator.uri,
                    current=f"{actual[0]}x{actual[1]}mm",
                    expected=size_rule.value,
                    fixable=True,
                )
        for side in ("top", "bottom", "left", "right"):
            rule = rules.get(f"page.margins.{side}_mm")
            if rule is None:
                continue
            actual_margin = _number(section.margins_mm.get(side))
            expected_margin = _number(rule.value)
            if actual_margin is None or expected_margin is None:
                continue
            if abs(actual_margin - expected_margin) > 0.5:
                add(
                    severity=Severity.P1,
                    category="page",
                    rule=rule,
                    message=f"{side} 页边距不符：当前 {actual_margin}mm",
                    locator=section.locator.uri,
                    current=actual_margin,
                    expected=expected_margin,
                    fixable=True,
                )

    # ------------------------------------------------------- 页码与页眉页脚
    def _role_value(raw_value: Any, role: str) -> tuple[bool, Any]:
        if isinstance(raw_value, dict):
            if role in raw_value:
                return True, raw_value[role]
            if "default" in raw_value:
                return True, raw_value["default"]
            return False, None
        return True, raw_value

    page_number_rule = rules.get("page.footer.page_number")
    number_format_rule = rules.get("page.footer.number_format")
    header_rule = rules.get("page.header.text")
    start_rule = rules.get("page.sections.start_new_page")
    different_first_rule = rules.get("page.sections.different_first_page")
    even_odd_rule = rules.get("page.sections.even_odd_headers")
    page_start_rule = rules.get("page.sections.page_number_start") or rules.get(
        "page.sections.body_page_number_start"
    )
    section_roles = list(ctx.section_roles) if ctx.section_roles is not None else _section_roles(ir)
    for section in ir.sections:
        role = section_roles[section.index] if 0 <= section.index < len(section_roles) else "body"
        if role == "back_matter":
            role = "body"
        if number_format_rule is not None:
            applies, expected_raw = _role_value(number_format_rule.value, role)
            if not applies or expected_raw is None:
                pass
            else:
                expected_format = str(expected_raw).lower()
                # 未显式设置 w:pgNumType 时 Word 按 decimal 编号；这样无需先补页码再二次审计格式。
                actual_format = section.page_number_format or "decimal"
                if actual_format.lower() != expected_format:
                    add(
                        severity=Severity.P3,
                        category="page",
                        rule=number_format_rule,
                        message=f"页码格式不符：当前 {actual_format}",
                        locator=section.locator.uri,
                        current=section.page_number_format,
                        expected=expected_format,
                        fixable=True,
                    )
        if page_number_rule is not None:
            applies, expected_raw = _role_value(page_number_rule.value, role)
            if applies and expected_raw is not None:
                expected_page_number = bool(expected_raw)
                actual_page_number = section.has_page_number
                if actual_page_number is not None and actual_page_number != expected_page_number:
                    add(
                        severity=Severity.P1,
                        category="page",
                        rule=page_number_rule,
                        message="页脚缺少页码域" if expected_page_number else "页脚不应包含页码域",
                        locator=section.locator.uri,
                        current=actual_page_number,
                        expected=expected_page_number,
                        fixable=True,
                    )
        if header_rule is not None:
            applies, expected_raw = _role_value(header_rule.value, role)
            if applies:
                expected_header = "" if expected_raw is None else str(expected_raw)
                actual_header = section.header_text or ""
                if expected_header not in actual_header:
                    add(
                        severity=Severity.P2,
                        category="page",
                        rule=header_rule,
                        message=(
                            f"页眉文字不符：当前「{actual_header[:60]}」"
                            if expected_header
                            else f"该节不应设置页眉：当前「{actual_header[:60]}」"
                        ),
                        locator=section.locator.uri,
                        current=actual_header or None,
                        expected=expected_header or None,
                        fixable=True,
                    )
        if start_rule is not None and section.index > 0 and section.start_type is not None:
            applies, expected_raw = _role_value(start_rule.value, role)
            if applies and expected_raw is not None:
                expected_new_page = bool(expected_raw)
                actual_new_page = section.start_type.startswith("new_page")
                if actual_new_page != expected_new_page:
                    add(
                        severity=Severity.P3,
                        category="page",
                        rule=start_rule,
                        message=(
                            "分节没有从新页开始" if expected_new_page else "分节不应强制另起一页"
                        ),
                        locator=section.locator.uri,
                        current=section.start_type,
                        expected="new_page" if expected_new_page else "continuous",
                        fixable=True,
                    )
        if different_first_rule is not None:
            applies, expected_raw = _role_value(different_first_rule.value, role)
            if applies and expected_raw is not None:
                expected_flag = bool(expected_raw)
                if bool(section.different_first_page) != expected_flag:
                    add(
                        severity=Severity.P3,
                        category="page",
                        rule=different_first_rule,
                        message="首页页眉页脚设置不符（应"
                        + ("启用" if expected_flag else "关闭")
                        + "“首页不同”）",
                        locator=section.locator.uri,
                        current=bool(section.different_first_page),
                        expected=expected_flag,
                    )
        if even_odd_rule is not None:
            applies, expected_raw = _role_value(even_odd_rule.value, role)
            if applies and expected_raw is not None:
                expected_flag = bool(expected_raw)
                if bool(section.even_odd_headers) != expected_flag:
                    add(
                        severity=Severity.P3,
                        category="page",
                        rule=even_odd_rule,
                        message="奇偶页页眉页脚设置不符",
                        locator=section.locator.uri,
                        current=bool(section.even_odd_headers),
                        expected=expected_flag,
                    )
        if page_start_rule is not None and role == "body":
            applies, expected_raw = _role_value(page_start_rule.value, role)
            if applies and expected_raw is not None:
                expected_start = _number(expected_raw)
                actual_start = section.page_number_start
                if expected_start is not None:
                    effective_start = 1 if actual_start is None else actual_start
                    if effective_start != int(expected_start):
                        add(
                            severity=Severity.P2,
                            category="page",
                            rule=page_start_rule,
                            message=(
                                f"正文起始页码不符：当前 {effective_start}，"
                                f"应为 {int(expected_start)}"
                            ),
                            locator=section.locator.uri,
                            current=actual_start,
                            expected=int(expected_start),
                            fixable=True,
                        )
        for key, rule_path in (
            ("header_distance_mm", "page.header.distance_mm"),
            ("footer_distance_mm", "page.footer.distance_mm"),
        ):
            distance_rule = rules.get(rule_path)
            if distance_rule is None:
                continue
            actual_distance = _number(getattr(section, key))
            expected_distance = _number(distance_rule.value)
            if actual_distance is None or expected_distance is None:
                continue
            if abs(actual_distance - expected_distance) > 0.5:
                add(
                    severity=Severity.P3,
                    category="page",
                    rule=distance_rule,
                    message=f"页眉/页脚距边界不符：当前 {actual_distance}mm",
                    locator=section.locator.uri,
                    current=actual_distance,
                    expected=expected_distance,
                )
