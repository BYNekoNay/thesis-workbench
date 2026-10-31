"""版式估算：无渲染依赖的页码估算与真实页码区分。"""

from __future__ import annotations

from pathlib import Path

from document_ir.layout import ESTIMATE_WARNING, estimate_layout
from docx_engine import parse_docx
from pdf_engine import parse_pdf
from tests.fixtures.docx_files import build_long_paragraph_thesis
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
