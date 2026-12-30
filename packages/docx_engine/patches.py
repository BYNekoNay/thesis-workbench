"""DOCX 补丁引擎：只改计划内节点，失败不留半成品。

约束（计划 R-009 / KTD-004 / 0.4 验收）：

- 输入永远是**原稿**，输出写到给定目标路径；调用方负责原子落盘；
- 每个操作都有 locator 与旧值/新值，变更清单可逐条核对；
- 任何一步失败立即抛错并删除目标文件，原稿一个字节都不动；
- 同一份原稿 + 同一份计划 → 同一份字节（幂等，无漂移）。
"""

from __future__ import annotations

import hashlib
import math
import os
import re
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import docx
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_LINE_SPACING
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Pt
from docx.text.run import Run

from docx_engine.object_guard import (
    InlinePlaceholder,
    PatchError,
    PlaceholderExtraction,
    _auto_keep_figure_paragraphs,
    _object_fingerprint,
    _paragraph_line_spacing_guard_reason,
    _position_value,
    _restore_run_position,
    _rewrite_mixed_paragraph,
    _run_has_embedded_object,
    _verify_object_integrity,
    extract_inline_placeholders,
)
from docx_engine.section_ops import _apply_section_op

PATCHABLE_OPS = (
    "set_margins",
    "set_page_size",
    "set_section_header",
    "set_section_footer",
    "set_page_number_format",
    "set_section_start_type",
    "set_run_font",
    "set_paragraph_style",
    "set_line_spacing",
    "set_paragraph_format",
    "set_keep_with_next",
    "set_table_alignment",
    "set_table_header_repeat",
    "set_table_borders",
    "rewrite_paragraph",
    "rewrite_heading_text",
    "rewrite_caption_text",
    "rewrite_reference_text",
    "rewrite_textbox",
    "delete_paragraph",
)

_ALIGNMENTS = {
    "left": WD_ALIGN_PARAGRAPH.LEFT,
    "center": WD_ALIGN_PARAGRAPH.CENTER,
    "right": WD_ALIGN_PARAGRAPH.RIGHT,
    "justify": WD_ALIGN_PARAGRAPH.JUSTIFY,
}

_SPECIAL_HEADING_WHITESPACE_RE = re.compile(r"[\s\u3000]+")
_FIXED_UNNUMBERED_SPECIAL_HEADINGS = {
    "摘要",
    "中文摘要",
    "英文摘要",
    "abstract",
    "目录",
    "目次",
    "结论",
    "总结",
    "结语",
    "参考文献",
    "致谢",
    "谢辞",
    "附录",
}
_FIXED_UNNUMBERED_APPENDIX_RE = re.compile(
    r"^(?:附录(?:[A-Za-z]|\d+|[一二三四五六七八九十]+)?|appendix(?:[A-Za-z]|\d+|[ivx]+)?)$",
    re.IGNORECASE,
)


def is_fixed_unnumbered_heading(text: str) -> bool:
    """判断标题是否属于固定不编号的前置/后置特殊章节。

    去除全部半角/全角空白后匹配：摘要、中文摘要、英文摘要、ABSTRACT、目录、目次、
    结论、总结、结语、参考文献、致谢、谢辞、附录及 附录A / 附录1 等已有附录标签。
    """
    compact = _SPECIAL_HEADING_WHITESPACE_RE.sub("", text or "")
    lowered = compact.lower()
    if lowered in _FIXED_UNNUMBERED_SPECIAL_HEADINGS:
        return True
    return _FIXED_UNNUMBERED_APPENDIX_RE.match(lowered) is not None


@dataclass(frozen=True, slots=True)
class PatchOperation:
    op: str
    target_locator: str
    old_value: Any
    new_value: Any
    rule_id: str
    confidence: float = 1.0
    reversible: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "op": self.op,
            "target_locator": self.target_locator,
            "old_value": self.old_value,
            "new_value": self.new_value,
            "rule_id": self.rule_id,
            "confidence": self.confidence,
            "reversible": self.reversible,
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> PatchOperation:
        op = str(payload["op"])
        if op not in PATCHABLE_OPS:
            raise PatchError("unsupported_operation", f"不支持的补丁操作 {op!r}")
        return cls(
            op=op,
            target_locator=str(payload["target_locator"]),
            old_value=payload.get("old_value"),
            new_value=payload.get("new_value"),
            rule_id=str(payload.get("rule_id", "")),
            confidence=float(payload.get("confidence", 1.0)),
            reversible=bool(payload.get("reversible", True)),
        )


@dataclass(frozen=True, slots=True)
class PatchOutcome:
    sha256: str
    size_bytes: int
    changes: tuple[dict[str, Any], ...]


@dataclass(frozen=True, slots=True)
class PatchTarget:
    kind: str
    index: int
    row: int | None = None
    col: int | None = None


_TABLE_TARGET_RE = re.compile(
    r"^docx:body/tbl\[(\d+)\](?:\.row\[(\d+)\]|\.cell\[(\d+)(?:,|\]\[)(\d+)\])?$"
)


def parse_target(locator: str) -> PatchTarget:
    if not locator.startswith("docx:"):
        raise PatchError("invalid_locator", f"只支持 docx 定位符，收到 {locator!r}")
    body = locator.removeprefix("docx:")
    table_match = _TABLE_TARGET_RE.match(locator)
    if table_match is not None:
        table_index = int(table_match.group(1))
        if table_match.group(2) is not None:
            return PatchTarget("table_row", table_index, row=int(table_match.group(2)))
        if table_match.group(3) is not None:
            return PatchTarget(
                "table_cell",
                table_index,
                row=int(table_match.group(3)),
                col=int(table_match.group(4)),
            )
        return PatchTarget("table", table_index)
    for prefix, kind in (("body/p[", "paragraph"), ("section[", "section")):
        if body.startswith(prefix) and body.endswith("]"):
            try:
                index = int(body[len(prefix) : -1])
            except ValueError as exc:
                raise PatchError("invalid_locator", f"定位符索引不是整数：{locator!r}") from exc
            if index < 0:
                raise PatchError("invalid_locator", f"定位符索引不能为负数：{locator!r}")
            return PatchTarget(kind, index)
    raise PatchError("invalid_locator", f"无法解析定位符：{locator!r}")


def parse_locator(locator: str) -> tuple[str, Any]:
    parsed = parse_target(locator)
    if parsed.kind == "table_row":
        return "table_row", (parsed.index, parsed.row)
    if parsed.kind == "table_cell":
        return "table_cell", (parsed.index, parsed.row, parsed.col)
    return parsed.kind, parsed.index


def _blocks(document: Any) -> tuple[list[Any], list[Any]]:
    """分别按"段落序号"和"表格序号"收集块。

    必须和 DocumentIR 的 locator 计数方式一致：`body/p[i]` 只数段落，
    `body/tbl[i]` 只数表格。混在一个列表里会让表格后面的段落全部错位。
    """
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    paragraphs: list[Any] = []
    tables: list[Any] = []
    for child in document.element.body.iterchildren():
        tag = child.tag.rsplit("}", 1)[-1]
        if tag == "p":
            paragraphs.append(Paragraph(child, document))
        elif tag == "tbl":
            tables.append(Table(child, document))
    return paragraphs, tables


def _ensure_rfonts(run: Any) -> Any:
    r_pr = run._element.get_or_add_rPr()
    r_fonts = r_pr.find(qn("w:rFonts"))
    if r_fonts is None:
        r_fonts = OxmlElement("w:rFonts")
        style_node = r_pr.find(qn("w:rStyle"))
        if style_node is not None:
            style_node.addnext(r_fonts)
        else:
            r_pr.insert(0, r_fonts)
    return r_fonts


def _set_east_asia(run: Any, font: str) -> None:
    _ensure_rfonts(run).set(qn("w:eastAsia"), font)


def _set_latin_font(run: Any, font: str) -> None:
    """只改西文字体槽位，绝不触碰 w:eastAsia（中文标题黑体不能被西文字体清掉）。"""
    r_fonts = _ensure_rfonts(run)
    r_fonts.set(qn("w:ascii"), font)
    r_fonts.set(qn("w:hAnsi"), font)


def _tbl_pr(table: Any) -> Any:
    """取得（必要时创建）表格的 tblPr；python-docx 没有 get_or_add_tblPr。"""
    tbl_pr = table._tbl.tblPr
    if tbl_pr is None:
        tbl_pr = OxmlElement("w:tblPr")
        table._tbl.insert(0, tbl_pr)
    return tbl_pr


_TBL_PR_ORDER = (
    "w:tblStyle",
    "w:tblpPr",
    "w:tblOverlap",
    "w:bidiVisual",
    "w:tblStyleRowBandSize",
    "w:tblStyleColBandSize",
    "w:tblW",
    "w:jc",
    "w:tblCellSpacing",
    "w:tblInd",
    "w:tblBorders",
    "w:shd",
    "w:tblLayout",
    "w:tblCellMar",
    "w:tblLook",
    "w:tblCaption",
    "w:tblDescription",
)
_TR_PR_ORDER = (
    "w:cnfStyle",
    "w:divId",
    "w:gridBefore",
    "w:gridAfter",
    "w:wBefore",
    "w:wAfter",
    "w:cantSplit",
    "w:trHeight",
    "w:tblHeader",
    "w:tblCellSpacing",
    "w:jc",
    "w:hidden",
)


def _insert_tbl_borders(tbl_pr: Any, borders: Any) -> None:
    """按 OOXML 顺序把 tblBorders 放到表级属性正确位置。"""
    anchor = None
    for tag in _TBL_PR_ORDER[: _TBL_PR_ORDER.index("w:tblBorders")]:
        node = tbl_pr.find(qn(tag))
        if node is not None:
            anchor = node
    if anchor is None:
        tbl_pr.insert(0, borders)
    else:
        anchor.addnext(borders)


def _set_table_center_alignment(tbl_pr: Any) -> None:
    """仅写 w:tblPr/w:jc=center，遵守 OOXML 子节点顺序。"""
    existing = tbl_pr.find(qn("w:jc"))
    if existing is not None:
        existing.set(qn("w:val"), "center")
        return
    node = OxmlElement("w:jc")
    node.set(qn("w:val"), "center")
    index = _TBL_PR_ORDER.index("w:jc")
    for child in list(tbl_pr):
        tag_index = next(
            (i for i, tag in enumerate(_TBL_PR_ORDER) if child.tag == qn(tag)),
            len(_TBL_PR_ORDER),
        )
        if tag_index > index:
            child.addprevious(node)
            return
    tbl_pr.append(node)


def _set_tr_flag(tr_pr: Any, tag: str) -> None:
    """在 trPr 中写入布尔开关（cantSplit / tblHeader），并去重保持顺序。"""
    for stale in list(tr_pr.findall(qn(tag))):
        tr_pr.remove(stale)
    node = OxmlElement(tag)
    index = _TR_PR_ORDER.index(tag)
    for child in list(tr_pr):
        tag_index = next(
            (i for i, name in enumerate(_TR_PR_ORDER) if child.tag == qn(name)),
            len(_TR_PR_ORDER),
        )
        if tag_index > index:
            child.addprevious(node)
            return
    tr_pr.append(node)


def _set_three_line_borders(table: Any) -> None:
    """把表格改成学术三线表：1.5pt 顶/底线、0.75pt 表头栏线，其余框线 nil。

    同步写入表格居中、首行跨页重复表头与全表行禁止跨页截断；只改纯样式 XML，
    不触碰任何单元格文字、图片或合并结构。
    """

    if not table.rows:
        return
    tbl_pr = _tbl_pr(table)
    _set_table_center_alignment(tbl_pr)
    existing = tbl_pr.find(qn("w:tblBorders"))
    if existing is not None:
        tbl_pr.remove(existing)
    borders = OxmlElement("w:tblBorders")
    for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
        node = OxmlElement(f"w:{edge}")
        if edge in {"top", "bottom"}:
            node.set(qn("w:val"), "single")
            node.set(qn("w:sz"), "12")
            node.set(qn("w:color"), "000000")
        else:
            node.set(qn("w:val"), "nil")
        borders.append(node)
    _insert_tbl_borders(tbl_pr, borders)

    # 先清掉所有单元格级边框，避免它们覆盖表级三线表设置。
    _tc_borders = qn("w:tcBorders")
    for row in table.rows:
        seen_cells: set[int] = set()
        for cell in row.cells:
            if id(cell._tc) in seen_cells:
                continue
            seen_cells.add(id(cell._tc))
            tc_pr = cell._tc.get_or_add_tcPr()
            for node in list(tc_pr.findall(_tc_borders)):
                tc_pr.remove(node)

    # 首行表头：跨页重复 + 栏目线（0.75pt）。
    header_tr_pr = table.rows[0]._tr.get_or_add_trPr()
    _set_tr_flag(header_tr_pr, "w:tblHeader")
    for row in table.rows:
        _set_tr_flag(row._tr.get_or_add_trPr(), "w:cantSplit")

    # 表头下线是第三条线；放在首行每个单元格的下边框上，不影响其他内部行。
    # 合并表头会让 row.cells 重复返回同一个 tc，按 id(cell._tc) 去重，避免重复写入 tcBorders。
    seen_header_cells: set[int] = set()
    for cell in table.rows[0].cells:
        if id(cell._tc) in seen_header_cells:
            continue
        seen_header_cells.add(id(cell._tc))
        tc_pr = cell._tc.get_or_add_tcPr()
        # 写入前清理已有 tcBorders，确保每个 tcPr 最多保留 1 个 w:tcBorders。
        for stale in list(tc_pr.findall(_tc_borders)):
            tc_pr.remove(stale)
        tc_borders = OxmlElement("w:tcBorders")
        for predecessor in ("w:vMerge", "w:gridSpan", "w:tcW", "w:cnfStyle"):
            anchor = tc_pr.find(qn(predecessor))
            if anchor is not None:
                anchor.addnext(tc_borders)
                break
        else:
            tc_pr.insert(0, tc_borders)
        bottom = OxmlElement("w:bottom")
        bottom.set(qn("w:val"), "single")
        bottom.set(qn("w:sz"), "6")
        bottom.set(qn("w:color"), "000000")
        tc_borders.append(bottom)


def _unsafe_delete_reason(element: Any) -> str | None:
    """删除整段前的安全判定：返回原因，安全时返回 None。

    ``delete_paragraph`` 会连同段内的分节符、分页符、图片、公式、域和书签一起删掉，
    这些内容无法从正文文字看出来，删了会破坏版式且原稿不可恢复。宁可退回人工确认，
    也不替用户做这种不可逆操作。
    """
    if any(True for _ in element.iter(qn("w:sectPr"))):
        return "section_break"
    for node in element.iter(qn("w:br")):
        if node.get(qn("w:type")) == "page":
            return "page_break"
    if any(True for _ in element.iter(qn("w:lastRenderedPageBreak"))):
        return "page_break"
    if any(
        True
        for tag in ("pic:pic", "w:pict", "w:object", "m:oMath", "m:oMathPara")
        for _ in element.iter(qn(tag))
    ):
        return "embedded_object"
    if any(True for _ in element.iter(qn("w:bookmarkStart"))) or any(
        True for _ in element.iter(qn("w:bookmarkEnd"))
    ):
        return "bookmark"
    if any(
        True for tag in ("w:fldSimple", "w:instrText", "w:fldChar") for _ in element.iter(qn(tag))
    ):
        return "field"
    if any(True for _ in element.iter(qn("w:txbxContent"))):
        return "textbox"
    if any(
        True for tag in ("w:footnoteReference", "w:endnoteReference") for _ in element.iter(qn(tag))
    ):
        return "footnote"
    if any(
        True
        for tag in ("w:commentRangeStart", "w:commentRangeEnd", "w:commentReference")
        for _ in element.iter(qn(tag))
    ):
        return "comment"
    if any(True for tag in ("w:ins", "w:del") for _ in element.iter(qn(tag))):
        return "tracked_change"
    if any(True for _ in element.iter(qn("w:hyperlink"))):
        return "hyperlink"
    if any(True for _ in element.iter(qn("w:sdt"))):
        return "sdt"
    # 不拦“非空文字”的删除：用户在预览里明确接受了对某一段的删除，
    # 正文内容是他看见的；这里只拦那些仅凭文字看不出来的结构/对象。
    return None


_CHAPTER_ONE_RE = re.compile(r"^\s*(?:1[\s\u3000]+\S|第\s*1\s*章(?:\s|$)|一\s*[、.．]?\s*\S)")
_TOC_GAP_FORBIDDEN_TAGS = (
    "w:sectPr",
    "w:drawing",
    "w:pict",
    "w:object",
    "w:txbxContent",
    "m:oMath",
    "m:oMathPara",
    "w:fldSimple",
    "w:fldChar",
    "w:instrText",
    "w:bookmarkStart",
    "w:bookmarkEnd",
    "w:footnoteReference",
    "w:endnoteReference",
    "w:commentRangeStart",
    "w:commentRangeEnd",
    "w:commentReference",
    "w:ins",
    "w:del",
    "w:hyperlink",
    "w:sdt",
    "w:tbl",
)


def _is_toc_anchor(paragraph: Any) -> bool:
    """判断段落是否属于目录标题/目录条目/TOC 域承载段。"""
    style = getattr(paragraph, "style", None)
    names = []
    if style is not None:
        names.append(str(getattr(style, "name", "") or "").strip().lower())
        names.append(str(getattr(style, "style_id", "") or "").strip().lower())
    if any(name.startswith("toc") for name in names):
        return True
    text = (paragraph.text or "").strip()
    if "".join(text.split()) == "目录":
        return True
    for instr in paragraph._p.iter(qn("w:instrText")):
        if "TOC" in (instr.text or "").upper():
            return True
    return False


def _is_pure_empty_hard_page_break(paragraph: Any) -> bool:
    """严格判定：纯空、含硬分页、且不含分节符/对象/域/书签/文本框/修订等。"""
    element = paragraph._p
    if (paragraph.text or "").strip():
        return False
    if any(next(element.iter(qn(tag)), None) is not None for tag in _TOC_GAP_FORBIDDEN_TAGS):
        return False
    p_pr = element.pPr
    has_page_break_before = p_pr is not None and p_pr.find(qn("w:pageBreakBefore")) is not None
    has_page_break_run = any(br.get(qn("w:type")) == "page" for br in element.iter(qn("w:br")))
    return has_page_break_before or has_page_break_run


def _gap_has_page_starting_section_break(paragraphs: list[Any]) -> bool:
    """gap 内是否存在会把下一段推到新页的分节符（不修改任何 sectPr）。"""
    for paragraph in paragraphs:
        for sect_pr in paragraph._p.iter(qn("w:sectPr")):
            type_node = sect_pr.find(qn("w:type"))
            value = (type_node.get(qn("w:val")) if type_node is not None else None) or "nextPage"
            if value.lower() in {"nextpage", "oddpage", "evenpage"}:
                return True
    return False


def trim_redundant_toc_gap_pages(path: Path) -> list[str]:
    """保守移除目录与第 1 章之间多余的纯空硬分页段，返回被移除段落 locator。

    仅在段落自身完全是纯空硬分页（``w:pageBreakBefore`` 或 ``w:br type="page"``）
    且不含 ``w:sectPr``、图形对象、域、书签、文本框、批注、修订等任何结构内容时
    才删除；若没有分节符/章标题 pageBreakBefore，则保留最后一个分页符作为目录与
    第 1 章之间的必要分隔。
    """
    document = docx.Document(str(path))
    paragraphs, _tables = _blocks(document)
    chapter_one_index: int | None = None
    for index, paragraph in enumerate(paragraphs):
        if _is_toc_anchor(paragraph):
            continue
        if _CHAPTER_ONE_RE.match((paragraph.text or "").strip()):
            chapter_one_index = index
            break
    if chapter_one_index is None:
        return []
    toc_anchors = [index for index in range(chapter_one_index) if _is_toc_anchor(paragraphs[index])]
    if not toc_anchors:
        return []
    last_toc_index = max(toc_anchors)
    gap = paragraphs[last_toc_index + 1 : chapter_one_index]
    candidates = [paragraph for paragraph in gap if _is_pure_empty_hard_page_break(paragraph)]
    if not candidates:
        return []
    chapter_one = paragraphs[chapter_one_index]
    chapter_p_pr = chapter_one._p.pPr
    chapter_break_before = (
        chapter_p_pr is not None and chapter_p_pr.find(qn("w:pageBreakBefore")) is not None
    )
    starts_new_page = chapter_break_before or _gap_has_page_starting_section_break(gap)
    remove_paragraphs = candidates if starts_new_page else candidates[:-1]
    if not remove_paragraphs:
        return []

    index_by_element = {id(paragraph._p): index for index, paragraph in enumerate(paragraphs)}
    removed_locators: list[str] = []
    for paragraph in remove_paragraphs:
        original_index = index_by_element[id(paragraph._p)]
        parent = paragraph._p.getparent()
        if parent is None:
            continue
        parent.remove(paragraph._p)
        removed_locators.append(f"docx:body/p[{original_index}]")
    if not removed_locators:
        return []
    temp = path.with_name(f".{path.name}.toc-gap-cleanup.tmp.docx")
    try:
        document.save(str(temp))
        _normalize_zip(temp)
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)
    return removed_locators


def _target_paragraphs(
    parsed: PatchTarget, document: Any, paragraphs: list[Any], tables: list[Any]
) -> list[Any]:
    if parsed.kind == "paragraph":
        if parsed.index >= len(paragraphs):
            raise PatchError(
                "invalid_locator",
                f"body/p[{parsed.index}] 超出文档范围（共 {len(paragraphs)} 段）",
            )
        return [paragraphs[parsed.index]]
    if parsed.kind not in {"table", "table_row", "table_cell"}:
        raise PatchError("invalid_target", f"不支持的段落目标类型 {parsed.kind}")
    if parsed.index >= len(tables):
        raise PatchError("invalid_locator", f"body/tbl[{parsed.index}] 不存在")
    table = tables[parsed.index]
    if parsed.kind == "table":
        cells = []
        seen: set[int] = set()
        for row in table.rows:
            for cell in row.cells:
                if id(cell._tc) in seen:
                    continue
                seen.add(id(cell._tc))
                cells.append(cell)
    elif parsed.kind == "table_row":
        row_index = parsed.row or 0
        if row_index >= len(table.rows):
            raise PatchError("invalid_locator", f"body/tbl[{parsed.index}].row[{row_index}] 不存在")
        cells = list(table.rows[row_index].cells)
    else:
        row_index = parsed.row or 0
        col_index = parsed.col or 0
        if row_index >= len(table.rows) or (
            row_index < 0 or col_index < 0 or col_index >= len(table.columns)
        ):
            raise PatchError(
                "invalid_locator",
                f"body/tbl[{parsed.index}].cell[{row_index},{col_index}] 不存在",
            )
        cells = [table.cell(row_index, col_index)]
    result: list[Any] = []
    seen_paragraphs: set[int] = set()
    for cell in cells:
        for paragraph in cell.paragraphs:
            if id(paragraph._p) in seen_paragraphs:
                continue
            seen_paragraphs.add(id(paragraph._p))
            result.append(paragraph)
    return result


_HEADING_STYLE_RE = re.compile(r"^(?:标题|heading)\s*([1-9]\d*)$", re.IGNORECASE)


def _patch_rule_value(rules: Mapping[str, Any] | None, path: str) -> Any:
    if not rules or path not in rules:
        return None
    value = getattr(rules[path], "value", rules[path])
    return value


def _style_rfonts_value(style: Any, attr: str) -> str | None:
    if style is None:
        return None
    element = getattr(style, "element", None)
    if element is None:
        return None
    r_pr = element.find(qn("w:rPr"))
    if r_pr is None:
        return None
    r_fonts = r_pr.find(qn("w:rFonts"))
    if r_fonts is None:
        return None
    value = r_fonts.get(qn(f"w:{attr}"))
    return str(value) if value else None


def _element_has_active_num_pr(element: Any) -> bool:
    p_pr = element.find(qn("w:pPr"))
    if p_pr is None:
        return False
    num_pr = p_pr.find(qn("w:numPr"))
    if num_pr is None:
        return False
    num_id = num_pr.find(qn("w:numId"))
    if num_id is None:
        return num_pr.find(qn("w:ilvl")) is not None
    return (num_id.get(qn("w:val")) or "").strip() not in {"", "0"}


def _paragraph_has_active_num_pr(paragraph: Any) -> bool:
    """段落自身或样式继承链是否存在生效的 w:numPr（排除 numId=0）。"""
    if _element_has_active_num_pr(paragraph._p):
        return True
    current: Any = paragraph.style
    seen: set[int] = set()
    while current is not None and id(current.element) not in seen:
        seen.add(id(current.element))
        if _element_has_active_num_pr(current.element):
            return True
        current = current.base_style
    return False


def _disable_paragraph_auto_numbering(paragraph: Any) -> None:
    """写入段落级 numPr(numId=0) 覆盖段落/样式继承的 Word 自动编号。"""
    p_pr = paragraph._p.get_or_add_pPr()
    num_pr = p_pr.get_or_add_numPr()
    ilvl = num_pr.get_or_add_ilvl()
    ilvl.set(qn("w:val"), "0")
    num_id = num_pr.get_or_add_numId()
    num_id.set(qn("w:val"), "0")


def _rewrite_heading_text_preserving_runs(
    target: Any,
    old_text: str,
    new_text: str,
) -> None:
    """只替换标题开头的编号/空格，保留核心标题文字与书签/域等非 run 元素。

    与 ``rewrite_paragraph`` 不同，这里不删任何 run：仅改写前导编号覆盖到的
    ``w:t`` 节点，因此 ``w:bookmarkStart/End``、目录域锚点与图片/公式对象都不受影响。
    """
    prefix_re = re.compile(r"^\s*\d+(?:\.\d+)*\.?\s*")
    old = old_text.strip()
    new = new_text.strip()
    if not old or not new:
        raise PatchError("heading_text_empty", "标题文本不能为空")
    if is_fixed_unnumbered_heading(old) and prefix_re.match(new) is not None:
        raise PatchError(
            "heading_fixed_unnumbered_numbered",
            "固定不编号特殊章节禁止添加数字章号前缀",
            details={"old": old, "new": new},
        )
    if old == new:
        return
    old_match = prefix_re.match(old)
    new_match = prefix_re.match(new)
    adding_prefix = old_match is None
    if new_match is None or (adding_prefix and new[new_match.end() :].strip() != old):
        raise PatchError(
            "heading_number_required",
            "标题文本修订只允许修改开头编号与编号后空格",
            details={"old": old, "new": new},
        )
    tail_old = old if old_match is None else old[old_match.end() :]
    tail_new = new[new_match.end() :]
    if not tail_old or tail_old != tail_new:
        raise PatchError(
            "heading_core_changed",
            "标题核心文字必须保持不变，只允许修正编号/点号/编号后空格",
            details={"old_tail": tail_old, "new_tail": tail_new},
        )
    current = target.text or ""
    if current.strip() != old:
        raise PatchError(
            "heading_text_mismatch",
            "段落当前文本与预期标题原文不一致",
            details={"current": current, "expected": old},
        )
    # 当前文本可能带首尾空白；首行 tab/空白 run 不一定在 w:t 里（例如 <w:tab/>），
    # 定位前导编号必须以实际 w:t 文本为准，同时保留外部 tab run 不破坏标题版式。
    text_nodes = list(target._p.iter(qn("w:t")))
    full = "".join(node.text or "" for node in text_nodes)
    if full.strip() != old:
        raise PatchError(
            "heading_text_unsupported",
            "段落文本分散在非普通 run 结构中，无法安全定位编号前缀",
            details={"current": full},
        )
    leading_ws = len(full) - len(full.lstrip())
    actual_old = full.strip()
    new_prefix = new[: new_match.end()]
    if adding_prefix:
        # 原稿标题完全漏写编号：在核心标题起点插入新编号前缀，不删改任何已有 w:t。
        insert_at = len(full) - len(full.lstrip())
        cursor = 0
        inserted = False
        for node in text_nodes:
            value = node.text or ""
            if insert_at <= cursor + len(value):
                local = insert_at - cursor
                node.text = value[:local] + new_prefix + value[local:]
                node.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
                inserted = True
                break
            cursor += len(value)
        if not inserted:
            raise PatchError("heading_prefix_missing", "没有找到可写入标题编号前缀的文本节点")
        if (target.text or "").strip() != new:
            raise PatchError(
                "heading_rewrite_failed",
                "标题编号文本没有按预期写入",
                details={"current": target.text or "", "expected": new},
            )
        if _paragraph_has_active_num_pr(target):
            _disable_paragraph_auto_numbering(target)
        return
    assert old_match is not None
    actual_old_match = prefix_re.match(actual_old)
    assert actual_old_match is not None
    cut_old = leading_ws + actual_old_match.end()
    # 构造每个文本节点的切片范围 [start, end)。
    ranges: list[tuple[Any, int, int]] = []
    cursor = 0
    for node in text_nodes:
        value = node.text or ""
        ranges.append((node, cursor, cursor + len(value)))
        cursor += len(value)
    first_prefix_node: Any = None
    for node, start, end in ranges:
        value = node.text or ""
        if end <= cut_old:
            # 整个节点都在旧前缀内。
            if first_prefix_node is None:
                first_prefix_node = node
                node.text = new_prefix
            else:
                node.text = ""
            node.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
        elif start < cut_old < end:
            # 节点跨越前缀边界：保留其尾段（核心标题文字）。
            tail_in_node = value[cut_old - start :]
            if first_prefix_node is None:
                first_prefix_node = node
                node.text = new_prefix + tail_in_node
            else:
                node.text = tail_in_node
            node.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
            break
        elif start == cut_old:
            break
        else:  # pragma: no cover - 防御性
            break
    if first_prefix_node is None:
        raise PatchError("heading_prefix_missing", "没有找到可写入标题编号前缀的文本节点")
    if (target.text or "").strip() != new:
        raise PatchError(
            "heading_rewrite_failed",
            "标题编号文本没有按预期写入",
            details={"current": target.text or "", "expected": new},
        )
    if _paragraph_has_active_num_pr(target):
        _disable_paragraph_auto_numbering(target)


def _rewrite_text_preserving_runs(
    target: Any,
    old_text: str,
    new_text: str,
    *,
    error_prefix: str,
) -> None:
    """整段替换普通文本，但只改直接 run 的 w:t 节点。

    保留段落样式、run 元素、书签/域锚点/图片/OLE/公式对象；仅把新文本写入首个
    w:t，其余直接 run 的 w:t 清空。用于题注编号与正文图表引用这类短文本修订。
    """
    old = (old_text or "").strip()
    new = (new_text or "").strip()
    if not old or not new:
        raise PatchError(f"{error_prefix}_empty", "待替换文本不能为空")
    current = target.text or ""
    if current.strip() != old:
        raise PatchError(
            f"{error_prefix}_mismatch",
            "段落当前文本与预期原文不一致",
            details={"current": current, "expected": old},
        )
    if old == new:
        return
    text_nodes: list[Any] = []
    for run in target.runs:
        text_nodes.extend(run._r.iter(qn("w:t")))
    if not text_nodes:
        raise PatchError(
            f"{error_prefix}_unsupported",
            "段落没有可直接改写的 w:t 文本节点",
            details={"current": current},
        )
    text_nodes[0].text = new
    text_nodes[0].set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
    for extra in text_nodes[1:]:
        extra.text = ""
        extra.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
    if (target.text or "").strip() != new:
        raise PatchError(
            f"{error_prefix}_rewrite_failed",
            "段落文本没有按预期写入",
            details={"current": target.text or "", "expected": new},
        )


_VML_NS = "urn:schemas-microsoft-com:vml"
_WP_NS = "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"
_A_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"
_WPS_NS = "http://schemas.microsoft.com/office/word/2010/wordprocessingShape"
_VML_TEXTBOX_CONTAINER_TAGS = frozenset(
    {
        f"{{{_VML_NS}}}shape",
        f"{{{_VML_NS}}}rect",
        f"{{{_VML_NS}}}roundrect",
        f"{{{_VML_NS}}}oval",
    }
)
_CSS_LENGTH_TO_PT = {
    "pt": 1.0,
    "in": 72.0,
    "cm": 72.0 / 2.54,
    "mm": 72.0 / 25.4,
    "px": 0.75,
    "pc": 12.0,
}
_VML_WIDTH_RE = re.compile(
    r"(?i)(?P<prefix>(?:^|;)\s*width\s*:\s*)(?P<num>[0-9]*\.?[0-9]+)\s*(?P<unit>pt|in|cm|mm|px|pc)\b"
)


def _format_css_length(value: float, unit: str) -> str:
    text = f"{value:.4f}".rstrip("0").rstrip(".")
    return f"{text}{unit}"


def _text_display_units(text: str) -> float:
    """估算题注显示宽度：中日韩全角字符按 2、其余 ASCII 按 1 计。"""
    units = 0.0
    for char in text:
        if unicodedata.combining(char):
            continue
        if unicodedata.east_asian_width(char) in {"W", "F", "A"}:
            units += 2.0
        else:
            units += 1.0
    return units


def _scale_vml_width_style(style: str, factor: float) -> tuple[str, float, float] | None:
    match = _VML_WIDTH_RE.search(style)
    if match is None:
        return None
    unit = match.group("unit").lower()
    old_value = float(match.group("num"))
    scale = _CSS_LENGTH_TO_PT.get(unit)
    if scale is None:
        return None
    new_value = old_value * factor
    new_style = (
        style[: match.start("num")] + _format_css_length(new_value, unit) + style[match.end() :]
    )
    return new_style, old_value * scale, new_value * scale


def _scale_drawingml_extent(element: Any, factor: float) -> tuple[int, int] | None:
    raw_cx = element.get("cx")
    if raw_cx is None:
        return None
    try:
        old_cx = int(str(raw_cx))
    except (TypeError, ValueError):
        return None
    if old_cx <= 0:
        return None
    new_cx = max(old_cx + 1, math.ceil(old_cx * factor))
    element.set("cx", str(new_cx))
    return old_cx, new_cx


def _enable_drawingml_sp_auto_fit(wsp: Any) -> bool:
    for candidate in wsp.iter():
        if candidate.tag not in {f"{{{_WPS_NS}}}bodyPr", f"{{{_A_NS}}}bodyPr"}:
            continue
        for child in list(candidate):
            if child.tag in {
                f"{{{_A_NS}}}noAutofit",
                f"{{{_A_NS}}}normAutofit",
                f"{{{_A_NS}}}spAutoFit",
            }:
                candidate.remove(child)
        candidate.append(OxmlElement("a:spAutoFit"))
        return True
    return False


def _widen_textbox_container(box: Any, factor: float) -> dict[str, Any] | None:
    """按显示宽度增量等比加宽 w:txbxContent 所属的 VML / DrawingML 容器。"""
    update: dict[str, Any] = {}

    cursor = box.getparent()
    while cursor is not None:
        if cursor.tag in _VML_TEXTBOX_CONTAINER_TAGS:
            style = cursor.get("style")
            if isinstance(style, str) and style:
                scaled = _scale_vml_width_style(style, factor)
                if scaled is not None:
                    new_style, old_pt, new_pt = scaled
                    cursor.set("style", new_style)
                    update["vml_width_before_pt"] = round(old_pt, 3)
                    update["vml_width_after_pt"] = round(new_pt, 3)
            break
        cursor = cursor.getparent()

    cursor = box.getparent()
    while cursor is not None:
        if cursor.tag == f"{{{_WPS_NS}}}wsp":
            old_ext_cx: int | None = None
            for descendant in cursor.iter():
                if descendant.tag == f"{{{_A_NS}}}xfrm":
                    extent = descendant.find(f"{{{_A_NS}}}ext")
                    if extent is not None:
                        scaled_ext = _scale_drawingml_extent(extent, factor)
                        if scaled_ext is not None:
                            old_ext_cx, new_ext_cx = scaled_ext
                            update["drawing_ext_before_cx"] = old_ext_cx
                            update["drawing_ext_after_cx"] = new_ext_cx
                    break
            auto_fit = _enable_drawingml_sp_auto_fit(cursor)
            if auto_fit:
                update["sp_auto_fit"] = True
            # 同步外层 wp:anchor / wp:inline 的 wp:extent，保持与形状几何一致。
            anchor_cursor = cursor.getparent()
            while anchor_cursor is not None:
                if anchor_cursor.tag in {
                    f"{{{_WP_NS}}}anchor",
                    f"{{{_WP_NS}}}inline",
                }:
                    extent = anchor_cursor.find(f"{{{_WP_NS}}}extent")
                    if extent is not None:
                        try:
                            anchor_cx = int(str(extent.get("cx")))
                        except (TypeError, ValueError):
                            anchor_cx = None
                        if anchor_cx is not None and (
                            old_ext_cx is None or anchor_cx == old_ext_cx
                        ):
                            scaled_anchor = _scale_drawingml_extent(extent, factor)
                            if scaled_anchor is not None:
                                update["anchor_extent_before_cx"] = scaled_anchor[0]
                                update["anchor_extent_after_cx"] = scaled_anchor[1]
                    break
                anchor_cursor = anchor_cursor.getparent()
            break
        cursor = cursor.getparent()

    if not update:
        return None
    return update


def _has_graphic_object(paragraph: Any) -> bool:
    """段落是否含图片/图形/OLE 对象（w:drawing / w:pict / w:object）。"""
    element = getattr(paragraph, "_p", None)
    if element is None:
        return False
    return any(
        next(element.iter(qn(tag)), None) is not None for tag in ("w:drawing", "w:pict", "w:object")
    )


def _ensure_keep_with_next(paragraph: Any, enabled: bool = True) -> None:
    """设置/清除段落级 w:keepNext，确保与下一段不跨页分离。"""
    if enabled:
        paragraph.paragraph_format.keep_with_next = True
        return
    p_pr = paragraph._p.pPr
    if p_pr is None:
        return
    for node in list(p_pr.findall(qn("w:keepNext"))):
        p_pr.remove(node)


def _previous_content_paragraph(paragraphs: list[Any], index: int) -> Any | None:
    """向前找到紧邻的非空段落：有文字或含图片/图形/OLE 对象；跳过纯空段。"""
    for cursor in range(index - 1, -1, -1):
        candidate = paragraphs[cursor]
        if (candidate.text or "").strip() or _has_graphic_object(candidate):
            return candidate
    return None


def _ensure_caption_keep_next(document: Any, paragraph: Any, caption_text: str) -> None:
    """表题注自身写 keepNext；图题注让紧邻上方含图形对象的段落写 keepNext。"""
    caption = (caption_text or "").lstrip()
    if caption.startswith("表"):
        _ensure_keep_with_next(paragraph, True)
        return
    if not caption.startswith("图"):
        return
    paragraphs, _tables = _blocks(document)
    target_index: int | None = None
    for index, candidate in enumerate(paragraphs):
        if candidate._p is paragraph._p:
            target_index = index
            break
    if target_index is None:
        return
    previous = _previous_content_paragraph(paragraphs, target_index)
    if previous is not None and _has_graphic_object(previous):
        _ensure_keep_with_next(previous, True)


def _set_caption_alignment_and_indent(
    paragraph: Any,
    caption_text: str,
    rules: Mapping[str, Any] | None,
) -> None:
    """题注重写后按规则包居中（默认居中）并清除首行/左缩进及其字符单位残留。"""
    prefix = "figures" if caption_text.lstrip().startswith("图") else "tables"
    raw_alignment = _patch_rule_value(rules, f"{prefix}.caption.alignment")
    alignment_name = (
        str(raw_alignment).strip().lower()
        if isinstance(raw_alignment, str) and raw_alignment.strip()
        else "center"
    )
    if alignment_name not in _ALIGNMENTS:
        alignment_name = "center"
    paragraph_format = paragraph.paragraph_format
    paragraph_format.alignment = _ALIGNMENTS[alignment_name]
    paragraph_format.first_line_indent = Pt(0)
    paragraph_format.left_indent = Pt(0)
    p_pr = paragraph._p.get_or_add_pPr()
    ind = p_pr.find(qn("w:ind"))
    if ind is None:
        return
    for attr in (
        "w:firstLineChars",
        "w:leftChars",
        "w:rightChars",
        "w:hangingChars",
        "w:startChars",
        "w:endChars",
        "w:hanging",
    ):
        ind.attrib.pop(qn(attr), None)
    ind.set(qn("w:firstLine"), "0")
    ind.set(qn("w:left"), "0")


def _apply_heading_switch_runs(
    paragraph: Any,
    style_name: str,
    rules: Mapping[str, Any] | None,
) -> None:
    """切换到标题样式后清掉旧正文 run 直写格式，并按规则包补齐标题字重/字号/字体。"""
    match = _HEADING_STYLE_RE.match(style_name.strip())
    if match is None:
        return
    level = int(match.group(1))
    prefix = f"styles.heading_{level}."
    size_pt = _patch_rule_value(rules, prefix + "size_pt")
    font_cn = _patch_rule_value(rules, prefix + "font_cn")
    font_en = _patch_rule_value(rules, prefix + "font_en")
    bold = _patch_rule_value(rules, prefix + "bold")
    style_east = _style_rfonts_value(getattr(paragraph, "style", None), "eastAsia")
    for run_element in list(paragraph._p.iter(qn("w:r"))):
        if _run_has_embedded_object(run_element):
            continue
        r_pr = run_element.get_or_add_rPr()
        r_fonts = r_pr.find(qn("w:rFonts"))
        existing_east = (
            str(r_fonts.get(qn("w:eastAsia")))
            if r_fonts is not None and r_fonts.get(qn("w:eastAsia"))
            else None
        )
        existing_ascii = (
            str(r_fonts.get(qn("w:ascii")))
            if r_fonts is not None and r_fonts.get(qn("w:ascii"))
            else None
        )
        # 清掉旧正文的字符样式与字体/字号/加粗直写覆盖，防止盖住新标题样式。
        for tag in ("w:rStyle", "w:rFonts", "w:sz", "w:szCs", "w:b", "w:bCs"):
            for node in list(r_pr.findall(qn(tag))):
                r_pr.remove(node)
        run = Run(run_element, paragraph)
        if isinstance(size_pt, (int, float)) and not isinstance(size_pt, bool):
            run.font.size = Pt(float(size_pt))
        east_to_write: str | None = None
        if isinstance(font_cn, str) and font_cn.strip():
            east_to_write = font_cn.strip()
        elif style_east:
            east_to_write = style_east
        elif existing_east:
            east_to_write = existing_east
        if east_to_write:
            _set_east_asia(run, east_to_write)
        latin_to_write: str | None = None
        if isinstance(font_en, str) and font_en.strip():
            latin_to_write = font_en.strip()
        elif existing_ascii and not font_en:
            latin_to_write = existing_ascii
        if latin_to_write:
            _set_latin_font(run, latin_to_write)
        if isinstance(bold, (bool, int)):
            run.font.bold = bool(bold)


def _apply_one(
    document: Any,
    operation: PatchOperation,
    *,
    rules: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    parsed = parse_target(operation.target_locator)
    kind = parsed.kind
    value = operation.new_value
    extra: dict[str, Any] = {}

    if kind == "section" or operation.op in {
        "set_margins",
        "set_page_size",
        "set_section_header",
        "set_section_footer",
        "set_page_number_format",
        "set_section_start_type",
    }:
        return _apply_section_op(document, operation, parsed)

    paragraphs, tables = _blocks(document)
    table: Any = None
    if kind in {"table", "table_row", "table_cell"}:
        if parsed.index >= len(tables):
            raise PatchError("invalid_locator", f"body/tbl[{parsed.index}] 不存在")
        table = tables[parsed.index]

    target: Any = None
    paragraph_targets: list[Any] | None = None

    if operation.op == "set_paragraph_style":
        paragraph_targets = _target_paragraphs(parsed, document, paragraphs, tables)
        name = str(value)
        try:
            style = document.styles[name]
        except KeyError as exc:
            raise PatchError("unknown_style", f"样式 {name!r} 不存在") from exc
        for paragraph in paragraph_targets:
            paragraph.style = style
            _apply_heading_switch_runs(paragraph, style.name, rules)
    elif operation.op == "set_line_spacing":
        if kind not in {"paragraph", "table", "table_row", "table_cell"}:
            raise PatchError("invalid_target", "set_line_spacing 只能作用于正文段落或表格单元格")
        exact_value: float | None = None
        if isinstance(value, dict) and value.get("exact_pt") is not None:
            exact_value = float(str(value["exact_pt"]))
        degraded_reasons: dict[str, int] = {}
        for paragraph in _target_paragraphs(parsed, document, paragraphs, tables):
            if exact_value is not None:
                reason = _paragraph_line_spacing_guard_reason(paragraph, document)
                if reason is not None:
                    # 防切图：含行内公式图/OLE/正文夹带普通插图时，固定行距会削切对象，
                    # 自动降级为“最小值”（AT_LEAST）并按对象类型记录原因。
                    paragraph.paragraph_format.line_spacing = Pt(exact_value)
                    paragraph.paragraph_format.line_spacing_rule = WD_LINE_SPACING.AT_LEAST
                    degraded_reasons[reason] = degraded_reasons.get(reason, 0) + 1
                else:
                    paragraph.paragraph_format.line_spacing = Pt(exact_value)
            else:
                paragraph.paragraph_format.line_spacing = float(str(value))
        if degraded_reasons:
            degrade_reason = (
                "inline_formula_fixed_line_spacing"
                if "inline_formula_fixed_line_spacing" in degraded_reasons
                else "embedded_object_fixed_line_spacing"
            )
            extra.update(
                {
                    "degraded": True,
                    "degrade_reason": degrade_reason,
                    "line_spacing_rule": "at_least",
                    "requested_exact_pt": exact_value,
                    "degraded_paragraphs": sum(degraded_reasons.values()),
                }
            )
    elif operation.op == "set_paragraph_format":
        if kind not in {"paragraph", "table", "table_row", "table_cell"}:
            raise PatchError("invalid_target", "set_paragraph_format 只能作用于段落或单元格")
        spec: dict[str, Any] = value if isinstance(value, dict) else {}
        for target_paragraph in _target_paragraphs(parsed, document, paragraphs, tables):
            fmt = target_paragraph.paragraph_format
            if spec.get("alignment") is not None:
                name = str(spec["alignment"]).lower()
                alignment = _ALIGNMENTS.get(name)
                if alignment is None:
                    raise PatchError("invalid_value", f"不支持的对齐方式 {spec['alignment']!r}")
                fmt.alignment = alignment
            if spec.get("space_before_pt") is not None:
                fmt.space_before = Pt(float(spec["space_before_pt"]))
            if spec.get("space_after_pt") is not None:
                fmt.space_after = Pt(float(spec["space_after_pt"]))
            if spec.get("first_line_indent_pt") is not None:
                fmt.first_line_indent = Pt(float(spec["first_line_indent_pt"]))
            if spec.get("left_indent_pt") is not None:
                fmt.left_indent = Pt(float(spec["left_indent_pt"]))
            if spec.get("hanging_indent_pt") is not None:
                hanging = Pt(float(spec["hanging_indent_pt"]))
                left = fmt.left_indent or hanging
                fmt.left_indent = left
                fmt.first_line_indent = -hanging
            if spec.get("keep_with_next") is not None:
                fmt.keep_with_next = bool(spec["keep_with_next"])
    elif operation.op == "set_keep_with_next":
        if kind != "paragraph":
            raise PatchError("invalid_target", "set_keep_with_next 只能作用于正文段落")
        target = _target_paragraphs(parsed, document, paragraphs, tables)[0]
        _ensure_keep_with_next(target, bool(value))
    elif operation.op == "set_table_alignment":
        if kind != "table":
            raise PatchError("invalid_target", "set_table_alignment 只能作用于表格")
        name = str(value).lower()
        if name not in {"left", "center", "right", "justify"}:
            raise PatchError("invalid_value", f"不支持的表格对齐方式 {value!r}")
        jc = _tbl_pr(table).get_or_add_jc()
        jc.set(qn("w:val"), "both" if name == "justify" else name)
    elif operation.op == "set_table_header_repeat":
        if kind != "table":
            raise PatchError("invalid_target", "set_table_header_repeat 只能作用于表格")
        if not table.rows:
            raise PatchError("invalid_target", "空表格不能设置重复标题行")
        tr_pr = table.rows[0]._tr.get_or_add_trPr()
        header = tr_pr.find(qn("w:tblHeader"))
        if bool(value):
            if header is None:
                header = OxmlElement("w:tblHeader")
                tr_pr.append(header)
            header.set(qn("w:val"), "true")
        elif header is not None:
            tr_pr.remove(header)
    elif operation.op == "set_table_borders":
        if kind != "table":
            raise PatchError("invalid_target", "set_table_borders 只能作用于表格")
        style = str(value.get("style") if isinstance(value, dict) else value or "three_line")
        if style != "three_line":
            raise PatchError("invalid_value", f"不支持的表格边框样式 {style!r}")
        _set_three_line_borders(table)
    elif operation.op == "set_run_font":
        if kind not in {"paragraph", "table", "table_row", "table_cell"}:
            raise PatchError("invalid_target", "set_run_font 只能作用于段落或表格")
        spec = value if isinstance(value, dict) else {"size_pt": value}
        for target_paragraph in _target_paragraphs(parsed, document, paragraphs, tables):
            # 保存所有 run（含对象 run）原有 w:position 下沉偏移，改完逐一核对并恢复。
            # 必须保留 run 代理引用，不能用 id(run) 做键——lxml 代理回收后 id 会复用。
            runs = list(target_paragraph._p.iter(qn("w:r")))
            positions = [(run_el, _position_value(run_el)) for run_el in runs]
            # Paragraph.runs 不包含超链接/修订/sdt 里的嵌套 run；直接遍历 w:r。
            for run_element in runs:
                if _run_has_embedded_object(run_element):
                    # 仅修改文字 run：图片/OLE/公式 run 的字体与 w:position 严格不动。
                    continue
                run = Run(run_element, target_paragraph)
                if spec.get("size_pt") is not None:
                    run.font.size = Pt(float(spec["size_pt"]))
                if spec.get("font_cn"):
                    _set_east_asia(run, str(spec["font_cn"]))
                if spec.get("font_en"):
                    _set_latin_font(run, str(spec["font_en"]))
                if spec.get("bold") is not None:
                    run.font.bold = bool(spec["bold"])
            for run_element, original in positions:
                if original is not None and _position_value(run_element) != original:
                    _restore_run_position(run_element, original)
    elif operation.op == "rewrite_paragraph":
        if kind != "paragraph":
            raise PatchError("invalid_target", "rewrite_paragraph 只能作用于正文段落")
        target = _target_paragraphs(parsed, document, paragraphs, tables)[0]
        if not hasattr(target, "runs"):
            raise PatchError("invalid_target", "rewrite_paragraph 只能作用于正文段落")
        text = str(value)
        non_object_unsafe = (
            ("w:footnoteReference", "footnote"),
            ("w:endnoteReference", "endnote"),
            ("w:hyperlink", "hyperlink"),
            ("w:fldSimple", "field"),
            ("w:instrText", "field"),
            ("w:fldChar", "field"),
            ("w:bookmarkStart", "bookmark"),
            ("w:bookmarkEnd", "bookmark"),
            ("w:commentRangeStart", "comment"),
            ("w:commentRangeEnd", "comment"),
            ("w:commentReference", "comment"),
            ("w:txbxContent", "textbox"),
            ("w:ins", "tracked_change"),
            ("w:del", "tracked_change"),
            ("w:sdt", "sdt"),
        )
        for tag, reason in non_object_unsafe:
            if any(True for _ in target._p.iter(qn(tag))):
                raise PatchError(
                    f"unsafe_rewrite_{reason}",
                    f"段落含 {reason}，不能整段重写，需人工处理",
                    details={"locator": operation.target_locator, "reason": reason},
                )
        has_drawing = any(
            True for tag in ("w:drawing", "pic:pic", "w:pict") for _ in target._p.iter(qn(tag))
        )
        has_ole = any(True for _ in target._p.iter(qn("w:object")))
        has_formula = any(
            True for tag in ("m:oMath", "m:oMathPara") for _ in target._p.iter(qn(tag))
        )
        if has_drawing or has_ole or has_formula:
            if not (target.text or "").strip():
                reason = "drawing" if has_drawing else ("object" if has_ole else "formula")
                raise PatchError(
                    f"unsafe_rewrite_{reason}",
                    f"段落含 {reason}，不能整段重写，需人工处理",
                    details={"locator": operation.target_locator, "reason": reason},
                )
            # 混合段落：文字可改写，行内公式图/OLE/OMML 用占位符原位回填。
            _rewrite_mixed_paragraph(target, text, operation)
            return {
                "locator": operation.target_locator,
                "op": operation.op,
                "old": operation.old_value,
                "new": value,
                **extra,
            }
        # 保留第一个 run 的字符格式与段落样式，删除其余 run；这是有意的取舍：
        # 段落级润色不重建行内格式（引用上标等），避免把格式信息猜错。
        if target.runs:
            target.runs[0].text = text
            for run in target.runs[1:]:
                run._element.getparent().remove(run._element)
        else:
            target.add_run(text)
        if target.text != text:
            raise PatchError("rewrite_failed", "段落文本没有按预期写入")
    elif operation.op == "rewrite_heading_text":
        if kind != "paragraph":
            raise PatchError("invalid_target", "rewrite_heading_text 只能作用于正文段落")
        target = _target_paragraphs(parsed, document, paragraphs, tables)[0]
        if not hasattr(target, "_p"):
            raise PatchError("invalid_target", "rewrite_heading_text 只能作用于正文段落")
        _rewrite_heading_text_preserving_runs(
            target,
            str(operation.old_value or ""),
            str(value),
        )
    elif operation.op == "rewrite_caption_text":
        if kind != "paragraph":
            raise PatchError("invalid_target", "rewrite_caption_text 只能作用于正文段落")
        target = _target_paragraphs(parsed, document, paragraphs, tables)[0]
        if not hasattr(target, "_p"):
            raise PatchError("invalid_target", "rewrite_caption_text 只能作用于正文段落")
        old_caption = str(operation.old_value or "").strip()
        new_caption = str(value).strip()
        caption_prefix_re = re.compile(r"^\s*(图|表)\s*[（(]?\d+(?:\s*[-–—.]\s*\d+)?[）)]?\s*")
        bare_caption_prefix_re = re.compile(r"^\s*\d+\s*[.．]\s*\d+(?![\d.．])\s*")
        old_prefix_match = caption_prefix_re.match(old_caption)
        old_bare_match = (
            bare_caption_prefix_re.match(old_caption) if old_prefix_match is None else None
        )
        new_prefix_match = caption_prefix_re.match(new_caption)
        if (old_prefix_match is None and old_bare_match is None) or new_prefix_match is None:
            raise PatchError(
                "caption_prefix_missing",
                "题注必须以「图」或「表」编号开头（裸编号图题可补「图」前缀）",
            )
        if old_prefix_match is not None:
            old_kind = old_prefix_match.group(1)
            new_kind = new_prefix_match.group(1)
            if old_kind != new_kind:
                raise PatchError(
                    "caption_prefix_changed",
                    "题注只能修改编号与空格，不能改变图/表类型",
                )
        elif new_prefix_match.group(1) != "图":
            raise PatchError(
                "caption_prefix_changed",
                "裸编号图题只允许补「图」前缀，不能改成表题",
            )
        old_prefix_match = old_prefix_match or old_bare_match
        assert old_prefix_match is not None
        old_core = old_caption[old_prefix_match.end() :].strip()
        new_core = new_caption[new_prefix_match.end() :].strip()
        if not old_core or old_core != new_core:
            raise PatchError(
                "caption_core_changed",
                "题注只允许修改编号与编号空格，题名核心文字必须保持不变",
                details={"old_core": old_core, "new_core": new_core},
            )
        _rewrite_text_preserving_runs(
            target,
            old_caption,
            new_caption,
            error_prefix="caption_text",
        )
        _set_caption_alignment_and_indent(target, new_caption, rules)
        _ensure_caption_keep_next(document, target, new_caption)
    elif operation.op == "rewrite_reference_text":
        if kind != "paragraph":
            raise PatchError("invalid_target", "rewrite_reference_text 只能作用于正文段落")
        target = _target_paragraphs(parsed, document, paragraphs, tables)[0]
        if not hasattr(target, "_p"):
            raise PatchError("invalid_target", "rewrite_reference_text 只能作用于正文段落")
        _rewrite_text_preserving_runs(
            target,
            str(operation.old_value or ""),
            str(value),
            error_prefix="reference_text",
        )
    elif operation.op == "rewrite_textbox":
        if kind != "paragraph":
            raise PatchError("invalid_target", "rewrite_textbox 只能作用于正文段落")
        target = _target_paragraphs(parsed, document, paragraphs, tables)[0]
        if not hasattr(target, "runs"):
            raise PatchError("invalid_target", "rewrite_textbox 只能作用于正文段落")
        # 图题注可能被放进浮动文本框（w:txbxContent），它不是正文段落的一部分。
        # 这里按"旧文字"在该段落的所有文本框里定位并改写；AlternateContent 的
        # Choice/Fallback 两份副本都要改，否则 Word 可能显示没改的那份。
        old = str(operation.old_value or "").strip()
        new = str(value).strip()
        old_units = _text_display_units(old)
        new_units = _text_display_units(new)
        widen_factor = (
            max(1.2, (new_units / old_units) * 1.2)
            if old_units > 0 and new_units > old_units
            else 1.0
        )
        width_updates: list[dict[str, Any]] = []
        rewritten = 0
        for box in target._p.iter(qn("w:txbxContent")):
            for candidate in box.findall(qn("w:p")):
                nodes = list(candidate.iter(qn("w:t")))
                current = "".join(node.text or "" for node in nodes).strip()
                if current != old:
                    continue
                if nodes:
                    nodes[0].text = new
                    nodes[0].set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
                    for extra_node in nodes[1:]:
                        extra_node.text = ""  # pyright: ignore[reportAttributeAccessIssue]
                else:
                    from docx.text.paragraph import Paragraph

                    Paragraph(candidate, target._parent).add_run(new)
                if widen_factor > 1.0:
                    width_update = _widen_textbox_container(box, widen_factor)
                    if width_update:
                        width_updates.append(width_update)
                rewritten += 1
        if rewritten == 0:
            raise PatchError("textbox_caption_missing", f"文本框里找不到题注 {old!r}")
        if width_updates:
            extra["textbox_width_updates"] = width_updates
    elif operation.op == "delete_paragraph":
        if kind != "paragraph":
            raise PatchError("invalid_target", "delete_paragraph 只能作用于正文段落")
        target = _target_paragraphs(parsed, document, paragraphs, tables)[0]
        # 删除整段（含其中的图片/公式）；调用方负责按倒序给出删除操作，
        # 否则后面的 p[i] 会因序号前移而指向错误段落。
        # 先做安全判定：分节符/分页符/对象/域/书签/文本框一律不删。
        reason = _unsafe_delete_reason(target._element)
        if reason is not None:
            raise PatchError(
                f"unsafe_delete_{reason}",
                "该段落含分节符/分页符/对象/域/书签/文本框，删除会破坏版式，需人工处理",
                details={"locator": operation.target_locator, "reason": reason},
            )
        parent = target._element.getparent()
        if parent is None:
            raise PatchError("delete_failed", "段落没有父节点，无法删除")
        parent.remove(target._element)
    else:  # pragma: no cover - 构造时已校验
        raise PatchError("unsupported_operation", operation.op)

    return {
        "locator": operation.target_locator,
        "op": operation.op,
        "old": operation.old_value,
        "new": value,
        **extra,
    }


def _has_updateable_fields(document: Any) -> bool:
    import re

    pattern = re.compile(r"\b(?:TOC|REF|PAGEREF)\b", re.IGNORECASE)
    for instr in document.element.body.iter(qn("w:instrText")):
        if pattern.search(instr.text or ""):
            return True
    for simple in document.element.body.iter(qn("w:fldSimple")):
        if pattern.search(simple.get(qn("w:instr")) or ""):
            return True
    return False


_UPDATE_FIELD_DIRTY_RE = re.compile(r"^\s*(?:TOC|PAGEREF|REF)\b", re.IGNORECASE)


def _mark_refreshable_field_dirty(body: Any) -> None:
    """给正文中 TOC / PAGEREF / REF 复杂域的 begin fldChar 写入 w:dirty=true。"""
    stack: list[dict[str, Any]] = []
    fld_char_tag = qn("w:fldChar")
    instr_text_tag = qn("w:instrText")
    fld_char_type = qn("w:fldCharType")
    dirty_attr = qn("w:dirty")
    for element in body.iter():
        if element.tag == fld_char_tag:
            kind = element.get(fld_char_type)
            if kind == "begin":
                stack.append({"begin": element, "parts": [], "marked": False})
            elif kind in {"separate", "end"} and stack:
                frame = stack[-1]
                if not frame["marked"]:
                    instruction = "".join(frame["parts"]).strip()
                    if _UPDATE_FIELD_DIRTY_RE.match(instruction):
                        frame["begin"].set(dirty_attr, "true")
                        frame["marked"] = True
                if kind == "end":
                    stack.pop()
        elif element.tag == instr_text_tag and stack:
            stack[-1]["parts"].append(element.text or "")


def _enable_update_fields(document: Any) -> None:
    settings = document.settings.element
    existing = settings.find(qn("w:updateFields"))
    if existing is None:
        existing = OxmlElement("w:updateFields")
        settings.append(existing)
    existing.set(qn("w:val"), "true")
    _mark_refreshable_field_dirty(document.element.body)


def _normalize_zip(path: Path) -> None:
    """重写 zip 条目时间戳，保证同一计划产出**字节稳定**的 DOCX。

    python-docx 保存时把 zip 条目时间写成"当前时间"，会让同一份补丁产出不同哈希；
    幂等（0.4 验收）要求重复执行不产生漂移，所以这里统一成固定时间。
    """
    import zipfile

    with zipfile.ZipFile(path) as source_zip:
        items = sorted(
            (info.filename, source_zip.read(info.filename)) for info in source_zip.infolist()
        )
    tmp = path.with_name(path.name + ".normalized")
    try:
        with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_DEFLATED) as target_zip:
            for name, data in items:
                info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
                info.compress_type = zipfile.ZIP_DEFLATED
                info.external_attr = 0o600 << 16
                target_zip.writestr(info, data)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def apply_patch(
    *,
    source: Path,
    target: Path,
    operations: list[PatchOperation],
    rules: Mapping[str, Any] | None = None,
) -> PatchOutcome:
    """把 operations 应用到 source，写出 target。失败时删除 target。

    ``rules`` 可选传入当前规则包（dict[path, Rule|value]）；标题样式切换与
    字体补丁会据此补齐该级标题的字号/字体/字重。
    """
    if not operations:
        raise PatchError("empty_plan", "补丁计划为空")

    document = docx.Document(str(source))
    before_counts, before_media = _object_fingerprint(document)
    changes = []

    def run_one(operation: PatchOperation) -> dict[str, Any]:
        # rules 为空时保持旧的两参数调用签名，兼容外部对 _apply_one 的包装/测试替身。
        if rules is None:
            return _apply_one(document, operation)
        return _apply_one(document, operation, rules=rules)

    try:
        # 非删除操作先按原顺序执行；删除统一按原段落索引降序执行，
        # 避免前一处删除导致后续 locator 下标前移而误删/误改其他段落。
        deletes: list[PatchOperation] = []
        for operation in operations:
            if operation.op == "delete_paragraph":
                deletes.append(operation)
            else:
                changes.append(run_one(operation))
        unique_deletes: list[tuple[int, PatchOperation]] = []
        seen_indexes: set[int] = set()
        for operation in deletes:
            kind, index = parse_locator(operation.target_locator)
            if kind != "paragraph":
                changes.append(run_one(operation))
                continue
            if index in seen_indexes:
                continue
            seen_indexes.add(index)
            unique_deletes.append((index, operation))
        for _index, operation in sorted(unique_deletes, key=lambda item: item[0], reverse=True):
            changes.append(run_one(operation))
        _auto_keep_figure_paragraphs(document)
        # 写盘前硬校验：图片/OLE/OMML 节点数只增不减（本引擎不会新增），
        # 媒体与嵌入对象哈希必须与原件一致；否则拒绝落盘。
        after_counts, after_media = _object_fingerprint(document)
        _verify_object_integrity(before_counts, before_media, after_counts, after_media)
        if _has_updateable_fields(document):
            _enable_update_fields(document)
        document.save(str(target))
        _normalize_zip(target)
        payload = target.read_bytes()
    except PatchError:
        target.unlink(missing_ok=True)
        raise
    except Exception as exc:
        target.unlink(missing_ok=True)
        raise PatchError("patch_failed", f"写入失败：{type(exc).__name__}") from exc

    return PatchOutcome(
        sha256=hashlib.sha256(payload).hexdigest(),
        size_bytes=len(payload),
        changes=tuple(changes),
    )


__all__ = [
    "PATCHABLE_OPS",
    "InlinePlaceholder",
    "PatchError",
    "PatchOperation",
    "PatchOutcome",
    "PlaceholderExtraction",
    "apply_patch",
    "extract_inline_placeholders",
    "is_fixed_unnumbered_heading",
    "parse_locator",
    "trim_redundant_toc_gap_pages",
]
