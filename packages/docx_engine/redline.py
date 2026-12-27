"""Word 原生修订对比稿（Track Changes）生成器。

输入 ``base_docx`` 与 ``revised_docx``，以修订稿为底稿：

- 文本变化的普通段落使用字符级 diff 生成标准 OOXML ``<w:del>`` /
  ``<w:ins>``（带 ``w:author`` 与 ISO ``w:date``）；
- 含图片（``w:drawing``/``w:pict``）、公式（``m:oMath``）、超链接/域等复杂节点的
  段落不做破坏性重写，只在修订摘要中提示人工核对；
- 版式/字体/行距/缩进变化在段落末尾追加修订说明，表格与纸张/页边距/页码等
  节级变化汇总到文末的修订摘要页（同样以修订插入形式呈现，可在 Word 中接受/拒绝）。

输出文件可被 ``python-docx`` 与 ``lxml`` 无错重新打开。
"""

from __future__ import annotations

import copy
import difflib
import re
import zipfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn

DEFAULT_AUTHOR = "thesis-workbench"
_XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"

_COMPLEX_TAGS = tuple(
    qn(tag)
    for tag in (
        "w:drawing",
        "w:pict",
        "w:object",
        "w:txbxContent",
        "m:oMath",
        "m:oMathPara",
        "w:hyperlink",
        "w:fldChar",
        "w:fldSimple",
        "w:instrText",
        "w:bookmarkStart",
        "w:bookmarkEnd",
        "w:commentRangeStart",
        "w:commentRangeEnd",
        "w:footnoteReference",
        "w:endnoteReference",
        "w:sdt",
        "w:smartTag",
    )
)


@dataclass(frozen=True, slots=True)
class RedlineResult:
    output_path: Path
    changed: bool
    text_changes: int
    format_changes: int
    skipped_complex: int
    paragraphs_inserted: int
    paragraphs_deleted: int
    summary: tuple[str, ...]

    def to_metadata(self) -> dict[str, Any]:
        return {
            "included": self.changed,
            "text_changes": self.text_changes,
            "format_changes": self.format_changes,
            "skipped_complex": self.skipped_complex,
            "paragraphs_inserted": self.paragraphs_inserted,
            "paragraphs_deleted": self.paragraphs_deleted,
            "summary_count": len(self.summary),
        }


class _RevisionContext:
    def __init__(self, author: str, date: str) -> None:
        self.author = author
        self.date = date
        self._next_id = 1

    def next_id(self) -> str:
        value = str(self._next_id)
        self._next_id += 1
        return value


def _iso_timestamp(value: datetime | str | None) -> str:
    if isinstance(value, str) and value.strip():
        return value.strip()
    current = value if isinstance(value, datetime) else datetime.now(UTC)
    if current.tzinfo is None:
        current = current.replace(tzinfo=UTC)
    return current.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def _paragraph_text(p: Any) -> str:
    chunks: list[str] = []
    for node in p.iter(qn("w:t")):
        if node.text:
            chunks.append(node.text)
    return "".join(chunks)


def _has_complex_content(p: Any) -> bool:
    for node in p.iter():
        if node is p:
            continue
        if node.tag in _COMPLEX_TAGS:
            return True
    return False


def _body_paragraphs(document: Any) -> list[Any]:
    body = document.element.body
    paragraphs: list[Any] = []
    for p in body.iter(qn("w:p")):
        ancestor = p.getparent()
        nested = False
        while ancestor is not None and ancestor is not body:
            if ancestor.tag == qn("w:p"):
                nested = True
                break
            ancestor = ancestor.getparent()
        if not nested:
            paragraphs.append(p)
    return paragraphs


def _first_rpr(p: Any) -> Any | None:
    for child in p:
        if child.tag == qn("w:r"):
            rpr = child.find(qn("w:rPr"))
            return rpr
    return None


def _run_element(
    text: str,
    *,
    deleted: bool,
    rpr: Any | None,
) -> Any:
    run = OxmlElement("w:r")
    if rpr is not None:
        run.append(copy.deepcopy(rpr))
    text_el = OxmlElement("w:delText" if deleted else "w:t")
    text_el.set(_XML_SPACE, "preserve")
    text_el.text = text
    run.append(text_el)
    return run


def _revision_wrapper(tag: str, ctx: _RevisionContext) -> Any:
    wrapper = OxmlElement(tag)
    wrapper.set(qn("w:id"), ctx.next_id())
    wrapper.set(qn("w:author"), ctx.author)
    wrapper.set(qn("w:date"), ctx.date)
    return wrapper


def _append_tracked(
    p: Any,
    text: str,
    *,
    deleted: bool,
    rpr: Any | None,
    ctx: _RevisionContext,
) -> None:
    wrapper = _revision_wrapper("w:del" if deleted else "w:ins", ctx)
    wrapper.append(_run_element(text, deleted=deleted, rpr=rpr))
    p.append(wrapper)


def _append_normal_run(p: Any, text: str, *, rpr: Any | None) -> None:
    if not text:
        return
    p.append(_run_element(text, deleted=False, rpr=rpr))


def _rewrite_paragraph_text(
    p: Any,
    *,
    base_text: str,
    revised_text: str,
    base_rpr: Any | None,
    revised_rpr: Any | None,
    ctx: _RevisionContext,
) -> None:
    """保留 pPr，替换段落内 run 为字符级修订标签。调用方须先排除复杂节点。"""
    ppr = p.find(qn("w:pPr"))
    for child in list(p):
        if child is ppr:
            continue
        p.remove(child)

    matcher = difflib.SequenceMatcher(None, base_text, revised_text, autojunk=False)
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            _append_normal_run(p, revised_text[j1:j2], rpr=revised_rpr)
            continue
        if tag in {"delete", "replace"} and i1 < i2:
            _append_tracked(
                p,
                base_text[i1:i2],
                deleted=True,
                rpr=base_rpr,
                ctx=ctx,
            )
        if tag in {"insert", "replace"} and j1 < j2:
            _append_tracked(
                p,
                revised_text[j1:j2],
                deleted=False,
                rpr=revised_rpr,
                ctx=ctx,
            )


def _twips_to_pt(raw: str | None) -> str | None:
    if raw is None:
        return None
    try:
        value = float(raw) / 20.0
    except ValueError:
        return raw
    return f"{value:g}pt"


def _twips_raw_to_pt(raw: str | None) -> float | None:
    if raw is None:
        return None
    try:
        return round(float(raw) / 20.0, 1)
    except ValueError:
        return None


def _bool_attr(element: Any) -> bool:
    if element is None:
        return False
    val = element.get(qn("w:val"))
    return val not in {"0", "false", "off"}


def _paragraph_format(p: Any) -> dict[str, Any]:
    fmt: dict[str, Any] = {}
    ppr = p.find(qn("w:pPr"))
    if ppr is not None:
        style = ppr.find(qn("w:pStyle"))
        if style is not None and style.get(qn("w:val")):
            fmt["style"] = style.get(qn("w:val"))
        jc = ppr.find(qn("w:jc"))
        if jc is not None and jc.get(qn("w:val")):
            raw = jc.get(qn("w:val"))
            fmt["alignment"] = "justify" if raw == "both" else raw
        spacing = ppr.find(qn("w:spacing"))
        if spacing is not None:
            if spacing.get(qn("w:before")) is not None:
                fmt["space_before"] = _twips_to_pt(spacing.get(qn("w:before")))
            if spacing.get(qn("w:after")) is not None:
                fmt["space_after"] = _twips_to_pt(spacing.get(qn("w:after")))
            if spacing.get(qn("w:line")) is not None:
                line_raw = spacing.get(qn("w:line"))
                rule = spacing.get(qn("w:lineRule")) or "auto"
                try:
                    line_val = float(line_raw)
                except (TypeError, ValueError):
                    line_val = None
                if line_val is not None:
                    if rule == "auto":
                        fmt["line_spacing"] = f"{line_val / 240.0:g}倍"
                    else:
                        fmt["line_spacing"] = f"{line_val / 20.0:g}pt"
        ind = ppr.find(qn("w:ind"))
        if ind is not None:
            first = ind.get(qn("w:firstLine"))
            hanging = ind.get(qn("w:hanging"))
            left = ind.get(qn("w:left")) or ind.get(qn("w:start"))
            right = ind.get(qn("w:right")) or ind.get(qn("w:end"))
            if first is not None:
                fmt["first_line_indent"] = _twips_to_pt(first)
            if hanging is not None:
                fmt["hanging_indent"] = _twips_to_pt(hanging)
            if left is not None:
                fmt["left_indent"] = _twips_to_pt(left)
            if right is not None:
                fmt["right_indent"] = _twips_to_pt(right)
        keep_next = ppr.find(qn("w:keepNext"))
        if keep_next is not None:
            fmt["keep_with_next"] = "是" if _bool_attr(keep_next) else "否"
        page_break = ppr.find(qn("w:pageBreakBefore"))
        if page_break is not None:
            fmt["page_break_before"] = "是" if _bool_attr(page_break) else "否"

    rpr = _first_rpr(p)
    if rpr is not None:
        fonts = rpr.find(qn("w:rFonts"))
        if fonts is not None:
            east = fonts.get(qn("w:eastAsia"))
            latin = fonts.get(qn("w:ascii")) or fonts.get(qn("w:hAnsi"))
            if east:
                fmt["font_cn"] = east
            if latin:
                fmt["font_en"] = latin
        sz = rpr.find(qn("w:sz"))
        if sz is not None and sz.get(qn("w:val")):
            try:
                fmt["font_size"] = f"{float(sz.get(qn('w:val'))) / 2.0:g}pt"
            except ValueError:
                fmt["font_size"] = sz.get(qn("w:val"))
        bold = rpr.find(qn("w:b"))
        if bold is not None:
            fmt["bold"] = "是" if _bool_attr(bold) else "否"
        italic = rpr.find(qn("w:i"))
        if italic is not None:
            fmt["italic"] = "是" if _bool_attr(italic) else "否"
    return fmt


_FORMAT_LABELS: tuple[tuple[str, str], ...] = (
    ("style", "样式"),
    ("alignment", "对齐"),
    ("font_cn", "中文字体"),
    ("font_en", "西文字体"),
    ("font_size", "字号"),
    ("bold", "加粗"),
    ("italic", "斜体"),
    ("line_spacing", "行距"),
    ("space_before", "段前"),
    ("space_after", "段后"),
    ("first_line_indent", "首行缩进"),
    ("hanging_indent", "悬挂缩进"),
    ("left_indent", "左缩进"),
    ("right_indent", "右缩进"),
    ("keep_with_next", "与下段同页"),
    ("page_break_before", "段前分页"),
)

_ALIGNMENT_ZH = {
    "left": "左对齐",
    "center": "居中",
    "right": "右对齐",
    "justify": "两端对齐",
    "both": "两端对齐",
}


def _format_value_display(key: str, value: Any) -> str:
    if value is None:
        return "未设置"
    if key == "alignment":
        return _ALIGNMENT_ZH.get(str(value), str(value))
    return str(value)


def _format_changes(base: dict[str, Any], revised: dict[str, Any]) -> list[str]:
    changes: list[str] = []
    for key, label in _FORMAT_LABELS:
        before = base.get(key)
        after = revised.get(key)
        if before == after:
            continue
        changes.append(
            f"{label} {_format_value_display(key, before)} → {_format_value_display(key, after)}"
        )
    return changes


def _append_format_note(
    p: Any,
    *,
    changes: Sequence[str],
    ctx: _RevisionContext,
) -> None:
    note = "【格式修订：" + "；".join(changes[:8]) + "】"
    _append_tracked(p, note, deleted=False, rpr=None, ctx=ctx)


def _table_signature(tbl: Any) -> dict[str, str]:
    sig: dict[str, str] = {}
    tbl_pr = tbl.find(qn("w:tblPr"))
    if tbl_pr is not None:
        style = tbl_pr.find(qn("w:tblStyle"))
        if style is not None and style.get(qn("w:val")):
            sig["表格样式"] = style.get(qn("w:val")) or ""
        jc = tbl_pr.find(qn("w:jc"))
        if jc is not None and jc.get(qn("w:val")):
            sig["表格对齐"] = _ALIGNMENT_ZH.get(
                jc.get(qn("w:val")) or "", jc.get(qn("w:val")) or ""
            )
        borders = tbl_pr.find(qn("w:tblBorders"))
        if borders is not None:
            edge_parts: list[str] = []
            for edge in ("top", "bottom", "left", "right", "insideH", "insideV"):
                node = borders.find(qn(f"w:{edge}"))
                if node is None:
                    edge_parts.append(f"{edge}:无")
                else:
                    val = node.get(qn("w:val")) or "无"
                    size = node.get(qn("w:sz")) or ""
                    edge_parts.append(f"{edge}:{val}{('/' + size) if size else ''}")
            sig["表格边框"] = ",".join(edge_parts)
    # 表头重复标记
    first_row = tbl.find(qn("w:tr"))
    header_repeat = "否"
    if first_row is not None:
        tr_pr = first_row.find(qn("w:trPr"))
        if tr_pr is not None and tr_pr.find(qn("w:tblHeader")) is not None:
            header_repeat = "是"
    sig["表头跨页重复"] = header_repeat
    return sig


def _section_signature(document: Any) -> list[dict[str, str]]:
    sections: list[dict[str, str]] = []
    for index, section in enumerate(document.sections, start=1):

        def _mm(value: Any) -> str:
            if value is None:
                return "未设置"
            return f"{round(float(value) / 36000.0, 1):g}mm"

        sig: dict[str, str] = {
            "纸张宽度": _mm(section.page_width),
            "纸张高度": _mm(section.page_height),
            "上边距": _mm(section.top_margin),
            "下边距": _mm(section.bottom_margin),
            "左边距": _mm(section.left_margin),
            "右边距": _mm(section.right_margin),
            "页眉距边界": _mm(section.header_distance),
            "页脚距边界": _mm(section.footer_distance),
        }
        sect_pr = section._sectPr
        pg_num = sect_pr.find(qn("w:pgNumType"))
        if pg_num is not None:
            sig["页码格式"] = pg_num.get(qn("w:fmt")) or "未设置"
            sig["起始页码"] = pg_num.get(qn("w:start")) or "续前节"
        else:
            sig["页码格式"] = "未设置"
            sig["起始页码"] = "续前节"
        type_el = sect_pr.find(qn("w:type"))
        sig["分节起始"] = type_el.get(qn("w:val")) if type_el is not None else "nextPage"
        sig["首页不同"] = "是" if section.different_first_page_header_footer else "否"
        title_pg = sect_pr.find(qn("w:titlePg"))
        if title_pg is not None:
            sig["首页不同"] = "是" if _bool_attr(title_pg) else "否"
        sections.append({f"第{index}节·{key}": value for key, value in sig.items()})
    return sections


def _preview(text: str, limit: int = 48) -> str:
    compact = re.sub(r"\s+", " ", text).strip()
    if len(compact) <= limit:
        return compact
    return compact[: limit - 1] + "…"


def _append_summary_page(document: Any, lines: Sequence[str], ctx: _RevisionContext) -> None:
    if not lines:
        return
    body = document.element.body
    sect_pr = body.find(qn("w:sectPr"))

    def _new_para() -> Any:
        p = OxmlElement("w:p")
        if sect_pr is not None:
            sect_pr.addprevious(p)
        else:
            body.append(p)
        return p

    heading = _new_para()
    _append_tracked(heading, "修订摘要（thesis-workbench）", deleted=False, rpr=None, ctx=ctx)
    for line in lines:
        p = _new_para()
        _append_tracked(p, f"• {line}", deleted=False, rpr=None, ctx=ctx)


def _change_lines_from_items(changeset_items: Sequence[Mapping[str, Any]] | None) -> list[str]:
    if not changeset_items:
        return []
    lines: list[str] = []
    for item in changeset_items[:30]:
        if not isinstance(item, Mapping):
            continue
        locator = str(item.get("locator") or "").strip() or "文档"
        operation = str(item.get("operation") or item.get("op") or "修改").strip()
        reason = str(item.get("reason") or "").strip()
        if not reason:
            before = item.get("before")
            after = item.get("after")
            if before is not None or after is not None:
                reason = f"{_preview(str(before or '空'), 24)} → {_preview(str(after or '空'), 24)}"
        line = f"变更集 {operation}：{locator}"
        if reason:
            line += f"（{_preview(reason, 80)}）"
        lines.append(line)
    if len(changeset_items) > 30:
        lines.append(f"……另有 {len(changeset_items) - 30} 条变更集记录未逐条列出")
    return lines


def build_redline_docx(
    base_path: Path | str,
    revised_path: Path | str,
    output_path: Path | str,
    *,
    changeset_items: Sequence[Mapping[str, Any]] | None = None,
    author: str = DEFAULT_AUTHOR,
    timestamp: datetime | str | None = None,
) -> RedlineResult:
    """生成 Word 原生修订对比稿。

    以修订稿（``revised_path``）为底稿，避免破坏原稿中的图片、公式、页眉页脚与样式；
    ``output_path`` 总会写出合法 DOCX，``changed`` 表示是否存在可审阅的差异。
    """
    base_doc = Document(str(base_path))
    revised_doc = Document(str(revised_path))
    ctx = _RevisionContext(author, _iso_timestamp(timestamp))

    base_paragraphs = _body_paragraphs(base_doc)
    revised_paragraphs = _body_paragraphs(revised_doc)
    base_texts = [_paragraph_text(p) for p in base_paragraphs]
    revised_texts = [_paragraph_text(p) for p in revised_paragraphs]

    text_changes = 0
    format_changes = 0
    skipped_complex = 0
    paragraphs_inserted = 0
    paragraphs_deleted = 0
    summary_lines: list[str] = []

    def _handle_pair(base_index: int, revised_index: int) -> None:
        nonlocal text_changes, format_changes, skipped_complex
        base_p = base_paragraphs[base_index]
        revised_p = revised_paragraphs[revised_index]
        base_text = base_texts[base_index]
        revised_text = revised_texts[revised_index]
        base_complex = _has_complex_content(base_p)
        revised_complex = _has_complex_content(revised_p)

        base_fmt = _paragraph_format(base_p)
        revised_fmt = _paragraph_format(revised_p)
        fmt_diff = _format_changes(base_fmt, revised_fmt)

        if base_text != revised_text:
            if base_complex or revised_complex:
                skipped_complex += 1
                summary_lines.append(
                    "含图片/公式/域等复杂节点，未自动标记文本修订，请人工核对："
                    f"「{_preview(base_text, 30)}」→「{_preview(revised_text, 30)}」"
                )
            else:
                _rewrite_paragraph_text(
                    revised_p,
                    base_text=base_text,
                    revised_text=revised_text,
                    base_rpr=_first_rpr(base_p),
                    revised_rpr=_first_rpr(revised_p),
                    ctx=ctx,
                )
                text_changes += 1

        if fmt_diff:
            if base_complex or revised_complex:
                summary_lines.append(
                    f"「{_preview(revised_text, 30)}」格式变更（复杂段落仅记录）："
                    + "；".join(fmt_diff[:8])
                )
            else:
                _append_format_note(revised_p, changes=fmt_diff, ctx=ctx)
            format_changes += 1

    matcher = difflib.SequenceMatcher(None, base_texts, revised_texts, autojunk=False)
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            for offset in range(i2 - i1):
                _handle_pair(i1 + offset, j1 + offset)
        elif tag == "replace":
            paired = min(i2 - i1, j2 - j1)
            for offset in range(paired):
                _handle_pair(i1 + offset, j1 + offset)
            for index in range(i1 + paired, i2):
                paragraphs_deleted += 1
                summary_lines.append(f"删除段落：{_preview(base_texts[index])}")
            for index in range(j1 + paired, j2):
                paragraphs_inserted += 1
                summary_lines.append(f"新增段落：{_preview(revised_texts[index])}")
        elif tag == "delete":
            for index in range(i1, i2):
                paragraphs_deleted += 1
                summary_lines.append(f"删除段落：{_preview(base_texts[index])}")
        elif tag == "insert":
            for index in range(j1, j2):
                paragraphs_inserted += 1
                summary_lines.append(f"新增段落：{_preview(revised_texts[index])}")

    # 表格层级版式差异
    base_tables = base_doc.element.body.findall(qn("w:tbl"))
    revised_tables = revised_doc.element.body.findall(qn("w:tbl"))
    if len(base_tables) != len(revised_tables):
        summary_lines.append(
            f"表格数量变化：{len(base_tables)} 个 → {len(revised_tables)} 个（请人工核对表格增删）"
        )
    for index in range(min(len(base_tables), len(revised_tables))):
        before = _table_signature(base_tables[index])
        after = _table_signature(revised_tables[index])
        diffs = [
            f"{key} {before.get(key, '未设置')} → {after.get(key, '未设置')}"
            for key in sorted(set(before) | set(after))
            if before.get(key) != after.get(key)
        ]
        if diffs:
            format_changes += 1
            summary_lines.append(f"表格 {index + 1} 版式变更：" + "；".join(diffs[:8]))

    # 节级差异（页边距/纸张/页码格式/起始页）
    base_sections = _section_signature(base_doc)
    revised_sections = _section_signature(revised_doc)
    if len(base_sections) != len(revised_sections):
        summary_lines.append(f"分节数量变化：{len(base_sections)} 节 → {len(revised_sections)} 节")
    for index in range(min(len(base_sections), len(revised_sections))):
        before = base_sections[index]
        after = revised_sections[index]
        diffs = [
            f"{key} {before.get(key, '未设置')} → {after.get(key, '未设置')}"
            for key in before
            if before.get(key) != after.get(key)
        ]
        if diffs:
            format_changes += 1
            summary_lines.append(f"页面设置变更（第{index + 1}节）：" + "；".join(diffs[:10]))

    item_lines = _change_lines_from_items(changeset_items)
    summary_lines.extend(item_lines)

    changed = bool(
        text_changes
        or format_changes
        or skipped_complex
        or paragraphs_inserted
        or paragraphs_deleted
    )
    if changed:
        _append_summary_page(revised_doc, summary_lines, ctx)

    output = Path(output_path)
    output.parent.mkdir(parents=True, exist_ok=True)
    revised_doc.save(str(output))
    _validate_docx_package(output)
    return RedlineResult(
        output_path=output,
        changed=changed,
        text_changes=text_changes,
        format_changes=format_changes,
        skipped_complex=skipped_complex,
        paragraphs_inserted=paragraphs_inserted,
        paragraphs_deleted=paragraphs_deleted,
        summary=tuple(summary_lines),
    )


def _validate_docx_package(path: Path) -> None:
    """保存后自检：ZIP 完整、document.xml 可被 lxml 解析。"""
    from lxml.etree import fromstring

    with zipfile.ZipFile(path) as archive:
        names = set(archive.namelist())
        if "word/document.xml" not in names:
            raise ValueError("redline-docx 缺少 word/document.xml")
        fromstring(archive.read("word/document.xml"))


def build_redline_bytes(
    base_bytes: bytes,
    revised_bytes: bytes,
    *,
    changeset_items: Sequence[Mapping[str, Any]] | None = None,
    author: str = DEFAULT_AUTHOR,
    timestamp: datetime | str | None = None,
) -> tuple[bytes, RedlineResult]:
    """字节版封装：便于导出包在内存/临时目录中直接生成。"""
    import tempfile

    with tempfile.TemporaryDirectory(prefix="tsw-redline-") as tmpdir:
        root = Path(tmpdir)
        base_path = root / "base.docx"
        revised_path = root / "revised.docx"
        output_path = root / "redline-diff.docx"
        base_path.write_bytes(base_bytes)
        revised_path.write_bytes(revised_bytes)
        result = build_redline_docx(
            base_path,
            revised_path,
            output_path,
            changeset_items=changeset_items,
            author=author,
            timestamp=timestamp,
        )
        return output_path.read_bytes(), result


__all__ = [
    "DEFAULT_AUTHOR",
    "RedlineResult",
    "build_redline_bytes",
    "build_redline_docx",
]
