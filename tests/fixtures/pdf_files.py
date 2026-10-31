"""PDF 样例生成器：文本页与"只有图片"的扫描页。"""

from __future__ import annotations

from pathlib import Path

import pymupdf


def build_text_pdf(path: Path, pages: int = 3) -> Path:
    document = pymupdf.open()
    for index in range(pages):
        page = document.new_page()
        page.insert_text((72, 72), f"Page {index + 1} - thesis format guideline", fontsize=14)
        page.insert_text(
            (72, 110),
            "Margins: top 25mm, bottom 25mm, left 30mm. Body text uses 12pt font.",
            fontsize=10,
        )
        page.insert_text((72, 140), "This page is text-based and can be parsed.", fontsize=10)
    document.save(str(path))
    document.close()
    return path


def build_scanned_pdf(path: Path) -> Path:
    """整页只有一张图，没有可提取文本：应被标为疑似扫描页。"""
    document = pymupdf.open()
    page = document.new_page()
    pixmap = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 16, 16), 0)
    pixmap.set_rect(pixmap.irect, (180, 180, 180))
    page.insert_image(pymupdf.Rect(72, 72, 500, 700), pixmap=pixmap)
    document.save(str(path))
    document.close()
    return path
