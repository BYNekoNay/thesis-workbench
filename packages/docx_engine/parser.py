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
# PAGE 域（不含 NUMPAGES）；页码缺失是常见的人工项。
_PAGE_FIELD = re.compile(r"\bPAGE\b", re.IGNORECASE)
# TOC 域：自动目录；只有文字“目录”不代表目录能更新。
_TOC_FIELD = re.compile(r"\bTOC\b", re.IGNORECASE)


def _emu_to_mm(value: Any) -> float | None:
    if value is None:
        return None
    try:
        return round(int(value) / 36000, 1)
    except (TypeError, ValueError):
        return None


def _start_type_name(value: Any) -> str | None:
    """分节起始方式统一成小写名字（new_page/continuous/even_page/...）。"""
    if value is None:
        return None
    return str(getattr(value, "name", None) or value).lower()


def _part_has_page_field(part: Any) -> bool:
    """页眉/页脚里是否有 PAGE 域；NUMPAGES 不算页码。"""
    element = part._element
    for instr in element.iter(qn("w:instrText")):
        if _PAGE_FIELD.search(instr.text or ""):
            return True
    for simple in element.iter(qn("w:fldSimple")):
        if _PAGE_FIELD.search(simple.get(qn("w:instr")) or ""):
            return True
    return False


def _page_number_format(section: Any) -> str:
    """页码格式；未设置时按 Word 默认 decimal。"""
    node = section._sectPr.find(qn("w:pgNumType"))
    if node is None:
        return "decimal"
    value = node.get(qn("w:fmt"))
    return str(value).lower() if value else "decimal"


def _has_toc_field(document: Any) -> bool:
    body = document.element.body
    for instr in body.iter(qn("w:instrText")):
        if _TOC_FIELD.search(instr.text or ""):
            return True
    for simple in body.iter(qn("w:fldSimple")):
        if _TOC_FIELD.search(simple.get(qn("w:instr")) or ""):
            return True
    return False


def _effective_footer(sections: Any, index: int) -> Any:
    """返回第 index 节实际生效的页脚：链接到前一节时沿链回溯。"""
    current = index
    while current > 0:
        footer = sections[current].footer
        if not footer.is_linked_to_previous:
            return footer
        current -= 1
    return sections[current].footer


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


def _alignment_name(value: Any) -> str | None:
    """对齐方式统一成小写名字（left/center/right/justify）；未设置时为 None。"""
    if value is None:
        return None
    name = getattr(value, "name", None) or str(value)
    return str(name).lower()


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
        "alignment": _alignment_name(fmt.alignment),
        "space_before_pt": _length_pt(fmt.space_before),
        "space_after_pt": _length_pt(fmt.space_after),
        "keep_with_next": fmt.keep_with_next,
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
    alignment = _alignment_name(fmt.alignment)
    if alignment is None and paragraph.style is not None:
        alignment = _alignment_name(paragraph.style.paragraph_format.alignment)
    return {
        "fonts_cn": sorted(set(fonts_cn)),
        "fonts_latin": sorted(set(fonts_latin)),
        "sizes_pt": sorted(set(sizes)),
        "bold_any": bool(bold),
        "line_spacing": line if isinstance(line, float) else None,
        "line_spacing_pt": _length_pt(line),
        "first_line_indent_pt": _length_pt(fmt.first_line_indent),
        "alignment": alignment,
        "space_before_pt": _length_pt(fmt.space_before),
        "space_after_pt": _length_pt(fmt.space_after),
        "keep_with_next": fmt.keep_with_next,
    }


def _caption_candidate(text: str) -> bool:
    """题注候选：短、不带句末标点、以 图/表/式 开头。

    长句子（如"式（3.2）表示的线性规划，称为……"）是正文，不是题注。
    """
    raw = (text or "").strip()
    if not raw or len(raw) > 40:
        return False
    if raw.endswith(("。", "；", "，", ",", "：", ":", "！", "？", "?")):
        return False
    return bool(_CAPTION_HINT.match(raw))


def _textbox_captions(paragraph: Paragraph) -> list[str]:
    """提取段落里图形文本框中的题注文字。

    有些学校的模板把图题注放进浮动文本框（``w:txbxContent``），它不属于正文段落，
    常规解析看不到。这里只登记"像题注"的文字，供编号检查/修复改写文本框内容。
    ``mc:AlternateContent`` 会同时保留 Choice 与 Fallback 两份，按文字去重。
    """
    captions: list[str] = []
    for box in paragraph._p.iter(qn("w:txbxContent")):
        for candidate in box.findall(qn("w:p")):
            text = "".join(node.text or "" for node in candidate.iter(qn("w:t"))).strip()
            if text and _caption_candidate(text) and text not in captions:
                captions.append(text)
    return captions


_TABLE_JC = {
    "left": "left",
    "start": "left",
    "center": "center",
    "right": "right",
    "end": "right",
    "both": "justify",
    "distribute": "distribute",
}
_NIL_BORDERS = {"nil", "none", "0", "false", "off"}


def _image_extents(paragraph: Paragraph) -> list[dict[str, float | None]]:
    """段落里每张内联/浮动图片的显示尺寸（mm）。"""
    extents: list[dict[str, float | None]] = []
    for extent in paragraph._p.iter(qn("wp:extent")):
        extents.append(
            {
                "width_mm": _emu_to_mm(extent.get("cx")),
                "height_mm": _emu_to_mm(extent.get("cy")),
            }
        )
    return extents


def _header_repeat(table: Table) -> bool:
    """首行是否设置了“跨页重复标题行”（w:tblHeader）。"""
    if not table.rows:
        return False
    tr_pr = table.rows[0]._tr.find(qn("w:trPr"))
    if tr_pr is None:
        return False
    node = tr_pr.find(qn("w:tblHeader"))
    if node is None:
        return False
    return (node.get(qn("w:val")) or "true").lower() not in _NIL_BORDERS


def _table_borders(table: Table) -> dict[str, str | None]:
    """返回表格显式边框设置；未设置时为空字典（继承表格样式）。"""
    tbl_pr = table._tbl.tblPr
    node = tbl_pr.find(qn("w:tblBorders")) if tbl_pr is not None else None
    if node is None:
        return {}
    borders: dict[str, str | None] = {}
    for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
        item = node.find(qn(f"w:{edge}"))
        borders[edge] = item.get(qn("w:val")) if item is not None else None
    return borders


def _visible_border(borders: dict[str, str | None], edge: str) -> bool:
    value = borders.get(edge)
    return value is not None and str(value).lower() not in _NIL_BORDERS


def _first_row_has_bottom_border(table: Table) -> bool:
    if not table.rows:
        return False
    for cell in table.rows[0].cells:
        tc_pr = cell._tc.tcPr
        if tc_pr is None:
            continue
        tc_borders = tc_pr.find(qn("w:tcBorders"))
        if tc_borders is None:
            continue
        bottom = tc_borders.find(qn("w:bottom"))
        if bottom is not None:
            value = bottom.get(qn("w:val"))
            if value is not None and str(value).lower() not in _NIL_BORDERS:
                return True
    return False


def _is_three_line_table(table: Table, borders: dict[str, str | None]) -> bool:
    """三线表：只有顶线、表头下线、底线，没有左右/内部竖线。

    这里只认显式边框；依赖表格样式的表格返回 False（需要人工确认）。
    """
    if not table.rows:
        return False
    no_verticals = not any(_visible_border(borders, edge) for edge in ("left", "right", "insideV"))
    no_inner_rows = not _visible_border(borders, "insideH")
    has_outer = _visible_border(borders, "top") and _visible_border(borders, "bottom")
    return no_verticals and no_inner_rows and has_outer and _first_row_has_bottom_border(table)


def _merged_cell_count(table: Table) -> int:
    """合并单元格数量：横向 gridSpan 或纵向 vMerge 的单元格都算。"""
    count = 0
    for cell in table._tbl.iter(qn("w:tc")):
        tc_pr = cell.tcPr
        if tc_pr is None:
            continue
        if tc_pr.find(qn("w:gridSpan")) is not None or tc_pr.find(qn("w:vMerge")) is not None:
            count += 1
    return count


def _table_alignment(table: Table) -> str:
    """表格对齐；OOXML 未设置时默认左对齐。"""
    tbl_pr = table._tbl.tblPr
    node = tbl_pr.find(qn("w:jc")) if tbl_pr is not None else None
    if node is None:
        return "left"
    return _TABLE_JC.get(str(node.get(qn("w:val")) or "").lower(), "left")


def _paragraph_facts(paragraph: Paragraph) -> dict[str, Any]:
    xml = paragraph._p.xml
    images = xml.count("<pic:pic") + xml.count("<w:pict")
    equations = xml.count("<m:oMath>") + xml.count("<m:oMath ")
    page_break = any(node.get(qn("w:type")) == "page" for node in paragraph._p.iter(qn("w:br")))
    numbered_list = "<w:numPr" in xml
    if not numbered_list and paragraph.style is not None:
        # Word 的“列表编号”样式把 numPr 放在样式定义里，而不是段落本身。
        numbered_list = paragraph.style.element.find(".//" + qn("w:numPr")) is not None
    facts: dict[str, Any] = {
        "images": images,
        "equations": equations,
        "caption_candidate": _caption_candidate(paragraph.text or ""),
        "numbered_list": numbered_list,
        "runs": len(paragraph.runs),
        "typography": _paragraph_typography(paragraph),
        "image_extents": _image_extents(paragraph),
        # 删除空标题/空段落前必须看的“不可删”事实：这些内容不属于正文文字，
        # 删掉会破坏分节、分页、域或浮动对象，且原稿不可恢复。
        "has_section_break": any(True for _ in paragraph._p.iter(qn("w:sectPr"))),
        "has_page_break": page_break,
        "has_object": images > 0 or equations > 0,
        "has_field": any(
            True
            for _ in list(paragraph._p.iter(qn("w:fldSimple")))
            + list(paragraph._p.iter(qn("w:instrText")))
        ),
        "has_bookmark": any(True for _ in paragraph._p.iter(qn("w:bookmarkStart"))),
        "has_textbox": any(True for _ in paragraph._p.iter(qn("w:txbxContent"))),
        "has_non_whitespace_run": bool((paragraph.text or "").strip()),
    }
    textbox_captions = _textbox_captions(paragraph)
    if textbox_captions:
        facts["textbox_captions"] = textbox_captions
    return facts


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
                start_type=_start_type_name(section.start_type),
                header_distance_mm=_emu_to_mm(section.header_distance),
                footer_distance_mm=_emu_to_mm(section.footer_distance),
                has_page_number=_part_has_page_field(_effective_footer(document.sections, index)),
                page_number_format=_page_number_format(section),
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
            extents = list(facts["image_extents"])
            for image_index in range(int(facts["images"])):
                extent = extents[image_index] if image_index < len(extents) else {}
                add(
                    NodeKind.figure,
                    SourceLocator("docx", f"body/p[{paragraph_index}]/figure[{image_index}]"),
                    text=text[:MAX_TEXT] or None,
                    meta={
                        "paragraph": paragraph_index,
                        "caption_candidate": facts["caption_candidate"],
                        # OOXML 未设置段落对齐时默认左对齐。
                        "alignment": facts["typography"].get("alignment") or "left",
                        "width_mm": extent.get("width_mm"),
                        "height_mm": extent.get("height_mm"),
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
            borders = _table_borders(table)
            add(
                NodeKind.table,
                SourceLocator("docx", f"body/tbl[{table_index}]"),
                text=first_row[:MAX_TEXT] or None,
                meta={
                    "rows": rows,
                    "cols": columns,
                    "cells": rows * columns,
                    "alignment": _table_alignment(table),
                    "header_repeat": _header_repeat(table),
                    "merged_cells": _merged_cell_count(table),
                    "borders": borders,
                    "three_line": _is_three_line_table(table, borders),
                },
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
            has_toc=_has_toc_field(document),
        ),
        sections=sections,
        nodes=nodes,
        styles=styles,
        styles_detail=styles_detail,
        warnings=warnings,
    )


__all__ = ["MAX_NODES", "MEDIA_TYPE", "PARSER", "PARSER_VERSION", "parse_docx"]
