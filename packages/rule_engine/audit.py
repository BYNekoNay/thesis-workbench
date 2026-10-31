"""格式审计：DocumentIR + 已确认 RulePack → 可定位的问题清单。

纯函数，不碰数据库/网络/模型：同一份 IR 与同一份规则包必然得到同一份报告
（计划 KTD-003 / 0.3 验收）。只执行 ``confirmed`` 规则；``inferred`` 规则不参与判定。
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from document_ir import DocumentIR, DocumentNode, NodeKind
from rule_engine.models import (
    SEVERITY_ORDER,
    Rule,
    RulePack,
    RuleStatus,
    Severity,
)

SEVERITY_RANK = {severity: index for index, severity in enumerate(SEVERITY_ORDER)}
CAPTION_SCOPES = (("图", "figures", NodeKind.figure), ("表", "tables", NodeKind.table))

# 标题前导编号：``5.2.1 功能描述`` / ``1 绪论``；第二组捕获"编号后面有没有空格"。
_NUMBER_PREFIX = re.compile(r"^(\d+(?:\.\d+)*)(\s*)")
# ``第 3 章 系统设计``；只认阿拉伯数字，中文数字章号不猜。
_CHAPTER_PREFIX = re.compile(r"^第\s*(\d+)\s*章")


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


def _confirmed(rules: Mapping[str, Rule]) -> dict[str, Rule]:
    return {
        path: rule
        for path, rule in rules.items()
        if rule.status is RuleStatus.confirmed and rule.value is not None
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

    paragraphs = ir.of_kind(NodeKind.paragraph)
    body_style_rule = rules.get("styles.body.style_name")
    body_style = str(body_style_rule.value) if body_style_rule is not None else "Normal"
    body_detail = ir.styles_detail.get(body_style, {})

    # ------------------------------------------------------------ 正文字体
    size_rule = rules.get("styles.body.size_pt")
    font_rule = rules.get("styles.body.font_cn")
    for node in paragraphs:
        if (node.style or "Normal") != body_style or not (node.text or "").strip():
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

    # ------------------------------------------------------------ 标题层级
    heading_nodes = [node for node in paragraphs if node.level]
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

    # ---------------------------------------------------------- 一级标题字号
    heading_size_rule = rules.get("styles.heading_1.size_pt")
    if heading_size_rule is not None:
        expected_size = _number(heading_size_rule.value)
        for node in heading_nodes:
            if node.level != 1:
                continue
            style_detail = ir.styles_detail.get(node.style or "", {})
            sizes = _effective_sizes(node, style_detail)
            wrong = [
                size
                for size in sizes
                if expected_size is not None and abs(size - expected_size) > 0.2
            ]
            if wrong:
                add(
                    severity=Severity.P2,
                    category="heading",
                    rule=heading_size_rule,
                    message=f"一级标题字号不符：当前 {wrong[0]}pt",
                    locator=node.locator.uri,
                    current=wrong[0],
                    expected=expected_size,
                    node_id=node.id,
                    fixable=True,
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
