"""参考文献条目抽取：``[n]``、Word 自动编号、无编号三种写法。

只登记“参考文献”标题之后、下一个一级标题/致谢/附录之前的段落；条目不猜内容，
只给出编号方式与文本，格式是否合规由规则引擎判断。抽取保守：

- 以 ``[1]`` / ``［１］`` 开头 → bracket；
- 段落带 Word 自动编号（``numPr``）→ auto；
- 含 ``[J]/[M]/...`` 类型标识但没有编号 → none；
- 没有编号也没有类型标识时，只有“像文献条目”的长句（≥15 字且以英文句点结尾）
  才算条目，避免把说明性段落当成文献。
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from document_ir.models import DocumentIR, DocumentNode, NodeKind

_REFERENCES = re.compile(r"^参\s*考\s*文\s*献$")
_BACK_MARKERS = ("致谢", "附录")
_BRACKET = re.compile(r"^\[\s*(\d+)\s*\]")
_TYPE_MARKER = re.compile(r"\[[A-Z]{1,4}(?:/[A-Z]{1,4})?\]")
_FULLWIDTH_MARKER = re.compile(r"[\uFF10-\uFF19\uFF21-\uFF3A\uFF3B\uFF3D\uFF41-\uFF5A]")
_YEAR = re.compile(r"(?<!\d)(?:19|20)\d{2}(?!\d)")
_CHAPTER = re.compile(r"^(?:\d+(?:\.\d+)*|第\s*(?:\d+|[零一二三四五六七八九十百]+)\s*章)")


def normalize_reference_text(text: str | None) -> str:
    """全角括号/字母/句点折成 ASCII，便于识别 ``［Ｊ］`` 这类写法。"""
    return unicodedata.normalize("NFKC", text or "").strip()


def has_reference_type_marker(text: str | None) -> bool:
    """是否包含 GB/T 7714 文献类型标识（如 ``[J]``、``[EB/OL]``）。"""
    return _TYPE_MARKER.search(normalize_reference_text(text)) is not None


def has_fullwidth_reference_marker(text: str | None) -> bool:
    """条目是否混用全角方括号或全角字母/数字标识（如 ``［１］``、``［Ｊ］``）。"""
    return _FULLWIDTH_MARKER.search(text or "") is not None


def is_web_reference(text: str | None) -> bool:
    """是否为网页/联机文献条目（``/OL`` 或 ``[EB]`` 类型）。"""
    normal = normalize_reference_text(text)
    return "/OL]" in normal.upper() or "[EB]" in normal.upper()


def reference_has_year(text: str | None) -> bool:
    return _YEAR.search(normalize_reference_text(text)) is not None


@dataclass(frozen=True, slots=True)
class ReferenceEntry:
    index: int
    node_id: str
    locator: str
    text: str
    number: int | None
    marker_type: str

    def to_dict(self) -> dict[str, object]:
        return {
            "index": self.index,
            "node_id": self.node_id,
            "locator": self.locator,
            "text": self.text,
            "number": self.number,
            "marker_type": self.marker_type,
        }


def _references_start(ir: DocumentIR) -> int | None:
    for index, node in enumerate(ir.nodes):
        if node.kind is not NodeKind.paragraph:
            continue
        if _REFERENCES.match(normalize_reference_text(node.text)):
            return index
    return None


def _references_end(ir: DocumentIR, start: int) -> int:
    for index in range(start + 1, len(ir.nodes)):
        node = ir.nodes[index]
        if node.kind is not NodeKind.paragraph:
            continue
        text = normalize_reference_text(node.text)
        if not text:
            continue
        if node.level is not None and node.level <= 1:
            return index
        if any(text.startswith(marker) for marker in _BACK_MARKERS) and len(text) <= 20:
            return index
        if _CHAPTER.match(text) and node.level is not None and node.level <= 2:
            return index
    return len(ir.nodes)


def _entry_marker(node: DocumentNode) -> tuple[int | None, str] | None:
    normal = normalize_reference_text(node.text)
    bracket = _BRACKET.match(normal)
    if bracket is not None:
        return int(bracket.group(1)), "bracket"
    if node.meta.get("numbered_list"):
        return None, "auto"
    if _TYPE_MARKER.search(normal):
        return None, "none"
    # 无编号、无类型标识：只接受“像文献条目”的长句，避免把说明段落算进来。
    if len(normal) >= 15 and normal.endswith("."):
        return None, "none"
    return None


def extract_reference_entries(ir: DocumentIR) -> list[ReferenceEntry]:
    """返回参考文献条目；没有“参考文献”标题时返回空列表。"""
    start = _references_start(ir)
    if start is None:
        return []
    entries: list[ReferenceEntry] = []
    end = _references_end(ir, start)
    for node in ir.nodes[start + 1 : end]:
        if node.kind is not NodeKind.paragraph:
            continue
        text = (node.text or "").strip()
        if not text:
            continue
        marker = _entry_marker(node)
        if marker is None:
            continue
        number, marker_type = marker
        entries.append(
            ReferenceEntry(
                index=len(entries) + 1,
                node_id=node.id,
                locator=node.locator.uri,
                text=text,
                number=number,
                marker_type=marker_type,
            )
        )
    return entries


__all__ = [
    "ReferenceEntry",
    "extract_reference_entries",
    "has_fullwidth_reference_marker",
    "has_reference_type_marker",
    "is_web_reference",
    "normalize_reference_text",
    "reference_has_year",
]
