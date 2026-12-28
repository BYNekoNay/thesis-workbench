"""全稿结构化重度色差 Diff 引擎（M5-B）。

输入两份 ``DocumentIR``（或两份 DOCX 字节），按段落序列稳定对齐并输出：

- 字符级 ``spans``（equal / delete / insert）；
- 排版属性变化 ``format_changes``（字体、字号、行距、对齐等）；
- 高危改动标记 ``danger_flags``（整段删除、大幅删减、内嵌对象数量变化）；
- 全稿统计与媒体完整性摘要 ``summary.media_integrity``。

纯标准库实现，不引入第三方 diff 依赖；200+ 段落文档全稿 Diff 控制在 200ms 内。
"""

from __future__ import annotations

import difflib
import hashlib
import tempfile
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from document_ir import DocumentIR, DocumentNode, NodeKind
from docx_engine import parse_docx

SpanOp = Literal["equal", "delete", "insert"]
DiffStatus = Literal["unchanged", "modified", "deleted", "inserted"]


class DiffSpan(BaseModel):
    op: SpanOp
    text: str


class ParagraphDiffItem(BaseModel):
    index: int
    status: DiffStatus
    base_paragraph_id: str | None = None
    revised_paragraph_id: str | None = None
    section_path: list[str] = Field(default_factory=list)
    heading_title: str | None = None
    base_text: str = ""
    revised_text: str = ""
    spans: list[DiffSpan] = Field(default_factory=list)
    format_changes: list[str] = Field(default_factory=list)
    danger_flags: list[str] = Field(default_factory=list)


class MediaIntegrity(BaseModel):
    base_inline_formulas: int = 0
    revised_inline_formulas: int = 0
    base_figures: int = 0
    revised_figures: int = 0
    base_ole_objects: int = 0
    revised_ole_objects: int = 0
    base_omml_formulas: int = 0
    revised_omml_formulas: int = 0
    lost_objects_count: int = 0
    intact: bool = True


class DiffSummary(BaseModel):
    total_paragraphs: int = 0
    unchanged_count: int = 0
    modified_count: int = 0
    deleted_count: int = 0
    inserted_count: int = 0
    format_only_count: int = 0
    total_deleted_chars: int = 0
    total_inserted_chars: int = 0
    danger_count: int = 0
    media_integrity: MediaIntegrity = Field(default_factory=MediaIntegrity)


class DocumentTextDiff(BaseModel):
    summary: DiffSummary
    paragraphs: list[ParagraphDiffItem] = Field(default_factory=list)
    base_sha256: str | None = None
    revised_sha256: str | None = None


# ------------------------------------------------------------------ 段落抽取


def _paragraph_nodes(ir: DocumentIR) -> list[DocumentNode]:
    return [node for node in ir.nodes if node.kind == NodeKind.paragraph]


def _section_paths(paragraphs: list[DocumentNode]) -> list[tuple[list[str], str | None]]:
    stack: list[tuple[int, str]] = []
    result: list[tuple[list[str], str | None]] = []
    for node in paragraphs:
        level = node.level
        title = (node.text or "").strip()
        if level is not None and 1 <= level <= 3 and title:
            stack = [(lvl, text) for lvl, text in stack if lvl < level]
            stack.append((level, title))
        result.append(([text for _, text in stack], stack[-1][1] if stack else None))
    return result


def _paragraph_object_count(node: DocumentNode | None) -> int:
    if node is None:
        return 0
    meta = node.meta or {}
    images = meta.get("image_objects") or []
    equations = meta.get("equations") or 0
    try:
        eq_count = int(equations)
    except (TypeError, ValueError):
        eq_count = 0
    return len(images) + max(0, eq_count)


def _alignment_name(value: Any) -> str:
    raw = str(value or "").strip().lower()
    return {
        "both": "justify",
        "justify": "justify",
        "distribute": "justify",
        "left": "left",
        "start": "left",
        "center": "center",
        "right": "right",
        "end": "right",
    }.get(raw, raw or "default")


def _line_spacing_label(typo: dict[str, Any]) -> str | None:
    rule = str(typo.get("line_spacing_rule") or "").lower()
    pt = typo.get("line_spacing_pt")
    multiple = typo.get("line_spacing")
    if rule == "exactly" and pt is not None:
        return f"EXACTLY {float(pt):g}pt"
    if rule == "at_least" and pt is not None:
        return f"AT_LEAST {float(pt):g}pt"
    if multiple is not None:
        return f"MULTIPLE {float(multiple):g}"
    if pt is not None:
        return f"{float(pt):g}pt"
    return None


def _font_label(typo: dict[str, Any]) -> str:
    fonts_cn = [str(item) for item in typo.get("fonts_cn") or [] if item]
    fonts_latin = [str(item) for item in typo.get("fonts_latin") or [] if item]
    if fonts_cn:
        return "/".join(fonts_cn)
    if fonts_latin:
        return "/".join(fonts_latin)
    return "未设置"


def _latin_font_label(typo: dict[str, Any]) -> str:
    fonts_latin = [str(item) for item in typo.get("fonts_latin") or [] if item]
    return "/".join(fonts_latin) if fonts_latin else "未设置"


def _size_label(typo: dict[str, Any]) -> str:
    sizes = [float(item) for item in typo.get("sizes_pt") or []]
    if not sizes:
        return "未设置"
    return "/".join(f"{value:g}pt" for value in sorted(set(sizes)))


def _format_changes(base: DocumentNode, revised: DocumentNode) -> list[str]:
    base_typo = dict((base.meta or {}).get("typography") or {})
    rev_typo = dict((revised.meta or {}).get("typography") or {})
    changes: list[str] = []

    if base.style != revised.style:
        changes.append(f"style: {base.style or '未设置'}→{revised.style or '未设置'}")
    if base.level != revised.level:
        changes.append(f"heading_level: {base.level or 0}→{revised.level or 0}")

    before_font = _font_label(base_typo)
    after_font = _font_label(rev_typo)
    if before_font != after_font:
        changes.append(f"font: {before_font}→{after_font}")

    before_latin = _latin_font_label(base_typo)
    after_latin = _latin_font_label(rev_typo)
    if before_latin != after_latin:
        changes.append(f"font_latin: {before_latin}→{after_latin}")

    before_size = _size_label(base_typo)
    after_size = _size_label(rev_typo)
    if before_size != after_size:
        changes.append(f"font_size: {before_size}→{after_size}")

    before_spacing = _line_spacing_label(base_typo)
    after_spacing = _line_spacing_label(rev_typo)
    if before_spacing != after_spacing:
        changes.append(f"line_spacing: {before_spacing or '未设置'}→{after_spacing or '未设置'}")

    before_align = _alignment_name(base_typo.get("alignment"))
    after_align = _alignment_name(rev_typo.get("alignment"))
    if before_align != after_align:
        changes.append(f"alignment: {before_align}→{after_align}")

    for key, label in (
        ("first_line_indent_pt", "first_line_indent"),
        ("space_before_pt", "space_before"),
        ("space_after_pt", "space_after"),
    ):
        before_val = base_typo.get(key)
        after_val = rev_typo.get(key)
        if before_val != after_val:
            fmt_val = lambda value: "未设置" if value is None else f"{float(value):g}pt"  # noqa: E731
            changes.append(f"{label}: {fmt_val(before_val)}→{fmt_val(after_val)}")

    before_bold = bool(base_typo.get("bold_any"))
    after_bold = bool(rev_typo.get("bold_any"))
    if before_bold != after_bold:
        changes.append(f"bold: {str(before_bold).lower()}→{str(after_bold).lower()}")

    before_keep = bool(base_typo.get("keep_with_next"))
    after_keep = bool(rev_typo.get("keep_with_next"))
    if before_keep != after_keep:
        changes.append(f"keep_with_next: {str(before_keep).lower()}→{str(after_keep).lower()}")
    return changes


# ------------------------------------------------------------------ 字符级 diff


def _character_spans(base_text: str, revised_text: str) -> list[DiffSpan]:
    if base_text == revised_text:
        return [DiffSpan(op="equal", text=base_text)] if base_text else []
    matcher = difflib.SequenceMatcher(None, base_text, revised_text, autojunk=False)
    spans: list[DiffSpan] = []
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            _append_span(spans, "equal", base_text[i1:i2])
        elif tag == "delete":
            _append_span(spans, "delete", base_text[i1:i2])
        elif tag == "insert":
            _append_span(spans, "insert", revised_text[j1:j2])
        else:  # replace
            _append_span(spans, "delete", base_text[i1:i2])
            _append_span(spans, "insert", revised_text[j1:j2])
    return spans


def character_spans(base_text: str, revised_text: str) -> list[DiffSpan]:
    """公开的字符级 diff 入口（M6-B：段落 AI 辅助红绿色差确认复用）。"""
    return _character_spans(base_text, revised_text)


def _append_span(spans: list[DiffSpan], op: SpanOp, text: str) -> None:
    if not text:
        return
    if spans and spans[-1].op == op:
        spans[-1] = DiffSpan(op=op, text=spans[-1].text + text)
    else:
        spans.append(DiffSpan(op=op, text=text))


# ------------------------------------------------------------------ 媒体完整性


def _media_counts(ir: DocumentIR) -> dict[str, int]:
    inline_formulas = 0
    figures = 0
    ole_objects = 0
    omml_formulas = 0
    for node in ir.nodes:
        if node.kind == NodeKind.figure:
            meta = node.meta or {}
            role = str(meta.get("object_role") or "figure")
            kind = str(meta.get("kind") or "")
            if role == "inline_formula":
                inline_formulas += 1
            elif role == "figure":
                figures += 1
            if kind == "ole":
                ole_objects += 1
        elif node.kind == NodeKind.equation and (node.meta or {}).get("omml"):
            omml_formulas += 1
    return {
        "inline_formulas": inline_formulas,
        "figures": figures,
        "ole_objects": ole_objects,
        "omml_formulas": omml_formulas,
    }


def _media_integrity(base_ir: DocumentIR, revised_ir: DocumentIR) -> MediaIntegrity:
    before = _media_counts(base_ir)
    after = _media_counts(revised_ir)
    lost = sum(max(0, before[key] - after[key]) for key in before)
    return MediaIntegrity(
        base_inline_formulas=before["inline_formulas"],
        revised_inline_formulas=after["inline_formulas"],
        base_figures=before["figures"],
        revised_figures=after["figures"],
        base_ole_objects=before["ole_objects"],
        revised_ole_objects=after["ole_objects"],
        base_omml_formulas=before["omml_formulas"],
        revised_omml_formulas=after["omml_formulas"],
        lost_objects_count=lost,
        intact=lost == 0,
    )


# ------------------------------------------------------------------ 主引擎


def _make_item(
    *,
    index: int,
    status: DiffStatus,
    base_node: DocumentNode | None,
    revised_node: DocumentNode | None,
    section_path: list[str],
    heading_title: str | None,
) -> ParagraphDiffItem:
    base_text = (base_node.text or "") if base_node is not None else ""
    revised_text = (revised_node.text or "") if revised_node is not None else ""
    format_changes = (
        _format_changes(base_node, revised_node)
        if base_node is not None and revised_node is not None
        else []
    )
    if status == "deleted":
        spans = [DiffSpan(op="delete", text=base_text)] if base_text else []
    elif status == "inserted":
        spans = [DiffSpan(op="insert", text=revised_text)] if revised_text else []
    elif base_text == revised_text:
        spans = [DiffSpan(op="equal", text=base_text)] if base_text else []
    else:
        spans = _character_spans(base_text, revised_text)

    danger_flags: list[str] = []
    deleted_chars = sum(len(span.text) for span in spans if span.op == "delete")
    if status == "deleted" and base_text.strip():
        danger_flags.append("whole_paragraph_deleted")
    if base_text and deleted_chars >= 15 and deleted_chars / len(base_text) >= 0.3:
        danger_flags.append("large_deletion")
    if _paragraph_object_count(base_node) != _paragraph_object_count(revised_node):
        danger_flags.append("object_count_changed")

    return ParagraphDiffItem(
        index=index,
        status=status,
        base_paragraph_id=base_node.id if base_node is not None else None,
        revised_paragraph_id=revised_node.id if revised_node is not None else None,
        section_path=section_path,
        heading_title=heading_title,
        base_text=base_text,
        revised_text=revised_text,
        spans=spans,
        format_changes=format_changes,
        danger_flags=danger_flags,
    )


def diff_document_ir(
    base_ir: DocumentIR,
    revised_ir: DocumentIR,
    *,
    base_sha256: str | None = None,
    revised_sha256: str | None = None,
) -> DocumentTextDiff:
    """对两份 DocumentIR 做段落对齐 + 字符级差异 + 格式/危险标记分析。"""

    base_paragraphs = _paragraph_nodes(base_ir)
    revised_paragraphs = _paragraph_nodes(revised_ir)
    base_sections = _section_paths(base_paragraphs)
    rev_sections = _section_paths(revised_paragraphs)
    base_texts = [node.text or "" for node in base_paragraphs]
    rev_texts = [node.text or "" for node in revised_paragraphs]

    matcher = difflib.SequenceMatcher(None, base_texts, rev_texts, autojunk=False)
    items: list[ParagraphDiffItem] = []
    display_index = 0
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            for offset in range(i2 - i1):
                bi = i1 + offset
                rj = j1 + offset
                changes = _format_changes(base_paragraphs[bi], revised_paragraphs[rj])
                item = _make_item(
                    index=display_index,
                    status="unchanged",
                    base_node=base_paragraphs[bi],
                    revised_node=revised_paragraphs[rj],
                    section_path=base_sections[bi][0],
                    heading_title=base_sections[bi][1],
                )
                if changes or item.format_changes or item.danger_flags:
                    item.status = "modified"
                items.append(item)
                display_index += 1
        elif tag == "delete":
            for bi in range(i1, i2):
                items.append(
                    _make_item(
                        index=display_index,
                        status="deleted",
                        base_node=base_paragraphs[bi],
                        revised_node=None,
                        section_path=base_sections[bi][0],
                        heading_title=base_sections[bi][1],
                    )
                )
                display_index += 1
        elif tag == "insert":
            for rj in range(j1, j2):
                items.append(
                    _make_item(
                        index=display_index,
                        status="inserted",
                        base_node=None,
                        revised_node=revised_paragraphs[rj],
                        section_path=rev_sections[rj][0],
                        heading_title=rev_sections[rj][1],
                    )
                )
                display_index += 1
        else:  # replace：成对标记 modified，多余部分 deleted / inserted
            base_count = i2 - i1
            rev_count = j2 - j1
            paired = min(base_count, rev_count)
            for offset in range(paired):
                bi = i1 + offset
                rj = j1 + offset
                items.append(
                    _make_item(
                        index=display_index,
                        status="modified",
                        base_node=base_paragraphs[bi],
                        revised_node=revised_paragraphs[rj],
                        section_path=base_sections[bi][0],
                        heading_title=base_sections[bi][1],
                    )
                )
                display_index += 1
            for bi in range(i1 + paired, i2):
                items.append(
                    _make_item(
                        index=display_index,
                        status="deleted",
                        base_node=base_paragraphs[bi],
                        revised_node=None,
                        section_path=base_sections[bi][0],
                        heading_title=base_sections[bi][1],
                    )
                )
                display_index += 1
            for rj in range(j1 + paired, j2):
                items.append(
                    _make_item(
                        index=display_index,
                        status="inserted",
                        base_node=None,
                        revised_node=revised_paragraphs[rj],
                        section_path=rev_sections[rj][0],
                        heading_title=rev_sections[rj][1],
                    )
                )
                display_index += 1

    summary = DiffSummary(
        total_paragraphs=len(items),
        unchanged_count=sum(1 for item in items if item.status == "unchanged"),
        modified_count=sum(1 for item in items if item.status == "modified"),
        deleted_count=sum(1 for item in items if item.status == "deleted"),
        inserted_count=sum(1 for item in items if item.status == "inserted"),
        format_only_count=sum(
            1
            for item in items
            if item.status == "modified"
            and item.base_text == item.revised_text
            and bool(item.format_changes)
        ),
        total_deleted_chars=sum(
            len(span.text) for item in items for span in item.spans if span.op == "delete"
        ),
        total_inserted_chars=sum(
            len(span.text) for item in items for span in item.spans if span.op == "insert"
        ),
        danger_count=sum(1 for item in items if item.danger_flags),
        media_integrity=_media_integrity(base_ir, revised_ir),
    )
    return DocumentTextDiff(
        summary=summary,
        paragraphs=items,
        base_sha256=base_sha256,
        revised_sha256=revised_sha256,
    )


def _parse_bytes(data: bytes, filename: str) -> DocumentIR:
    sha256 = hashlib.sha256(data).hexdigest()
    with tempfile.TemporaryDirectory(prefix="tsw-text-diff-") as tmp:
        path = Path(tmp) / "doc.docx"
        path.write_bytes(data)
        return parse_docx(path, filename=filename, sha256=sha256, size_bytes=len(data))


def diff_docx_bytes(
    base_bytes: bytes,
    revised_bytes: bytes,
    *,
    base_filename: str = "base.docx",
    revised_filename: str = "revised.docx",
    base_ir: DocumentIR | None = None,
    revised_ir: DocumentIR | None = None,
) -> DocumentTextDiff:
    """对两份 DOCX 字节做全稿差异对比；可复用已有 IR 避免重复解析。"""

    base_sha = hashlib.sha256(base_bytes).hexdigest()
    revised_sha = hashlib.sha256(revised_bytes).hexdigest()
    left = base_ir or _parse_bytes(base_bytes, base_filename)
    right = revised_ir or _parse_bytes(revised_bytes, revised_filename)
    return diff_document_ir(left, right, base_sha256=base_sha, revised_sha256=revised_sha)


__all__ = [
    "DiffSpan",
    "DiffSummary",
    "DocumentTextDiff",
    "MediaIntegrity",
    "ParagraphDiffItem",
    "character_spans",
    "diff_document_ir",
    "diff_docx_bytes",
]
