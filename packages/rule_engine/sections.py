"""论文前置/后置文本区间：摘要、关键词、ABSTRACT、参考文献。

这些部分常常不是 Heading 样式（"摘  要"可能只是 Normal 段落），所以不能只靠
``node.level`` 找。这里用文本标记 + 下一个一级标题/下一个标记做区间切分，
只做定位，不做判断；判断仍由 ``audit_document`` 按规则执行。
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from document_ir import DocumentIR, DocumentNode, NodeKind

_ABSTRACT_ZH = re.compile(r"^摘\s*要$")
_ABSTRACT_EN = re.compile(r"^ABSTRACT$", re.IGNORECASE)
_KEYWORDS_ZH = re.compile(r"^关键词(?:\s*[：:]|\s+)")
_KEYWORDS_EN = re.compile(r"^KEY\s*WORDS(?:\s*[：:]|\s+)", re.IGNORECASE)
_REFERENCES = re.compile(r"^参\s*考\s*文\s*献$")
_BACK_MARKERS = ("致谢", "附录")


@dataclass(frozen=True, slots=True)
class BodyRegion:
    """正文区间：从第一个章节标题开始，到参考文献/致谢/附录前结束。

    正文规则（正文字号/字体/行距/首行缩进）只能作用在这个区间里：
    封面、摘要、目录、参考文献各自有独立规则，混在一起会把封面标题改成正文小四号。
    """

    start_index: int
    end_index: int
    nodes: tuple[DocumentNode, ...]


@dataclass(frozen=True, slots=True)
class TextSection:
    key: str
    marker_index: int
    marker: DocumentNode
    start_index: int
    end_index: int
    nodes: tuple[DocumentNode, ...]

    @property
    def marker_locator(self) -> str:
        return self.marker.locator.uri


def _is_paragraph(node: DocumentNode) -> bool:
    return node.kind is NodeKind.paragraph


def _marker_key(node: DocumentNode) -> str | None:
    text = (node.text or "").strip()
    if not text or not _is_paragraph(node):
        return None
    if _ABSTRACT_ZH.match(text):
        return "abstract_zh"
    if _ABSTRACT_EN.match(text):
        return "abstract_en"
    if _KEYWORDS_ZH.match(text):
        return "keywords_zh"
    if _KEYWORDS_EN.match(text):
        return "keywords_en"
    if _REFERENCES.match(text):
        return "references"
    return None


def _is_standalone_marker(text: str | None) -> bool:
    raw = (text or "").strip()
    if not raw or len(raw) > 20:
        return False
    if raw.endswith(("。", "；", "，", ",", ".", "！", "？", "?", "!", ";")):
        return False
    normalized = _normalized(raw)
    if normalized in {"摘要", "ABSTRACT", "目录", "参考文献", "致谢", "附录"}:
        return True
    return bool(re.fullmatch(r"(?:附录|参考文献|致谢)[A-Z0-9一二三四五六七八九十]+", normalized))


def _next_boundary(
    nodes: list[DocumentNode], start: int, *, markers: dict[int, str], stop_at_h1: bool
) -> int:
    for index in range(start, len(nodes)):
        node = nodes[index]
        if index in markers and index != start:
            return index
        if node.kind is NodeKind.paragraph:
            if stop_at_h1 and _is_standalone_marker(node.text):
                return index
            if stop_at_h1 and node.level == 1:
                return index
    return len(nodes)


_CHAPTER_NUMBER = re.compile(r"^(?:\d+(?:\.\d+)*|第\s*(?:\d+|[零一二三四五六七八九十百]+)\s*章)")
_FRONT_OR_BACK = ("摘要", "ABSTRACT", "目录", "参考文献", "致谢", "附录")


def _normalized(text: str | None) -> str:
    return re.sub(r"\s+", "", (text or "")).upper()


def _is_chapter_heading(node: DocumentNode) -> bool:
    if node.kind is not NodeKind.paragraph or node.level != 1:
        return False
    text = (node.text or "").strip()
    normalized = _normalized(text)
    if _is_standalone_marker(text):
        return False
    if any(normalized.startswith(item) for item in _FRONT_OR_BACK):
        return False
    return bool(_CHAPTER_NUMBER.match(text))


def locate_body_region(ir: DocumentIR) -> BodyRegion:
    """定位正文区间；找不到章节标题时返回空区间，宁可不查也不误改封面。"""
    nodes = list(ir.nodes)
    start = next((index for index, node in enumerate(nodes) if _is_chapter_heading(node)), None)
    if start is None:
        return BodyRegion(start_index=0, end_index=0, nodes=())
    end = len(nodes)
    for index in range(start + 1, len(nodes)):
        node = nodes[index]
        if node.kind is not NodeKind.paragraph:
            continue
        # 后置部分的标题不一定是 Heading 1：有的论文把“参考文献”写成正文样式。
        # 只要文本是这些标记，就结束正文区间，避免正文规则把参考文献字号改回 12 磅。
        if _is_standalone_marker(node.text):
            end = index
            break
    return BodyRegion(start_index=start, end_index=end, nodes=tuple(nodes[start:end]))


def locate_sections(ir: DocumentIR) -> dict[str, TextSection]:
    """返回能找到的文本区间；找不到的 key 不返回（不伪造空区间）。"""
    nodes = list(ir.nodes)
    markers = {
        index: key for index, node in enumerate(nodes) if (key := _marker_key(node)) is not None
    }
    result: dict[str, TextSection] = {}

    def build(
        key: str, *, stop_at_h1: bool, body_after_marker: bool, single_line: bool = False
    ) -> None:
        marker_index = next((index for index, item in markers.items() if item == key), None)
        if marker_index is None:
            return
        start = marker_index + 1 if body_after_marker else marker_index
        end = (
            start + 1
            if single_line
            else _next_boundary(nodes, start, markers=markers, stop_at_h1=stop_at_h1)
        )
        result[key] = TextSection(
            key=key,
            marker_index=marker_index,
            marker=nodes[marker_index],
            start_index=start,
            end_index=end,
            nodes=tuple(nodes[start:end]),
        )

    build("abstract_zh", stop_at_h1=True, body_after_marker=True)
    # 关键词通常只有一行：不能一路吃到下一个一级标题，否则会把英文摘要正文当成关键词。
    build("keywords_zh", stop_at_h1=True, body_after_marker=False, single_line=True)
    build("abstract_en", stop_at_h1=True, body_after_marker=True)
    build("keywords_en", stop_at_h1=True, body_after_marker=False, single_line=True)
    build("references", stop_at_h1=True, body_after_marker=True)
    return result


__all__ = ["BodyRegion", "TextSection", "locate_body_region", "locate_sections"]
