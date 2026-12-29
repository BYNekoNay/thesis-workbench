"""标题检查器：层级跳级、H1-H3 排版、编号、空标题与伪标题（含 TOC 过滤）。"""

from __future__ import annotations

import re
from typing import Any

from document_ir import DocumentNode, NodeKind
from rule_engine.checkers.common import (
    AuditContext,
    _body_locators_with_roles,
    _effective_alignment,
    _effective_bold,
    _effective_fonts_cn,
    _effective_fonts_latin,
    _effective_keep_with_next,
    _effective_line_spacing,
    _effective_sizes,
    _effective_spacing,
    _number,
)
from rule_engine.models import Rule, Severity

# 标题前导编号：``5.2.1 功能描述`` / ``1 绪论``；第二组捕获"编号后面有没有空格"。
_NUMBER_PREFIX = re.compile(r"^(\d+(?:\.\d+)*)(\s*)")
# ``第 3 章 系统设计``；只认阿拉伯数字，中文数字章号不猜。
_CHAPTER_PREFIX = re.compile(r"^第\s*(\d+)\s*章")
# 参考文献条目：字面 [n] 开头；伪标题检查要排除它们。
_REF_ENTRY = re.compile(r"^\s*[\[［]\d+[\]］]")
_REF_YEAR = re.compile(r"\b(?:19|20)\d{2}\b")
_REF_PAGES = re.compile(r"\d+\s*[-–—~]\s*\d+")


def heading_numbers(text: str | None) -> tuple[list[int], bool] | None:
    """从标题文本里取前导编号，返回 (各段编号, 编号后是否有空白)。

    识别不出来（例如"摘 要""参考文献"）返回 ``None``——它们本来就不该编号。
    """
    raw = (text or "").strip()
    if not raw:
        return None
    match = _NUMBER_PREFIX.match(raw)
    if match is not None:
        try:
            return [int(part) for part in match.group(1).split(".")], bool(match.group(2))
        except ValueError:
            return None
    chapter = _CHAPTER_PREFIX.match(raw)
    if chapter is not None:
        return [int(chapter.group(1))], True
    return None


def is_plausible_heading(text: str | None) -> bool:
    """判断一行文字是否**像标题**：目录行、长句、句末带标点的正文都不算。

    典型噪声：
    - 目录行 ``1 绪论\\t1``（带制表符 + 页码）；
    - 正文句子被套了标题样式（"2 .预定票数量大于剩余票数量，搜索结果如下图"）。
    """
    raw = (text or "").strip()
    if not raw:
        return True
    if "\t" in raw:
        return False
    if len(raw) > 40:
        return False
    if raw.endswith(("。", "；", "，", ",", "：", ":", "！", "？", "?", ";", "!")):
        return False
    match = _NUMBER_PREFIX.match(raw)
    if match is not None:
        rest = raw[match.end() :].strip()
        # "2 .预定票数量……" 是编号列表/正文句子，不是标题。
        if rest.startswith((".", "．", "、", ")", "）", "。")):
            return False
        # "250 308 487 655 674;" 是数据行，不是标题。
        if rest and rest[0].isdigit():
            return False
    return True


def is_pseudo_heading_candidate(node: DocumentNode, body_style: str) -> bool:
    """正文样式伪装成的编号标题候选（供标题检查与正文检查共享互斥口径）。"""
    if node.level is not None:
        return False
    if (node.style or "Normal") != body_style:
        return False
    text = (node.text or "").strip()
    if not text or len(text) > 30 or not is_plausible_heading(text):
        return False
    if node.meta.get("caption_candidate") or "\t" in text or "…" in text:
        return False
    if _REF_ENTRY.match(text):
        return False
    return heading_numbers(text) is not None


def _check_heading_numbering(heading_nodes: list[DocumentNode], rule: Rule, add: Any) -> None:
    """章节标题编号：层级匹配、重复、同级缺号、编号后缺空格。"""
    seen: dict[tuple[int, ...], str] = {}
    last_child: dict[tuple[int, ...], int] = {}

    for node in heading_nodes:
        parsed = heading_numbers(node.text)
        if parsed is None:
            continue

        numbers, spaced = parsed
        key = tuple(numbers)
        label = ".".join(str(item) for item in numbers)
        level = int(node.level or 0)

        if level and len(numbers) != level:
            add(
                severity=Severity.P2,
                category="heading",
                rule=rule,
                message=f"编号 {label} 与标题层级 H{level} 不匹配（编号有 {len(numbers)} 段）",
                locator=node.locator.uri,
                current=f"{label} @ H{level}",
                expected=f"H{len(numbers)}",
                node_id=node.id,
            )

        if key in seen:
            add(
                severity=Severity.P1,
                category="heading",
                rule=rule,
                message=f"标题编号重复：{label} 已在 {seen[key]} 出现过",
                locator=node.locator.uri,
                current=label,
                expected="唯一编号",
                node_id=node.id,
            )
        else:
            seen[key] = node.locator.uri

        prefix = ".".join(str(item) for item in key[:-1])
        current = numbers[-1]
        previous = last_child.get(key[:-1])
        if previous is not None and current > previous + 1:
            missing = "、".join(
                f"{prefix}.{index}" if prefix else str(index)
                for index in range(previous + 1, current)
            )
            add(
                severity=Severity.P2,
                category="heading",
                rule=rule,
                message=f"同级编号缺号：{missing} 未出现（当前 {label}）",
                locator=node.locator.uri,
                current=label,
                expected=f"{prefix + '.' if prefix else ''}{previous} 之后应为 "
                f"{prefix + '.' if prefix else ''}{previous + 1}",
                node_id=node.id,
            )
        if previous is None or current > previous:
            last_child[key[:-1]] = current

        if not spaced:
            add(
                severity=Severity.P3,
                category="heading",
                rule=rule,
                message=f"编号 {label} 与标题文字之间缺少空格",
                locator=node.locator.uri,
                current=f"{label}标题",
                expected=f"{label} 标题",
                node_id=node.id,
            )


SUPPORTED_RULES: frozenset[str] = frozenset(
    {
        "headings.max_level",
        "headings.non_empty",
        "headings.numbering",
        "styles.heading_1.keep_with_next",
        "styles.heading_1.size_pt",
        "styles.heading_1.font_cn",
        "styles.heading_1.font_en",
        "styles.heading_1.alignment",
        "styles.heading_1.space_before_pt",
        "styles.heading_1.space_after_pt",
        "styles.heading_1.line_spacing_pt",
        "styles.heading_1.bold",
        "styles.heading_1.style_name",
        "styles.heading_2.keep_with_next",
        "styles.heading_2.size_pt",
        "styles.heading_2.font_cn",
        "styles.heading_2.font_en",
        "styles.heading_2.alignment",
        "styles.heading_2.space_before_pt",
        "styles.heading_2.space_after_pt",
        "styles.heading_2.line_spacing_pt",
        "styles.heading_2.bold",
        "styles.heading_2.style_name",
        "styles.heading_3.keep_with_next",
        "styles.heading_3.size_pt",
        "styles.heading_3.font_cn",
        "styles.heading_3.font_en",
        "styles.heading_3.alignment",
        "styles.heading_3.space_before_pt",
        "styles.heading_3.space_after_pt",
        "styles.heading_3.line_spacing_pt",
        "styles.heading_3.bold",
        "styles.heading_3.style_name",
    }
)


def run(ctx: AuditContext) -> None:
    ir = ctx.ir
    rules = ctx.rules
    add = ctx.add
    paragraphs = ir.of_kind(NodeKind.paragraph)
    body_style_rule = rules.get("styles.body.style_name")
    body_style = str(body_style_rule.value) if body_style_rule is not None else "Normal"
    body_locators = _body_locators_with_roles(ir, ctx.section_roles)

    # ------------------------------------------------------------ 标题层级
    heading_nodes = [
        node
        for node in paragraphs
        if node.level and not node.meta.get("is_toc") and "\t" not in (node.text or "")
    ]
    hierarchy_rule = rules.get("headings.max_level")
    previous = 0
    for node in heading_nodes:
        level = int(node.level or 0)
        if previous and level > previous + 1 and hierarchy_rule is not None:
            add(
                severity=Severity.P1,
                category="heading",
                rule=hierarchy_rule,
                message=f"标题层级跳级：H{previous} 之后直接出现 H{level}",
                locator=node.locator.uri,
                current=f"H{level}",
                expected=f"H{previous + 1}",
                node_id=node.id,
            )
        previous = level

    if heading_nodes and heading_nodes[0].level != 1 and hierarchy_rule is not None:
        first = heading_nodes[0]
        add(
            severity=Severity.P2,
            category="heading",
            rule=hierarchy_rule,
            message=f"首个标题应为一级标题，当前 H{first.level}",
            locator=first.locator.uri,
            current=f"H{first.level}",
            expected="H1",
            node_id=first.id,
        )

    max_level_rule = rules.get("headings.max_level")
    if max_level_rule is not None and heading_nodes:
        deepest = max(int(node.level or 0) for node in heading_nodes)
        expected_depth = int(_number(max_level_rule.value) or deepest)
        if deepest > expected_depth:
            add(
                severity=Severity.P2,
                category="heading",
                rule=max_level_rule,
                message=f"标题过深：出现 H{deepest}，模板最深为 H{expected_depth}",
                locator=heading_nodes[-1].locator.uri,
                current=f"H{deepest}",
                expected=f"H{expected_depth}",
                node_id=heading_nodes[-1].id,
            )

    # -------------------------------------------------------- 标题文本与编号
    non_empty_rule = rules.get("headings.non_empty")
    if non_empty_rule is not None:
        for node in heading_nodes:
            if (node.text or "").strip():
                continue
            add(
                severity=Severity.P1,
                category="heading",
                rule=non_empty_rule,
                message=f"H{node.level} 标题没有文字：可能是空行或分节符被识别成了标题",
                locator=node.locator.uri,
                current="(空)",
                expected="标题应有文字",
                node_id=node.id,
            )

    numbering_rule = rules.get("headings.numbering")
    if numbering_rule is not None:
        _check_heading_numbering(heading_nodes, numbering_rule, add)

    # ------------------------------------------------------- 各级标题字号/字体
    for level in (1, 2, 3):
        size_rule = rules.get(f"styles.heading_{level}.size_pt")
        font_rule = rules.get(f"styles.heading_{level}.font_cn")
        if size_rule is None and font_rule is None:
            continue
        expected_size = _number(size_rule.value) if size_rule is not None else None
        for node in heading_nodes:
            if node.level != level or not (node.text or "").strip():
                # 空标题没有可判定的字体字号；它由 headings.non_empty / 结构修复处理。
                continue
            style_detail = ir.styles_detail.get(node.style or "", {})
            if size_rule is not None:
                wrong = [
                    size
                    for size in _effective_sizes(node, style_detail)
                    if expected_size is not None and abs(size - expected_size) > 0.2
                ]
                if wrong:
                    add(
                        severity=Severity.P2,
                        category="heading",
                        rule=size_rule,
                        message=f"{level} 级标题字号不符：当前 {wrong[0]}pt",
                        locator=node.locator.uri,
                        current=wrong[0],
                        expected=expected_size,
                        node_id=node.id,
                        fixable=True,
                    )
            if font_rule is not None:
                fonts = _effective_fonts_cn(node, style_detail)
                if fonts and str(font_rule.value) not in fonts:
                    add(
                        severity=Severity.P2,
                        category="heading",
                        rule=font_rule,
                        message=f"{level} 级标题中文字体不符：当前 {'/'.join(fonts)}",
                        locator=node.locator.uri,
                        current="/".join(fonts),
                        expected=font_rule.value,
                        node_id=node.id,
                        fixable=True,
                    )
    for level in (1, 2, 3):
        keep_rule = rules.get(f"styles.heading_{level}.keep_with_next")
        if keep_rule is None:
            continue
        expected_keep = bool(keep_rule.value)
        for node in heading_nodes:
            if node.level != level or not (node.text or "").strip():
                continue
            style_detail = ir.styles_detail.get(node.style or "", {})
            actual_keep = _effective_keep_with_next(node, style_detail)
            if actual_keep is None or actual_keep == expected_keep:
                continue
            add(
                severity=Severity.P3,
                category="heading",
                rule=keep_rule,
                message=f"标题{'未' if expected_keep else '不应'}设置“与下段同页”",
                locator=node.locator.uri,
                current=actual_keep,
                expected=expected_keep,
                node_id=node.id,
                fixable=True,
            )
    for level in (1, 2, 3):
        bold_rule = rules.get(f"styles.heading_{level}.bold")
        style_rule = rules.get(f"styles.heading_{level}.style_name")
        if bold_rule is None and style_rule is None:
            continue
        for node in heading_nodes:
            if node.level != level or not (node.text or "").strip():
                continue
            style_detail = ir.styles_detail.get(node.style or "", {})
            if bold_rule is not None:
                expected_bold = bool(bold_rule.value)
                actual_bold = _effective_bold(node, style_detail)
                if actual_bold is not None and actual_bold != expected_bold:
                    add(
                        severity=Severity.P2,
                        category="heading",
                        rule=bold_rule,
                        message=f"{level} 级标题{'未加粗' if expected_bold else '不应加粗'}",
                        locator=node.locator.uri,
                        current=actual_bold,
                        expected=expected_bold,
                        node_id=node.id,
                        fixable=True,
                    )
            if style_rule is not None and (node.style or "") != str(style_rule.value):
                add(
                    severity=Severity.P2,
                    category="heading",
                    rule=style_rule,
                    message=f"{level} 级标题样式不符：当前 {node.style or '(无)'}",
                    locator=node.locator.uri,
                    current=node.style,
                    expected=style_rule.value,
                    node_id=node.id,
                )
    # ------------------------------------------- 标题西文字体/对齐/间距/行距
    for level in (1, 2, 3):
        font_en_rule = rules.get(f"styles.heading_{level}.font_en")
        alignment_rule = rules.get(f"styles.heading_{level}.alignment")
        spacing_rules = {
            "space_before_pt": rules.get(f"styles.heading_{level}.space_before_pt"),
            "space_after_pt": rules.get(f"styles.heading_{level}.space_after_pt"),
        }
        line_rule = rules.get(f"styles.heading_{level}.line_spacing_pt")
        if (
            font_en_rule is None
            and alignment_rule is None
            and line_rule is None
            and not any(spacing_rules.values())
        ):
            continue
        for node in heading_nodes:
            if node.level != level or not (node.text or "").strip():
                continue
            style_detail = ir.styles_detail.get(node.style or "", {})
            if font_en_rule is not None:
                fonts_latin = _effective_fonts_latin(node, style_detail)
                if fonts_latin and str(font_en_rule.value) not in fonts_latin:
                    add(
                        severity=Severity.P2,
                        category="heading",
                        rule=font_en_rule,
                        message=f"{level} 级标题西文字体不符：当前 {'/'.join(fonts_latin)}",
                        locator=node.locator.uri,
                        current="/".join(fonts_latin),
                        expected=font_en_rule.value,
                        node_id=node.id,
                        fixable=True,
                    )
            if alignment_rule is not None:
                actual_alignment = _effective_alignment(node, style_detail)
                expected_alignment = str(alignment_rule.value).lower()
                if actual_alignment is not None and actual_alignment != expected_alignment:
                    add(
                        severity=Severity.P2,
                        category="heading",
                        rule=alignment_rule,
                        message=f"{level} 级标题对齐方式不符：当前 {actual_alignment}",
                        locator=node.locator.uri,
                        current=actual_alignment,
                        expected=expected_alignment,
                        node_id=node.id,
                        fixable=True,
                    )
            for key, spacing_rule in spacing_rules.items():
                if spacing_rule is None:
                    continue
                expected_spacing = _number(spacing_rule.value)
                if expected_spacing is None:
                    continue
                actual_spacing = _effective_spacing(node, style_detail, key)
                if actual_spacing is not None and abs(actual_spacing - expected_spacing) > 1.0:
                    add(
                        severity=Severity.P2,
                        category="heading",
                        rule=spacing_rule,
                        message=(
                            f"{level} 级标题段{'前' if key == 'space_before_pt' else '后'}"
                            f"距不符：当前 {actual_spacing}pt"
                        ),
                        locator=node.locator.uri,
                        current=actual_spacing,
                        expected=expected_spacing,
                        node_id=node.id,
                        fixable=True,
                    )
            if line_rule is not None:
                expected_line = _number(line_rule.value)
                exact, multiple = _effective_line_spacing(node, style_detail)
                if expected_line is not None:
                    if exact is not None and abs(exact - expected_line) > 1.0:
                        add(
                            severity=Severity.P2,
                            category="heading",
                            rule=line_rule,
                            message=f"{level} 级标题行距不符：当前 {exact}pt",
                            locator=node.locator.uri,
                            current=exact,
                            expected=expected_line,
                            node_id=node.id,
                            fixable=True,
                        )
                    elif exact is None and multiple is not None:
                        add(
                            severity=Severity.P2,
                            category="heading",
                            rule=line_rule,
                            message=f"{level} 级标题行距不符：当前 {multiple} 倍",
                            locator=node.locator.uri,
                            current=multiple,
                            expected=expected_line,
                            node_id=node.id,
                            fixable=True,
                        )
                    elif exact is None and multiple is None:
                        add(
                            severity=Severity.P3,
                            category="heading",
                            rule=line_rule,
                            message=(f"{level} 级标题未显式设置固定行距，按 Word 默认行距可能不符"),
                            locator=node.locator.uri,
                            current="默认行距",
                            expected=expected_line,
                            node_id=node.id,
                            fixable=True,
                        )
    # 伪标题：有编号、短、像标题，但用的是正文样式
    numbering_rule = rules.get("headings.numbering")
    if numbering_rule is not None:
        for node in paragraphs:
            if (
                node.level is not None
                or node.locator.uri not in body_locators
                or node.locator.uri in ctx.non_body_locators
            ):
                continue
            if not is_pseudo_heading_candidate(node, body_style):
                continue
            text = (node.text or "").strip()
            parsed = heading_numbers(text)
            if parsed is None:  # pragma: no cover - 与 helper 同口径，防御未来改动
                continue
            style_name = next(
                (
                    candidate
                    for candidate in (f"标题{len(parsed[0])}", f"Heading {len(parsed[0])}")
                    if candidate in ir.styles_detail
                ),
                None,
            )
            add(
                severity=Severity.P2,
                category="heading",
                rule=numbering_rule,
                message=f"像标题但用了正文样式：「{text[:20]}」",
                locator=node.locator.uri,
                current=node.style or "Normal",
                expected=style_name or "对应标题样式",
                node_id=node.id,
                fixable=style_name is not None,
            )
