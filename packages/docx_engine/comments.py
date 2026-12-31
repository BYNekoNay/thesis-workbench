"""导师 Word 批注（``word/comments.xml``）只读解析与段落定位。

定位口径与 :func:`docx_engine.parser.parse_docx` 完全一致：

- body 下的直接子 ``w:p`` 依次编号为 ``docx:body/p[N]``（0 基）；
- body 下的直接子 ``w:tbl`` 依次编号为 ``docx:body/tbl[N]``（0 基）；
- 批注区间（``w:commentRangeStart`` / ``w:commentRangeEnd``）跨 run 时逐个 ``w:t`` 拼接，
  因此跨 run 的引文不会被截断。

本模块**只读**：不改写任何 XML，不改动正文文字，不产生 Artifact。
"""

from __future__ import annotations

import zipfile
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"

DOCUMENT_PART = "word/document.xml"
COMMENTS_PART = "word/comments.xml"

_RANGE_START = "commentRangeStart"
_RANGE_END = "commentRangeEnd"
_REFERENCE = "commentReference"
_PARAGRAPH = "p"
_TABLE = "tbl"
_TEXT = "t"


class DocxCommentsError(ValueError):
    """DOCX 批注解析失败（不是合法压缩包 / XML 损坏 / 缺少 document.xml）。"""


@dataclass(frozen=True, slots=True)
class DocxComment:
    """单条导师批注及其在正文中的落点。"""

    comment_id: str
    author: str | None
    date: str | None
    comment_text: str
    quoted_text: str
    paragraph_locator: str | None
    paragraph_text: str
    in_table: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "comment_id": self.comment_id,
            "author": self.author,
            "date": self.date,
            "comment_text": self.comment_text,
            "quoted_text": self.quoted_text,
            "paragraph_locator": self.paragraph_locator,
            "paragraph_text": self.paragraph_text,
            "in_table": self.in_table,
        }


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _attr(element: ET.Element, name: str) -> str | None:
    value = element.get(f"{{{W_NS}}}{name}")
    if value is None:
        value = element.get(name)
    return value.strip() if isinstance(value, str) and value.strip() else None


def _element_text(element: ET.Element) -> str:
    return "".join(node.text or "" for node in element.iter() if _local(node.tag) == _TEXT)


def _comment_meta(root: ET.Element) -> dict[str, dict[str, Any]]:
    meta: dict[str, dict[str, Any]] = {}
    for element in root.iter():
        if _local(element.tag) != "comment":
            continue
        comment_id = _attr(element, "id")
        if comment_id is None:
            continue
        meta[comment_id] = {
            "author": _attr(element, "author"),
            "date": _attr(element, "date"),
            "text": _element_text(element).strip(),
        }
    return meta


def _scan_body(body: ET.Element | None) -> dict[str, dict[str, Any]]:
    """按文档顺序扫描批注区间，返回 ``comment_id -> 落点``（保持出现顺序）。"""

    entries: dict[str, dict[str, Any]] = {}

    def ensure(comment_id: str, locator: str | None, paragraph_text: str, in_table: bool) -> dict:
        entry = entries.get(comment_id)
        if entry is None:
            entry = {
                "quoted": [],
                "locator": locator,
                "paragraph_text": paragraph_text,
                "in_table": in_table,
                "open": False,
            }
            entries[comment_id] = entry
        return entry

    def walk(node: ET.Element, locator: str | None, in_table: bool) -> None:
        current_text = ""
        for element in node.iter():
            tag = _local(element.tag)
            if tag == _PARAGRAPH:
                current_text = _element_text(element)
                continue
            if tag == _RANGE_START:
                comment_id = _attr(element, "id")
                if comment_id is None:
                    continue
                entry = ensure(comment_id, locator, current_text, in_table)
                entry["open"] = True
                if entry.get("locator") is None and locator is not None:
                    entry["locator"] = locator
                    entry["paragraph_text"] = current_text
                    entry["in_table"] = in_table
            elif tag == _RANGE_END:
                comment_id = _attr(element, "id")
                entry = entries.get(comment_id or "")
                if entry is not None:
                    entry["open"] = False
            elif tag == _REFERENCE:
                comment_id = _attr(element, "id")
                if comment_id is not None:
                    ensure(comment_id, locator, current_text, in_table)
            elif tag == _TEXT:
                text = element.text or ""
                if not text:
                    continue
                for entry in entries.values():
                    if entry["open"]:
                        entry["quoted"].append(text)

    if body is None:
        return entries

    paragraph_index = 0
    table_index = 0
    for child in body:
        tag = _local(child.tag)
        if tag == _PARAGRAPH:
            walk(child, f"docx:body/p[{paragraph_index}]", False)
            paragraph_index += 1
        elif tag == _TABLE:
            walk(child, f"docx:body/tbl[{table_index}]", True)
            table_index += 1
        else:
            # 与 parser 保持一致：不计入编号的容器（如 w:sdt）仍要扫描，避免漏批注。
            walk(child, None, False)
    return entries


def parse_comments_bytes(data: bytes) -> list[DocxComment]:
    """解析 DOCX 字节流中的全部批注；无 ``comments.xml`` 时返回空列表。"""

    try:
        with zipfile.ZipFile(BytesIO(data)) as archive:
            names = set(archive.namelist())
            if DOCUMENT_PART not in names:
                raise DocxCommentsError("DOCX 缺少 word/document.xml，无法解析批注。")
            document_root = ET.fromstring(archive.read(DOCUMENT_PART))
            meta: dict[str, dict[str, Any]] = {}
            if COMMENTS_PART in names:
                meta = _comment_meta(ET.fromstring(archive.read(COMMENTS_PART)))
    except zipfile.BadZipFile as exc:  # pragma: no cover - 损坏包由调用方转成 4xx
        raise DocxCommentsError("不是合法的 DOCX 压缩包，无法解析批注。") from exc
    except ET.ParseError as exc:  # pragma: no cover - XML 损坏由调用方转成 4xx
        raise DocxCommentsError("DOCX 内部 XML 解析失败，无法读取批注。") from exc

    body = next(
        (element for element in document_root.iter() if _local(element.tag) == "body"), None
    )
    entries = _scan_body(body)

    comments: list[DocxComment] = []
    for comment_id, entry in entries.items():
        info = meta.get(comment_id)
        if info is None:
            continue
        comments.append(
            DocxComment(
                comment_id=comment_id,
                author=info["author"],
                date=info["date"],
                comment_text=info["text"],
                quoted_text="".join(entry["quoted"]).strip(),
                paragraph_locator=entry["locator"],
                paragraph_text=(entry["paragraph_text"] or "").strip(),
                in_table=bool(entry["in_table"]),
            )
        )
    for comment_id, info in meta.items():
        if comment_id in entries:
            continue
        comments.append(
            DocxComment(
                comment_id=comment_id,
                author=info["author"],
                date=info["date"],
                comment_text=info["text"],
                quoted_text="",
                paragraph_locator=None,
                paragraph_text="",
            )
        )
    return comments


def parse_comments_package(path: Path) -> list[DocxComment]:
    """从磁盘上的 DOCX 文件解析批注（只读）。"""

    return parse_comments_bytes(Path(path).read_bytes())


def count_comments(path: Path) -> int:
    """批注条数（解析失败时返回 0，供只读体检兜底）。"""

    try:
        return len(parse_comments_package(path))
    except (DocxCommentsError, OSError):
        return 0


__all__ = [
    "DocxComment",
    "DocxCommentsError",
    "count_comments",
    "parse_comments_bytes",
    "parse_comments_package",
]
