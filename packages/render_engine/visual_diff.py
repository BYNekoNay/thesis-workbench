"""PDF 页级视觉 Diff 引擎（M4-C）。

纯 PyMuPDF（``pymupdf``）实现，零外部服务依赖、零 LLM 依赖：

- 接收基线 PDF 与修复 PDF（字节或路径），按固定 DPI 逐页渲染 RGB 缩略图；
- 逐像素比较（单通道差超过阈值即记为变化像素），得到每页差异率 ``diff_ratio``
  （0.0–1.0，保留 4 位小数）与状态（``unchanged`` / ``modified`` / ``added`` / ``removed``）；
- 为变化页生成差异高亮图：变化像素标红，未变化区域保留修复页的浅灰底图；
  新增/删除页整页红色调标注；
- 页码按「对齐索引」逐页配对：前 ``min(base, revised)`` 页逐页比较，多出的页记
  ``added`` / ``removed``，总页数偏移 ``page_delta = revised_pages - base_pages``。

确定性：同一份 PDF 重复渲染的像素完全一致（``unchanged`` 页 ``diff_ratio == 0.0``），
因此单元测试可直接用 PyMuPDF 程序化生成两份测试 PDF 实测，不依赖本机 LibreOffice。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import pymupdf

DEFAULT_DPI = 60
DIFF_PIXEL_THRESHOLD = 24
HIGHLIGHT_RED = (220, 38, 38)

PageDiffStatus = Literal["unchanged", "modified", "added", "removed"]

# 未变化像素：按 30% 墨量把修复页淡化成浅灰底，让红色变化区域更醒目。
_FADE_LUT = bytes(255 - ((255 - value) * 3) // 10 for value in range(256))


class VisualDiffError(ValueError):
    """PDF 无法打开或输入不是合法 PDF。"""

    code = "visual_diff_failed"


@dataclass(frozen=True, slots=True)
class PageDiffItem:
    """单页视觉对比结果（页码为对齐索引，1 起）。"""

    page: int
    base_page: int | None
    revised_page: int | None
    status: PageDiffStatus
    diff_ratio: float
    base_image_png: bytes | None = None
    revised_image_png: bytes | None = None
    highlight_image_png: bytes | None = None

    def to_dict(self, *, include_images: bool = False) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "page": self.page,
            "base_page": self.base_page,
            "revised_page": self.revised_page,
            "status": self.status,
            "diff_ratio": self.diff_ratio,
        }
        if include_images:
            payload["base_image_bytes"] = (
                len(self.base_image_png) if self.base_image_png is not None else 0
            )
            payload["revised_image_bytes"] = (
                len(self.revised_image_png) if self.revised_image_png is not None else 0
            )
            payload["highlight_image_bytes"] = (
                len(self.highlight_image_png) if self.highlight_image_png is not None else 0
            )
        return payload


@dataclass(frozen=True, slots=True)
class VisualDiffReport:
    """整份 PDF 的页级视觉对比报告。"""

    base_pages: int
    revised_pages: int
    page_delta: int
    changed_pages: int
    pages: tuple[PageDiffItem, ...]
    dpi: int = DEFAULT_DPI

    def to_dict(self, *, include_images: bool = False) -> dict[str, Any]:
        return {
            "base_pages": self.base_pages,
            "revised_pages": self.revised_pages,
            "page_delta": self.page_delta,
            "changed_pages": self.changed_pages,
            "dpi": self.dpi,
            "pages": [item.to_dict(include_images=include_images) for item in self.pages],
        }


@dataclass(frozen=True, slots=True)
class _Raster:
    width: int
    height: int
    samples: bytes
    png: bytes


def _open_pdf(source: bytes | bytearray | Path | str) -> pymupdf.Document:
    try:
        if isinstance(source, (bytes, bytearray)):
            return pymupdf.open(stream=bytes(source), filetype="pdf")
        return pymupdf.open(str(source))
    except Exception as exc:  # pymupdf 抛出的异常类型随版本变化
        raise VisualDiffError(f"无法打开 PDF：{type(exc).__name__}: {exc}") from exc


def _render_page(document: pymupdf.Document, index: int, dpi: int) -> _Raster:
    page = document[index]
    pixmap = page.get_pixmap(dpi=dpi, colorspace=pymupdf.csRGB, alpha=False)
    if pixmap.n != 3:  # pragma: no cover - csRGB + alpha=False 固定为 3 通道
        raise VisualDiffError(f"渲染通道数异常：{pixmap.n}")
    return _Raster(
        width=pixmap.width,
        height=pixmap.height,
        samples=bytes(pixmap.samples),
        png=bytes(pixmap.tobytes("png")),
    )


def render_page_png(document: pymupdf.Document, index: int, *, dpi: int = DEFAULT_DPI) -> bytes:
    """把 PDF 第 ``index``（0 起）页渲染为 PNG 字节。"""
    return _render_page(document, index, dpi).png


def _pad_white(raster: _Raster, width: int, height: int) -> bytes:
    if raster.width == width and raster.height == height:
        return raster.samples
    row_bytes = raster.width * 3
    padded_row = width * 3
    buffer = bytearray(b"\xff" * (padded_row * height))
    for y in range(raster.height):
        src = y * row_bytes
        dst = y * padded_row
        buffer[dst : dst + row_bytes] = raster.samples[src : src + row_bytes]
    return bytes(buffer)


def _diff_pixels(
    base: bytes, revised: bytes, width: int, height: int, *, threshold: int
) -> tuple[int, bytes]:
    """逐像素比较，返回 ``(changed_pixels, highlight_rgb_bytes)``。"""
    row_len = width * 3
    changed = 0
    highlight = bytearray(width * height * 3)
    for y in range(height):
        start = y * row_len
        end = start + row_len
        base_row = base[start:end]
        revised_row = revised[start:end]
        row_start = start
        if base_row == revised_row:
            highlight[start:end] = revised_row.translate(_FADE_LUT)
            continue
        for offset in range(0, row_len, 3):
            pos = row_start + offset
            dr = base_row[offset] - revised_row[offset]
            dg = base_row[offset + 1] - revised_row[offset + 1]
            db = base_row[offset + 2] - revised_row[offset + 2]
            if (
                dr > threshold
                or dr < -threshold
                or dg > threshold
                or dg < -threshold
                or db > threshold
                or db < -threshold
            ):
                changed += 1
                highlight[pos] = HIGHLIGHT_RED[0]
                highlight[pos + 1] = HIGHLIGHT_RED[1]
                highlight[pos + 2] = HIGHLIGHT_RED[2]
            else:
                highlight[pos] = _FADE_LUT[revised_row[offset]]
                highlight[pos + 1] = _FADE_LUT[revised_row[offset + 1]]
                highlight[pos + 2] = _FADE_LUT[revised_row[offset + 2]]
    return changed, bytes(highlight)


def _tint_red(samples: bytes, width: int, height: int) -> bytes:
    """整页红调（新增/删除页的差异高亮）：与红色按 55% 混合。"""
    out = bytearray(width * height * 3)
    red_r, red_g, red_b = HIGHLIGHT_RED
    for pos in range(0, width * height * 3, 3):
        out[pos] = (samples[pos] * 45 + red_r * 55) // 100
        out[pos + 1] = (samples[pos + 1] * 45 + red_g * 55) // 100
        out[pos + 2] = (samples[pos + 2] * 45 + red_b * 55) // 100
    return bytes(out)


def _rgb_to_png(samples: bytes, width: int, height: int) -> bytes:
    pixmap = pymupdf.Pixmap(pymupdf.csRGB, width, height, samples, 0)
    return bytes(pixmap.tobytes("png"))


def compare_pdfs(
    base_pdf: bytes | Path | str,
    revised_pdf: bytes | Path | str,
    *,
    dpi: int = DEFAULT_DPI,
    threshold: int = DIFF_PIXEL_THRESHOLD,
) -> VisualDiffReport:
    """逐页比较两份 PDF，输出每页差异率、状态与高亮图。"""
    if dpi <= 0:
        raise VisualDiffError("dpi 必须为正数")
    base_doc = _open_pdf(base_pdf)
    try:
        revised_doc = _open_pdf(revised_pdf)
    except VisualDiffError:
        base_doc.close()
        raise
    try:
        base_count = base_doc.page_count
        revised_count = revised_doc.page_count
        total = max(base_count, revised_count)
        pages: list[PageDiffItem] = []
        for index in range(total):
            has_base = index < base_count
            has_revised = index < revised_count
            page_no = index + 1
            base_page = page_no if has_base else None
            revised_page = page_no if has_revised else None
            if has_base and has_revised:
                base_raster = _render_page(base_doc, index, dpi)
                revised_raster = _render_page(revised_doc, index, dpi)
                width = max(base_raster.width, revised_raster.width)
                height = max(base_raster.height, revised_raster.height)
                base_samples = _pad_white(base_raster, width, height)
                revised_samples = _pad_white(revised_raster, width, height)
                changed, highlight = _diff_pixels(
                    base_samples, revised_samples, width, height, threshold=threshold
                )
                total_pixels = max(1, width * height)
                ratio = round(min(1.0, changed / total_pixels), 4)
                status: PageDiffStatus = "unchanged" if changed == 0 else "modified"
                pages.append(
                    PageDiffItem(
                        page=page_no,
                        base_page=base_page,
                        revised_page=revised_page,
                        status=status,
                        diff_ratio=ratio,
                        base_image_png=base_raster.png,
                        revised_image_png=revised_raster.png,
                        highlight_image_png=(
                            _rgb_to_png(highlight, width, height) if changed > 0 else None
                        ),
                    )
                )
            elif has_revised:
                revised_raster = _render_page(revised_doc, index, dpi)
                width, height = revised_raster.width, revised_raster.height
                highlight = _tint_red(revised_raster.samples, width, height)
                pages.append(
                    PageDiffItem(
                        page=page_no,
                        base_page=None,
                        revised_page=revised_page,
                        status="added",
                        diff_ratio=1.0,
                        base_image_png=None,
                        revised_image_png=revised_raster.png,
                        highlight_image_png=_rgb_to_png(highlight, width, height),
                    )
                )
            else:
                base_raster = _render_page(base_doc, index, dpi)
                width, height = base_raster.width, base_raster.height
                highlight = _tint_red(base_raster.samples, width, height)
                pages.append(
                    PageDiffItem(
                        page=page_no,
                        base_page=base_page,
                        revised_page=None,
                        status="removed",
                        diff_ratio=1.0,
                        base_image_png=base_raster.png,
                        revised_image_png=None,
                        highlight_image_png=_rgb_to_png(highlight, width, height),
                    )
                )
        changed_pages = sum(1 for item in pages if item.status != "unchanged")
        return VisualDiffReport(
            base_pages=base_count,
            revised_pages=revised_count,
            page_delta=revised_count - base_count,
            changed_pages=changed_pages,
            pages=tuple(pages),
            dpi=dpi,
        )
    finally:
        base_doc.close()
        revised_doc.close()


__all__ = [
    "DEFAULT_DPI",
    "DIFF_PIXEL_THRESHOLD",
    "PageDiffItem",
    "PageDiffStatus",
    "VisualDiffError",
    "VisualDiffReport",
    "compare_pdfs",
    "render_page_png",
]
