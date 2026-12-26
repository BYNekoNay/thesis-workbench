"""论文结构清单：封面、摘要、关键词、目录、正文、参考文献、致谢、附录。

只做“存在与位置”的登记，不做合规判断。识别用文本标记 + 一级章节标题：
学校模板里“摘  要”“目  录”常常不是 Heading 样式，不能只看 ``node.level``。
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from document_ir.models import DocumentIR, DocumentNode, NodeKind

SECTION_KEYS: tuple[str, ...] = (
    "cover",
    "abstract_zh",
    "keywords_zh",
    "abstract_en",
    "keywords_en",
    "toc",
    "body",
    "references",
    "acknowledgements",
    "appendix",
)

_MARKER_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("abstract_zh", re.compile(r"^摘\s*要$")),
    ("keywords_zh", re.compile(r"^关键词(?:\s*[：:]|\s+|$)")),
    ("abstract_en", re.compile(r"^ABSTRACT$", re.IGNORECASE)),
    ("keywords_en", re.compile(r"^KEY\s*WORDS(?:\s*[：:]|\s+|$)", re.IGNORECASE)),
    ("toc", re.compile(r"^目\s*录$")),
    ("references", re.compile(r"^参\s*考\s*文\s*献$")),
    ("acknowledgements", re.compile(r"^致\s*谢$")),
    ("appendix", re.compile(r"^附\s*录(?:\s*[A-Za-z\d一二三四五六七八九十]+)?$")),
)
_CHAPTER = re.compile(r"^(?:\d+(?:\.\d+)*|第\s*(?:\d+|[零一二三四五六七八九十百]+)\s*章)")
_FRONT_KEYS = (
    "abstract_zh",
    "keywords_zh",
    "abstract_en",
    "keywords_en",
    "toc",
    "body",
    "references",
)

# 规则里可能用中文写章节名；统一映射到内部 key。
SECTION_ALIASES: dict[str, str] = {
    "封面": "cover",
    "摘要": "abstract_zh",
    "中文摘要": "abstract_zh",
    "关键词": "keywords_zh",
    "中文关键词": "keywords_zh",
    "abstract": "abstract_en",
    "英文摘要": "abstract_en",
    "keywords": "keywords_en",
    "英文关键词": "keywords_en",
    "目录": "toc",
    "正文": "body",
    "参考文献": "references",
    "致谢": "acknowledgements",
    "附录": "appendix",
}


def section_key(value: str) -> str | None:
    """把规则里的章节名（中文或 key）转成内部 key；不认识的返回 None。"""
    raw = value.strip()
    key = raw.lower()
    if key in SECTION_KEYS:
        return key
    return SECTION_ALIASES.get(raw) or SECTION_ALIASES.get(key)


@dataclass(frozen=True, slots=True)
class SectionPresence:
    key: str
    index: int
    node_id: str
    locator: str

    def to_dict(self) -> dict[str, object]:
        return {
            "key": self.key,
            "index": self.index,
            "node_id": self.node_id,
            "locator": self.locator,
        }


def _node_marker(node: DocumentNode) -> str | None:
    text = (node.text or "").strip()
    for key, pattern in _MARKER_PATTERNS:
        if pattern.match(text):
            return key
    return None


def inspect_structure(ir: DocumentIR) -> list[SectionPresence]:
    """返回识别到的章节（每个 key 取第一次出现），按文档顺序排列。"""
    found: dict[str, SectionPresence] = {}
    first_text_index: int | None = None
    front_boundary: int | None = None

    for index, node in enumerate(ir.nodes):
        if node.kind is not NodeKind.paragraph:
            continue
        text = (node.text or "").strip()
        if not text:
            continue
        if first_text_index is None:
            first_text_index = index

        marker = _node_marker(node)
        if marker is not None:
            found.setdefault(
                marker,
                SectionPresence(key=marker, index=index, node_id=node.id, locator=node.locator.uri),
            )
            if marker in _FRONT_KEYS and front_boundary is None:
                front_boundary = index
            continue

        if node.level == 1 and _CHAPTER.match(text):
            found.setdefault(
                "body",
                SectionPresence(key="body", index=index, node_id=node.id, locator=node.locator.uri),
            )
            if front_boundary is None:
                front_boundary = index

    # 自动目录域（TOC）：没有“目 录”标题文字时也算有目录。
    if ir.source.has_toc is True and "toc" not in found:
        anchor = front_boundary if front_boundary is not None else 0
        found["toc"] = SectionPresence(key="toc", index=anchor, node_id="", locator="docx:toc")

    # 封面：第一个正文区标记之前如果还有非空段落，就认为有封面内容。
    if (
        first_text_index is not None
        and front_boundary is not None
        and first_text_index < front_boundary
        and "cover" not in found
    ):
        node = ir.nodes[first_text_index]
        found["cover"] = SectionPresence(
            key="cover", index=first_text_index, node_id=node.id, locator=node.locator.uri
        )

    return sorted(found.values(), key=lambda item: item.index)


def find_section(ir: DocumentIR, key: str) -> SectionPresence | None:
    return next((item for item in inspect_structure(ir) if item.key == key), None)


__all__ = [
    "SECTION_ALIASES",
    "SECTION_KEYS",
    "SectionPresence",
    "find_section",
    "inspect_structure",
    "section_key",
]
