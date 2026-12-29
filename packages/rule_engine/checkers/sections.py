"""章节与正文检查器：正文、摘要、关键词、必填章节与结构顺序。"""

from __future__ import annotations

import itertools
import re

from document_ir import NodeKind
from document_ir.structure import inspect_structure, section_key
from rule_engine.checkers.common import (
    AuditContext,
    _body_locators_with_roles,
    _effective_alignment,
    _effective_first_line_indent,
    _effective_fonts_cn,
    _effective_fonts_latin,
    _effective_line_spacing,
    _effective_sizes,
    _effective_spacing,
    _is_body_paragraph,
    _number,
    check_section_typography,
)
from rule_engine.checkers.headings import is_pseudo_heading_candidate
from rule_engine.models import Severity
from rule_engine.sections import locate_sections

SUPPORTED_RULES: frozenset[str] = frozenset(
    {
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
        "abstract.zh.size_pt",
        "abstract.zh.font_cn",
        "abstract.zh.line_spacing_pt",
        "abstract.zh.min_chars",
        "abstract.zh.max_chars",
        "keywords.zh.size_pt",
        "keywords.zh.font_cn",
        "keywords.zh.line_spacing_pt",
        "keywords.zh.count_min",
        "keywords.zh.count_max",
        "keywords.zh.separator",
        "abstract.en.size_pt",
        "abstract.en.font_en",
        "abstract.en.line_spacing_pt",
        "keywords.en.size_pt",
        "keywords.en.font_en",
        "keywords.en.line_spacing_pt",
        "keywords.en.count_min",
        "keywords.en.count_max",
        "keywords.en.separator",
        "structure.required_sections",
        "structure.required_front_matter",
        "structure.section_order",
    }
)


def run(ctx: AuditContext) -> None:
    ir = ctx.ir
    rules = ctx.rules
    add = ctx.add
    paragraphs = ir.of_kind(NodeKind.paragraph)
    body_style_rule = rules.get("styles.body.style_name")
    body_style = str(body_style_rule.value) if body_style_rule is not None else "Normal"
    body_detail = ir.styles_detail.get(body_style, {})
    sections = locate_sections(ir)
    body_locators = _body_locators_with_roles(ir, ctx.section_roles)

    def _is_body(node):
        # 正文规则只作用在正文区间：封面/摘要/目录/参考文献有各自规则。
        # 用正文样式伪装的编号标题交给标题检查器，避免两边下发 12pt 宋体互相覆盖。
        return (
            _is_body_paragraph(node, body_style)
            and node.locator.uri in body_locators
            and node.locator.uri not in ctx.non_body_locators
            and not is_pseudo_heading_candidate(node, body_style)
        )

    # ------------------------------------------------------------ 正文字体
    size_rule = rules.get("styles.body.size_pt")
    font_rule = rules.get("styles.body.font_cn")
    for node in paragraphs:
        if not _is_body(node):
            continue
        if size_rule is not None:
            expected_size = _number(size_rule.value)
            sizes = _effective_sizes(node, body_detail)
            wrong = [
                size
                for size in sizes
                if expected_size is not None and abs(size - expected_size) > 0.2
            ]
            if wrong:
                add(
                    severity=Severity.P2,
                    category="font",
                    rule=size_rule,
                    message=f"正文字号不符：当前 {wrong[0]}pt",
                    locator=node.locator.uri,
                    current=wrong[0],
                    expected=expected_size,
                    node_id=node.id,
                    fixable=True,
                )
        if font_rule is not None:
            fonts = _effective_fonts_cn(node, body_detail)
            if fonts and str(font_rule.value) not in fonts:
                add(
                    severity=Severity.P2,
                    category="font",
                    rule=font_rule,
                    message=f"中文字体不符：当前 {'/'.join(fonts)}",
                    locator=node.locator.uri,
                    current="/".join(fonts),
                    expected=font_rule.value,
                    node_id=node.id,
                    fixable=True,
                )

    line_spacing_rule = rules.get("styles.body.line_spacing_pt")
    if line_spacing_rule is not None:
        expected_spacing = _number(line_spacing_rule.value)
        for node in paragraphs:
            if not _is_body(node):
                continue
            actual_spacing, actual_multiple = _effective_line_spacing(node, body_detail)
            if expected_spacing is None:
                continue
            if actual_spacing is not None:
                if abs(actual_spacing - expected_spacing) <= 1.0:
                    continue
                message = f"正文行距不符：当前 {actual_spacing}pt"
            elif actual_multiple is not None:
                # 规则要的是固定磅值，1.5 倍行距无论折算成多少磅都不等于「固定 20 磅」。
                message = f"正文行距不符：当前 {actual_multiple} 倍行距"
            else:
                continue
            add(
                severity=Severity.P2,
                category="font",
                rule=line_spacing_rule,
                message=message,
                locator=node.locator.uri,
                current=actual_spacing if actual_spacing is not None else actual_multiple,
                expected=expected_spacing,
                node_id=node.id,
                fixable=True,
            )
    check_section_typography(
        ctx,
        "abstract_zh",
        "abstract.zh.size_pt",
        "abstract.zh.font_cn",
        "abstract.zh.line_spacing_pt",
        category="abstract",
    )
    abstract_zh = sections.get("abstract_zh")
    if abstract_zh is not None:
        abstract_text = "".join(
            node.text or "" for node in abstract_zh.nodes if node.kind is NodeKind.paragraph
        )
        # 字数按“去掉空白后的可见字符数”统计，结果确定且不依赖分词/模型。
        char_count = len(re.sub(r"\s+", "", abstract_text))
        if char_count > 0:
            for rule_path, is_lower, label in (
                ("abstract.zh.min_chars", True, "不足"),
                ("abstract.zh.max_chars", False, "超限"),
            ):
                limit_rule = rules.get(rule_path)
                if limit_rule is None:
                    continue
                limit_value = _number(limit_rule.value)
                if limit_value is None or limit_value <= 0:
                    continue
                limit = int(limit_value)
                violated = char_count < limit if is_lower else char_count > limit
                if not violated:
                    continue
                add(
                    severity=Severity.P2,
                    category="abstract",
                    rule=limit_rule,
                    message=f"中文摘要字数{label}：当前 {char_count} 字，"
                    f"{'少于下限' if is_lower else '超过上限'} {limit} 字",
                    locator=abstract_zh.marker_locator,
                    current=char_count,
                    expected=limit,
                    node_id=abstract_zh.marker.id,
                )
    check_section_typography(
        ctx,
        "keywords_zh",
        "keywords.zh.size_pt",
        "keywords.zh.font_cn",
        "keywords.zh.line_spacing_pt",
        category="keywords",
    )
    check_section_typography(
        ctx,
        "abstract_en",
        "abstract.en.size_pt",
        "abstract.en.font_en",
        "abstract.en.line_spacing_pt",
        latin=True,
        category="abstract",
    )
    check_section_typography(
        ctx,
        "keywords_en",
        "keywords.en.size_pt",
        "keywords.en.font_en",
        "keywords.en.line_spacing_pt",
        latin=True,
        category="keywords",
    )
    keywords_zh = sections.get("keywords_zh")
    if keywords_zh is not None:
        marker = keywords_zh.marker
        text = marker.text or ""
        body_text = re.sub(r"^关键词(?:\s*[：:]|\s+)", "", text).strip()
        terms = [item.strip() for item in re.split(r"[，,；;]", body_text) if item.strip()]
        min_rule = rules.get("keywords.zh.count_min")
        max_rule = rules.get("keywords.zh.count_max")
        min_count = int(_number(min_rule.value) or 0) if min_rule is not None else None
        max_count = int(_number(max_rule.value) or 9999) if max_rule is not None else None
        if min_count is not None or max_count is not None:
            too_few = min_count is not None and len(terms) < min_count
            too_many = max_count is not None and len(terms) > max_count
            if too_few or too_many:
                selected_rule = min_rule if min_rule is not None else max_rule
                assert selected_rule is not None
                expected = (
                    f"{min_count}-{max_count} 个"
                    if min_count is not None and max_count is not None
                    else min_count
                    if min_count is not None
                    else max_count
                )
                add(
                    severity=Severity.P2,
                    category="keywords",
                    rule=selected_rule,
                    message=f"中文关键词数量不符：当前 {len(terms)} 个",
                    locator=marker.locator.uri,
                    current=len(terms),
                    expected=expected,
                    node_id=marker.id,
                )
        separator_rule = rules.get("keywords.zh.separator")
        if separator_rule is not None:
            expected_sep = str(separator_rule.value)
            # 英文分隔符规则常写作 "; "（分号 + 空格），Word 文本里实际匹配的是单个分号；
            # 比较时忽略期望值首尾空白，避免把规范写法误报为错误。
            expected_separator_char = expected_sep.strip()[:1] or expected_sep
            found_separators = re.findall(r"[，,；;]", body_text)
            wrong_separators = sorted(
                {item for item in found_separators if item != expected_separator_char}
            )
            if wrong_separators:
                add(
                    severity=Severity.P3,
                    category="keywords",
                    rule=separator_rule,
                    message="中文关键词使用了不符合要求的分隔符",
                    locator=marker.locator.uri,
                    current="".join(wrong_separators),
                    expected=expected_sep,
                    node_id=marker.id,
                )

    keywords_en = sections.get("keywords_en")
    if keywords_en is not None:
        marker = keywords_en.marker
        text = marker.text or ""
        body_text = re.sub(r"^KEY\s*WORDS(?:\s*[：:]|\s+)", "", text, flags=re.IGNORECASE).strip()
        terms = [item.strip() for item in re.split(r"[，,；;]", body_text) if item.strip()]
        min_rule = rules.get("keywords.en.count_min")
        max_rule = rules.get("keywords.en.count_max")
        min_count = int(_number(min_rule.value) or 0) if min_rule is not None else None
        max_count = int(_number(max_rule.value) or 9999) if max_rule is not None else None
        if min_count is not None or max_count is not None:
            too_few = min_count is not None and len(terms) < min_count
            too_many = max_count is not None and len(terms) > max_count
            if too_few or too_many:
                selected_rule = min_rule if min_rule is not None else max_rule
                assert selected_rule is not None
                expected = (
                    f"{min_count}-{max_count} 个"
                    if min_count is not None and max_count is not None
                    else min_count
                    if min_count is not None
                    else max_count
                )
                add(
                    severity=Severity.P2,
                    category="keywords",
                    rule=selected_rule,
                    message=f"英文关键词数量不符：当前 {len(terms)} 个",
                    locator=marker.locator.uri,
                    current=len(terms),
                    expected=expected,
                    node_id=marker.id,
                )
        separator_rule = rules.get("keywords.en.separator")
        if separator_rule is not None:
            expected_sep = str(separator_rule.value)
            # 英文分隔符规则常写作 "; "（分号 + 空格），Word 文本里实际匹配的是单个分号；
            # 比较时忽略期望值首尾空白，避免把规范写法误报为错误。
            expected_separator_char = expected_sep.strip()[:1] or expected_sep
            found_separators = re.findall(r"[，,；;]", body_text)
            wrong_separators = sorted(
                {item for item in found_separators if item != expected_separator_char}
            )
            if wrong_separators:
                add(
                    severity=Severity.P3,
                    category="keywords",
                    rule=separator_rule,
                    message="英文关键词使用了不符合要求的分隔符",
                    locator=marker.locator.uri,
                    current="".join(wrong_separators),
                    expected=expected_sep,
                    node_id=marker.id,
                )
    # ------------------------------------- 模板已提取、但此前没有判定的规则
    body_font_en_rule = rules.get("styles.body.font_en")
    if body_font_en_rule is not None:
        for node in paragraphs:
            if not _is_body(node):
                continue
            fonts = _effective_fonts_latin(node, body_detail)
            if fonts and str(body_font_en_rule.value) not in fonts:
                add(
                    severity=Severity.P2,
                    category="font",
                    rule=body_font_en_rule,
                    message=f"正文西文字体不符：当前 {'/'.join(fonts)}",
                    locator=node.locator.uri,
                    current="/".join(fonts),
                    expected=body_font_en_rule.value,
                    node_id=node.id,
                    fixable=True,
                )

    body_indent_rule = rules.get("styles.body.first_line_indent_pt")
    if body_indent_rule is not None:
        expected_indent = _number(body_indent_rule.value)
        for node in paragraphs:
            if not _is_body(node):
                continue
            actual_indent = _effective_first_line_indent(node, body_detail)
            if expected_indent is None or actual_indent is None:
                continue
            if abs(actual_indent - expected_indent) > 1.0:
                add(
                    severity=Severity.P2,
                    category="font",
                    rule=body_indent_rule,
                    message=f"正文首行缩进不符：当前 {actual_indent}pt",
                    locator=node.locator.uri,
                    current=actual_indent,
                    expected=expected_indent,
                    node_id=node.id,
                    fixable=True,
                )

    body_alignment_rule = rules.get("styles.body.alignment")
    if body_alignment_rule is not None:
        expected_alignment = str(body_alignment_rule.value).lower()
        for node in paragraphs:
            if not _is_body(node):
                continue
            actual = _effective_alignment(node, body_detail)
            if actual is None or actual == expected_alignment:
                continue
            add(
                severity=Severity.P2,
                category="font",
                rule=body_alignment_rule,
                message=f"正文对齐方式不符：当前 {actual}",
                locator=node.locator.uri,
                current=actual,
                expected=expected_alignment,
                node_id=node.id,
                fixable=True,
            )

    for key, rule_path in (
        ("space_before_pt", "styles.body.space_before_pt"),
        ("space_after_pt", "styles.body.space_after_pt"),
    ):
        spacing_rule = rules.get(rule_path)
        if spacing_rule is None:
            continue
        expected_spacing = _number(spacing_rule.value)
        if expected_spacing is None:
            continue
        for node in paragraphs:
            if not _is_body(node):
                continue
            actual_spacing = _effective_spacing(node, body_detail, key)
            if actual_spacing is None or abs(actual_spacing - expected_spacing) <= 1.0:
                continue
            add(
                severity=Severity.P2,
                category="font",
                rule=spacing_rule,
                message=(
                    f"正文段{'前' if key == 'space_before_pt' else '后'}距不符："
                    f"当前 {actual_spacing}pt"
                ),
                locator=node.locator.uri,
                current=actual_spacing,
                expected=expected_spacing,
                node_id=node.id,
                fixable=True,
            )
    body_line_multiple_rule = rules.get("styles.body.line_spacing")
    if body_line_multiple_rule is not None:
        expected_multiple = _number(body_line_multiple_rule.value)
        for node in paragraphs:
            if not _is_body(node):
                continue
            _exact, actual_multiple = _effective_line_spacing(node, body_detail)
            if expected_multiple is None or actual_multiple is None:
                continue
            if abs(actual_multiple - expected_multiple) > 0.05:
                add(
                    severity=Severity.P2,
                    category="font",
                    rule=body_line_multiple_rule,
                    message=f"正文行距不符：当前 {actual_multiple} 倍",
                    locator=node.locator.uri,
                    current=actual_multiple,
                    expected=expected_multiple,
                    node_id=node.id,
                )
    # ------------------------------------------------------------ 论文结构清单
    presence = {item.key: item for item in inspect_structure(ir)}
    reported_missing: set[str] = set()
    for rule_path in ("structure.required_sections", "structure.required_front_matter"):
        required_rule = rules.get(rule_path)
        if required_rule is None:
            continue
        required = (
            required_rule.value if isinstance(required_rule.value, list) else [required_rule.value]
        )
        for raw in required:
            key = section_key(str(raw))
            if key is None or key in presence or key in reported_missing:
                continue
            reported_missing.add(key)
            add(
                severity=Severity.P2,
                category="structure",
                rule=required_rule,
                message=f"缺少章节：{raw}",
                locator="docx:document",
                current=None,
                expected=str(raw),
            )

    order_rule = rules.get("structure.section_order")
    if order_rule is not None and isinstance(order_rule.value, list):
        ordered: list[tuple[str, str, int]] = []
        for item in order_rule.value:
            key = section_key(str(item))
            if key is not None and key in presence:
                ordered.append((key, str(item), presence[key].index))
        for (_previous, previous_label, previous_index), (
            current,
            current_label,
            current_index,
        ) in itertools.pairwise(ordered):
            if previous_index > current_index:
                add(
                    severity=Severity.P2,
                    category="structure",
                    rule=order_rule,
                    message=(f"章节顺序不符：{current_label} 出现在 {previous_label} 之前"),
                    locator=presence[current].locator,
                    current=current_label,
                    expected=f"{previous_label} 之后",
                )
                break
