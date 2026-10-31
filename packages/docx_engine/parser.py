"""DOCX 解析：节、页边距、命名样式、段落、表格、图片、公式、页眉页脚。

只做**结构读取**，不做判断：标题层级、题注候选、公式存在性都是"观察到的事实"，
是否合格由规则引擎（U-005）决定。
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any
from zipfile import BadZipFile

import docx
from docx.enum.style import WD_STYLE_TYPE
from docx.opc.exceptions import PackageNotFoundError
from docx.oxml.ns import qn
from docx.table import Table
from docx.text.paragraph import Paragraph

from document_ir import (
    DocumentIR,
    DocumentNode,
    DocumentParseError,
    NodeKind,
    SectionInfo,
    SourceInfo,
    SourceLocator,
)

PARSER = "python-docx"
PARSER_VERSION = getattr(docx, "__version__", "1.1")
MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
MAX_NODES = 4000
MAX_TEXT = 2000

_HEADING_HINT = re.compile(r"(heading|标题|title)", re.IGNORECASE)
_CAPTION_HINT = re.compile(r"^\s*(图|表|式)\s*[（(]?[\d一二三四五六七八九十]")


def _emu_to_mm(value: Any) -> float | None:
    if value is None:
        return None
    try:
        return round(int(value) / 36000, 1)
    except (TypeError, ValueError):
        return None


def _heading_level(paragraph: Paragraph) -> int | None:
    style = paragraph.style
    if style is None:
        return None
    name = style.name or ""
    if _HEADING_HINT.search(name):
        match = re.search(r"(\d+)", name)
        return int(match.group(1)) if match else 1
    p_pr = paragraph._p.pPr
    if p_pr is not None:
        outline = p_pr.find(qn("w:outlineLvl"))
        if outline is not None:
            value = outline.get(qn("w:val"))
            if value is not None and value.isdigit():
                return int(value) + 1
    return None


def _length_pt(value: Any) -> float | None:
    if value is None:
        return None
    try:
        return round(float(value.pt), 2)  # type: ignore[attr-defined]
    except (AttributeError, TypeError, ValueError):
        return None


def _rfonts(element: Any) -> tuple[str | None, str | None]:
    """返回 (拉丁字体, 中文字体)。OOXML 把中文字体单独放在 w:eastAsia。"""
    r_pr = getattr(element, "rPr", None)
    if r_pr is None:
        return None, None
    r_fonts = r_pr.find(qn("w:rFonts"))
    if r_fonts is None:
        return None, None
    return r_fonts.get(qn("w:ascii")), r_fonts.get(qn("w:eastAsia"))


def _style_typography(style: Any) -> dict[str, Any]:
    latin, east = _rfonts(style.element)
    fmt = style.paragraph_format
    line = fmt.line_spacing
    return {
        "font_latin": latin or style.font.name,
        "font_cn": east,
        "size_pt": _length_pt(style.font.size),
        "bold": style.font.bold,
        "line_spacing": line if isinstance(line, float) else None,
        "line_spacing_pt": _length_pt(line),
        "first_line_indent_pt": _length_pt(fmt.first_line_indent),
        "alignment": str(fmt.alignment) if fmt.alignment is not None else None,
    }


def _paragraph_typography(paragraph: Paragraph) -> dict[str, Any]:
    fonts_cn: list[str] = []
    fonts_latin: list[str] = []
    sizes: list[float] = []
    bold: list[bool] = []
    for run in paragraph.runs:
        latin, east = _rfonts(run._element)
        if east:
            fonts_cn.append(east)
        if latin:
            fonts_latin.append(latin)
        if run.font.name:
            fonts_latin.append(run.font.name)
        size = _length_pt(run.font.size)
        if size is not None:
            sizes.append(size)
        if run.font.bold:
            bold.append(True)

    fmt = paragraph.paragraph_format
    line = fmt.line_spacing
    return {
        "fonts_cn": sorted(set(fonts_cn)),
        "fonts_latin": sorted(set(fonts_latin)),
        "sizes_pt": sorted(set(sizes)),
        "bold_any": bool(bold),
        "line_spacing": line if isinstance(line, float) else None,
        "line_spacing_pt": _length_pt(line),
        "first_line_indent_pt": _length_pt(fmt.first_line_indent),
    }


def _paragraph_facts(paragraph: Paragraph) -> dict[str, Any]:
    xml = paragraph._p.xml
    images = xml.count("<pic:pic") + xml.count("<w:pict")
    equations = xml.count("<m:oMath>") + xml.count("<m:oMath ")
    return {
        "images": images,
        "equations": equations,
        "caption_candidate": bool(_CAPTION_HINT.match(paragraph.text or "")),
        "runs": len(paragraph.runs),
        "typography": _paragraph_typography(paragraph),
    }


def parse_docx(path: Path, *, filename: str, sha256: str, size_bytes: int) -> DocumentIR:
    try:
        document = docx.Document(str(path))
    except PackageNotFoundError as exc:
        raise DocumentParseError(
            "corrupted_file",
            "不是有效的 DOCX（缺少 OOXML 包结构），可能是损坏文件或被加密的文件",
            details={"filename": filename},
        ) from exc
    except (KeyError, ValueError, OSError, BadZipFile) as exc:
        raise DocumentParseError(
            "corrupted_file",
            f"DOCX 解析失败：{type(exc).__name__}",
            details={"filename": filename},
        ) from exc

    nodes: list[DocumentNode] = []
    warnings: list[str] = []
    truncated = False

    def add(kind: NodeKind, locator: SourceLocator, **kwargs: Any) -> None:
        nonlocal truncated
        if len(nodes) >= MAX_NODES:
            truncated = True
            return
        nodes.append(DocumentNode.create(kind, locator, **kwargs))

    sections: list[SectionInfo] = []
    for index, section in enumerate(document.sections):
        header_text = " ".join(p.text.strip() for p in section.header.paragraphs if p.text.strip())
        footer_text = " ".join(p.text.strip() for p in section.footer.paragraphs if p.text.strip())
        locator = SourceLocator("docx", f"section[{index}]")
        sections.append(
            SectionInfo(
                index=index,
                locator=locator,
                page_width_mm=_emu_to_mm(section.page_width),
                page_height_mm=_emu_to_mm(section.page_height),
                margins_mm={
                    "top": _emu_to_mm(section.top_margin),
                    "bottom": _emu_to_mm(section.bottom_margin),
                    "left": _emu_to_mm(section.left_margin),
                    "right": _emu_to_mm(section.right_margin),
                },
                header_text=header_text or None,
                footer_text=footer_text or None,
            )
        )
        if header_text:
            add(NodeKind.header, SourceLocator("docx", f"header[{index}]"), text=header_text)
        if footer_text:
            add(NodeKind.footer, SourceLocator("docx", f"footer[{index}]"), text=footer_text)

    styles = [
        style.name
        for style in document.styles
        if getattr(style, "type", None) == WD_STYLE_TYPE.PARAGRAPH and style.name
    ]
    styles_detail = {
        style.name: _style_typography(style)
        for style in document.styles
        if getattr(style, "type", None) == WD_STYLE_TYPE.PARAGRAPH and style.name
    }

    paragraph_index = 0
    table_index = 0
    for child in document.element.body.iterchildren():
        tag = child.tag.rsplit("}", 1)[-1]
        if tag == "p":
            paragraph = Paragraph(child, document)
            text = (paragraph.text or "").strip()
            facts = _paragraph_facts(paragraph)
            p_locator = SourceLocator("docx", f"body/p[{paragraph_index}]")
            add(
                NodeKind.paragraph,
                p_locator,
                text=text[:MAX_TEXT] or None,
                style=paragraph.style.name if paragraph.style is not None else None,
                level=_heading_level(paragraph),
                meta=facts,
            )
            for image_index in range(int(facts["images"])):
                add(
                    NodeKind.figure,
                    SourceLocator("docx", f"body/p[{paragraph_index}]/figure[{image_index}]"),
                    text=text[:MAX_TEXT] or None,
                    meta={
                        "paragraph": paragraph_index,
                        "caption_candidate": facts["caption_candidate"],
                    },
                )
            for equation_index in range(int(facts["equations"])):
                add(
                    NodeKind.equation,
                    SourceLocator("docx", f"body/p[{paragraph_index}]/equation[{equation_index}]"),
                    text=text[:MAX_TEXT] or None,
                    meta={"omml": True, "paragraph": paragraph_index},
                )
            paragraph_index += 1
        elif tag == "tbl":
            table = Table(child, document)
            rows = len(table.rows)
            columns = max((len(row.cells) for row in table.rows), default=0)
            first_row = (
                " | ".join(cell.text.strip() for cell in table.rows[0].cells) if rows else ""
            )
            add(
                NodeKind.table,
                SourceLocator("docx", f"body/tbl[{table_index}]"),
                text=first_row[:MAX_TEXT] or None,
                meta={"rows": rows, "cols": columns, "cells": rows * columns},
            )
            table_index += 1

    if truncated:
        warnings.append(f"节点数超过 {MAX_NODES}，IR 已截断；请人工确认是否遗漏长尾内容")
    if not nodes:
        warnings.append("正文没有可读取的块（可能是空文档或内容都在文本框里）")

    return DocumentIR(
        source=SourceInfo(
            filename=filename,
            sha256=sha256,
            size_bytes=size_bytes,
            media_type=MEDIA_TYPE,
            parser=PARSER,
            parser_version=PARSER_VERSION,
            page_count=None,
        ),
        sections=sections,
        nodes=nodes,
        styles=styles,
        styles_detail=styles_detail,
        warnings=warnings,
    )


__all__ = ["MAX_NODES", "MEDIA_TYPE", "PARSER", "PARSER_VERSION", "parse_docx"]
