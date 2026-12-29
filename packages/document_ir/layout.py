"""基于 DocumentIR 的版式估算（无渲染、无外部依赖）。

用途只有一个：把"**可能**跨页"的表格/题注标成 ``needs_review``，并给候选段落一个
估算页码，供按页选段。它**不是**精确分页：

- 字号、行距、页边距来自 IR 的样式表与节属性；
- 行数按"可用宽度 / 字符宽度"估算，中文字符按 1 个单位、ASCII 按 0.5；
- 图片按固定高度、表格按行数估算，不读取图片真实尺寸；
- 结果统一带 ``estimated=True``，调用方展示时必须说明是估算。

PDF 输入已经有真实页码（``SourceInfo.page_count`` + locator.page），直接采用。
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from document_ir.models import DocumentIR, NodeKind

DEFAULT_PAGE_WIDTH_MM = 210.0
DEFAULT_PAGE_HEIGHT_MM = 297.0
DEFAULT_MARGINS_MM = {"top": 25.0, "bottom": 25.0, "left": 30.0, "right": 25.0}
DEFAULT_SIZE_PT = 12.0
DEFAULT_LINE_SPACING = 1.5
MM_PER_PT = 0.3528
LINE_HEIGHT_FACTOR = 1.2

# 没有真实尺寸时的保守占位高度。
FIGURE_HEIGHT_MM = 45.0
EQUATION_HEIGHT_MM = 12.0
TABLE_ROW_HEIGHT_MM = 8.0
HEADING_EXTRA_MM = 6.0

# 表格高度超过可用页高的这个比例时，标记为"可能跨页"的候选。
CROSS_PAGE_TABLE_RATIO = 0.8

ESTIMATE_WARNING = "版式页码为估算值（无渲染），跨页结论需要人工复核"


@dataclass(frozen=True, slots=True)
class Placement:
    node_id: str
    kind: str
    page: int
    top_mm: float
    height_mm: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "node_id": self.node_id,
            "kind": self.kind,
            "page": self.page,
            "top_mm": round(self.top_mm, 1),
            "height_mm": round(self.height_mm, 1),
        }


@dataclass(frozen=True, slots=True)
class LayoutEstimate:
    estimated: bool
    page_width_mm: float
    page_height_mm: float
    usable_width_mm: float
    usable_height_mm: float
    margins_mm: dict[str, float]
    placements: tuple[Placement, ...]
    page_count: int
    warnings: tuple[str, ...]

    def page_of(self, node_id: str) -> int | None:
        for item in self.placements:
            if item.node_id == node_id:
                return item.page
        return None

    def height_of(self, node_id: str) -> float:
        for item in self.placements:
            if item.node_id == node_id:
                return item.height_mm
        return 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "estimated": self.estimated,
            "page_width_mm": self.page_width_mm,
            "page_height_mm": self.page_height_mm,
            "usable_width_mm": round(self.usable_width_mm, 1),
            "usable_height_mm": round(self.usable_height_mm, 1),
            "margins_mm": self.margins_mm,
            "page_count": self.page_count,
            "warnings": list(self.warnings),
            "placements": [item.to_dict() for item in self.placements],
        }


def _display_units(text: str) -> float:
    units = 0.0
    for char in text:
        units += 0.5 if ord(char) < 128 else 1.0
    return units


def _style_size_and_spacing(ir: DocumentIR, node: Any) -> tuple[float, float, float | None]:
    detail = ir.styles_detail.get(node.style or "Normal") or {}
    typography = node.meta.get("typography") or {}

    size = detail.get("size_pt")
    if not size:
        sizes = typography.get("sizes_pt") or []
        size = sizes[0] if sizes else None
    exact = detail.get("line_spacing_pt")
    if exact is None:
        exact = typography.get("line_spacing_pt")
    spacing = detail.get("line_spacing")
    if spacing is None:
        spacing = typography.get("line_spacing")
    exact_pt = float(exact) if exact is not None else None
    return (
        float(size or DEFAULT_SIZE_PT),
        float(spacing if spacing is not None else DEFAULT_LINE_SPACING),
        exact_pt,
    )


def _paragraph_height(ir: DocumentIR, node: Any, usable_width_mm: float) -> float:
    size, spacing, exact_pt = _style_size_and_spacing(ir, node)
    char_width = size * MM_PER_PT
    chars_per_line = max(1.0, usable_width_mm / char_width)
    units = _display_units(node.text or "")
    lines = max(1, math.ceil(units / chars_per_line))
    line_height = (
        exact_pt * MM_PER_PT
        if exact_pt is not None
        else size * MM_PER_PT * LINE_HEIGHT_FACTOR * spacing
    )
    extra = HEADING_EXTRA_MM if node.level is not None else 0.0
    return lines * line_height + extra


def _node_height(ir: DocumentIR, node: Any, usable_width_mm: float) -> float:
    if node.kind is NodeKind.paragraph:
        return _paragraph_height(ir, node, usable_width_mm)
    if node.kind is NodeKind.table:
        rows = int(node.meta.get("rows") or 0)
        return max(1, rows) * TABLE_ROW_HEIGHT_MM
    if node.kind is NodeKind.figure:
        return FIGURE_HEIGHT_MM
    if node.kind is NodeKind.equation:
        return EQUATION_HEIGHT_MM
    return 0.0


def _keeps_with_next(ir: DocumentIR, node: Any) -> bool:
    if node.kind is not NodeKind.paragraph:
        return False
    meta = node.meta or {}
    typography = meta.get("typography") or {}
    if typography.get("keep_with_next") is True:
        return True
    if meta.get("keep_with_next") is True:
        return True
    detail = ir.styles_detail.get(node.style or "Normal") or {}
    raw = detail.get("keep_with_next")
    if raw is None:
        raw = (ir.styles_detail.get(node.style or "") or {}).get("keep_with_next")
    return raw is True


def _keep_group_end(ir: DocumentIR, nodes: tuple[Any, ...] | list[Any], start: int) -> int:
    """返回从 start 起被 keep_with_next 串成一组的结束下标（不含）。"""
    cursor = start
    end = start + 1
    while cursor < len(nodes):
        node = nodes[cursor]
        if not _keeps_with_next(ir, node):
            break
        # 同段落派生的 figure/equation 节点紧跟在段落之后，属于同一视觉块。
        prefix = node.locator.uri + "/"
        while end < len(nodes) and nodes[end].locator.uri.startswith(prefix):
            end += 1
        if end >= len(nodes):
            break
        # 与下一个块（通常是图题注或表格）绑定；若它自身也 keepNext 则继续串。
        nxt = nodes[end]
        end += 1
        if nxt.kind is not NodeKind.paragraph:
            break
        cursor = end - 1
    return end


def estimate_layout(ir: DocumentIR) -> LayoutEstimate:
    section = ir.sections[0] if ir.sections else None
    width = (
        float(section.page_width_mm or DEFAULT_PAGE_WIDTH_MM) if section else DEFAULT_PAGE_WIDTH_MM
    )
    height = (
        float(section.page_height_mm or DEFAULT_PAGE_HEIGHT_MM)
        if section
        else DEFAULT_PAGE_HEIGHT_MM
    )
    margins = {}
    for side in DEFAULT_MARGINS_MM:
        raw_margin = section.margins_mm.get(side) if section else None
        margins[side] = float(raw_margin if raw_margin is not None else DEFAULT_MARGINS_MM[side])
    usable_width = max(20.0, width - margins["left"] - margins["right"])
    usable_height = max(20.0, height - margins["top"] - margins["bottom"])

    if ir.source.page_count is not None:
        # PDF 等格式已有真实页码，不做估算。
        pdf_placements = tuple(
            Placement(
                node_id=node.id,
                kind=node.kind.value,
                page=node.locator.page or 1,
                top_mm=0.0,
                height_mm=0.0,
            )
            for node in ir.nodes
        )
        return LayoutEstimate(
            estimated=False,
            page_width_mm=width,
            page_height_mm=height,
            usable_width_mm=usable_width,
            usable_height_mm=usable_height,
            margins_mm=margins,
            placements=pdf_placements,
            page_count=ir.source.page_count,
            warnings=(),
        )

    page = 1
    used = 0.0
    docx_placements: list[Placement] = []
    nodes = ir.nodes
    index = 0
    while index < len(nodes):
        group_end = _keep_group_end(ir, nodes, index)
        group = nodes[index:group_end]
        if len(group) > 1:
            group_heights = [_node_height(ir, node, usable_width) for node in group]
            group_total = sum(group_heights)
            if 0 < group_total <= usable_height:
                if used > 0 and used + group_total > usable_height:
                    page += 1
                    used = 0.0
                for node, measured in zip(group, group_heights, strict=True):
                    docx_placements.append(
                        Placement(
                            node_id=node.id,
                            kind=node.kind.value,
                            page=page,
                            top_mm=used,
                            height_mm=measured,
                        )
                    )
                    used += measured
                if used >= usable_height:
                    used = 0.0
                    page += 1
                index = group_end
                continue
            # 超页大块降级为逐节点排布，避免错误整块吞页。
        node = nodes[index]
        measured = _node_height(ir, node, usable_width)
        if measured > usable_height:
            if used > 0:
                page += 1
                used = 0.0
            docx_placements.append(
                Placement(
                    node_id=node.id,
                    kind=node.kind.value,
                    page=page,
                    top_mm=0.0,
                    height_mm=measured,
                )
            )
            full_pages = int(measured // usable_height)
            remainder = measured - full_pages * usable_height
            if remainder <= 1e-6:
                page += full_pages
                used = 0.0
            else:
                page += full_pages
                used = remainder
            index += 1
            continue
        if measured > 0 and used > 0 and used + measured > usable_height:
            page += 1
            used = 0.0
        docx_placements.append(
            Placement(
                node_id=node.id,
                kind=node.kind.value,
                page=page,
                top_mm=used,
                height_mm=measured,
            )
        )
        used += measured
        if used >= usable_height:
            used = 0.0
            page += 1
        index += 1

    return LayoutEstimate(
        estimated=True,
        page_width_mm=width,
        page_height_mm=height,
        usable_width_mm=usable_width,
        usable_height_mm=usable_height,
        margins_mm=margins,
        placements=tuple(docx_placements),
        page_count=max(1, page - (1 if used == 0 else 0)),
        warnings=(ESTIMATE_WARNING,),
    )


__all__ = [
    "CROSS_PAGE_TABLE_RATIO",
    "DEFAULT_MARGINS_MM",
    "ESTIMATE_WARNING",
    "LayoutEstimate",
    "Placement",
    "estimate_layout",
]
