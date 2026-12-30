"""图表/公式/题注/引用的关系图与一致性检查。

纯逻辑：消耗 DocumentIR，产出对象、题注、正文引用、参考文献标记之间的关系，
以及可定位的问题（编号重复/缺失/乱序、引用悬空、对象未被引用、公式未编号）。

**不猜测**：题注与对象配不上、公式可能是图片时，产出的问题带 ``needs_review``，
交由用户确认，绝不静默改写。
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from itertools import pairwise
from typing import Any

from document_ir import DocumentIR, NodeKind
from document_ir.layout import CROSS_PAGE_TABLE_RATIO, estimate_layout
from document_ir.references import (
    extract_reference_entries,
    has_fullwidth_reference_marker,
    has_reference_type_marker,
    is_web_reference,
    reference_has_year,
)

CAPTION_RE = re.compile(r"^\s*(图|表|式)\s*[（(]?(\d+)(?:\s*[-–—.]\s*(\d+))?[）)]?")
CHAPTER_HEADING_RE = re.compile(r"^\s*(?:第\s*)?(\d+)\s*(?:章)?\s*")
REFERENCE_MARKERS = ("[M]", "[J]", "[C]", "[D]", "[N]", "[R]", "[S]", "[P]", "[EB/OL]", "[J/OL]")
CITE_FIG_RE = re.compile(
    r"图\s*(?:(\d+)\s*[-–—.]\s*(\d+)|(\d+)(?![\dA-Za-z%％])(?!\s*(?:年|月|日|个|次)))"
)
CITE_TAB_RE = re.compile(
    r"表\s*(?:(\d+)\s*[-–—.]\s*(\d+)|(\d+)(?![\dA-Za-z%％])(?!\s*(?:年|月|日|个|次)))"
)
CITE_EQ_RE = re.compile(r"式\s*[（(](?:(\d+)\s*[-–—.]\s*(\d+)|(\d+))[）)]")
REF_MARK_RE = re.compile(
    r"(?<![A-Za-z0-9_])[\[［]([0-9０-９]+(?:\s*[-–—,，]\s*[0-9０-９]+)*)[\]］]"
)
REF_ENTRY_RE = re.compile(r"^\s*\[(\d+)\]\s*\S")

KIND_OF_PREFIX = {"图": "figure", "表": "table", "式": "equation"}
PREFIX_OF_KIND = {"figure": "图", "table": "表", "equation": "式"}
OBJECT_KIND = {"figure": NodeKind.figure, "table": NodeKind.table, "equation": NodeKind.equation}
SEVERITY_RANK = {"P0": 0, "P1": 1, "P2": 2, "P3": 3}


def is_inline_formula_figure(node: Any) -> bool:
    """行内公式图（夹在正文文字里的小图/OLE）不是插图，不参与图题注/正文引用配对。"""
    if node.kind is not NodeKind.figure:
        return False
    meta = node.meta or {}
    return bool(meta.get("inline_formula")) or meta.get("object_role") == "inline_formula"


@dataclass(frozen=True, slots=True)
class SourceObject:
    kind: str
    node_id: str
    locator: str
    number: str | None = None
    chapter: int | None = None
    seq: int | None = None
    caption_locator: str | None = None
    # 图片承载的公式：没有 OMML，内容无法机器校验，必须人工复核。
    image_formula: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "node_id": self.node_id,
            "locator": self.locator,
            "number": self.number,
            "chapter": self.chapter,
            "seq": self.seq,
            "caption_locator": self.caption_locator,
            "image_formula": self.image_formula,
        }


@dataclass(frozen=True, slots=True)
class Citation:
    kind: str
    number: str
    node_id: str
    locator: str
    text: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "number": self.number,
            "node_id": self.node_id,
            "locator": self.locator,
            "text": self.text,
        }


@dataclass(frozen=True, slots=True)
class Caption:
    """被识别出的题注段落（无论是否配对到对象）。"""

    kind: str
    number: str
    node_id: str
    locator: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "number": self.number,
            "node_id": self.node_id,
            "locator": self.locator,
        }


@dataclass(frozen=True, slots=True)
class RelationIssue:
    code: str
    severity: str
    message: str
    locator: str
    node_id: str | None = None
    details: dict[str, Any] = field(default_factory=dict)
    # 所有关系体检项均为只读告警，工具不自动改写正文文字。
    auto_fixable: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "severity": self.severity,
            "message": self.message,
            "locator": self.locator,
            "node_id": self.node_id,
            "details": self.details,
            "auto_fixable": self.auto_fixable,
        }


@dataclass(frozen=True, slots=True)
class RelationsReport:
    objects: tuple[SourceObject, ...]
    captions: tuple[Caption, ...]
    citations: tuple[Citation, ...]
    reference_markers: tuple[int, ...]
    reference_entries: tuple[int, ...]
    issues: tuple[RelationIssue, ...]
    counts: dict[str, int]
    checksum: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "counts": self.counts,
            "objects": [item.to_dict() for item in self.objects],
            "captions": [item.to_dict() for item in self.captions],
            "citations": [item.to_dict() for item in self.citations],
            "reference_markers": list(self.reference_markers),
            "reference_entries": list(self.reference_entries),
            "issues": [item.to_dict() for item in self.issues],
            "checksum": self.checksum,
        }


def parse_caption(text: str | None) -> tuple[str, str, int | None, int] | None:
    """'图 1-2 系统结构' → ('figure', '1-2', 1, 2)。

    也接受全域编号（"图 1" / "表 1"）：此时章号为 ``None``、``seq`` 是整份文档的序号。
    """
    if not text:
        return None
    match = CAPTION_RE.match(text)
    if match is None:
        return None
    prefix = match.group(1)
    first = int(match.group(2))
    second = match.group(3)
    if second is None:
        return KIND_OF_PREFIX[prefix], str(first), None, first
    return KIND_OF_PREFIX[prefix], f"{first}-{int(second)}", first, int(second)


def _nearest_object(
    ir: DocumentIR, index: int, *, claimed_ids: set[str] | None = None
) -> tuple[int, str] | None:
    for distance in (1, 2):
        for candidate_index in (index - distance, index + distance):
            if not 0 <= candidate_index < len(ir.nodes):
                continue
            node = ir.nodes[candidate_index]
            if is_inline_formula_figure(node):
                continue
            if claimed_ids and node.id in claimed_ids:
                continue
            for kind, node_kind in OBJECT_KIND.items():
                if node.kind is node_kind:
                    return candidate_index, kind
    return None


def expand_reference_markers(text: str) -> list[int]:
    """把 ``[1-3]``、``[1, 2, 5]``、``［6，7］`` 展开为具体编号列表。"""
    import unicodedata

    normalized = unicodedata.normalize("NFKC", text or "")
    numbers: list[int] = []
    for match in REF_MARK_RE.finditer(normalized):
        for part in re.split(r"[,，]", match.group(1)):
            part = part.strip()
            if not part:
                continue
            range_match = re.fullmatch(r"(\d+)\s*[-–—]\s*(\d+)", part)
            if range_match is not None:
                start, end = int(range_match.group(1)), int(range_match.group(2))
                if start <= end and end - start <= 500:
                    numbers.extend(range(start, end + 1))
                continue
            if part.isdigit():
                numbers.append(int(part))
    return numbers


def _reference_region(ir: DocumentIR) -> set[int]:
    """参考文献标题之后、下一个一级标题/致谢/附录之前的节点下标。"""
    start: int | None = None
    for index, node in enumerate(ir.nodes):
        if node.kind is not NodeKind.paragraph:
            continue
        normalized = re.sub(r"\s+", "", node.text or "")
        if normalized == "参考文献":
            start = index
            break
    if start is None:
        return set()
    region: set[int] = set()
    for index in range(start + 1, len(ir.nodes)):
        node = ir.nodes[index]
        if node.kind is NodeKind.paragraph:
            text = re.sub(r"\s+", "", node.text or "")
            if node.level is not None and node.level <= 1:
                break
            if text in {"致谢", "附录"} or re.fullmatch(r"附录[A-Z0-9一二三四五六七八九十]+", text):
                break
        region.add(index)
    return region


_BARE_CAPTION_RE = re.compile(r"^(\d+)[.．](\d+)\s*(\S.*)$")


def bare_caption(ir: DocumentIR, index: int, text: str) -> tuple[str, str, int, int] | None:
    """没有"图/表"前缀的题注（如"4.34新闻资讯"）：必须紧挨着图/表对象才算。"""
    raw = text.strip()
    if not raw or len(raw) > 40 or raw.endswith(("。", "；", "，", "：", ":", ",")):
        return None
    match = _BARE_CAPTION_RE.match(raw)
    if match is None:
        return None
    rest = match.group(3)
    if rest.startswith((".", "．", "、", ")", "）")) or rest[0].isdigit():
        # "5.2.3 酒店管理模块" 是三级标题，不是题注。
        return None
    nearest = _nearest_object(ir, index)
    if nearest is None or nearest[1] not in {"figure", "table"}:
        return None
    chapter, seq = int(match.group(1)), int(match.group(2))
    return nearest[1], f"{chapter}-{seq}", chapter, seq


def _object_at(ir: DocumentIR, objects: list[SourceObject], index: int) -> SourceObject | None:
    locator = ir.nodes[index].locator.uri
    return next((item for item in objects if item.locator == locator), None)


def build_relations(ir: DocumentIR) -> RelationsReport:
    objects: list[SourceObject] = []
    captions: dict[int, tuple[str, str, int | None, int]] = {}
    caption_items: list[Caption] = []
    citations: list[Citation] = []
    markers: list[int] = []
    cited_sequence: list[tuple[int, str, str]] = []
    entries: list[int] = []
    issues: list[RelationIssue] = []
    current_chapter: int | None = None
    numbered_captions: list[SourceObject] = []
    reference_indices = _reference_region(ir)

    for index, node in enumerate(ir.nodes):
        if node.kind is NodeKind.paragraph:
            if node.meta.get("is_toc"):
                # Word 实算刷新后的目录条目（如 "4.3.1 E-R关系图\t15"）不是正文，跳过引用扫描。
                continue
            if node.level == 1:
                chapter_match = CHAPTER_HEADING_RE.match(node.text or "")
                current_chapter = int(chapter_match.group(1)) if chapter_match is not None else None
            text = node.text or ""
            parsed = parse_caption(text) if node.meta.get("caption_candidate") else None
            if parsed is None and node.level is None:
                # 有的学校只写"4.34新闻资讯"（没有"图/表"前缀），紧挨着图/表对象。
                parsed = bare_caption(ir, index, text)
            if parsed is not None:
                # 题注自身不是"正文引用"，登记后跳过引用/标记提取
                if (
                    current_chapter is not None
                    and parsed[2] is not None
                    and parsed[2] != current_chapter
                ):
                    issues.append(
                        RelationIssue(
                            code="caption_chapter_mismatch",
                            severity="P2",
                            message=f"题注「{PREFIX_OF_KIND[parsed[0]]} {parsed[1]}」"
                            f"的章号与所在第 {current_chapter} 章不一致",
                            locator=node.locator.uri,
                            node_id=node.id,
                            details={
                                "number": parsed[1],
                                "chapter": parsed[2],
                                "actual_chapter": current_chapter,
                            },
                        )
                    )
                captions[index] = parsed
                numbered_captions.append(
                    SourceObject(
                        kind=parsed[0],
                        node_id=node.id,
                        locator=node.locator.uri,
                        number=parsed[1],
                        chapter=parsed[2],
                        seq=parsed[3],
                        caption_locator=node.locator.uri,
                    )
                )
                caption_items.append(
                    Caption(
                        kind=parsed[0],
                        number=parsed[1],
                        node_id=node.id,
                        locator=node.locator.uri,
                    )
                )
            for textbox_text in node.meta.get("textbox_captions") or []:
                # 图形文本框里的题注：不属于正文段落，但同样是题注，要被编号检查看见。
                box_parsed = parse_caption(textbox_text)
                if box_parsed is None:
                    continue
                numbered_captions.append(
                    SourceObject(
                        kind=box_parsed[0],
                        node_id=node.id,
                        locator=node.locator.uri,
                        number=box_parsed[1],
                        chapter=box_parsed[2],
                        seq=box_parsed[3],
                        caption_locator=node.locator.uri,
                    )
                )
                caption_items.append(
                    Caption(
                        kind=box_parsed[0],
                        number=box_parsed[1],
                        node_id=node.id,
                        locator=node.locator.uri,
                    )
                )
                if (
                    current_chapter is not None
                    and box_parsed[2] is not None
                    and box_parsed[2] != current_chapter
                ):
                    issues.append(
                        RelationIssue(
                            code="caption_chapter_mismatch",
                            severity="P2",
                            message=f"题注「{PREFIX_OF_KIND[box_parsed[0]]} {box_parsed[1]}」"
                            f"（图形文本框）的章号与所在第 {current_chapter} 章不一致",
                            locator=node.locator.uri,
                            node_id=node.id,
                            details={
                                "number": box_parsed[1],
                                "chapter": box_parsed[2],
                                "actual_chapter": current_chapter,
                                "textbox": True,
                            },
                        )
                    )
            if parsed is None:
                entry = REF_ENTRY_RE.match(text)
                if index not in reference_indices and entry is None:
                    for kind, pattern in (
                        ("figure", CITE_FIG_RE),
                        ("table", CITE_TAB_RE),
                        ("equation", CITE_EQ_RE),
                    ):
                        for match in pattern.finditer(text):
                            if match.group(2) is not None:
                                number = f"{int(match.group(1))}-{int(match.group(2))}"
                            else:
                                number = str(int(match.group(3)))
                            citations.append(
                                Citation(
                                    kind=kind,
                                    number=number,
                                    node_id=node.id,
                                    locator=node.locator.uri,
                                    text=match.group(0),
                                )
                            )
                if entry is not None:
                    # 参考文献条目本身不是正文引用标记，先归类再跳过
                    entries.append(int(entry.group(1)))
                    continue
                if index in reference_indices:
                    continue
                markers_here = expand_reference_markers(text)
                for marker in markers_here:
                    cited_sequence.append((marker, node.locator.uri, node.id))
                markers.extend(markers_here)

        for kind, node_kind in OBJECT_KIND.items():
            if node.kind is node_kind:
                # 行内公式图不是独立插图：不计入图表对象，不触发图题注/未引用告警。
                if is_inline_formula_figure(node):
                    break
                objects.append(SourceObject(kind=kind, node_id=node.id, locator=node.locator.uri))
                break

    # 题注与对象配对：按节点顺序找最近的图/表/公式，已归属的对象不得被后续题注抢占
    claimed_object_ids: set[str] = set()
    for index, (kind, number, chapter, seq) in captions.items():
        caption_locator = ir.nodes[index].locator.uri
        nearest = _nearest_object(ir, index, claimed_ids=claimed_object_ids)

        if nearest is not None and kind == "equation" and nearest[1] == "figure":
            # 图片公式：题注写的是"式"，对象却是图片且尚未归属图题注。
            image = _object_at(ir, objects, nearest[0])
            if image is not None:
                claimed_object_ids.add(image.node_id)
                objects = [
                    SourceObject(
                        kind="equation",
                        node_id=image.node_id,
                        locator=image.locator,
                        number=number,
                        chapter=chapter,
                        seq=seq,
                        caption_locator=caption_locator,
                        image_formula=True,
                    )
                    if item is image
                    else item
                    for item in objects
                ]
                issues.append(
                    RelationIssue(
                        code="image_equation_needs_review",
                        severity="P2",
                        message=f"式 {number} 由图片承载，没有 OMML；公式内容需人工复核",
                        locator=caption_locator,
                        node_id=ir.nodes[index].id,
                        details={"number": number, "needs_review": True},
                    )
                )
                continue

        if nearest is None or nearest[1] != kind:
            issues.append(
                RelationIssue(
                    code="caption_without_object",
                    severity="P2",
                    message=f"题注「{kind} {number}」附近没有对应对象，可能是图片公式或浮动对象",
                    locator=caption_locator,
                    node_id=ir.nodes[index].id,
                    details={"needs_review": True},
                )
            )
            continue
        target = _object_at(ir, objects, nearest[0])
        if target is None:
            continue
        claimed_object_ids.add(target.node_id)
        replacement = SourceObject(
            kind=target.kind,
            node_id=target.node_id,
            locator=target.locator,
            number=number,
            chapter=chapter,
            seq=seq,
            caption_locator=caption_locator,
        )
        objects = [replacement if item is target else item for item in objects]

    # 编号/引用判定以**题注**为准：题注没有配对到对象也要算"存在"，
    # 否则未配对的题注会把正文引用误报成悬空、把真实编号误报成断号。
    issues.extend(_numbering_issues(numbered_captions))
    known_numbers = {(item.kind, item.number) for item in numbered_captions}

    cited_numbers = {(item.kind, item.number) for item in citations}
    for item in numbered_captions:
        if (item.kind, item.number) not in cited_numbers:
            issues.append(
                RelationIssue(
                    code="unreferenced_object",
                    severity="P3",
                    message=f"{item.kind} {item.number} 没有被正文引用",
                    locator=item.locator,
                    node_id=item.node_id,
                    details={"number": item.number},
                )
            )

    equation_captions = {item.number for item in numbered_captions if item.kind == "equation"}
    for citation in citations:
        if (citation.kind, citation.number) in known_numbers:
            continue
        if citation.kind == "equation" and not equation_captions:
            # 全文一个公式题注都没有：无法核实引用是否存在，交人工判断，不判"悬空"。
            issues.append(
                RelationIssue(
                    code="equation_citation_unverified",
                    severity="P2",
                    message=(
                        f"正文引用了式 {citation.number}，但全文没有可识别的公式题注，无法核实"
                    ),
                    locator=citation.locator,
                    node_id=citation.node_id,
                    details={"number": citation.number, "needs_review": True},
                )
            )
            continue
        issues.append(
            RelationIssue(
                code="dangling_citation",
                severity="P1",
                message=f"正文引用了不存在的 {citation.kind} {citation.number}",
                locator=citation.locator,
                node_id=citation.node_id,
                details={"number": citation.number},
            )
        )

    for item in objects:
        if item.kind == "equation" and item.number is None:
            issues.append(
                RelationIssue(
                    code="unnumbered_equation",
                    severity="P3",
                    message="公式没有编号，无法与正文引用对应",
                    locator=item.locator,
                    node_id=item.node_id,
                )
            )

    section_entries, auto_numbered = _reference_section(ir)
    numbering_note = "（Word 自动编号列表）" if auto_numbered else ""
    if section_entries and not entries:
        issues.append(
            RelationIssue(
                code="references_not_numbered",
                severity="P2",
                message=(
                    f"参考文献有 {len(section_entries)} 条，但没有 [n] 字面编号"
                    f"{numbering_note}；无法按编号重排，需人工确认"
                ),
                locator=section_entries[0].locator.uri,
                node_id=section_entries[0].id,
                details={
                    "entries": len(section_entries),
                    "auto_numbered": auto_numbered,
                    "needs_review": True,
                },
            )
        )

    marker_set = set(markers)
    entry_set = set(entries)
    for marker in sorted(marker_set - entry_set):
        if not entry_set or marker <= 0:
            # 列表本身没有字面编号（自动编号）或标记明显非法：[0]/[100] 不能判成"悬空"。
            issues.append(
                RelationIssue(
                    code="reference_marker_unverified",
                    severity="P2",
                    message=(
                        f"正文标记 [{marker}] 无法核实："
                        f"{'参考文献列表没有字面编号' if not entry_set else '标记编号非法'}"
                    ),
                    locator="docx:references",
                    details={"marker": marker, "needs_review": True},
                )
            )
            continue
        issues.append(
            RelationIssue(
                code="dangling_reference_marker",
                severity="P1",
                message=f"正文引用标记 [{marker}] 在参考文献列表里不存在",
                locator="docx:references",
                details={"marker": marker},
            )
        )
    for entry in sorted(entry_set - marker_set):
        issues.append(
            RelationIssue(
                code="unreferenced_reference_entry",
                severity="P3",
                message=f"参考文献 [{entry}] 没有被正文引用",
                locator="docx:references",
                details={"entry": entry},
            )
        )

    # GB/T 7714 文献条目格式只读体检 + 正文首次引用递增核验（绝不自动改字）。
    issues.extend(_reference_format_issues(ir))
    issues.extend(_citation_order_issues(cited_sequence))

    # 版式估算：只把"可能跨页"标成 needs_review，不冒充精确分页。
    layout = estimate_layout(ir)
    cross_page = 0
    if layout.estimated:
        for item in objects:
            height = layout.height_of(item.node_id)
            if item.kind == "table" and height >= layout.usable_height_mm * CROSS_PAGE_TABLE_RATIO:
                cross_page += 1
                label = f"表 {item.number}" if item.number else "表"
                issues.append(
                    RelationIssue(
                        code="table_cross_page",
                        severity="P2",
                        message=f"{label}估算高度超过页面可用高度，可能跨页，需要人工复核",
                        locator=item.caption_locator or item.locator,
                        node_id=item.node_id,
                        details={
                            "estimated": True,
                            "needs_review": True,
                            "height_mm": round(height, 1),
                            "usable_height_mm": round(layout.usable_height_mm, 1),
                        },
                    )
                )
            if item.caption_locator:
                caption_node = next(
                    (node for node in ir.nodes if node.locator.uri == item.caption_locator),
                    None,
                )
                if caption_node is None:
                    continue
                object_page = layout.page_of(item.node_id)
                caption_page = layout.page_of(caption_node.id)
                if object_page != caption_page:
                    cross_page += 1
                    label = f"{item.kind} {item.number}" if item.number else item.kind
                    issues.append(
                        RelationIssue(
                            code="caption_cross_page",
                            severity="P2",
                            message=f"{label} 的题注与对象估算在不同页，需要人工复核",
                            locator=item.caption_locator,
                            node_id=caption_node.id,
                            details={
                                "estimated": True,
                                "needs_review": True,
                                "object_page": object_page,
                                "caption_page": caption_page,
                            },
                        )
                    )

    issues.sort(key=lambda item: (SEVERITY_RANK[item.severity], item.locator, item.code))
    counts = {
        "figures": sum(1 for item in objects if item.kind == "figure"),
        "tables": sum(1 for item in objects if item.kind == "table"),
        "equations": sum(1 for item in objects if item.kind == "equation"),
        "image_equations": sum(
            1 for item in objects if item.kind == "equation" and item.image_formula
        ),
        "captions": len(caption_items),
        "citations": len(citations),
        "reference_markers": len(marker_set),
        "reference_entries": len(entry_set),
        "cross_page_candidates": cross_page,
        "issues": len(issues),
        "needs_review": sum(1 for issue in issues if issue.details.get("needs_review")),
    }
    for severity in ("P0", "P1", "P2", "P3"):
        counts[severity] = sum(1 for issue in issues if issue.severity == severity)

    checksum = hashlib.sha256(
        json.dumps(
            [[issue.code, issue.locator, issue.details] for issue in issues],
            ensure_ascii=False,
            sort_keys=True,
        ).encode()
    ).hexdigest()

    return RelationsReport(
        objects=tuple(objects),
        captions=tuple(caption_items),
        citations=tuple(citations),
        reference_markers=tuple(sorted(marker_set)),
        reference_entries=tuple(sorted(entry_set)),
        issues=tuple(issues),
        counts=counts,
        checksum=checksum,
    )


def _reference_entry_label(number: int | None, index: int) -> str:
    return f"[{number}]" if number is not None else f"第 {index} 条"


def _reference_format_issues(ir: DocumentIR) -> list[RelationIssue]:
    """GB/T 7714 条目格式只读体检：缺类型标识、全角标识、缺出版年份。"""
    issues: list[RelationIssue] = []
    for entry in extract_reference_entries(ir):
        label = _reference_entry_label(entry.number, entry.index)
        base_details: dict[str, Any] = {
            "index": entry.index,
            "number": entry.number,
            "auto_fixable": False,
        }
        if not has_reference_type_marker(entry.text):
            issues.append(
                RelationIssue(
                    code="reference_missing_type_marker",
                    severity="P2",
                    message=(
                        f"参考文献 {label} 缺少 GB/T 7714 文献类型标识"
                        "（如 [J]/[M]/[C]/[D]/[N]/[R]/[S]/[P]/[EB/OL]）"
                    ),
                    locator=entry.locator,
                    node_id=entry.node_id,
                    details=dict(base_details),
                    auto_fixable=False,
                )
            )
        if has_fullwidth_reference_marker(entry.text):
            issues.append(
                RelationIssue(
                    code="reference_fullwidth_punctuation",
                    severity="P2",
                    message=(
                        f"参考文献 {label} 混用全角方括号或全角字母/数字标识，"
                        "建议按 GB/T 7714 改为半角写法"
                    ),
                    locator=entry.locator,
                    node_id=entry.node_id,
                    details=dict(base_details),
                    auto_fixable=False,
                )
            )
        if not is_web_reference(entry.text) and not reference_has_year(entry.text):
            issues.append(
                RelationIssue(
                    code="reference_missing_year",
                    severity="P2",
                    message=f"参考文献 {label} 缺少 4 位出版年份（19xx/20xx）",
                    locator=entry.locator,
                    node_id=entry.node_id,
                    details=dict(base_details),
                    auto_fixable=False,
                )
            )
    return issues


def _citation_order_issues(
    cited_sequence: list[tuple[int, str, str]],
) -> list[RelationIssue]:
    """正文首次引用 [n] 应按递增顺序出现；仅报告不重排正文。"""
    issues: list[RelationIssue] = []
    seen: set[int] = set()
    first_order: list[int] = []
    max_seen = 0
    for marker, locator, node_id in cited_sequence:
        if marker <= 0 or marker in seen:
            continue
        seen.add(marker)
        first_order.append(marker)
        observed = list(first_order)
        if marker < max_seen:
            issues.append(
                RelationIssue(
                    code="reference_citation_out_of_order",
                    severity="P2",
                    message=(
                        f"正文首次引用 [{marker}] 出现在 [{max_seen}] 之后，"
                        "参考文献首次引用序号未按递增顺序出现"
                    ),
                    locator=locator,
                    node_id=node_id,
                    details={
                        "marker": marker,
                        "previous_max": max_seen,
                        "first_seen_order": observed,
                        "auto_fixable": False,
                    },
                    auto_fixable=False,
                )
            )
        else:
            max_seen = marker
    return issues


def _reference_section(ir: DocumentIR) -> tuple[list[Any], bool]:
    """ "参考文献"标题之后、下一个一级标题之前的条目段落。

    只用于**识别**（这条文献列表到底有没有编号）；是否重排由修复工具决定。
    条目判定保守：必须带 ``[M]/[J]/[C]`` 等文献类型标记，避免把说明性段落算进来。
    """
    start: int | None = None
    for index, node in enumerate(ir.nodes):
        if node.kind is NodeKind.paragraph and (node.text or "").replace(" ", "") == "参考文献":
            start = index
            break
    if start is None:
        return [], False

    items: list[Any] = []
    auto_numbered = False
    for node in ir.nodes[start + 1 :]:
        if node.kind is not NodeKind.paragraph:
            continue
        text = (node.text or "").strip()
        if node.level is not None and node.level <= 1 and text:
            break
        if not text:
            continue
        if not any(marker in text for marker in REFERENCE_MARKERS):
            continue
        items.append(node)
        if node.meta.get("numbered_list"):
            auto_numbered = True
    return items, auto_numbered


def _numbering_issues(objects: list[SourceObject]) -> list[RelationIssue]:
    issues: list[RelationIssue] = []
    seen: dict[tuple[str, str], SourceObject] = {}
    by_kind_chapter: dict[tuple[str, int], list[SourceObject]] = {}
    by_kind_global: dict[str, list[SourceObject]] = {}
    for item in objects:
        key = (item.kind, item.number or "")
        if key in seen:
            issues.append(
                RelationIssue(
                    code="duplicate_number",
                    severity="P1",
                    message=f"{item.kind} 编号 {item.number} 重复",
                    locator=item.caption_locator or item.locator,
                    node_id=item.node_id,
                    details={"number": item.number, "first_seen": seen[key].locator},
                )
            )
        else:
            seen[key] = item
        if item.chapter is not None and item.seq is not None:
            by_kind_chapter.setdefault((item.kind, item.chapter), []).append(item)
        elif item.chapter is None and item.seq is not None:
            by_kind_global.setdefault(item.kind, []).append(item)

    def _sequence_issues(
        items: list[SourceObject], *, kind: str, chapter: int | None
    ) -> list[RelationIssue]:
        found: list[RelationIssue] = []
        ordered = sorted(items, key=lambda item: item.seq or 0)
        sequences = [item.seq for item in ordered if item.seq is not None]
        expected = list(range(min(sequences), max(sequences) + 1)) if sequences else []
        missing = sorted(set(expected) - set(sequences))
        if missing:
            scope = f"第 {chapter} 章" if chapter is not None else "全文"
            found.append(
                RelationIssue(
                    code="numbering_gap",
                    severity="P2",
                    message=f"{kind} {scope}编号不连续，缺 {missing}",
                    locator=ordered[-1].caption_locator or ordered[-1].locator,
                    node_id=ordered[-1].node_id,
                    details={"chapter": chapter, "missing": missing},
                )
            )
        positions = [(item.seq, item) for item in items if item.seq is not None]
        for previous, current in pairwise(positions):
            if current[0] < previous[0]:
                found.append(
                    RelationIssue(
                        code="out_of_order",
                        severity="P2",
                        message=(
                            f"{kind} 编号顺序错误：{current[1].number} 在 {previous[1].number} 之后"
                        ),
                        locator=current[1].caption_locator or current[1].locator,
                        node_id=current[1].node_id,
                        details={"number": current[1].number},
                    )
                )
        return found

    for (kind, chapter), items in sorted(by_kind_chapter.items()):
        issues.extend(_sequence_issues(items, kind=kind, chapter=chapter))
    for kind, items in sorted(by_kind_global.items()):
        issues.extend(_sequence_issues(items, kind=kind, chapter=None))
    return issues


__all__ = [
    "Caption",
    "Citation",
    "RelationIssue",
    "RelationsReport",
    "SourceObject",
    "bare_caption",
    "build_relations",
    "is_inline_formula_figure",
    "parse_caption",
]
