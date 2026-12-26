"""文档中间模型（DocumentIR）。

设计约束（计划 R-006 / KTD-006）：

- 节点 ID 必须**由结构位置派生**，同一文件重复解析得到同一批 ID；
- 每个节点都带 ``SourceLocator``，报告里的每条结论都能回到源位置；
- IR 是可序列化的版本化结构（``document-ir/v1``），不依赖解析器内存对象；
- 不支持的能力用 ``warnings`` 表达，绝不静默猜测。
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

SCHEMA_VERSION = "document-ir/v2"


class NodeKind(StrEnum):
    section = "section"
    paragraph = "paragraph"
    table = "table"
    figure = "figure"
    equation = "equation"
    header = "header"
    footer = "footer"
    page = "page"
    text_block = "text_block"


class DocumentParseError(Exception):
    """解析失败：给调用方可读的 code，而不是裸的解析器异常。"""

    def __init__(self, code: str, message: str, *, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}

    def __str__(self) -> str:
        # 任务失败原因里要能同时看到稳定代码和中文解释，否则排查只能靠猜。
        return f"{self.code}: {self.message}"


def make_node_id(kind: NodeKind, locator_uri: str) -> str:
    digest = hashlib.sha1(f"{kind.value}|{locator_uri}".encode()).hexdigest()
    return f"{kind.value[:3]}-{digest[:12]}"


@dataclass(frozen=True, slots=True)
class SourceLocator:
    format: str
    path: str
    page: int | None = None

    @property
    def uri(self) -> str:
        return f"{self.format}:{self.path}"

    def to_dict(self) -> dict[str, Any]:
        return {"format": self.format, "path": self.path, "page": self.page}


@dataclass(frozen=True, slots=True)
class DocumentNode:
    id: str
    kind: NodeKind
    locator: SourceLocator
    text: str | None = None
    style: str | None = None
    level: int | None = None
    meta: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def create(
        cls,
        kind: NodeKind,
        locator: SourceLocator,
        *,
        text: str | None = None,
        style: str | None = None,
        level: int | None = None,
        meta: dict[str, Any] | None = None,
    ) -> DocumentNode:
        return cls(
            id=make_node_id(kind, locator.uri),
            kind=kind,
            locator=locator,
            text=text,
            style=style,
            level=level,
            meta=meta or {},
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind.value,
            "locator": self.locator.to_dict(),
            "text": self.text,
            "style": self.style,
            "level": self.level,
            "meta": self.meta,
        }


@dataclass(frozen=True, slots=True)
class SectionInfo:
    index: int
    locator: SourceLocator
    page_width_mm: float | None = None
    page_height_mm: float | None = None
    margins_mm: dict[str, float | None] = field(default_factory=dict)
    header_text: str | None = None
    footer_text: str | None = None
    # 分节起始方式（new_page/continuous/...）与页眉页脚距边界距离。
    start_type: str | None = None
    header_distance_mm: float | None = None
    footer_distance_mm: float | None = None
    # 页脚是否有 PAGE 域；没有页码时用户无法核对页数，通常要人工处理。
    has_page_number: bool | None = None
    # 页码格式（decimal/upperRoman/lowerRoman/...），来自 w:pgNumType/@w:fmt。
    page_number_format: str | None = None
    page_number_start: int | None = None
    different_first_page: bool = False
    even_odd_headers: bool = False
    first_page_header_text: str | None = None
    first_page_footer_text: str | None = None
    first_page_has_page_number: bool | None = None
    even_page_header_text: str | None = None
    even_page_footer_text: str | None = None
    even_page_has_page_number: bool | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "locator": self.locator.to_dict(),
            "page_width_mm": self.page_width_mm,
            "page_height_mm": self.page_height_mm,
            "margins_mm": self.margins_mm,
            "header_text": self.header_text,
            "footer_text": self.footer_text,
            "start_type": self.start_type,
            "header_distance_mm": self.header_distance_mm,
            "footer_distance_mm": self.footer_distance_mm,
            "has_page_number": self.has_page_number,
            "page_number_format": self.page_number_format,
            "page_number_start": self.page_number_start,
            "different_first_page": self.different_first_page,
            "even_odd_headers": self.even_odd_headers,
            "first_page_header_text": self.first_page_header_text,
            "first_page_footer_text": self.first_page_footer_text,
            "first_page_has_page_number": self.first_page_has_page_number,
            "even_page_header_text": self.even_page_header_text,
            "even_page_footer_text": self.even_page_footer_text,
            "even_page_has_page_number": self.even_page_has_page_number,
        }


@dataclass(frozen=True, slots=True)
class SourceInfo:
    filename: str
    sha256: str
    size_bytes: int
    media_type: str
    parser: str
    parser_version: str
    parsed_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    page_count: int | None = None
    # 文档是否包含自动目录域（TOC）。目录标题可能只是“目 录”文字，域才是可更新的目录。
    has_toc: bool | None = None

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["parsed_at"] = self.parsed_at.astimezone(UTC).isoformat().replace("+00:00", "Z")
        return data


@dataclass(frozen=True, slots=True)
class DocumentIR:
    source: SourceInfo
    sections: list[SectionInfo] = field(default_factory=list)
    nodes: list[DocumentNode] = field(default_factory=list)
    styles: list[str] = field(default_factory=list)
    # v2 新增：样式名 -> 字体/字号/行距/缩进；规则引擎据此判断"字体字号"类规则。
    styles_detail: dict[str, dict[str, Any]] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    schema_version: str = SCHEMA_VERSION

    def by_id(self, node_id: str) -> DocumentNode | None:
        for node in self.nodes:
            if node.id == node_id:
                return node
        return None

    def of_kind(self, *kinds: NodeKind) -> list[DocumentNode]:
        wanted = set(kinds)
        return [node for node in self.nodes if node.kind in wanted]

    @property
    def counts(self) -> dict[str, int]:
        counts = {kind.value: 0 for kind in NodeKind}
        for node in self.nodes:
            counts[node.kind.value] += 1
        counts["sections"] = len(self.sections)
        counts["styles"] = len(self.styles)
        counts["pages"] = self.source.page_count or 0
        return counts

    def summary(self) -> dict[str, Any]:
        return {
            "filename": self.source.filename,
            "format": self.source.parser,
            "page_count": self.source.page_count,
            "counts": self.counts,
            "warnings": list(self.warnings),
        }

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "source": self.source.to_dict(),
            "sections": [section.to_dict() for section in self.sections],
            "styles": list(self.styles),
            "styles_detail": self.styles_detail,
            "nodes": [node.to_dict() for node in self.nodes],
            "warnings": list(self.warnings),
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> DocumentIR:
        version = payload.get("schema_version")
        if version != SCHEMA_VERSION:
            raise DocumentParseError(
                "unsupported_ir_version",
                f"IR 版本 {version!r} 不受支持，期望 {SCHEMA_VERSION}",
            )
        source_raw = payload["source"]
        source = SourceInfo(
            filename=source_raw["filename"],
            sha256=source_raw["sha256"],
            size_bytes=int(source_raw["size_bytes"]),
            media_type=source_raw["media_type"],
            parser=source_raw["parser"],
            parser_version=source_raw["parser_version"],
            parsed_at=datetime.fromisoformat(str(source_raw["parsed_at"]).replace("Z", "+00:00")),
            page_count=source_raw.get("page_count"),
            has_toc=source_raw.get("has_toc"),
        )
        sections = [
            SectionInfo(
                index=int(item["index"]),
                locator=SourceLocator(**item["locator"]),
                page_width_mm=item.get("page_width_mm"),
                page_height_mm=item.get("page_height_mm"),
                margins_mm=dict(item.get("margins_mm") or {}),
                header_text=item.get("header_text"),
                footer_text=item.get("footer_text"),
                start_type=item.get("start_type"),
                header_distance_mm=item.get("header_distance_mm"),
                footer_distance_mm=item.get("footer_distance_mm"),
                has_page_number=item.get("has_page_number"),
                page_number_format=item.get("page_number_format"),
                page_number_start=item.get("page_number_start"),
                different_first_page=bool(item.get("different_first_page", False)),
                even_odd_headers=bool(item.get("even_odd_headers", False)),
                first_page_header_text=item.get("first_page_header_text"),
                first_page_footer_text=item.get("first_page_footer_text"),
                first_page_has_page_number=item.get("first_page_has_page_number"),
                even_page_header_text=item.get("even_page_header_text"),
                even_page_footer_text=item.get("even_page_footer_text"),
                even_page_has_page_number=item.get("even_page_has_page_number"),
            )
            for item in payload.get("sections", [])
        ]
        nodes = []
        for item in payload.get("nodes", []):
            locator = SourceLocator(**item["locator"])
            kind = NodeKind(item["kind"])
            expected = make_node_id(kind, locator.uri)
            if item["id"] != expected:
                raise DocumentParseError(
                    "unstable_node_id",
                    f"节点 ID 与 locator 不匹配：{item['id']} != {expected}",
                    details={"locator": locator.uri},
                )
            nodes.append(
                DocumentNode(
                    id=item["id"],
                    kind=kind,
                    locator=locator,
                    text=item.get("text"),
                    style=item.get("style"),
                    level=item.get("level"),
                    meta=dict(item.get("meta") or {}),
                )
            )
        return cls(
            source=source,
            sections=sections,
            nodes=nodes,
            styles=list(payload.get("styles", [])),
            styles_detail=dict(payload.get("styles_detail") or {}),
            warnings=list(payload.get("warnings", [])),
            schema_version=SCHEMA_VERSION,
        )


def pick_evidence(ir: DocumentIR, *, limit: int = 6) -> list[dict[str, Any]]:
    """挑几条代表性节点作为证据片段（标题 / 表格 / 图 / 公式 / 页眉页脚 / 首页）。"""
    wanted: Iterable[NodeKind] = (
        NodeKind.section,
        NodeKind.header,
        NodeKind.paragraph,
        NodeKind.table,
        NodeKind.figure,
        NodeKind.equation,
        NodeKind.page,
        NodeKind.text_block,
    )
    evidence: list[dict[str, Any]] = []
    for kind in wanted:
        for node in ir.of_kind(kind):
            if len(evidence) >= limit:
                return evidence
            evidence.append(
                {
                    "locator": node.locator.uri,
                    "quote": (node.text or "")[:120] or None,
                    "page": node.locator.page,
                    "node_id": node.id,
                }
            )
            break
    return evidence


__all__ = [
    "SCHEMA_VERSION",
    "DocumentIR",
    "DocumentNode",
    "DocumentParseError",
    "NodeKind",
    "SectionInfo",
    "SourceInfo",
    "SourceLocator",
    "make_node_id",
    "pick_evidence",
]
