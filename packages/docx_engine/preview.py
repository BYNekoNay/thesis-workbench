"""DOCX 阅读视图：为界面「完整显示论文」提供面向阅读的块结构。

与 ``parser.py`` 的分工：

- ``parser`` 产出审计用的 ``DocumentIR``，为控制提交体积会截断长段落（``MAX_TEXT``）、
  表格只保留首行；
- 本模块产出**给人读**的块：段落全文、表格全部单元格。图片只记录包内路径
  （形如 ``media/image1.png``），由调用方按需单独取图，避免把二进制塞进 JSON。

两者都只读原稿。取图时直接读 DOCX 压缩包里的 ``word/media/...``，不需要重新解析整篇文档。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any
from zipfile import BadZipFile

import docx
from docx.opc.exceptions import PackageNotFoundError
from docx.oxml.ns import qn
from docx.table import Table
from docx.text.paragraph import Paragraph

from docx_engine.parser import (
    _cell_grid_span,
    _cell_vmerge,
    _heading_level,
    _paragraph_figure_sources,
    _table_row_elements,
    _table_rows_clean,
    _tc_text,
)

MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
# 阅读视图是给人看的，上限比审计用的 IR 宽得多，但仍要有界。
MAX_BLOCKS = 20000
MAX_CELL_TEXT = 4000

_CAPTION_FIGURE = re.compile(r"^\s*图\s*[（(]?[\d一二三四五六七八九十]")
_CAPTION_TABLE = re.compile(r"^\s*表\s*[（(]?[\d一二三四五六七八九十]")


@dataclass(frozen=True, slots=True)
class PreviewCell:
    text: str
    colspan: int = 1
    rowspan: int = 1

    def to_dict(self) -> dict[str, Any]:
        return {"text": self.text, "colspan": self.colspan, "rowspan": self.rowspan}


@dataclass(frozen=True, slots=True)
class PreviewBlock:
    """一个可渲染的阅读块。

    ``locator`` 是与 parser 同口径的原稿位置（如 ``docx:body/p[3]``），
    供前端"点击 locator 定位到预览"使用；空标题/公式占位块同样携带，
    保证审计 finding 的 locator 在预览里有落点。
    """

    kind: str  # heading / paragraph / table / figure
    text: str | None = None
    level: int | None = None
    style: str | None = None
    rows: tuple[tuple[str, ...], ...] = ()
    cells: tuple[tuple[PreviewCell, ...], ...] = ()
    image_id: str | None = None
    caption: str | None = None
    locator: str | None = None

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"kind": self.kind}
        if self.text is not None:
            payload["text"] = self.text
        if self.level is not None:
            payload["level"] = self.level
        if self.style is not None:
            payload["style"] = self.style
        if self.rows:
            payload["rows"] = [list(row) for row in self.rows]
        if self.cells:
            payload["cells"] = [[cell.to_dict() for cell in row] for row in self.cells]
        if self.image_id is not None:
            payload["image_id"] = self.image_id
        if self.caption is not None:
            payload["caption"] = self.caption
        if self.locator is not None:
            payload["locator"] = self.locator
        return payload


@dataclass(frozen=True, slots=True)
class PreviewDocument:
    filename: str
    format: str
    blocks: tuple[PreviewBlock, ...]
    stats: dict[str, int]
    warnings: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "filename": self.filename,
            "format": self.format,
            # seq 是原稿块序号，既是稳定渲染 key，也是"第几块"的定位依据。
            "blocks": [
                {"seq": index, **block.to_dict()} for index, block in enumerate(self.blocks)
            ],
            "stats": self.stats,
            "warnings": list(self.warnings),
        }


def _image_ids(paragraph: Paragraph, document: Any) -> list[str | None]:
    """段落内每张图（含无 r:embed 的 VML 占位）转成包内路径。"""
    return _paragraph_figure_sources(paragraph, document)


def _table_rows(table: Table) -> tuple[tuple[str, ...], ...]:
    return tuple(tuple(row) for row in _table_rows_clean(table))


def _table_cells(table: Table) -> tuple[tuple[PreviewCell, ...], ...]:
    """结构化单元格（colspan/rowspan）；vMerge 续格不重复输出，由起始格覆盖。"""
    row_elements = _table_row_elements(table)
    # 每行按逻辑列下标记录 (colspan, vmerge)，gridSpan 会让物理 cell 下标错位。
    row_columns: list[dict[int, tuple[int, str | None]]] = []
    parsed_rows: list[list[tuple[str, int, str | None, int]]] = []
    for tr in row_elements:
        row: list[tuple[str, int, str | None, int]] = []
        mapping: dict[int, tuple[int, str | None]] = {}
        column = 0
        for tc in tr.findall(qn("w:tc")):
            colspan = max(1, _cell_grid_span(tc))
            vmerge = _cell_vmerge(tc)
            row.append((_tc_text(tc)[:MAX_CELL_TEXT], colspan, vmerge, column))
            for offset in range(colspan):
                mapping[column + offset] = (colspan, vmerge)
            column += colspan
        parsed_rows.append(row)
        row_columns.append(mapping)

    result: list[tuple[PreviewCell, ...]] = []
    for row_index, row in enumerate(parsed_rows):
        out: list[PreviewCell] = []
        for text, colspan, vmerge, start_column in row:
            if vmerge == "continue":
                continue
            rowspan = 1
            if vmerge == "restart":
                next_index = row_index + 1
                while next_index < len(parsed_rows):
                    continuation = row_columns[next_index].get(start_column)
                    if continuation is None:
                        break
                    next_colspan, next_vmerge = continuation
                    if next_vmerge != "continue" or next_colspan != colspan:
                        break
                    rowspan += 1
                    next_index += 1
            out.append(PreviewCell(text=text, colspan=colspan, rowspan=rowspan))
        result.append(tuple(out))
    return tuple(result)


def _attach_captions(blocks: list[PreviewBlock]) -> list[PreviewBlock]:
    """就近找题注，只用于图片的替代文本，不改变原块顺序也不删任何正文。

    常规惯例是图题在下、表题在上，但原稿未必如此（题注位置本身就是被审计的项目），
    所以两个方向都试一次；找不到就留空，由界面按原样显示。
    """
    result = list(blocks)

    def _nearby(index: int, pattern: re.Pattern[str], *, prefer_next: bool) -> str | None:
        order = (index + 1, index - 1) if prefer_next else (index - 1, index + 1)
        for position in order:
            if not 0 <= position < len(result):
                continue
            neighbour = result[position]
            if neighbour.kind == "paragraph" and neighbour.text and pattern.match(neighbour.text):
                return neighbour.text
        return None

    for index, block in enumerate(result):
        if block.caption is not None:
            continue
        if block.kind == "figure":
            caption = _nearby(index, _CAPTION_FIGURE, prefer_next=True)
        elif block.kind == "table":
            caption = _nearby(index, _CAPTION_TABLE, prefer_next=False)
        else:
            continue
        if caption is not None:
            result[index] = replace(block, caption=caption)
    return result


def build_preview(path: Path, *, filename: str | None = None) -> PreviewDocument:
    """把 DOCX 读成阅读块。只读，不写任何文件。"""
    try:
        document = docx.Document(str(path))
    except PackageNotFoundError as exc:
        raise ValueError(f"不是有效的 DOCX：{filename or path.name}") from exc
    except (KeyError, ValueError, OSError, BadZipFile) as exc:
        raise ValueError(f"DOCX 解析失败（{type(exc).__name__}）：{filename or path.name}") from exc

    blocks: list[PreviewBlock] = []
    warnings: list[str] = []
    truncated = False
    # 与 parser.py 同口径的计数器：每个 w:p 无条件递增（含空段落），
    # 这样块的 locator 才能与审计/关系检出的 locator 精确对齐。
    paragraph_index = 0
    table_index = 0

    for child in document.element.body.iterchildren():
        if len(blocks) >= MAX_BLOCKS:
            truncated = True
            break
        tag = child.tag.rsplit("}", 1)[-1]
        if tag == "p":
            paragraph = Paragraph(child, document)
            text = (paragraph.text or "").strip()
            level = _heading_level(paragraph)
            style = paragraph.style.name if paragraph.style is not None else None
            locator = f"docx:body/p[{paragraph_index}]"

            if text:
                blocks.append(
                    PreviewBlock(
                        kind="heading" if level is not None else "paragraph",
                        text=text,
                        level=level,
                        style=style,
                        locator=locator,
                    )
                )
            elif level is not None:
                # 空标题占位块：Word 里真实存在的段落，也是审计发现的对象；
                # 不产块的话，空标题的 finding 在预览里就没有落点。
                blocks.append(
                    PreviewBlock(
                        kind="heading",
                        text=None,
                        level=level,
                        style=style,
                        locator=locator,
                    )
                )
            elif "<m:oMath" in paragraph._p.xml:
                # 仅含公式的空段落：给 equation locator 的"回退到所在段落"留落点。
                blocks.append(
                    PreviewBlock(kind="paragraph", text=None, style=style, locator=locator)
                )

            for figure_index, image_id in enumerate(_image_ids(paragraph, document)):
                blocks.append(
                    PreviewBlock(
                        kind="figure",
                        image_id=image_id,
                        locator=f"{locator}/figure[{figure_index}]",
                    )
                )
            paragraph_index += 1
        elif tag == "tbl":
            parsed_table = Table(child, document)
            blocks.append(
                PreviewBlock(
                    kind="table",
                    rows=_table_rows(parsed_table),
                    cells=_table_cells(parsed_table),
                    locator=f"docx:body/tbl[{table_index}]",
                )
            )
            table_index += 1

    if truncated:
        warnings.append(f"块数超过 {MAX_BLOCKS}，阅读视图已截断")
    if not blocks:
        warnings.append("正文没有可读取的块（可能是空文档，或内容都在文本框里）")

    blocks = _attach_captions(blocks)
    stats = {
        "blocks": len(blocks),
        "headings": sum(1 for block in blocks if block.kind == "heading"),
        "paragraphs": sum(1 for block in blocks if block.kind == "paragraph"),
        "tables": sum(1 for block in blocks if block.kind == "table"),
        "figures": sum(1 for block in blocks if block.kind == "figure"),
        "characters": sum(len(block.text or "") for block in blocks),
    }
    return PreviewDocument(
        filename=filename or path.name,
        format="docx",
        blocks=tuple(blocks),
        stats=stats,
        warnings=tuple(warnings),
    )


__all__ = [
    "MAX_BLOCKS",
    "MEDIA_TYPE",
    "PreviewBlock",
    "PreviewCell",
    "PreviewDocument",
    "build_preview",
]
