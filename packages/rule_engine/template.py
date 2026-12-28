"""从模板 DocumentIR 提取候选规则。

所有规则标记 ``inferred``：模板里观察到的值**不等于**学校书面规定，
必须经用户确认后才能用于审计（R-004）。
"""

from __future__ import annotations

from typing import Any

from document_ir import DocumentIR, DocumentNode, NodeKind
from document_ir.relations import is_inline_formula_figure
from rule_engine.audit import heading_numbers
from rule_engine.models import (
    PackStatus,
    Rule,
    RulePack,
    RuleSource,
    RuleStatus,
    SourceKind,
)

BODY_STYLE_CANDIDATES = ("Normal", "正文", "Body Text", "Body")
HEADING_STYLE_TEMPLATES = ("Heading {level}", "标题 {level}", "标题{level}", "Heading{level}")
CAPTION_PREFIXES = ("图", "表")
CAPTION_SCOPES = {"图": "figures", "表": "tables"}


def _page_size_label(width_mm: float, height_mm: float) -> str:
    if abs(width_mm - 210) <= 1.5 and abs(height_mm - 297) <= 1.5:
        return "A4"
    return f"{width_mm:g}x{height_mm:g}mm"


def _heading_style(styles: dict[str, Any], level: int) -> str | None:
    for template in HEADING_STYLE_TEMPLATES:
        candidate = template.format(level=level)
        if candidate in styles:
            return candidate
    return None


def _is_caption(node: DocumentNode, prefix: str) -> bool:
    return bool(node.meta.get("caption_candidate")) and (node.text or "").lstrip().startswith(
        prefix
    )


def _caption_position(ir: DocumentIR, prefix: str) -> str | None:
    """判断题注在对象下方（below）还是上方（above）。"""
    object_kind = NodeKind.figure if prefix == "图" else NodeKind.table
    nodes = ir.nodes
    for index, node in enumerate(nodes):
        if node.kind is not NodeKind.paragraph or not _is_caption(node, prefix):
            continue
        before = any(
            candidate.kind is object_kind and not is_inline_formula_figure(candidate)
            for candidate in nodes[max(0, index - 2) : index]
        )
        after = any(
            candidate.kind is object_kind and not is_inline_formula_figure(candidate)
            for candidate in nodes[index + 1 : index + 3]
        )
        if before and not after:
            return "below"
        if after and not before:
            return "above"
    return None


def analyze_template(ir: DocumentIR, *, source_file: str) -> RulePack:
    rules: dict[str, Rule] = {}

    def add(
        path: str,
        value: Any,
        *,
        confidence: float,
        style_name: str | None = None,
        quote: str | None = None,
    ) -> None:
        rules[path] = Rule(
            path=path,
            value=value,
            source=RuleSource(
                kind=SourceKind.template,
                file=source_file,
                style_name=style_name,
                quote=quote,
                confidence=confidence,
            ),
            status=RuleStatus.inferred,
        )

    if ir.sections:
        section = ir.sections[0]
        if section.page_width_mm and section.page_height_mm:
            add(
                "page.size",
                _page_size_label(section.page_width_mm, section.page_height_mm),
                confidence=0.9,
                quote=f"页面 {section.page_width_mm}x{section.page_height_mm}mm",
            )
        for side in ("top", "bottom", "left", "right"):
            margin = section.margins_mm.get(side)
            if margin is not None:
                add(
                    f"page.margins.{side}_mm",
                    round(float(margin), 1),
                    confidence=0.9,
                    quote=f"{side} 页边距 {margin}mm",
                )

    body_style = next((name for name in BODY_STYLE_CANDIDATES if name in ir.styles_detail), None)
    if body_style:
        detail = ir.styles_detail[body_style]
        add("styles.body.style_name", body_style, confidence=0.85, style_name=body_style)
        for key, path, confidence in (
            ("size_pt", "styles.body.size_pt", 0.8),
            ("font_cn", "styles.body.font_cn", 0.8),
            ("font_latin", "styles.body.font_en", 0.8),
            ("line_spacing", "styles.body.line_spacing", 0.7),
            ("first_line_indent_pt", "styles.body.first_line_indent_pt", 0.6),
        ):
            value = detail.get(key)
            if value is not None:
                add(path, value, confidence=confidence, style_name=body_style)

    for level in (1, 2, 3):
        name = _heading_style(ir.styles_detail, level)
        if name is None:
            continue
        add(f"styles.heading_{level}.style_name", name, confidence=0.8, style_name=name)
        detail = ir.styles_detail[name]
        for key, path, confidence in (
            ("size_pt", f"styles.heading_{level}.size_pt", 0.8),
            ("font_cn", f"styles.heading_{level}.font_cn", 0.8),
            ("font_latin", f"styles.heading_{level}.font_en", 0.8),
            ("bold", f"styles.heading_{level}.bold", 0.7),
            ("alignment", f"styles.heading_{level}.alignment", 0.7),
            ("space_before_pt", f"styles.heading_{level}.space_before_pt", 0.6),
            ("space_after_pt", f"styles.heading_{level}.space_after_pt", 0.6),
        ):
            value = detail.get(key)
            if value is None:
                continue
            if key == "bold":
                value = bool(value)
            add(path, value, confidence=confidence, style_name=name)

    levels = [node.level for node in ir.of_kind(NodeKind.paragraph) if node.level]
    if levels:
        add(
            "headings.max_level",
            max(levels),
            confidence=0.6,
            quote=f"模板中出现的最深标题层级：H{max(levels)}",
        )

    heading_nodes = [node for node in ir.of_kind(NodeKind.paragraph) if node.level]
    if heading_nodes:
        # 标题非空是普遍要求，无条件生成——"模板里没有空标题"不能作为前提：
        # 恰恰是存在空标题的论文最需要这条检查，而它们多半出现在被当模板用的原稿里。
        add(
            "headings.non_empty",
            True,
            confidence=0.85,
            quote=f"模板中含 {len(heading_nodes)} 个标题，标题均要求有文字",
        )
        numbered = [node for node in heading_nodes if heading_numbers(node.text) is not None]
        if numbered:
            add(
                "headings.numbering",
                "arabic-multilevel",
                confidence=0.7,
                quote=f"模板中有 {len(numbered)} 个标题带阿拉伯数字编号（如 5.2.1）",
            )

    for prefix, scope in CAPTION_SCOPES.items():
        add(f"{scope}.caption.prefix", prefix, confidence=0.9, quote=f"题注以「{prefix}」开头")
        position = _caption_position(ir, prefix)
        if position is not None:
            add(f"{scope}.caption.position", position, confidence=0.65)
        else:
            rules[f"{scope}.caption.position"] = Rule(
                path=f"{scope}.caption.position",
                value=None,
                source=RuleSource(
                    kind=SourceKind.template,
                    file=source_file,
                    confidence=0.0,
                    quote="模板中未找到可判定的题注位置，需要人工确认",
                ),
                status=RuleStatus.needs_review,
            )

    return RulePack(
        pack_id="",
        version=0,
        status=PackStatus.draft,
        rules=rules,
        school="",
        document_type="thesis",
    )


__all__ = ["BODY_STYLE_CANDIDATES", "CAPTION_SCOPES", "analyze_template"]
