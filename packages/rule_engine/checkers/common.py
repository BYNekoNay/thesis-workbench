"""审计共享上下文、问题模型、定位与排版比较工具。

所有 checker 只通过 ``AuditContext.add`` 产出 Finding；这里统一处理规则例外、
None 策略与样式回退，避免各领域 checker 重复实现细节。
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from document_ir import DocumentIR, DocumentNode, NodeKind
from rule_engine.models import Rule, RuleStatus, Severity
from rule_engine.sections import locate_body_region, locate_sections

CAPTION_SCOPES = (("图", "figures", NodeKind.figure), ("表", "tables", NodeKind.table))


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
    # 显式写入 w:b w:val="0"（全部文字 run 都明确取消加粗）优先于样式默认值；
    # 否则标题样式自带 bold=True 时会反复误报“不应加粗”，修复永远不收敛。
    if typography.get("bold_all") is False:
        return False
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
    """旧启发式：仅当文档没有可用的节内容线索时兜底。"""
    if total <= 1:
        return "body"
    if index == 0:
        return "cover"
    if index == total - 1:
        return "body"
    return "front_matter"


_FRONT_BACK_KEYS = ("摘要", "ABSTRACT", "目录", "参考文献", "致谢", "附录")
_FRONT_BACK_KEY_SET = {re.sub(r"\s+", "", key).upper() for key in _FRONT_BACK_KEYS}
_PUNCT_ENDINGS = ("。", "；", "，", ",", "：", ":", "！", "？", "?", ";", "!")


def _normalize_text(text: str | None) -> str:
    return re.sub(r"\s+", "", text or "").upper()


def _is_front_or_back_marker(text: str | None) -> bool:
    normalized = _normalize_text(text)
    if not normalized:
        return False
    if normalized in _FRONT_BACK_KEY_SET:
        return True
    return any(normalized.startswith(key) for key in _FRONT_BACK_KEY_SET)


def _looks_like_chapter_title(text: str | None) -> bool:
    raw = (text or "").strip()
    if not raw or len(raw) > 30 or "\t" in raw or "…" in raw:
        return False
    if raw.endswith(_PUNCT_ENDINGS) or _is_front_or_back_marker(raw):
        return False
    if re.match(r"^第\s*(?:\d+|[零一二三四五六七八九十百]+)\s*章", raw):
        return True
    if re.match(r"^\d{1,2}\s+\S", raw):
        return True
    return bool(re.match(r"^\d{1,2}[\u4e00-\u9fff]", raw))


def _header_suggests_chapter(header_text: str | None) -> bool:
    raw = (header_text or "").strip()
    if not raw:
        return False
    normalized = _normalize_text(raw)
    if any(key in normalized for key in ("摘要", "ABSTRACT", "目录", "参考文献", "致谢", "附录")):
        return False
    return bool(
        re.search(r"第\s*(?:\d+|[零一二三四五六七八九十百]+)\s*章", raw)
        or re.search(r"(?:^|\s)\d{1,2}\s*[\u4e00-\u9fff]", raw)
    )


def _section_content_looks_like_front(section: Any, nodes: list[DocumentNode]) -> bool:
    for node in nodes:
        text = (node.text or "").strip()
        if text and _is_front_or_back_marker(text):
            return True
    if not any((node.text or "").strip() for node in nodes):
        return _is_front_or_back_marker(section.header_text)
    return False


def _find_body_start_section(
    ir: DocumentIR, by_section: Mapping[int, list[DocumentNode]], total: int
) -> int | None:
    region = locate_body_region(ir)
    if region.nodes:
        index = region.nodes[0].meta.get("section_index")
        if isinstance(index, int) and 0 <= index < total:
            return index
    for section_index in range(total):
        nodes = by_section.get(section_index, [])
        for node in nodes:
            text = (node.text or "").strip()
            if not text or node.meta.get("is_toc") or node.meta.get("numbered_list"):
                continue
            if node.meta.get("caption_candidate"):
                continue
            if _is_front_or_back_marker(text):
                continue
            if node.level == 1 and _looks_like_chapter_title(text):
                return section_index
        for node in nodes:
            text = (node.text or "").strip()
            if not text or node.meta.get("is_toc") or node.meta.get("numbered_list"):
                continue
            if node.meta.get("caption_candidate"):
                continue
            if _looks_like_chapter_title(text):
                return section_index
        if _header_suggests_chapter(ir.sections[section_index].header_text):
            return section_index
    return None


def _section_roles(ir: DocumentIR) -> list[str]:
    """按文档结构识别每一节角色，避免多节论文把正文章节误判成前置罗马页码。"""
    total = len(ir.sections)
    if total <= 1:
        return ["body"] * total
    paragraphs = [node for node in ir.nodes if node.kind is NodeKind.paragraph]
    by_section: dict[int, list[DocumentNode]] = {index: [] for index in range(total)}
    has_section_metadata = False
    for node in paragraphs:
        index = node.meta.get("section_index")
        if isinstance(index, int) and 0 <= index < total:
            by_section[index].append(node)
            has_section_metadata = True
    if not has_section_metadata:
        return [_section_role(index, total) for index in range(total)]
    body_start = _find_body_start_section(ir, by_section, total)
    if body_start is None:
        return [_section_role(index, total) for index in range(total)]
    roles: list[str] = []
    for index in range(total):
        if index >= body_start:
            roles.append("body")
        elif index == 0 and not _section_content_looks_like_front(
            ir.sections[0], by_section.get(0, [])
        ):
            roles.append("cover")
        else:
            roles.append("front_matter")
    return roles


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


def _body_locators_with_roles(ir: DocumentIR, section_roles: tuple[str, ...] | None) -> set[str]:
    """优先按 AI/调用方确认的节角色圈定正文段落，缺省回退正则启发式正文区。"""
    if section_roles is None:
        return {node.locator.uri for node in locate_body_region(ir).nodes}
    total = len(ir.sections)
    return {
        node.locator.uri
        for node in ir.of_kind(NodeKind.paragraph)
        if isinstance((idx := node.meta.get("section_index")), int)
        and 0 <= idx < min(total, len(section_roles))
        and section_roles[idx] == "body"
    }


@dataclass
class AuditContext:
    """一次审计的共享上下文：输入 IR + 已确认规则 + 收集中的问题列表。"""

    ir: DocumentIR
    rules: Mapping[str, Rule]
    section_roles: tuple[str, ...] | None = None
    non_body_locators: frozenset[str] = field(default_factory=frozenset)
    findings: list[Finding] = field(default_factory=list)

    def add(
        self,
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
        self.findings.append(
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


def check_section_typography(
    ctx: AuditContext,
    key: str,
    size_path: str,
    font_path: str,
    line_path: str,
    *,
    latin: bool = False,
    font_en_path: str | None = None,
    category: str = "text",
) -> None:
    rules = ctx.rules
    ir = ctx.ir
    add = ctx.add
    section = locate_sections(ir).get(key)
    if section is None:
        return
    size_rule = rules.get(size_path)
    font_rule = rules.get(font_path)
    font_en_rule = rules.get(font_en_path) if font_en_path is not None else None
    line_rule = rules.get(line_path)
    if size_rule is None and font_rule is None and font_en_rule is None and line_rule is None:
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


__all__ = [
    "CAPTION_SCOPES",
    "AuditContext",
    "AuditReport",
    "Finding",
    "_body_locators_with_roles",
    "_canonical",
    "_confirmed",
    "_effective_alignment",
    "_effective_bold",
    "_effective_first_line_indent",
    "_effective_fonts_cn",
    "_effective_fonts_latin",
    "_effective_keep_with_next",
    "_effective_line_spacing",
    "_effective_sizes",
    "_effective_spacing",
    "_finding_id",
    "_is_body_paragraph",
    "_number",
    "_parse_page_size",
    "_section_role",
    "_section_roles",
    "_typography",
    "check_section_typography",
]
