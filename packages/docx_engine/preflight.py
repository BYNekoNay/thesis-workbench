"""DOCX 包级交稿前只读扫描：批注、修订痕迹、目录状态与版式风险。

纯读取 ZIP 与 XML，不写回文档、不改正文文字；供导出预览与终审 Checklist、
审计报告复用。
"""

from __future__ import annotations

import io
import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from xml.etree import ElementTree

_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_M = "{http://schemas.openxmlformats.org/officeDocument/2006/math}"
_PIC = "{http://schemas.openxmlformats.org/drawingml/2006/picture}"
_V = "{urn:schemas-microsoft-com:vml}"
_TOC_RE = re.compile(r"\bTOC\b", re.IGNORECASE)
_TRUE_VALUES = {"true", "1", "on", "yes"}


class DocxPreflightError(ValueError):
    """DOCX 无法作为合法压缩包/XML 进行只读扫描。"""


@dataclass(frozen=True, slots=True)
class DocxPackageScan:
    comments_count: int = 0
    revisions_count: int = 0
    toc_status: str = "none"  # refreshed | dirty | none
    blank_page_count: int = 0
    rows_without_cant_split: int = 0
    object_counts: dict[str, int] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "comments_count": self.comments_count,
            "revisions_count": self.revisions_count,
            "toc_status": self.toc_status,
            "blank_page_count": self.blank_page_count,
            "rows_without_cant_split": self.rows_without_cant_split,
            "object_counts": dict(self.object_counts),
        }


def _bool_true(value: str | None, *, default: bool = False) -> bool:
    if value is None:
        return default
    return value.strip().lower() in _TRUE_VALUES


def _read_xml(archive: zipfile.ZipFile, name: str, *, required: bool = False) -> Any | None:
    try:
        raw = archive.read(name)
    except KeyError as exc:
        if required:
            raise DocxPreflightError(f"DOCX 缺少必要部件：{name}") from exc
        return None
    try:
        return ElementTree.fromstring(raw)
    except ElementTree.ParseError as exc:
        raise DocxPreflightError(f"DOCX 部件 XML 损坏：{name}") from exc


def _count_comments(archive: zipfile.ZipFile) -> int:
    root = _read_xml(archive, "word/comments.xml")
    if root is None:
        return 0
    count = 0
    for comment in root.iter(f"{_W}comment"):
        text = "".join(comment.itertext()).strip()
        if text:
            count += 1
    return count


def _toc_status(root: Any, settings_root: Any | None) -> str:
    has_toc = False
    dirty = False
    for simple in root.iter(f"{_W}fldSimple"):
        instruction = simple.get(f"{_W}instr") or ""
        if _TOC_RE.search(instruction):
            has_toc = True
            if _bool_true(simple.get(f"{_W}dirty")):
                dirty = True

    stack: list[dict[str, Any]] = []
    for element in root.iter():
        if element.tag == f"{_W}fldChar":
            kind = element.get(f"{_W}fldCharType") or ""
            if kind == "begin":
                stack.append(
                    {
                        "instr": [],
                        "dirty": _bool_true(element.get(f"{_W}dirty")),
                    }
                )
            elif kind == "end" and stack:
                frame = stack.pop()
                instruction = "".join(frame["instr"])
                if _TOC_RE.search(instruction):
                    has_toc = True
                    if frame["dirty"]:
                        dirty = True
        elif element.tag == f"{_W}instrText" and stack:
            stack[-1]["instr"].append(element.text or "")

    if settings_root is not None:
        update = settings_root.find(f"{_W}updateFields")
        if update is not None and _bool_true(update.get(f"{_W}val"), default=True):
            dirty = True
    if not has_toc:
        return "none"
    return "dirty" if dirty else "refreshed"


def _paragraph_is_page_break_only(paragraph: Any) -> bool:
    has_break = False
    for node in paragraph.iter():
        if node.tag == f"{_W}br" and (node.get(f"{_W}type") or "") == "page":
            has_break = True
            continue
        if node.tag == f"{_W}pageBreakBefore":
            if _bool_true(node.get(f"{_W}val"), default=True):
                has_break = True
            continue
        if node.tag in {
            f"{_W}drawing",
            f"{_W}pict",
            f"{_W}object",
            f"{_W}txbxContent",
            f"{_W}control",
            f"{_W}fldChar",
            f"{_W}instrText",
            f"{_W}bookmarkStart",
            f"{_M}oMath",
        }:
            return False
    if not has_break:
        return False
    text = "".join(node.text or "" for node in paragraph.iter(f"{_W}t")).strip()
    return not text


def _blank_page_candidates(body: Any) -> int:
    blank = 0
    previous_break_only = False
    for child in list(body):
        if child.tag != f"{_W}p":
            previous_break_only = False
            continue
        is_break_only = _paragraph_is_page_break_only(child)
        if is_break_only and previous_break_only:
            blank += 1
        previous_break_only = is_break_only
    return blank


def _rows_without_cant_split(body: Any) -> int:
    count = 0
    for row in body.iter(f"{_W}tr"):
        tr_pr = row.find(f"{_W}trPr")
        flag = tr_pr.find(f"{_W}cantSplit") if tr_pr is not None else None
        if flag is None or not _bool_true(flag.get(f"{_W}val"), default=True):
            count += 1
    return count


def _object_counts(body: Any) -> dict[str, int]:
    return {
        "images": sum(1 for _ in body.iter(f"{_PIC}pic"))
        + sum(1 for _ in body.iter(f"{_V}imagedata")),
        "omml_formulas": sum(1 for _ in body.iter(f"{_M}oMath")),
        "textboxes": sum(1 for _ in body.iter(f"{_W}txbxContent")),
        "ole_objects": sum(1 for _ in body.iter(f"{_W}object"))
        + sum(1 for _ in body.iter(f"{_W}control")),
    }


def scan_docx_bytes(data: bytes) -> DocxPackageScan:
    """只读扫描 DOCX 字节，返回批注/修订/目录/对象与版式风险计数。"""
    if not data:
        raise DocxPreflightError("DOCX 内容为空")
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            document_root = _read_xml(archive, "word/document.xml", required=True)
            assert document_root is not None
            settings_root = _read_xml(archive, "word/settings.xml")
            comments_count = _count_comments(archive)
    except zipfile.BadZipFile as exc:
        raise DocxPreflightError(f"DOCX 压缩包损坏：{exc}") from exc
    except OSError as exc:
        raise DocxPreflightError(f"DOCX 读取失败：{exc}") from exc

    body = document_root.find(f"{_W}body")
    if body is None:
        raise DocxPreflightError("DOCX 缺少 w:body")
    revisions = sum(1 for _ in body.iter(f"{_W}ins")) + sum(1 for _ in body.iter(f"{_W}del"))
    return DocxPackageScan(
        comments_count=comments_count,
        revisions_count=revisions,
        toc_status=_toc_status(document_root, settings_root),
        blank_page_count=_blank_page_candidates(body),
        rows_without_cant_split=_rows_without_cant_split(body),
        object_counts=_object_counts(body),
    )


def scan_docx_package(path: Path) -> DocxPackageScan:
    """从磁盘路径只读扫描 DOCX。"""
    try:
        data = Path(path).read_bytes()
    except OSError as exc:
        raise DocxPreflightError(f"DOCX 读取失败：{exc}") from exc
    return scan_docx_bytes(data)


__all__ = [
    "DocxPackageScan",
    "DocxPreflightError",
    "scan_docx_bytes",
    "scan_docx_package",
]
