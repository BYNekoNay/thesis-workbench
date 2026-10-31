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

from docx_engine.parser import _heading_level

MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
# 阅读视图是给人看的，上限比审计用的 IR 宽得多，但仍要有界。
MAX_BLOCKS = 20000
MAX_CELL_TEXT = 4000

_CAPTION_FIGURE = re.compile(r"^\s*图\s*[（(]?[\d一二三四五六七八九十]")
_CAPTION_TABLE = re.compile(r"^\s*表\s*[（(]?[\d一二三四五六七八九十]")


@dataclass(frozen=True, slots=True)
class PreviewBlock:
    """一个可渲染的阅读块。"""

    kind: str  # heading / paragraph / table / figure
    text: str | None = None
    level: int | None = None
    style: str | None = None
    rows: tuple[tuple[str, ...], ...] = ()
    image_id: str | None = None
    caption: str | None = None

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
        if self.image_id is not None:
            payload["image_id"] = self.image_id
        if self.caption is not None:
            payload["caption"] = self.caption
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


def _image_ids(paragraph: Paragraph, document: Any) -> list[str]:
    """段落内每个图片的关系 id 换成包内路径（``media/image1.png``）。"""
    image_ids: list[str] = []
    for blip in paragraph._p.iter(qn("a:blip")):
        embed = blip.get(qn("r:embed"))
        if not embed:
            continue
        part = document.part.related_parts.get(embed)
        if part is None:
            continue
        name = str(part.partname)
        name = name[len("/word/") :] if name.startswith("/word/") else name.lstrip("/")
        image_ids.append(name)
    return image_ids


def _table_rows(table: Table) -> tuple[tuple[str, ...], ...]:
    rows: list[tuple[str, ...]] = []
    for row in table.rows:
        rows.append(tuple((cell.text or "").strip()[:MAX_CELL_TEXT] for cell in row.cells))
    return tuple(rows)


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
            if text:
                blocks.append(
                    PreviewBlock(
                        kind="heading" if level is not None else "paragraph",
                        text=text,
                        level=level,
                        style=style,
                    )
                )
            for image_id in _image_ids(paragraph, document):
                blocks.append(PreviewBlock(kind="figure", image_id=image_id))
        elif tag == "tbl":
            blocks.append(PreviewBlock(kind="table", rows=_table_rows(Table(child, document))))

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
    "PreviewDocument",
    "build_preview",
]
