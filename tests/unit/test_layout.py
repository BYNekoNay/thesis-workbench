"""版式估算：无渲染依赖的页码估算与真实页码区分。"""

from __future__ import annotations

from pathlib import Path

import pytest

from document_ir.layout import (
    CROSS_PAGE_TABLE_RATIO,
    EQUATION_HEIGHT_MM,
    ESTIMATE_WARNING,
    FIGURE_HEIGHT_MM,
    HEADING_EXTRA_MM,
    TABLE_ROW_HEIGHT_MM,
    estimate_layout,
)
from docx_engine import parse_docx
from pdf_engine import parse_pdf
from tests.fixtures.docx_files import build_long_paragraph_thesis, build_long_table_thesis
from tests.fixtures.pdf_files import build_text_pdf


def _docx_ir(path: Path):
    return parse_docx(path, filename=path.name, sha256="a" * 64, size_bytes=path.stat().st_size)


def test_docx_layout_is_estimated_and_multi_page(tmp_path: Path) -> None:
    ir = _docx_ir(build_long_paragraph_thesis(tmp_path / "long.docx"))

    layout = estimate_layout(ir)

    assert layout.estimated is True
    assert layout.page_count > 1
    assert ESTIMATE_WARNING in layout.warnings
    assert all(1 <= item.page <= layout.page_count for item in layout.placements)
    pages = [item.page for item in layout.placements if item.kind == "paragraph"]
    assert pages == sorted(pages), "估算页码必须单调不减"


def test_pdf_layout_uses_real_pages(tmp_path: Path) -> None:
    path = build_text_pdf(tmp_path / "text.pdf", pages=3)
    ir = parse_pdf(path, filename=path.name, sha256="a" * 64, size_bytes=path.stat().st_size)

    layout = estimate_layout(ir)

    assert layout.estimated is False
    assert layout.page_count == 3
    assert layout.warnings == ()
    page_node = next(item for item in ir.nodes if item.kind.value == "page")
    assert layout.page_of(page_node.id) == page_node.locator.page


def test_layout_placeholder_heights_are_pinned() -> None:
    """占位高度是估算口径的一部分，调整必须是显式决定。

    上一轮把图 45→40、公式 12→10、表行 8→7、标题 6→4、阈值 0.8→0.75，
    直接让 caption_cross_page 静默失效且无人察觉。改这些值请同步改本断言并写明依据。
    """
    assert {
        "figure_mm": FIGURE_HEIGHT_MM,
        "equation_mm": EQUATION_HEIGHT_MM,
        "table_row_mm": TABLE_ROW_HEIGHT_MM,
        "heading_extra_mm": HEADING_EXTRA_MM,
        "cross_page_ratio": CROSS_PAGE_TABLE_RATIO,
    } == {
        "figure_mm": 45.0,
        "equation_mm": 12.0,
        "table_row_mm": 8.0,
        "heading_extra_mm": 6.0,
        "cross_page_ratio": 0.8,
    }


def test_long_table_estimate_matches_placeholder_contract(tmp_path: Path) -> None:
    """把"表行 8mm"钉在行为上，避免常量改了却没接到 estimator。"""
    ir = _docx_ir(build_long_table_thesis(tmp_path / "long-table.docx"))
    layout = estimate_layout(ir)
    table = next(node for node in ir.nodes if node.kind.value == "table")

    assert layout.usable_height_mm == pytest.approx(247.0, abs=0.05)  # 297 - 25 - 25
    assert layout.height_of(table.id) == pytest.approx(240.0, abs=0.05)  # 30 行 × 8mm
    assert layout.page_of(table.id) == 2
