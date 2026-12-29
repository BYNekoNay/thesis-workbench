"""表格、图片与题注检查器：三线表、单元格排版、题注与公式编号。"""

from __future__ import annotations

import re
from typing import Any

from document_ir import NodeKind
from document_ir.relations import is_inline_formula_figure
from rule_engine.checkers.common import (
    AuditContext,
    _effective_alignment,
    _effective_bold,
    _effective_fonts_cn,
    _effective_fonts_latin,
    _effective_line_spacing,
    _effective_sizes,
    _effective_spacing,
    _number,
)
from rule_engine.models import Severity
from rule_engine.sections import locate_sections

_EQUATION_NUMBER_ONLY = re.compile(r"^[（(]\s*\d+(?:\s*[-–—.]\s*\d+)?\s*[）)]\s*$")
_EQUATION_NUMBER_PREFIX = re.compile(r"^[（(]\s*\d+(?:\s*[-–—.]\s*\d+)?\s*[）)]")

SUPPORTED_RULES: frozenset[str] = frozenset(
    {
        "tables.alignment",
        "tables.header_repeat",
        "tables.style.three_line",
        "tables.cell.font_cn",
        "tables.cell.font_en",
        "tables.cell.size_pt",
        "tables.cell.bold",
        "tables.cell.alignment",
        "tables.cell.line_spacing_pt",
        "figures.alignment",
        "figures.fit_content_width",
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
        "equations.caption.prefix",
    }
)


def run(ctx: AuditContext) -> None:
    ir = ctx.ir
    rules = ctx.rules
    add = ctx.add

    equation_rule = rules.get("equations.caption.prefix")
    if equation_rule is not None:
        references = locate_sections(ir).get("references")
        reference_locators = (
            {node.locator.uri for node in references.nodes} if references is not None else set()
        )
        for node in ir.nodes:
            if node.kind is not NodeKind.paragraph:
                continue
            if node.locator.uri in reference_locators:
                continue
            text = (node.text or "").lstrip()
            if not text or text.startswith(("图", "表")):
                continue
            has_formula_object = bool(
                node.meta.get("equations") or node.meta.get("display_formula_images")
            )
            looks_like_equation_caption = (
                (node.meta.get("caption_candidate") and ("式" in text or "公式" in text))
                # 独立公式编号行：只认空数字编号（如“（1.1）”），不把“（1）当时…”、
                # “（1）王萼芳…”、“(7.6)的特征多项式…”等编号列表/文献引用当题注。
                or bool(_EQUATION_NUMBER_ONLY.fullmatch(text))
                or (
                    has_formula_object
                    and len(text) <= 24
                    and bool(_EQUATION_NUMBER_PREFIX.match(text))
                )
            )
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
        if is_inline_formula_figure(node):
            # 行内公式图不是插图：不检查插图对齐/版心宽度。
            continue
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
        text = (node.text or "").lstrip()
        if text.startswith("式"):
            # 公式题注（“式（4-1）…”）由 equations.caption.* 检查，不能按图/表题注误判。
            continue

        # 按"最近的图/表对象"判定题注归属；只看 ±2 个节点，避免把相邻的另一个题注误判。
        nearest_kind: NodeKind | None = None
        actual_position: str | None = None
        for distance in (1, 2):
            for candidate_index in (index - distance, index + distance):
                if not 0 <= candidate_index < len(nodes):
                    continue
                candidate = nodes[candidate_index]
                if is_inline_formula_figure(candidate):
                    continue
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
