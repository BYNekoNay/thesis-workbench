"""格式审计：DocumentIR + 已确认 RulePack → 可定位的问题清单。

纯函数，不碰数据库/网络/模型：同一份 IR 与同一份规则包必然得到同一份报告
（计划 KTD-003 / 0.3 验收）。只执行 ``confirmed`` 规则；``inferred`` 规则不参与判定。
"""

from __future__ import annotations

import hashlib
import itertools
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from document_ir import DocumentIR, DocumentNode, NodeKind
from document_ir.references import extract_reference_entries, normalize_reference_text
from document_ir.structure import inspect_structure, section_key
from rule_engine.models import (
    SEVERITY_ORDER,
    Rule,
    RulePack,
    RuleStatus,
    Severity,
)
from rule_engine.sections import locate_body_region, locate_sections

SEVERITY_RANK = {severity: index for index, severity in enumerate(SEVERITY_ORDER)}
CAPTION_SCOPES = (("图", "figures", NodeKind.figure), ("表", "tables", NodeKind.table))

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


@dataclass(frozen=True, slots=True)
class Finding:
    id: str
    severity: Severity
    category: str
    rule_path: str
    message: str
    locator: str
    node_id: str | None
    current: Any
    expected: Any
    fixable: bool
    evidence: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "severity": self.severity.value,
            "category": self.category,
            "rule_path": self.rule_path,
            "message": self.message,
            "locator": self.locator,
            "node_id": self.node_id,
            "current": self.current,
            "expected": self.expected,
            "fixable": self.fixable,
            "evidence": list(self.evidence),
        }


@dataclass(frozen=True, slots=True)
class AuditReport:
    findings: tuple[Finding, ...]
    rule_pack_id: str
    rule_pack_version: int
    rule_pack_checksum: str
    counts: dict[str, int]
    checksum: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "rule_pack": {
                "id": self.rule_pack_id,
                "version": self.rule_pack_version,
                "checksum": self.rule_pack_checksum,
            },
            "counts": self.counts,
            "checksum": self.checksum,
            "findings": [finding.to_dict() for finding in self.findings],
        }


def _canonical(payload: Any) -> str:
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)


def _finding_id(rule_path: str, locator: str, current: Any, expected: Any) -> str:
    material = f"{rule_path}|{locator}|{_canonical(current)}|{_canonical(expected)}"
    return "fnd-" + hashlib.sha1(material.encode()).hexdigest()[:12]


def _parse_page_size(value: Any) -> tuple[float, float] | None:
    if not isinstance(value, str):
        return None
    text = value.strip().upper()
    if text == "A4":
        return (210.0, 297.0)
    match = re.fullmatch(r"([\d.]+)\s*[X×]\s*([\d.]+)\s*MM", text)
    if match:
        return (float(match.group(1)), float(match.group(2)))
    return None


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    return None


def _evidence(rule: Rule) -> tuple[str, ...]:
    return (rule.source.describe(),)


def _typography(node: DocumentNode) -> dict[str, Any]:
    typography = node.meta.get("typography")
    return typography if isinstance(typography, dict) else {}


def _effective_sizes(node: DocumentNode, style_detail: Mapping[str, Any]) -> list[float]:
    sizes = _typography(node).get("sizes_pt") or []
    values = [float(size) for size in sizes if _number(size) is not None]
    if values:
        return values
    style_size = _number(style_detail.get("size_pt"))
    return [style_size] if style_size is not None else []


def _effective_fonts_cn(node: DocumentNode, style_detail: Mapping[str, Any]) -> list[str]:
    fonts = _typography(node).get("fonts_cn") or []
    values = [str(font) for font in fonts if font]
    if values:
        return values
    style_font = style_detail.get("font_cn")
    return [str(style_font)] if style_font else []


def _effective_fonts_latin(node: DocumentNode, style_detail: Mapping[str, Any]) -> list[str]:
    fonts = _typography(node).get("fonts_latin") or []
    values = [str(font) for font in fonts if font]
    if values:
        return values
    style_font = style_detail.get("font_latin")
    return [str(style_font)] if style_font else []


def _effective_first_line_indent(
    node: DocumentNode, style_detail: Mapping[str, Any]
) -> float | None:
    typography = _typography(node)
    value = _number(typography.get("first_line_indent_pt"))
    if value is not None:
        return value
    return _number(style_detail.get("first_line_indent_pt"))


def _effective_alignment(node: DocumentNode, style_detail: Mapping[str, Any]) -> str | None:
    value = _typography(node).get("alignment")
    if value:
        return str(value).lower()
    style = style_detail.get("alignment")
    return str(style).lower() if style else None


def _effective_spacing(
    node: DocumentNode, style_detail: Mapping[str, Any], key: str
) -> float | None:
    value = _number(_typography(node).get(key))
    if value is not None:
        return value
    return _number(style_detail.get(key))


def _effective_keep_with_next(node: DocumentNode, style_detail: Mapping[str, Any]) -> bool | None:
    value = _typography(node).get("keep_with_next")
    if value is not None:
        return bool(value)
    style = style_detail.get("keep_with_next")
    return bool(style) if style is not None else None


def _effective_bold(node: DocumentNode, style_detail: Mapping[str, Any]) -> bool | None:
    """标题是否加粗：段落 run 明确加粗优先，否则回退到样式定义。

    段落没有直接 bold 时，``bold_any`` 为 False 但样式可能是加粗的；
    直接把它当真会误报“标题未加粗”。
    """
    typography = _typography(node)
    if typography.get("bold_any") is True:
        return True
    value = style_detail.get("bold")
    if value is not None:
        return bool(value)
    if "bold_any" in typography:
        return False
    return None


def _effective_line_spacing(
    node: DocumentNode, style_detail: Mapping[str, Any]
) -> tuple[float | None, float | None]:
    """返回 (固定行距 pt, 倍数行距)。

    段落的行距可能只写在样式上（Normal 设 1.5 倍时，段落本身没有直接格式）。
    只看直接格式会把"1.5 倍行距"整批漏掉，所以这里和字号/字体一样回退到样式。
    """
    typography = _typography(node)
    exact = _number(typography.get("line_spacing_pt"))
    multiple = _number(typography.get("line_spacing"))
    if exact is not None or multiple is not None:
        return exact, multiple
    return _number(style_detail.get("line_spacing_pt")), _number(style_detail.get("line_spacing"))


def _section_role(index: int, total: int) -> str:
    """节角色推断：首节封面、末节正文，其余为前置部分。"""
    if total <= 1:
        return "body"
    if index == 0:
        return "cover"
    if index == total - 1:
        return "body"
    return "front_matter"


def _is_body_paragraph(node: DocumentNode, body_style: str) -> bool:
    """正文检查只覆盖“正文样式且不是标题”的段落。

    有的论文标题用 Normal 样式 + 大纲级别（outlineLvl）伪装成标题：它既会被正文规则
    要求 12pt/宋体，又会被标题规则要求 15pt/黑体，两套补丁会互相覆盖，永远收敛不了。
    标题归标题规则管，正文规则在这里跳过它。
    """
    if (node.style or "Normal") != body_style or node.level:
        return False
    return bool((node.text or "").strip())


def _confirmed(rules: Mapping[str, Rule]) -> dict[str, Rule]:
    """只执行已确认、有值、scope=global 的规则。

    章节级规则（scope != global）本期没有统一的章节解析器，直接执行会把
    "本章适用"误当成"全文适用"，所以先不纳入审计；它们会在覆盖率报告里
    以 ``unchecked_confirmed_rules`` 的形式暴露，避免静默生效。
    """
    return {
        path: rule
        for path, rule in rules.items()
        if rule.status is RuleStatus.confirmed and rule.value is not None and rule.scope == "global"
    }


def audit_document(ir: DocumentIR, pack: RulePack) -> AuditReport:
    rules = _confirmed(pack.rules)
    findings: list[Finding] = []

    def add(
        *,
        severity: Severity,
        category: str,
        rule: Rule,
        message: str,
        locator: str,
        current: Any,
        expected: Any,
        node_id: str | None = None,
        fixable: bool = False,
    ) -> None:
        if any(
            locator == exception or locator.startswith(exception) for exception in rule.exceptions
        ):
            return
        findings.append(
            Finding(
                id=_finding_id(rule.path, locator, current, expected),
                severity=severity,
                category=category,
                rule_path=rule.path,
                message=message,
                locator=locator,
                node_id=node_id,
                current=current,
                expected=expected,
                fixable=fixable,
                evidence=_evidence(rule),
            )
        )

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
    total_sections = len(ir.sections)
    for section in ir.sections:
        role = _section_role(section.index, total_sections)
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

    paragraphs = ir.of_kind(NodeKind.paragraph)
    body_style_rule = rules.get("styles.body.style_name")
    body_style = str(body_style_rule.value) if body_style_rule is not None else "Normal"
    body_detail = ir.styles_detail.get(body_style, {})
    sections = locate_sections(ir)
    body_region = locate_body_region(ir)
    body_locators = {node.locator.uri for node in body_region.nodes}

    def _is_body(node: DocumentNode) -> bool:
        # 正文规则只作用于正文区间：封面/摘要/目录/参考文献有各自规则。
        return _is_body_paragraph(node, body_style) and node.locator.uri in body_locators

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

    # ------------------------------------------------ 摘要/关键词/参考文献

    def _check_section_typography(
        key: str,
        size_path: str,
        font_path: str,
        line_path: str,
        *,
        latin: bool = False,
        font_en_path: str | None = None,
        category: str = "text",
    ) -> None:
        section = sections.get(key)
        if section is None:
            return
        size_rule = rules.get(size_path)
        font_rule = rules.get(font_path)
        font_en_rule = rules.get(font_en_path) if font_en_path is not None else None
        line_rule = rules.get(line_path)
        if (
            size_rule is None
            and font_rule is None
            and font_en_rule is None
            and line_rule is None
        ):
            return
        for node in section.nodes:
            if node.kind is not NodeKind.paragraph or not (node.text or "").strip():
                continue
            style_detail = ir.styles_detail.get(node.style or "", {})
            if size_rule is not None:
                expected_size = _number(size_rule.value)
                wrong = [
                    size
                    for size in _effective_sizes(node, style_detail)
                    if expected_size is not None and abs(size - expected_size) > 0.2
                ]
                if wrong:
                    add(
                        severity=Severity.P2,
                        category=category,
                        rule=size_rule,
                        message=f"{key} 字号不符：当前 {wrong[0]}pt",
                        locator=node.locator.uri,
                        current=wrong[0],
                        expected=expected_size,
                        node_id=node.id,
                        fixable=True,
                    )
            if font_rule is not None:
                fonts = (
                    _effective_fonts_latin(node, style_detail)
                    if latin
                    else _effective_fonts_cn(node, style_detail)
                )
                if fonts and str(font_rule.value) not in fonts:
                    add(
                        severity=Severity.P2,
                        category=category,
                        rule=font_rule,
                        message=f"{key} 字体不符：当前 {'/'.join(fonts)}",
                        locator=node.locator.uri,
                        current="/".join(fonts),
                        expected=font_rule.value,
                        node_id=node.id,
                        fixable=True,
                    )
            if font_en_rule is not None:
                latin_fonts = _effective_fonts_latin(node, style_detail)
                if latin_fonts and str(font_en_rule.value) not in latin_fonts:
                    add(
                        severity=Severity.P2,
                        category=category,
                        rule=font_en_rule,
                        message=f"{key} 西文字体不符：当前 {'/'.join(latin_fonts)}",
                        locator=node.locator.uri,
                        current="/".join(latin_fonts),
                        expected=font_en_rule.value,
                        node_id=node.id,
                        fixable=True,
                    )
            if line_rule is not None:
                expected_spacing = _number(line_rule.value)
                actual_spacing, actual_multiple = _effective_line_spacing(node, style_detail)
                if expected_spacing is None:
                    continue
                if actual_spacing is not None and abs(actual_spacing - expected_spacing) <= 1.0:
                    continue
                if actual_spacing is None and actual_multiple is None:
                    add(
                        severity=Severity.P3,
                        category=category,
                        rule=line_rule,
                        message=f"{key} 未显式设置固定行距，按 Word 默认行距可能不符",
                        locator=node.locator.uri,
                        current="默认行距",
                        expected=expected_spacing,
                        node_id=node.id,
                        fixable=True,
                    )
                    continue
                current = actual_spacing if actual_spacing is not None else actual_multiple
                add(
                    severity=Severity.P2,
                    category=category,
                    rule=line_rule,
                    message=f"{key} 行距不符：当前 {current}",
                    locator=node.locator.uri,
                    current=current,
                    expected=expected_spacing,
                    node_id=node.id,
                    fixable=True,
                )

    _check_section_typography(
        "abstract_zh",
        "abstract.zh.size_pt",
        "abstract.zh.font_cn",
        "abstract.zh.line_spacing_pt",
        category="abstract",
    )
    _check_section_typography(
        "keywords_zh",
        "keywords.zh.size_pt",
        "keywords.zh.font_cn",
        "keywords.zh.line_spacing_pt",
        category="keywords",
    )
    _check_section_typography(
        "abstract_en",
        "abstract.en.size_pt",
        "abstract.en.font_en",
        "abstract.en.line_spacing_pt",
        latin=True,
        category="abstract",
    )
    _check_section_typography(
        "keywords_en",
        "keywords.en.size_pt",
        "keywords.en.font_en",
        "keywords.en.line_spacing_pt",
        latin=True,
        category="keywords",
    )
    _check_section_typography(
        "references",
        "references.entry.size_pt",
        "references.entry.font_cn",
        "references.entry.line_spacing_pt",
        font_en_path="references.entry.font_en",
        category="references",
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
            found_separators = re.findall(r"[，,；;]", body_text)
            wrong_separators = sorted({item for item in found_separators if item != expected_sep})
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
            found_separators = re.findall(r"[，,；;]", body_text)
            wrong_separators = sorted({item for item in found_separators if item != expected_sep})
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

    equation_rule = rules.get("equations.caption.prefix")
    if equation_rule is not None:
        for node in ir.nodes:
            if node.kind is not NodeKind.paragraph:
                continue
            text = (node.text or "").lstrip()
            if not text or text.startswith(("图", "表")):
                continue
            looks_like_equation_caption = (
                node.meta.get("caption_candidate") and ("式" in text or "公式" in text)
            ) or bool(re.match(r"^[（(]\s*\d+(?:\s*[-–—.]\s*\d+)?\s*[）)]", text))
            if not looks_like_equation_caption:
                continue
            if not text.startswith(str(equation_rule.value)):
                add(
                    severity=Severity.P3,
                    category="caption",
                    rule=equation_rule,
                    message=f"公式题注前缀不符：当前「{text[:2]}」",
                    locator=node.locator.uri,
                    current=text[:2],
                    expected=equation_rule.value,
                    node_id=node.id,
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
                            message=(
                                f"{level} 级标题未显式设置固定行距，按 Word 默认行距可能不符"
                            ),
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
            if node.level is not None or node.locator.uri not in body_locators:
                continue
            text = (node.text or "").strip()
            if not text or len(text) > 30 or not is_plausible_heading(text):
                continue
            if node.meta.get("caption_candidate") or "\t" in text or "…" in text:
                continue
            if _REF_ENTRY.match(text):
                continue
            parsed = heading_numbers(text)
            if parsed is None:
                continue
            if (node.style or "Normal") != body_style:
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

    # ------------------------------------------------------------ 表格/图片版式
    first_section = ir.sections[0] if ir.sections else None
    usable_width_mm: float | None = None
    if first_section is not None and first_section.page_width_mm:
        left = _number(first_section.margins_mm.get("left")) or 0.0
        right = _number(first_section.margins_mm.get("right")) or 0.0
        usable_width_mm = float(first_section.page_width_mm) - left - right

    table_alignment_rule = rules.get("tables.alignment")
    header_repeat_rule = rules.get("tables.header_repeat")
    three_line_rule = rules.get("tables.style.three_line")
    for node in ir.of_kind(NodeKind.table):
        actual_alignment = node.meta.get("alignment")
        if table_alignment_rule is not None and actual_alignment is not None:
            expected_alignment = str(table_alignment_rule.value).lower()
            if str(actual_alignment).lower() != expected_alignment:
                add(
                    severity=Severity.P2,
                    category="table",
                    rule=table_alignment_rule,
                    message=f"表格对齐方式不符：当前 {actual_alignment}",
                    locator=node.locator.uri,
                    current=actual_alignment,
                    expected=expected_alignment,
                    node_id=node.id,
                    fixable=True,
                )
        actual_header = node.meta.get("header_repeat")
        rows = int(node.meta.get("rows") or 0)
        if header_repeat_rule is not None and actual_header is not None and rows >= 2:
            expected_header = bool(header_repeat_rule.value)
            if bool(actual_header) != expected_header:
                add(
                    severity=Severity.P2,
                    category="table",
                    rule=header_repeat_rule,
                    message=(
                        "表格首行未设置跨页重复标题行"
                        if expected_header
                        else "表格首行不应重复为标题行"
                    ),
                    locator=node.locator.uri,
                    current=bool(actual_header),
                    expected=expected_header,
                    node_id=node.id,
                    fixable=True,
                )
        actual_three_line = node.meta.get("three_line")
        if three_line_rule is not None and actual_three_line is not None:
            expected_three_line = bool(three_line_rule.value)
            if bool(actual_three_line) != expected_three_line:
                add(
                    severity=Severity.P2,
                    category="table",
                    rule=three_line_rule,
                    message="表格不是三线表（存在左右/内部框线或缺少顶/底线）",
                    locator=node.locator.uri,
                    current=bool(actual_three_line),
                    expected=expected_three_line,
                    node_id=node.id,
                    fixable=True,
                )

    figure_alignment_rule = rules.get("figures.alignment")
    fit_width_rule = rules.get("figures.fit_content_width")
    for node in ir.of_kind(NodeKind.figure):
        actual_alignment = node.meta.get("alignment")
        if figure_alignment_rule is not None and actual_alignment is not None:
            expected_alignment = str(figure_alignment_rule.value).lower()
            if str(actual_alignment).lower() != expected_alignment:
                add(
                    severity=Severity.P2,
                    category="figure",
                    rule=figure_alignment_rule,
                    message=f"图片对齐方式不符：当前 {actual_alignment}",
                    locator=node.locator.uri,
                    current=actual_alignment,
                    expected=expected_alignment,
                    node_id=node.id,
                )
        width_mm = _number(node.meta.get("width_mm"))
        if (
            fit_width_rule is not None
            and bool(fit_width_rule.value)
            and width_mm is not None
            and usable_width_mm is not None
            and width_mm > usable_width_mm + 0.5
        ):
            add(
                severity=Severity.P2,
                category="figure",
                rule=fit_width_rule,
                message=f"图片宽度超出版心：{width_mm}mm > {round(usable_width_mm, 1)}mm",
                locator=node.locator.uri,
                current=width_mm,
                expected=round(usable_width_mm, 1),
                node_id=node.id,
            )

    # ------------------------------------------------------------ 题注
    nodes = ir.nodes
    scope_of_kind = {NodeKind.figure: "figures", NodeKind.table: "tables"}
    for index, node in enumerate(nodes):
        if node.kind is not NodeKind.paragraph or not node.meta.get("caption_candidate"):
            continue

        # 按"最近的图/表对象"判定题注归属；只看 ±2 个节点，避免把相邻的另一个题注误判。
        nearest_kind: NodeKind | None = None
        actual_position: str | None = None
        for distance in (1, 2):
            for candidate_index in (index - distance, index + distance):
                if not 0 <= candidate_index < len(nodes):
                    continue
                candidate = nodes[candidate_index]
                if candidate.kind in scope_of_kind:
                    nearest_kind = candidate.kind
                    actual_position = "below" if candidate_index < index else "above"
                    break
            if nearest_kind is not None:
                break
        if nearest_kind is None or actual_position is None:
            continue

        scope = scope_of_kind[nearest_kind]
        position_rule = rules.get(f"{scope}.caption.position")
        prefix_rule = rules.get(f"{scope}.caption.prefix")
        text = (node.text or "").lstrip()

        if prefix_rule is not None and not text.startswith(str(prefix_rule.value)):
            add(
                severity=Severity.P3,
                category="caption",
                rule=prefix_rule,
                message=f"题注前缀不符：当前「{text[:1]}」",
                locator=node.locator.uri,
                current=text[:1],
                expected=prefix_rule.value,
                node_id=node.id,
            )
        if (
            position_rule is not None
            and position_rule.value in {"above", "below"}
            and actual_position != position_rule.value
        ):
            label = "图" if nearest_kind is NodeKind.figure else "表"
            where = "上方" if actual_position == "above" else "下方"
            add(
                severity=Severity.P2,
                category="caption",
                rule=position_rule,
                message=f"{label}题位置不符：当前在对象{where}",
                locator=node.locator.uri,
                current=actual_position,
                expected=position_rule.value,
                node_id=node.id,
            )

        style_detail = ir.styles_detail.get(node.style or "", {})
        for suffix in (
            "font_cn",
            "font_en",
            "size_pt",
            "bold",
            "alignment",
            "space_before_pt",
            "space_after_pt",
            "line_spacing_pt",
        ):
            typography_rule = rules.get(f"{scope}.caption.{suffix}")
            if typography_rule is None:
                continue
            expected_value = typography_rule.value
            if suffix == "font_cn":
                fonts = _effective_fonts_cn(node, style_detail)
                if fonts and str(expected_value) not in fonts:
                    add(
                        severity=Severity.P2,
                        category="caption",
                        rule=typography_rule,
                        message=f"题注中文字体不符：当前 {'/'.join(fonts)}",
                        locator=node.locator.uri,
                        current="/".join(fonts),
                        expected=expected_value,
                        node_id=node.id,
                        fixable=True,
                    )
            elif suffix == "font_en":
                latin_fonts = _effective_fonts_latin(node, style_detail)
                if latin_fonts and str(expected_value) not in latin_fonts:
                    add(
                        severity=Severity.P2,
                        category="caption",
                        rule=typography_rule,
                        message=f"题注西文字体不符：当前 {'/'.join(latin_fonts)}",
                        locator=node.locator.uri,
                        current="/".join(latin_fonts),
                        expected=expected_value,
                        node_id=node.id,
                        fixable=True,
                    )
            elif suffix == "size_pt":
                expected_size = _number(expected_value)
                wrong_sizes = [
                    size
                    for size in _effective_sizes(node, style_detail)
                    if expected_size is not None and abs(size - expected_size) > 0.2
                ]
                if wrong_sizes:
                    add(
                        severity=Severity.P2,
                        category="caption",
                        rule=typography_rule,
                        message=f"题注字号不符：当前 {wrong_sizes[0]}pt",
                        locator=node.locator.uri,
                        current=wrong_sizes[0],
                        expected=expected_size,
                        node_id=node.id,
                        fixable=True,
                    )
            elif suffix == "bold":
                actual_bold = _effective_bold(node, style_detail)
                if actual_bold is not None and bool(actual_bold) != bool(expected_value):
                    add(
                        severity=Severity.P2,
                        category="caption",
                        rule=typography_rule,
                        message=f"题注{'未加粗' if expected_value else '不应加粗'}",
                        locator=node.locator.uri,
                        current=bool(actual_bold),
                        expected=bool(expected_value),
                        node_id=node.id,
                        fixable=True,
                    )
            elif suffix == "alignment":
                actual_alignment = _effective_alignment(node, style_detail)
                expected_alignment = str(expected_value).lower()
                if actual_alignment is not None and actual_alignment != expected_alignment:
                    add(
                        severity=Severity.P2,
                        category="caption",
                        rule=typography_rule,
                        message=f"题注对齐方式不符：当前 {actual_alignment}",
                        locator=node.locator.uri,
                        current=actual_alignment,
                        expected=expected_alignment,
                        node_id=node.id,
                        fixable=True,
                    )
            elif suffix in {"space_before_pt", "space_after_pt"}:
                expected_spacing = _number(expected_value)
                actual_spacing = _effective_spacing(node, style_detail, suffix)
                if (
                    expected_spacing is not None
                    and actual_spacing is not None
                    and abs(actual_spacing - expected_spacing) > 1.0
                ):
                    add(
                        severity=Severity.P2,
                        category="caption",
                        rule=typography_rule,
                        message=(
                            f"题注段{'前' if suffix == 'space_before_pt' else '后'}"
                            f"距不符：当前 {actual_spacing}pt"
                        ),
                        locator=node.locator.uri,
                        current=actual_spacing,
                        expected=expected_spacing,
                        node_id=node.id,
                        fixable=True,
                    )
            elif suffix == "line_spacing_pt":
                expected_line = _number(expected_value)
                exact, multiple = _effective_line_spacing(node, style_detail)
                if expected_line is not None:
                    if (exact is not None and abs(exact - expected_line) > 1.0) or (
                        exact is None and multiple is not None
                    ):
                        current_value = exact if exact is not None else multiple
                        add(
                            severity=Severity.P2,
                            category="caption",
                            rule=typography_rule,
                            message=f"题注行距不符：当前 {current_value}",
                            locator=node.locator.uri,
                            current=current_value,
                            expected=expected_line,
                            node_id=node.id,
                            fixable=True,
                        )
                    elif exact is None and multiple is None:
                        add(
                            severity=Severity.P3,
                            category="caption",
                            rule=typography_rule,
                            message="题注未显式设置固定行距，按 Word 默认行距可能不符",
                            locator=node.locator.uri,
                            current="默认行距",
                            expected=expected_line,
                            node_id=node.id,
                            fixable=True,
                        )

    # --------------------------------------------------------- 表格单元格排版
    cell_rules = [
        (path, rule)
        for path, rule in rules.items()
        if path.startswith(("tables.cell.", "tables.cells."))
    ]
    if cell_rules:
        for table_node in ir.of_kind(NodeKind.table):
            cells = table_node.meta.get("cell_typography") or []
            for cell in cells:
                row = int(cell.get("row", 0))
                col = int(cell.get("col", 0))
                cell_locator = f"{table_node.locator.uri}.cell[{row},{col}]"
                for path, cell_rule in cell_rules:
                    suffix = path.rsplit(".", 1)[-1]
                    expected_value = cell_rule.value
                    current_value: Any = None
                    message = ""
                    violated = False
                    if suffix == "font_cn":
                        fonts = [str(item) for item in cell.get("fonts_cn") or []]
                        if fonts and str(expected_value) not in fonts:
                            violated = True
                            current_value = "/".join(fonts)
                            message = f"表格单元格中文字体不符：当前 {current_value}"
                    elif suffix == "font_en":
                        fonts = [str(item) for item in cell.get("fonts_latin") or []]
                        if fonts and str(expected_value) not in fonts:
                            violated = True
                            current_value = "/".join(fonts)
                            message = f"表格单元格西文字体不符：当前 {current_value}"
                    elif suffix == "size_pt":
                        expected_size = _number(expected_value)
                        sizes = [float(item) for item in cell.get("sizes_pt") or []]
                        wrong = [
                            size
                            for size in sizes
                            if expected_size is not None and abs(size - expected_size) > 0.2
                        ]
                        if wrong:
                            violated = True
                            current_value = wrong[0]
                            message = f"表格单元格字号不符：当前 {current_value}pt"
                    elif suffix == "bold":
                        actual_bold = bool(cell.get("bold_any"))
                        if actual_bold != bool(expected_value):
                            violated = True
                            current_value = actual_bold
                            message = "表格单元格不应加粗" if actual_bold else "表格单元格未加粗"
                    elif suffix == "alignment":
                        actual_alignment = str(cell.get("alignment") or "left").lower()
                        expected_alignment = str(expected_value).lower()
                        if actual_alignment != expected_alignment:
                            violated = True
                            current_value = actual_alignment
                            message = f"表格单元格对齐方式不符：当前 {actual_alignment}"
                    elif suffix == "line_spacing_pt":
                        expected_spacing = _number(expected_value)
                        actual_spacing = _number(cell.get("line_spacing_pt"))
                        if (
                            actual_spacing is not None
                            and expected_spacing is not None
                            and abs(actual_spacing - expected_spacing) > 1.0
                        ):
                            violated = True
                            current_value = actual_spacing
                            message = f"表格单元格行距不符：当前 {actual_spacing}pt"
                    if violated:
                        add(
                            severity=Severity.P2,
                            category="table",
                            rule=cell_rule,
                            message=message,
                            locator=cell_locator,
                            current=current_value,
                            expected=expected_value,
                            node_id=table_node.id,
                            fixable=True,
                        )

    findings.sort(
        key=lambda item: (SEVERITY_RANK[item.severity], item.category, item.locator, item.id)
    )
    counts = {severity.value: 0 for severity in SEVERITY_ORDER}
    for finding in findings:
        counts[finding.severity.value] += 1

    checksum = hashlib.sha256(
        _canonical(
            [
                [
                    finding.severity.value,
                    finding.rule_path,
                    finding.locator,
                    finding.current,
                    finding.expected,
                ]
                for finding in findings
            ]
        ).encode()
    ).hexdigest()

    return AuditReport(
        findings=tuple(findings),
        rule_pack_id=pack.pack_id,
        rule_pack_version=pack.version,
        rule_pack_checksum=pack.checksum,
        counts=counts,
        checksum=checksum,
    )


__all__ = ["AuditReport", "Finding", "audit_document"]
