"""DOCX 补丁引擎：只改计划内节点，失败不留半成品。

约束（计划 R-009 / KTD-004 / 0.4 验收）：

- 输入永远是**原稿**，输出写到给定目标路径；调用方负责原子落盘；
- 每个操作都有 locator 与旧值/新值，变更清单可逐条核对；
- 任何一步失败立即抛错并删除目标文件，原稿一个字节都不动；
- 同一份原稿 + 同一份计划 → 同一份字节（幂等，无漂移）。
"""

from __future__ import annotations

import copy
import hashlib
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import docx
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_LINE_SPACING
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Mm, Pt
from docx.text.run import Run

PATCHABLE_OPS = (
    "set_margins",
    "set_page_size",
    "set_section_header",
    "set_section_footer",
    "set_page_number_format",
    "set_section_start_type",
    "set_run_font",
    "set_paragraph_style",
    "set_line_spacing",
    "set_paragraph_format",
    "set_table_alignment",
    "set_table_header_repeat",
    "set_table_borders",
    "rewrite_paragraph",
    "rewrite_textbox",
    "delete_paragraph",
)

_ALIGNMENTS = {
    "left": WD_ALIGN_PARAGRAPH.LEFT,
    "center": WD_ALIGN_PARAGRAPH.CENTER,
    "right": WD_ALIGN_PARAGRAPH.RIGHT,
    "justify": WD_ALIGN_PARAGRAPH.JUSTIFY,
}


class PatchError(Exception):
    def __init__(self, code: str, message: str, *, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}


@dataclass(frozen=True, slots=True)
class PatchOperation:
    op: str
    target_locator: str
    old_value: Any
    new_value: Any
    rule_id: str
    confidence: float = 1.0
    reversible: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "op": self.op,
            "target_locator": self.target_locator,
            "old_value": self.old_value,
            "new_value": self.new_value,
            "rule_id": self.rule_id,
            "confidence": self.confidence,
            "reversible": self.reversible,
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> PatchOperation:
        op = str(payload["op"])
        if op not in PATCHABLE_OPS:
            raise PatchError("unsupported_operation", f"不支持的补丁操作 {op!r}")
        return cls(
            op=op,
            target_locator=str(payload["target_locator"]),
            old_value=payload.get("old_value"),
            new_value=payload.get("new_value"),
            rule_id=str(payload.get("rule_id", "")),
            confidence=float(payload.get("confidence", 1.0)),
            reversible=bool(payload.get("reversible", True)),
        )


@dataclass(frozen=True, slots=True)
class PatchOutcome:
    sha256: str
    size_bytes: int
    changes: tuple[dict[str, Any], ...]


@dataclass(frozen=True, slots=True)
class PatchTarget:
    kind: str
    index: int
    row: int | None = None
    col: int | None = None


_MARKER_RE = re.compile(r"\[\[OBJ_(\d+)\]\]")
_OBJECT_RUN_CHILD_TAGS = {
    qn("w:drawing"),
    qn("w:pict"),
    qn("w:object"),
    qn("m:oMath"),
    qn("m:oMathPara"),
    "{http://schemas.openxmlformats.org/markup-compatibility/2006}AlternateContent",
}
_OBJECT_CONTAINER_TAGS = (
    qn("pic:pic"),
    qn("w:pict"),
    qn("w:object"),
    qn("w:drawing"),
    qn("m:oMath"),
    qn("m:oMathPara"),
)
_VML_LENGTH_RE = re.compile(
    r"(?:^|;)\s*(width|height)\s*:\s*([\d.]+)\s*(pt|in|cm|mm|px|emu)?", re.I
)
_VML_PT_FACTOR = {
    "pt": 1.0,
    "in": 72.0,
    "cm": 28.3465,
    "mm": 2.83465,
    "px": 0.75,
    "emu": 1 / 12700.0,
}
_XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"


@dataclass(frozen=True, slots=True)
class InlinePlaceholder:
    """段落内一个行内对象（图片/OLE/OMML）的占位符快照。"""

    marker: str
    kind: str
    node: Any
    xml: bytes
    width_pt: float | None = None
    height_pt: float | None = None


@dataclass(frozen=True, slots=True)
class PlaceholderExtraction:
    """混合段落占位符抽取结果：``text`` 是带 ``[[OBJ_n]]`` 标记的纯文字。"""

    text: str
    placeholders: tuple[InlinePlaceholder, ...]
    base_rpr: Any | None = None


def _xml_bytes(element: Any) -> bytes:
    from lxml.etree import tostring

    return bytes(tostring(element))


def _canonical_xml(source: Any) -> bytes:
    """独占 C14N 规范化 XML：忽略命名空间声明位置差异，只比较节点结构与属性。"""
    from lxml.etree import fromstring, tostring

    element = fromstring(source) if isinstance(source, (bytes, bytearray)) else source
    return bytes(tostring(element, method="c14n", exclusive=True))


def _placeholder_dimensions(node: Any) -> tuple[float | None, float | None]:
    for extent in node.iter(qn("wp:extent")):
        cx, cy = extent.get("cx"), extent.get("cy")
        width = float(cx) / 12700.0 if cx is not None else None
        height = float(cy) / 12700.0 if cy is not None else None
        if width is not None or height is not None:
            return width, height
    for shape in node.iter("{urn:schemas-microsoft-com:vml}shape"):
        style = shape.get("style") or ""
        found: dict[str, float] = {}
        for match in _VML_LENGTH_RE.finditer(style):
            unit = (match.group(3) or "pt").lower()
            try:
                found[match.group(1).lower()] = float(match.group(2)) * _VML_PT_FACTOR[unit]
            except (ValueError, KeyError):
                continue
        if found:
            return found.get("width"), found.get("height")
    return None, None


def _object_kind(element: Any) -> str:
    tag = element.tag
    if tag in (qn("m:oMath"), qn("m:oMathPara")):
        return "formula"
    if tag == qn("w:object"):
        return "ole"
    if tag == qn("w:pict"):
        return "vml"
    if tag in (qn("w:drawing"), qn("pic:pic")):
        return "drawing"
    # 整条对象 run 快照：按内部承载的对象类型判定。
    if (
        next(element.iter(qn("m:oMath")), None) is not None
        or next(element.iter(qn("m:oMathPara")), None) is not None
    ):
        return "formula"
    if next(element.iter(qn("w:object")), None) is not None:
        return "ole"
    if next(element.iter(qn("w:pict")), None) is not None:
        return "vml"
    if (
        next(element.iter(qn("w:drawing")), None) is not None
        or next(element.iter(qn("pic:pic")), None) is not None
    ):
        return "drawing"
    return "object"


def _run_object_children(run_el: Any) -> list[Any]:
    """run 内直接承载对象的子元素（不重复计嵌套的 pic:pic）。"""
    found: list[Any] = []
    for child in run_el:
        if child.tag in _OBJECT_RUN_CHILD_TAGS:
            found.append(child)
    return found


def _run_text(run_el: Any) -> str:
    parts: list[str] = []
    for child in run_el:
        if child.tag == qn("w:t"):
            parts.append(child.text or "")
        elif child.tag == qn("w:tab"):
            parts.append("\t")
        elif child.tag in (qn("w:br"), qn("w:cr")):
            parts.append("\n")
    return "".join(parts)


def extract_inline_placeholders(paragraph: Any) -> PlaceholderExtraction:
    """抽取混合段落中的行内对象并替换为 ``[[OBJ_n]]`` 占位符。

    适用于“正文文字 + 行内公式图/OLE/OMML”的段落：按文档顺序为每个对象分配
    占位符并暂存原始 XML 节点（整段对象 run 或独立的 ``m:oMath`` 节点），
    供 ``rewrite_paragraph`` 在改写后按原顺序、原 XML 回填。
    """
    p_el = getattr(paragraph, "_p", paragraph)
    text_parts: list[str] = []
    placeholders: list[InlinePlaceholder] = []
    base_rpr: Any | None = None

    def add_placeholder(node: Any) -> None:
        marker = f"[[OBJ_{len(placeholders) + 1}]]"
        width, height = _placeholder_dimensions(node)
        placeholders.append(
            InlinePlaceholder(
                marker=marker,
                kind=_object_kind(node),
                node=node,
                xml=_xml_bytes(node),
                width_pt=width,
                height_pt=height,
            )
        )
        text_parts.append(marker)

    for child in p_el:
        tag = child.tag
        if tag == qn("w:pPr"):
            continue
        if tag == qn("w:r"):
            r_pr = child.find(qn("w:rPr"))
            object_children = _run_object_children(child)
            if not object_children:
                if r_pr is not None and base_rpr is None:
                    base_rpr = copy.deepcopy(r_pr)
                text_parts.append(_run_text(child))
                continue
            # 对象 run 里若没有文字，整条 run 原样快照（保留 w:position 等 rPr）。
            has_text = bool(_run_text(child))
            if not has_text and len(object_children) == 1:
                add_placeholder(copy.deepcopy(child))
                continue
            if r_pr is not None and base_rpr is None and has_text:
                base_rpr = copy.deepcopy(r_pr)
            for run_child in child:
                if run_child.tag == qn("w:rPr"):
                    continue
                if run_child.tag in _OBJECT_RUN_CHILD_TAGS:
                    synthetic = OxmlElement("w:r")
                    if r_pr is not None:
                        synthetic.append(copy.deepcopy(r_pr))
                    synthetic.append(copy.deepcopy(run_child))
                    add_placeholder(synthetic)
                elif run_child.tag == qn("w:t"):
                    text_parts.append(run_child.text or "")
                elif run_child.tag == qn("w:tab"):
                    text_parts.append("\t")
                elif run_child.tag in (qn("w:br"), qn("w:cr")):
                    text_parts.append("\n")
            continue
        if tag in (qn("m:oMath"), qn("m:oMathPara")):
            add_placeholder(copy.deepcopy(child))
            continue
        # 其他非对象节点（如 proofErr、软换行标记）：只摘取可见文字。
        if tag in (qn("w:proofErr"), qn("w:permStart"), qn("w:permEnd")):
            continue
        text_parts.append("".join(node.text or "" for node in child.iter(qn("w:t"))))

    return PlaceholderExtraction(
        text="".join(text_parts), placeholders=tuple(placeholders), base_rpr=base_rpr
    )


def _contains_object_node(element: Any) -> bool:
    return any(True for tag in _OBJECT_CONTAINER_TAGS for _ in element.iter(tag))


def _append_text_run(p_el: Any, text: str, base_rpr: Any | None) -> None:
    if not text:
        return
    run_el = OxmlElement("w:r")
    if base_rpr is not None:
        run_el.append(copy.deepcopy(base_rpr))
    text_el = OxmlElement("w:t")
    text_el.set(_XML_SPACE, "preserve")
    text_el.text = text
    run_el.append(text_el)
    p_el.append(run_el)


def _rewrite_mixed_paragraph(target: Any, text: str, operation: PatchOperation) -> None:
    """占位符原位回填：保留全部对象且顺序完整才替换，否则拒绝并回滚段落 XML。"""
    extraction = extract_inline_placeholders(target)
    expected_markers = [item.marker for item in extraction.placeholders]
    found_markers = [match.group(0) for match in _MARKER_RE.finditer(text)]
    if found_markers != expected_markers or text.count("[[OBJ_") != len(found_markers):
        raise PatchError(
            "rewrite_placeholder_mismatch",
            "改写文本缺少、重复或打乱了行内对象占位符，已拒绝回填",
            details={
                "locator": operation.target_locator,
                "expected": expected_markers,
                "found": found_markers,
            },
        )
    p_el = target._p
    backup = [copy.deepcopy(child) for child in p_el if child.tag != qn("w:pPr")]
    plain_expected = _MARKER_RE.sub("", text)
    try:
        for child in list(p_el):
            if child.tag != qn("w:pPr"):
                p_el.remove(child)
        by_marker = {item.marker: item for item in extraction.placeholders}
        cursor = 0
        for match in _MARKER_RE.finditer(text):
            _append_text_run(p_el, text[cursor : match.start()], extraction.base_rpr)
            p_el.append(copy.deepcopy(by_marker[match.group(0)].node))
            cursor = match.end()
        _append_text_run(p_el, text[cursor:], extraction.base_rpr)
        restored = [
            child for child in p_el if child.tag != qn("w:pPr") and _contains_object_node(child)
        ]
        if len(restored) != len(extraction.placeholders):
            raise PatchError(
                "rewrite_placeholder_lost",
                "回填后行内对象数量不符，已回滚",
                details={"locator": operation.target_locator},
            )
        for node, placeholder in zip(restored, extraction.placeholders, strict=True):
            if _canonical_xml(node) != _canonical_xml(placeholder.xml):
                raise PatchError(
                    "rewrite_placeholder_corrupted",
                    "回填后的行内对象 XML 与原节点不一致，已回滚",
                    details={"locator": operation.target_locator, "marker": placeholder.marker},
                )
        if (target.text or "") != plain_expected:
            raise PatchError("rewrite_failed", "段落文本没有按预期写入，已回滚")
    except Exception:
        for child in list(p_el):
            if child.tag != qn("w:pPr"):
                p_el.remove(child)
        for child in backup:
            p_el.append(copy.deepcopy(child))
        raise


def _position_value(run_el: Any) -> str | None:
    r_pr = run_el.find(qn("w:rPr"))
    if r_pr is None:
        return None
    pos = r_pr.find(qn("w:position"))
    return pos.get(qn("w:val")) if pos is not None else None


def _restore_run_position(run_el: Any, value: str | None) -> None:
    if value is None:
        return
    r_pr = run_el.find(qn("w:rPr"))
    if r_pr is None:
        r_pr = OxmlElement("w:rPr")
        run_el.insert(0, r_pr)
    pos = r_pr.find(qn("w:position"))
    if pos is None:
        pos = OxmlElement("w:position")
        r_pr.append(pos)
    pos.set(qn("w:val"), value)


def _run_has_embedded_object(run_el: Any) -> bool:
    return _contains_object_node(run_el)


def _paragraph_needs_line_spacing_guard(paragraph: Any, document: Any) -> bool:
    """段落是否需要行距防切图保护：行内公式图、独立公式图，或正文中夹带的非浮动图片。"""
    from docx_engine.parser import _paragraph_image_objects

    objects = _paragraph_image_objects(paragraph, document)
    if not objects:
        return False
    text = (paragraph.text or "").strip()
    for obj in objects:
        role = obj.get("role")
        if role in ("inline_formula", "display_formula"):
            return True
        if role == "figure" and not obj.get("is_floating") and text:
            return True
    return False


def _auto_keep_figure_paragraphs(document: Any) -> None:
    """对独立插图段落自动设置 ``w:keepNext``，避免图片与下方图题跨页分离。"""
    from docx_engine.parser import _paragraph_image_objects

    for paragraph in document.paragraphs:
        objects = _paragraph_image_objects(paragraph, document)
        if not objects:
            continue
        roles = {str(obj.get("role") or "figure") for obj in objects}
        # 只处理不含行内公式的纯插图段落；有正文文字的段落不强行设置。
        if "inline_formula" in roles or "figure" not in roles:
            continue
        if (paragraph.text or "").strip():
            continue
        fmt = paragraph.paragraph_format
        if fmt.keep_with_next is None:
            fmt.keep_with_next = True


def _object_fingerprint(document: Any) -> tuple[dict[str, int], dict[str, str]]:
    """保存前“数人头 + 指纹”：统计图片/OLE/VML/OMML 节点数与媒体/嵌入对象哈希。"""
    counts = {"picture": 0, "ole": 0, "vml": 0, "omml": 0}
    for element in document.element.iter():
        tag = element.tag
        if tag == qn("pic:pic"):
            counts["picture"] += 1
        elif tag == qn("w:object"):
            counts["ole"] += 1
        elif tag == qn("w:pict"):
            counts["vml"] += 1
        elif tag in (qn("m:oMath"), qn("m:oMathPara")):
            counts["omml"] += 1
    media: dict[str, str] = {}
    package = document.part.package
    parts = (
        list(package.iter_parts())
        if hasattr(package, "iter_parts")
        else list(getattr(package, "parts", []))
    )
    for part in parts:
        content_type = str(getattr(part, "content_type", "") or "")
        partname = str(getattr(part, "partname", "") or "")
        if (
            content_type.startswith("image/")
            or "/embeddings/" in partname
            or "ole" in content_type.lower()
        ):
            blob = getattr(part, "blob", b"")
            media[partname] = hashlib.sha256(bytes(blob)).hexdigest()
    return counts, media


def _verify_object_integrity(
    before_counts: dict[str, int],
    before_media: dict[str, str],
    after_counts: dict[str, int],
    after_media: dict[str, str],
) -> None:
    lost = [
        f"{kind}: {before_counts[kind]}→{after_counts.get(kind, 0)}"
        for kind in ("picture", "ole", "vml", "omml")
        if after_counts.get(kind, 0) < before_counts.get(kind, 0)
    ]
    if lost:
        raise PatchError(
            "object_loss_detected",
            "写盘前校验发现图片/OLE/OMML 对象丢失，已拒绝保存",
            details={"lost": lost},
        )
    duplicated = [
        f"{kind}: {before_counts[kind]}→{after_counts.get(kind, 0)}"
        for kind in ("picture", "ole", "vml", "omml")
        if after_counts.get(kind, 0) > before_counts.get(kind, 0)
    ]
    if duplicated:
        raise PatchError(
            "object_duplicated_detected",
            "写盘前校验发现图片/OLE/OMML 对象被重复复制，已拒绝保存",
            details={"duplicated": duplicated},
        )
    missing_media = sorted(set(before_media) - set(after_media))
    changed_media = sorted(
        name
        for name, digest in before_media.items()
        if name in after_media and after_media[name] != digest
    )
    if missing_media or changed_media:
        raise PatchError(
            "object_media_corrupted",
            "写盘前校验发现媒体/嵌入对象哈希变化，已拒绝保存",
            details={"missing": missing_media, "changed": changed_media},
        )


_TABLE_TARGET_RE = re.compile(
    r"^docx:body/tbl\[(\d+)\](?:\.row\[(\d+)\]|\.cell\[(\d+)(?:,|\]\[)(\d+)\])?$"
)


def parse_target(locator: str) -> PatchTarget:
    if not locator.startswith("docx:"):
        raise PatchError("invalid_locator", f"只支持 docx 定位符，收到 {locator!r}")
    body = locator.removeprefix("docx:")
    table_match = _TABLE_TARGET_RE.match(locator)
    if table_match is not None:
        table_index = int(table_match.group(1))
        if table_match.group(2) is not None:
            return PatchTarget("table_row", table_index, row=int(table_match.group(2)))
        if table_match.group(3) is not None:
            return PatchTarget(
                "table_cell",
                table_index,
                row=int(table_match.group(3)),
                col=int(table_match.group(4)),
            )
        return PatchTarget("table", table_index)
    for prefix, kind in (("body/p[", "paragraph"), ("section[", "section")):
        if body.startswith(prefix) and body.endswith("]"):
            try:
                index = int(body[len(prefix) : -1])
            except ValueError as exc:
                raise PatchError("invalid_locator", f"定位符索引不是整数：{locator!r}") from exc
            if index < 0:
                raise PatchError("invalid_locator", f"定位符索引不能为负数：{locator!r}")
            return PatchTarget(kind, index)
    raise PatchError("invalid_locator", f"无法解析定位符：{locator!r}")


def parse_locator(locator: str) -> tuple[str, Any]:
    parsed = parse_target(locator)
    if parsed.kind == "table_row":
        return "table_row", (parsed.index, parsed.row)
    if parsed.kind == "table_cell":
        return "table_cell", (parsed.index, parsed.row, parsed.col)
    return parsed.kind, parsed.index


def _blocks(document: Any) -> tuple[list[Any], list[Any]]:
    """分别按"段落序号"和"表格序号"收集块。

    必须和 DocumentIR 的 locator 计数方式一致：`body/p[i]` 只数段落，
    `body/tbl[i]` 只数表格。混在一个列表里会让表格后面的段落全部错位。
    """
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    paragraphs: list[Any] = []
    tables: list[Any] = []
    for child in document.element.body.iterchildren():
        tag = child.tag.rsplit("}", 1)[-1]
        if tag == "p":
            paragraphs.append(Paragraph(child, document))
        elif tag == "tbl":
            tables.append(Table(child, document))
    return paragraphs, tables


def _set_east_asia(run: Any, font: str) -> None:
    r_pr = run._element.get_or_add_rPr()
    r_fonts = r_pr.find(qn("w:rFonts"))
    if r_fonts is None:
        from docx.oxml import OxmlElement

        r_fonts = OxmlElement("w:rFonts")
        style_node = r_pr.find(qn("w:rStyle"))
        if style_node is not None:
            style_node.addnext(r_fonts)
        else:
            r_pr.insert(0, r_fonts)
    r_fonts.set(qn("w:eastAsia"), font)


def _tbl_pr(table: Any) -> Any:
    """取得（必要时创建）表格的 tblPr；python-docx 没有 get_or_add_tblPr。"""
    tbl_pr = table._tbl.tblPr
    if tbl_pr is None:
        from docx.oxml import OxmlElement

        tbl_pr = OxmlElement("w:tblPr")
        table._tbl.insert(0, tbl_pr)
    return tbl_pr


def _insert_tbl_borders(tbl_pr: Any, borders: Any) -> None:
    """按 OOXML 顺序把 tblBorders 放到 tblW/jc/tblInd 之后。"""
    ordered = (
        "w:tblStyle",
        "w:tblpPr",
        "w:tblW",
        "w:jc",
        "w:tblCellSpacing",
        "w:tblInd",
    )
    anchor = None
    for tag in ordered:
        node = tbl_pr.find(qn(tag))
        if node is not None:
            anchor = node
    if anchor is None:
        tbl_pr.insert(0, borders)
    else:
        anchor.addnext(borders)


def _set_three_line_borders(table: Any) -> None:
    """把表格改成三线表：顶线、表头下线、底线，其余框线设为 nil。"""
    from docx.oxml import OxmlElement

    if not table.rows:
        return
    tbl_pr = _tbl_pr(table)
    existing = tbl_pr.find(qn("w:tblBorders"))
    if existing is not None:
        tbl_pr.remove(existing)
    borders = OxmlElement("w:tblBorders")
    for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
        node = OxmlElement(f"w:{edge}")
        if edge in {"top", "bottom"}:
            node.set(qn("w:val"), "single")
            node.set(qn("w:sz"), "8")
            node.set(qn("w:color"), "000000")
        else:
            node.set(qn("w:val"), "nil")
        borders.append(node)
    _insert_tbl_borders(tbl_pr, borders)

    # 先清掉所有单元格级边框，避免它们覆盖表级三线表设置。
    _tc_borders = qn("w:tcBorders")
    for row in table.rows:
        seen_cells: set[int] = set()
        for cell in row.cells:
            if id(cell._tc) in seen_cells:
                continue
            seen_cells.add(id(cell._tc))
            tc_pr = cell._tc.get_or_add_tcPr()
            for node in list(tc_pr.findall(_tc_borders)):
                tc_pr.remove(node)

    # 表头下线是第三条线；放在首行每个单元格的下边框上，不影响其他内部行。
    # 合并表头会让 row.cells 重复返回同一个 tc，按 id(cell._tc) 去重，避免重复写入 tcBorders。
    seen_header_cells: set[int] = set()
    for cell in table.rows[0].cells:
        if id(cell._tc) in seen_header_cells:
            continue
        seen_header_cells.add(id(cell._tc))
        tc_pr = cell._tc.get_or_add_tcPr()
        # 写入前清理已有 tcBorders，确保每个 tcPr 最多保留 1 个 w:tcBorders。
        for stale in list(tc_pr.findall(_tc_borders)):
            tc_pr.remove(stale)
        tc_borders = OxmlElement("w:tcBorders")
        for predecessor in ("w:vMerge", "w:gridSpan", "w:tcW", "w:cnfStyle"):
            anchor = tc_pr.find(qn(predecessor))
            if anchor is not None:
                anchor.addnext(tc_borders)
                break
        else:
            tc_pr.insert(0, tc_borders)
        bottom = OxmlElement("w:bottom")
        bottom.set(qn("w:val"), "single")
        bottom.set(qn("w:sz"), "8")
        bottom.set(qn("w:color"), "000000")
        tc_borders.append(bottom)


def _unsafe_delete_reason(element: Any) -> str | None:
    """删除整段前的安全判定：返回原因，安全时返回 None。

    ``delete_paragraph`` 会连同段内的分节符、分页符、图片、公式、域和书签一起删掉，
    这些内容无法从正文文字看出来，删了会破坏版式且原稿不可恢复。宁可退回人工确认，
    也不替用户做这种不可逆操作。
    """
    if any(True for _ in element.iter(qn("w:sectPr"))):
        return "section_break"
    for node in element.iter(qn("w:br")):
        if node.get(qn("w:type")) == "page":
            return "page_break"
    if any(True for _ in element.iter(qn("w:lastRenderedPageBreak"))):
        return "page_break"
    if any(
        True
        for tag in ("pic:pic", "w:pict", "w:object", "m:oMath", "m:oMathPara")
        for _ in element.iter(qn(tag))
    ):
        return "embedded_object"
    if any(True for _ in element.iter(qn("w:bookmarkStart"))) or any(
        True for _ in element.iter(qn("w:bookmarkEnd"))
    ):
        return "bookmark"
    if any(
        True for tag in ("w:fldSimple", "w:instrText", "w:fldChar") for _ in element.iter(qn(tag))
    ):
        return "field"
    if any(True for _ in element.iter(qn("w:txbxContent"))):
        return "textbox"
    if any(
        True for tag in ("w:footnoteReference", "w:endnoteReference") for _ in element.iter(qn(tag))
    ):
        return "footnote"
    if any(
        True
        for tag in ("w:commentRangeStart", "w:commentRangeEnd", "w:commentReference")
        for _ in element.iter(qn(tag))
    ):
        return "comment"
    if any(True for tag in ("w:ins", "w:del") for _ in element.iter(qn(tag))):
        return "tracked_change"
    if any(True for _ in element.iter(qn("w:hyperlink"))):
        return "hyperlink"
    if any(True for _ in element.iter(qn("w:sdt"))):
        return "sdt"
    # 不拦“非空文字”的删除：用户在预览里明确接受了对某一段的删除，
    # 正文内容是他看见的；这里只拦那些仅凭文字看不出来的结构/对象。
    return None


def _set_part_text(part: Any, text: str) -> None:
    part.is_linked_to_previous = False
    paragraphs = list(part.paragraphs)
    if not paragraphs:
        paragraphs = [part.add_paragraph()]
    paragraphs[0].text = text
    for extra in paragraphs[1:]:
        extra._p.getparent().remove(extra._p)


def _add_page_field(paragraph: Any) -> None:
    from docx.oxml import OxmlElement

    run = paragraph.add_run()
    begin = OxmlElement("w:fldChar")
    begin.set(qn("w:fldCharType"), "begin")
    instr = OxmlElement("w:instrText")
    instr.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
    instr.text = " PAGE "
    end = OxmlElement("w:fldChar")
    end.set(qn("w:fldCharType"), "end")
    run._r.append(begin)
    run._r.append(instr)
    run._r.append(end)


_PAGE_FIELD_PATTERN = re.compile(r"^\s*PAGE\b", re.IGNORECASE)


def _is_page_field_instruction(text: str) -> bool:
    return bool(_PAGE_FIELD_PATTERN.match(text or ""))


def _nearest_paragraph(element: Any) -> Any | None:
    return next((item for item in element.iterancestors() if item.tag == qn("w:p")), None)


def _part_paragraph_elements(part: Any):
    """页眉/页脚里的顶层段落（含表格单元格段落，排除文本框内嵌套段落）。"""
    for element in part._element.iter(qn("w:p")):
        if _nearest_paragraph(element) is None:
            yield element


def _part_has_page_field(part: Any) -> bool:
    for run in part._element.iter(qn("w:r")):
        text = "".join(node.text or "" for node in run.iter(qn("w:instrText")))
        if _is_page_field_instruction(text):
            return True
    for simple in part._element.iter(qn("w:fldSimple")):
        if _is_page_field_instruction(simple.get(qn("w:instr")) or ""):
            return True
    return False


def _remove_page_fields(part: Any) -> None:
    """删除页码域（``PAGE``），保留 ``NUMPAGES`` / ``PAGEREF`` 等其他域。

    同时处理 ``w:fldSimple`` 与 ``fldChar[begin..end]`` 复合域：复合域跨多个 run 时，
    必须从 begin 到匹配 end 的整组 runs 一起删除，只删含指令的 run 会留下残片。
    """
    part.is_linked_to_previous = False
    fld_char_tag = qn("w:fldChar")
    instr_text_tag = qn("w:instrText")
    for p_element in _part_paragraph_elements(part):
        for simple in list(p_element.iter(qn("w:fldSimple"))):
            if _nearest_paragraph(simple) is not p_element:
                continue
            if _is_page_field_instruction(simple.get(qn("w:instr")) or ""):
                parent = simple.getparent()
                if parent is not None:
                    parent.remove(simple)

        stack: list[dict[str, Any]] = []
        for run in list(p_element.iter(qn("w:r"))):
            if _nearest_paragraph(run) is not p_element:
                continue
            tokens = [el for el in run.iter() if el.tag in (fld_char_tag, instr_text_tag)]
            has_fld_char = any(el.tag == fld_char_tag for el in tokens)
            if not has_fld_char:
                if stack:
                    stack[-1]["runs"].append(run)
                    stack[-1]["instr"].extend(
                        el.text or "" for el in tokens if el.tag == instr_text_tag
                    )
                continue
            recorded = False
            for token in tokens:
                if token.tag == instr_text_tag:
                    if stack:
                        stack[-1]["instr"].append(token.text or "")
                    continue
                kind = token.get(qn("w:fldCharType"))
                if kind == "begin":
                    frame: dict[str, Any] = {"runs": [run], "instr": []}
                    stack.append(frame)
                    recorded = True
                elif kind == "end":
                    if not stack:
                        continue
                    frame = stack.pop()
                    if run not in frame["runs"]:
                        frame["runs"].append(run)
                    if _is_page_field_instruction("".join(frame["instr"])):
                        for member in frame["runs"]:
                            parent = member.getparent()
                            if parent is not None:
                                parent.remove(member)
                    elif stack:
                        for member in frame["runs"]:
                            if member not in stack[-1]["runs"]:
                                stack[-1]["runs"].append(member)
                    recorded = True
                else:  # separate 等：属于当前最内层域的结果区间
                    if stack:
                        if run not in stack[-1]["runs"]:
                            stack[-1]["runs"].append(run)
                        recorded = True
            if stack and not recorded and run not in stack[-1]["runs"]:
                stack[-1]["runs"].append(run)


def _resolve_part(section: Any, document: Any, kind: str, variant: str) -> Any:
    if variant == "first":
        if kind == "header":
            section.different_first_page_header_footer = True
        else:
            section.different_first_page_header_footer = True
    elif variant == "even":
        from docx.oxml import OxmlElement

        settings = document.settings.element
        if settings.find(qn("w:evenAndOddHeaders")) is None:
            settings.append(OxmlElement("w:evenAndOddHeaders"))
    attr_map = {
        ("header", "default"): "header",
        ("header", "first"): "first_page_header",
        ("header", "even"): "even_page_header",
        ("footer", "default"): "footer",
        ("footer", "first"): "first_page_footer",
        ("footer", "even"): "even_page_footer",
    }
    return getattr(section, attr_map[(kind, variant)])


def _apply_section_op(
    document: Any, operation: PatchOperation, parsed: PatchTarget
) -> dict[str, Any]:
    if parsed.kind != "section":
        raise PatchError("invalid_locator", f"{operation.op} 只能作用于 section")
    if parsed.index >= len(document.sections):
        raise PatchError("invalid_locator", f"section[{parsed.index}] 不存在")
    section = document.sections[parsed.index]
    value = operation.new_value
    if operation.op == "set_margins":
        for side in ("top", "bottom", "left", "right"):
            if isinstance(value, dict) and value.get(side) is not None:
                setattr(section, f"{side}_margin", Mm(float(value[side])))
    elif operation.op == "set_page_size":
        size_map = {
            "a4": (210.0, 297.0),
            "a3": (297.0, 420.0),
            "b5": (176.0, 250.0),
            "letter": (215.9, 279.4),
        }
        width: float | None = None
        height: float | None = None
        if isinstance(value, dict):
            if value.get("width_mm") is not None and value.get("height_mm") is not None:
                width = float(value["width_mm"])
                height = float(value["height_mm"])
        elif isinstance(value, (list, tuple)) and len(value) == 2:
            width, height = float(value[0]), float(value[1])
        elif isinstance(value, str):
            mapped = size_map.get(value.strip().lower())
            if mapped is not None:
                width, height = mapped
        if width is None or height is None or width <= 0 or height <= 0:
            raise PatchError("invalid_value", f"不支持的纸张尺寸 {value!r}")
        section.page_width = Mm(width)
        section.page_height = Mm(height)
    elif operation.op in {"set_section_header", "set_section_footer"}:
        kind = "header" if operation.op == "set_section_header" else "footer"
        spec = value if isinstance(value, dict) else {"text": value}
        variant = str(spec.get("variant") or "default").lower()
        if variant not in {"default", "first", "even"}:
            raise PatchError("invalid_value", f"不支持的页眉页脚变体 {variant!r}")
        part = _resolve_part(section, document, kind, variant)
        if "text" in spec and spec.get("text") is not None:
            _set_part_text(part, str(spec["text"]))
        if "page_number" in spec and spec.get("page_number") is not None:
            if bool(spec["page_number"]):
                part.is_linked_to_previous = False
                if not _part_has_page_field(part):
                    if not part.paragraphs:
                        part.add_paragraph()
                    _add_page_field(part.paragraphs[0])
            else:
                _remove_page_fields(part)
        if not ({"text", "page_number"} & set(spec)):
            _set_part_text(part, str(value))
    elif operation.op == "set_page_number_format":
        spec = value if isinstance(value, dict) else {"format": value}
        pg_node = section._sectPr.find(qn("w:pgNumType"))
        if pg_node is None:
            from docx.oxml import OxmlElement

            pg_node = OxmlElement("w:pgNumType")
            section._sectPr.append(pg_node)
        format_name = spec.get("format")
        if format_name is not None:
            mapping = {
                "decimal": "decimal",
                "upperroman": "upperRoman",
                "lowerroman": "lowerRoman",
                "upperletter": "upperLetter",
                "lowerletter": "lowerLetter",
            }
            raw = str(format_name).lower()
            if raw not in mapping:
                raise PatchError("invalid_value", f"不支持的页码格式 {format_name!r}")
            pg_node.set(qn("w:fmt"), mapping[raw])
        if "start" in spec:
            if spec.get("start") is None:
                pg_node.attrib.pop(qn("w:start"), None)
            else:
                start = int(spec["start"])
                if start < 0:
                    raise PatchError("invalid_value", "起始页码不能为负数")
                pg_node.set(qn("w:start"), str(start))
    elif operation.op == "set_section_start_type":
        from docx.enum.section import WD_SECTION

        mapping = {
            "new_page": WD_SECTION.NEW_PAGE,
            "continuous": WD_SECTION.CONTINUOUS,
            "new_column": WD_SECTION.NEW_COLUMN,
            "even_page": WD_SECTION.EVEN_PAGE,
            "odd_page": WD_SECTION.ODD_PAGE,
        }
        raw = str(value).lower()
        if raw not in mapping:
            raise PatchError("invalid_value", f"不支持的分节起始方式 {value!r}")
        section.start_type = mapping[raw]
    return {
        "locator": operation.target_locator,
        "op": operation.op,
        "old": operation.old_value,
        "new": value,
    }


def _target_paragraphs(
    parsed: PatchTarget, document: Any, paragraphs: list[Any], tables: list[Any]
) -> list[Any]:
    if parsed.kind == "paragraph":
        if parsed.index >= len(paragraphs):
            raise PatchError(
                "invalid_locator",
                f"body/p[{parsed.index}] 超出文档范围（共 {len(paragraphs)} 段）",
            )
        return [paragraphs[parsed.index]]
    if parsed.kind not in {"table", "table_row", "table_cell"}:
        raise PatchError("invalid_target", f"不支持的段落目标类型 {parsed.kind}")
    if parsed.index >= len(tables):
        raise PatchError("invalid_locator", f"body/tbl[{parsed.index}] 不存在")
    table = tables[parsed.index]
    if parsed.kind == "table":
        cells = []
        seen: set[int] = set()
        for row in table.rows:
            for cell in row.cells:
                if id(cell._tc) in seen:
                    continue
                seen.add(id(cell._tc))
                cells.append(cell)
    elif parsed.kind == "table_row":
        row_index = parsed.row or 0
        if row_index >= len(table.rows):
            raise PatchError("invalid_locator", f"body/tbl[{parsed.index}].row[{row_index}] 不存在")
        cells = list(table.rows[row_index].cells)
    else:
        row_index = parsed.row or 0
        col_index = parsed.col or 0
        if row_index >= len(table.rows) or (
            row_index < 0 or col_index < 0 or col_index >= len(table.columns)
        ):
            raise PatchError(
                "invalid_locator",
                f"body/tbl[{parsed.index}].cell[{row_index},{col_index}] 不存在",
            )
        cells = [table.cell(row_index, col_index)]
    result: list[Any] = []
    seen_paragraphs: set[int] = set()
    for cell in cells:
        for paragraph in cell.paragraphs:
            if id(paragraph._p) in seen_paragraphs:
                continue
            seen_paragraphs.add(id(paragraph._p))
            result.append(paragraph)
    return result


def _apply_one(document: Any, operation: PatchOperation) -> dict[str, Any]:
    parsed = parse_target(operation.target_locator)
    kind = parsed.kind
    value = operation.new_value
    extra: dict[str, Any] = {}

    if kind == "section" or operation.op in {
        "set_margins",
        "set_page_size",
        "set_section_header",
        "set_section_footer",
        "set_page_number_format",
        "set_section_start_type",
    }:
        return _apply_section_op(document, operation, parsed)

    paragraphs, tables = _blocks(document)
    table: Any = None
    if kind in {"table", "table_row", "table_cell"}:
        if parsed.index >= len(tables):
            raise PatchError("invalid_locator", f"body/tbl[{parsed.index}] 不存在")
        table = tables[parsed.index]

    target: Any = None
    paragraph_targets: list[Any] | None = None

    if operation.op == "set_paragraph_style":
        paragraph_targets = _target_paragraphs(parsed, document, paragraphs, tables)
        name = str(value)
        try:
            style = document.styles[name]
        except KeyError as exc:
            raise PatchError("unknown_style", f"样式 {name!r} 不存在") from exc
        for paragraph in paragraph_targets:
            paragraph.style = style
    elif operation.op == "set_line_spacing":
        if kind not in {"paragraph", "table", "table_row", "table_cell"}:
            raise PatchError("invalid_target", "set_line_spacing 只能作用于正文段落或表格单元格")
        exact_value: float | None = None
        if isinstance(value, dict) and value.get("exact_pt") is not None:
            exact_value = float(str(value["exact_pt"]))
        degraded_count = 0
        for paragraph in _target_paragraphs(parsed, document, paragraphs, tables):
            if exact_value is not None:
                if _paragraph_needs_line_spacing_guard(paragraph, document):
                    # 防切图：含行内公式图/OLE 的段落若强行固定行距会削切公式，
                    # 自动降级为“最小值”（AT_LEAST）并记录原因。
                    paragraph.paragraph_format.line_spacing = Pt(exact_value)
                    paragraph.paragraph_format.line_spacing_rule = WD_LINE_SPACING.AT_LEAST
                    degraded_count += 1
                else:
                    paragraph.paragraph_format.line_spacing = Pt(exact_value)
            else:
                paragraph.paragraph_format.line_spacing = float(str(value))
        if degraded_count:
            extra.update(
                {
                    "degraded": True,
                    "degrade_reason": "inline_formula_fixed_line_spacing",
                    "line_spacing_rule": "at_least",
                    "requested_exact_pt": exact_value,
                    "degraded_paragraphs": degraded_count,
                }
            )
    elif operation.op == "set_paragraph_format":
        if kind not in {"paragraph", "table", "table_row", "table_cell"}:
            raise PatchError("invalid_target", "set_paragraph_format 只能作用于段落或单元格")
        spec: dict[str, Any] = value if isinstance(value, dict) else {}
        for target_paragraph in _target_paragraphs(parsed, document, paragraphs, tables):
            fmt = target_paragraph.paragraph_format
            if spec.get("alignment") is not None:
                name = str(spec["alignment"]).lower()
                alignment = _ALIGNMENTS.get(name)
                if alignment is None:
                    raise PatchError("invalid_value", f"不支持的对齐方式 {spec['alignment']!r}")
                fmt.alignment = alignment
            if spec.get("space_before_pt") is not None:
                fmt.space_before = Pt(float(spec["space_before_pt"]))
            if spec.get("space_after_pt") is not None:
                fmt.space_after = Pt(float(spec["space_after_pt"]))
            if spec.get("first_line_indent_pt") is not None:
                fmt.first_line_indent = Pt(float(spec["first_line_indent_pt"]))
            if spec.get("left_indent_pt") is not None:
                fmt.left_indent = Pt(float(spec["left_indent_pt"]))
            if spec.get("hanging_indent_pt") is not None:
                hanging = Pt(float(spec["hanging_indent_pt"]))
                left = fmt.left_indent or hanging
                fmt.left_indent = left
                fmt.first_line_indent = -hanging
            if spec.get("keep_with_next") is not None:
                fmt.keep_with_next = bool(spec["keep_with_next"])
    elif operation.op == "set_table_alignment":
        if kind != "table":
            raise PatchError("invalid_target", "set_table_alignment 只能作用于表格")
        name = str(value).lower()
        if name not in {"left", "center", "right", "justify"}:
            raise PatchError("invalid_value", f"不支持的表格对齐方式 {value!r}")
        jc = _tbl_pr(table).get_or_add_jc()
        jc.set(qn("w:val"), "both" if name == "justify" else name)
    elif operation.op == "set_table_header_repeat":
        if kind != "table":
            raise PatchError("invalid_target", "set_table_header_repeat 只能作用于表格")
        if not table.rows:
            raise PatchError("invalid_target", "空表格不能设置重复标题行")
        tr_pr = table.rows[0]._tr.get_or_add_trPr()
        header = tr_pr.find(qn("w:tblHeader"))
        if bool(value):
            if header is None:
                from docx.oxml import OxmlElement

                header = OxmlElement("w:tblHeader")
                tr_pr.append(header)
            header.set(qn("w:val"), "true")
        elif header is not None:
            tr_pr.remove(header)
    elif operation.op == "set_table_borders":
        if kind != "table":
            raise PatchError("invalid_target", "set_table_borders 只能作用于表格")
        style = str(value.get("style") if isinstance(value, dict) else value or "three_line")
        if style != "three_line":
            raise PatchError("invalid_value", f"不支持的表格边框样式 {style!r}")
        _set_three_line_borders(table)
    elif operation.op == "set_run_font":
        if kind not in {"paragraph", "table", "table_row", "table_cell"}:
            raise PatchError("invalid_target", "set_run_font 只能作用于段落或表格")
        spec = value if isinstance(value, dict) else {"size_pt": value}
        for target_paragraph in _target_paragraphs(parsed, document, paragraphs, tables):
            # 保存所有 run（含对象 run）原有 w:position 下沉偏移，改完逐一核对并恢复。
            # 必须保留 run 代理引用，不能用 id(run) 做键——lxml 代理回收后 id 会复用。
            runs = list(target_paragraph._p.iter(qn("w:r")))
            positions = [(run_el, _position_value(run_el)) for run_el in runs]
            # Paragraph.runs 不包含超链接/修订/sdt 里的嵌套 run；直接遍历 w:r。
            for run_element in runs:
                if _run_has_embedded_object(run_element):
                    # 仅修改文字 run：图片/OLE/公式 run 的字体与 w:position 严格不动。
                    continue
                run = Run(run_element, target_paragraph)
                if spec.get("size_pt") is not None:
                    run.font.size = Pt(float(spec["size_pt"]))
                if spec.get("font_cn"):
                    _set_east_asia(run, str(spec["font_cn"]))
                if spec.get("font_en"):
                    run.font.name = str(spec["font_en"])
                if spec.get("bold") is not None:
                    run.font.bold = bool(spec["bold"])
            for run_element, original in positions:
                if original is not None and _position_value(run_element) != original:
                    _restore_run_position(run_element, original)
    elif operation.op == "rewrite_paragraph":
        if kind != "paragraph":
            raise PatchError("invalid_target", "rewrite_paragraph 只能作用于正文段落")
        target = _target_paragraphs(parsed, document, paragraphs, tables)[0]
        if not hasattr(target, "runs"):
            raise PatchError("invalid_target", "rewrite_paragraph 只能作用于正文段落")
        text = str(value)
        non_object_unsafe = (
            ("w:footnoteReference", "footnote"),
            ("w:endnoteReference", "endnote"),
            ("w:hyperlink", "hyperlink"),
            ("w:fldSimple", "field"),
            ("w:instrText", "field"),
            ("w:fldChar", "field"),
            ("w:bookmarkStart", "bookmark"),
            ("w:bookmarkEnd", "bookmark"),
            ("w:commentRangeStart", "comment"),
            ("w:commentRangeEnd", "comment"),
            ("w:commentReference", "comment"),
            ("w:txbxContent", "textbox"),
            ("w:ins", "tracked_change"),
            ("w:del", "tracked_change"),
            ("w:sdt", "sdt"),
        )
        for tag, reason in non_object_unsafe:
            if any(True for _ in target._p.iter(qn(tag))):
                raise PatchError(
                    f"unsafe_rewrite_{reason}",
                    f"段落含 {reason}，不能整段重写，需人工处理",
                    details={"locator": operation.target_locator, "reason": reason},
                )
        has_drawing = any(
            True for tag in ("w:drawing", "pic:pic", "w:pict") for _ in target._p.iter(qn(tag))
        )
        has_ole = any(True for _ in target._p.iter(qn("w:object")))
        has_formula = any(
            True for tag in ("m:oMath", "m:oMathPara") for _ in target._p.iter(qn(tag))
        )
        if has_drawing or has_ole or has_formula:
            if not (target.text or "").strip():
                reason = "drawing" if has_drawing else ("object" if has_ole else "formula")
                raise PatchError(
                    f"unsafe_rewrite_{reason}",
                    f"段落含 {reason}，不能整段重写，需人工处理",
                    details={"locator": operation.target_locator, "reason": reason},
                )
            # 混合段落：文字可改写，行内公式图/OLE/OMML 用占位符原位回填。
            _rewrite_mixed_paragraph(target, text, operation)
            return {
                "locator": operation.target_locator,
                "op": operation.op,
                "old": operation.old_value,
                "new": value,
                **extra,
            }
        # 保留第一个 run 的字符格式与段落样式，删除其余 run；这是有意的取舍：
        # 段落级润色不重建行内格式（引用上标等），避免把格式信息猜错。
        if target.runs:
            target.runs[0].text = text
            for run in target.runs[1:]:
                run._element.getparent().remove(run._element)
        else:
            target.add_run(text)
        if target.text != text:
            raise PatchError("rewrite_failed", "段落文本没有按预期写入")
    elif operation.op == "rewrite_textbox":
        if kind != "paragraph":
            raise PatchError("invalid_target", "rewrite_textbox 只能作用于正文段落")
        target = _target_paragraphs(parsed, document, paragraphs, tables)[0]
        if not hasattr(target, "runs"):
            raise PatchError("invalid_target", "rewrite_textbox 只能作用于正文段落")
        # 图题注可能被放进浮动文本框（w:txbxContent），它不是正文段落的一部分。
        # 这里按"旧文字"在该段落的所有文本框里定位并改写；AlternateContent 的
        # Choice/Fallback 两份副本都要改，否则 Word 可能显示没改的那份。
        old = str(operation.old_value or "").strip()
        new = str(value)
        rewritten = 0
        for box in target._p.iter(qn("w:txbxContent")):
            for candidate in box.findall(qn("w:p")):
                nodes = list(candidate.iter(qn("w:t")))
                current = "".join(node.text or "" for node in nodes).strip()
                if current != old:
                    continue
                if nodes:
                    nodes[0].text = new
                    nodes[0].set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
                    for extra in nodes[1:]:
                        extra.text = ""  # pyright: ignore[reportAttributeAccessIssue]
                else:
                    from docx.text.paragraph import Paragraph

                    Paragraph(candidate, target._parent).add_run(new)
                rewritten += 1
        if rewritten == 0:
            raise PatchError("textbox_caption_missing", f"文本框里找不到题注 {old!r}")
    elif operation.op == "delete_paragraph":
        if kind != "paragraph":
            raise PatchError("invalid_target", "delete_paragraph 只能作用于正文段落")
        target = _target_paragraphs(parsed, document, paragraphs, tables)[0]
        # 删除整段（含其中的图片/公式）；调用方负责按倒序给出删除操作，
        # 否则后面的 p[i] 会因序号前移而指向错误段落。
        # 先做安全判定：分节符/分页符/对象/域/书签/文本框一律不删。
        reason = _unsafe_delete_reason(target._element)
        if reason is not None:
            raise PatchError(
                f"unsafe_delete_{reason}",
                "该段落含分节符/分页符/对象/域/书签/文本框，删除会破坏版式，需人工处理",
                details={"locator": operation.target_locator, "reason": reason},
            )
        parent = target._element.getparent()
        if parent is None:
            raise PatchError("delete_failed", "段落没有父节点，无法删除")
        parent.remove(target._element)
    else:  # pragma: no cover - 构造时已校验
        raise PatchError("unsupported_operation", operation.op)

    return {
        "locator": operation.target_locator,
        "op": operation.op,
        "old": operation.old_value,
        "new": value,
        **extra,
    }


def _has_updateable_fields(document: Any) -> bool:
    import re

    pattern = re.compile(r"\b(?:TOC|REF|PAGEREF)\b", re.IGNORECASE)
    for instr in document.element.body.iter(qn("w:instrText")):
        if pattern.search(instr.text or ""):
            return True
    for simple in document.element.body.iter(qn("w:fldSimple")):
        if pattern.search(simple.get(qn("w:instr")) or ""):
            return True
    return False


def _enable_update_fields(document: Any) -> None:
    from docx.oxml import OxmlElement

    settings = document.settings.element
    existing = settings.find(qn("w:updateFields"))
    if existing is None:
        existing = OxmlElement("w:updateFields")
        settings.append(existing)
    existing.set(qn("w:val"), "true")


def _normalize_zip(path: Path) -> None:
    """重写 zip 条目时间戳，保证同一计划产出**字节稳定**的 DOCX。

    python-docx 保存时把 zip 条目时间写成"当前时间"，会让同一份补丁产出不同哈希；
    幂等（0.4 验收）要求重复执行不产生漂移，所以这里统一成固定时间。
    """
    import zipfile

    with zipfile.ZipFile(path) as source_zip:
        items = sorted(
            (info.filename, source_zip.read(info.filename)) for info in source_zip.infolist()
        )
    tmp = path.with_name(path.name + ".normalized")
    try:
        with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_DEFLATED) as target_zip:
            for name, data in items:
                info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
                info.compress_type = zipfile.ZIP_DEFLATED
                info.external_attr = 0o600 << 16
                target_zip.writestr(info, data)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def apply_patch(*, source: Path, target: Path, operations: list[PatchOperation]) -> PatchOutcome:
    """把 operations 应用到 source，写出 target。失败时删除 target。"""
    if not operations:
        raise PatchError("empty_plan", "补丁计划为空")

    document = docx.Document(str(source))
    before_counts, before_media = _object_fingerprint(document)
    changes = []
    try:
        # 非删除操作先按原顺序执行；删除统一按原段落索引降序执行，
        # 避免前一处删除导致后续 locator 下标前移而误删/误改其他段落。
        deletes: list[PatchOperation] = []
        for operation in operations:
            if operation.op == "delete_paragraph":
                deletes.append(operation)
            else:
                changes.append(_apply_one(document, operation))
        unique_deletes: list[tuple[int, PatchOperation]] = []
        seen_indexes: set[int] = set()
        for operation in deletes:
            kind, index = parse_locator(operation.target_locator)
            if kind != "paragraph":
                changes.append(_apply_one(document, operation))
                continue
            if index in seen_indexes:
                continue
            seen_indexes.add(index)
            unique_deletes.append((index, operation))
        for _index, operation in sorted(unique_deletes, key=lambda item: item[0], reverse=True):
            changes.append(_apply_one(document, operation))
        _auto_keep_figure_paragraphs(document)
        # 写盘前硬校验：图片/OLE/OMML 节点数只增不减（本引擎不会新增），
        # 媒体与嵌入对象哈希必须与原件一致；否则拒绝落盘。
        after_counts, after_media = _object_fingerprint(document)
        _verify_object_integrity(before_counts, before_media, after_counts, after_media)
        if _has_updateable_fields(document):
            _enable_update_fields(document)
        document.save(str(target))
        _normalize_zip(target)
        payload = target.read_bytes()
    except PatchError:
        target.unlink(missing_ok=True)
        raise
    except Exception as exc:
        target.unlink(missing_ok=True)
        raise PatchError("patch_failed", f"写入失败：{type(exc).__name__}") from exc

    return PatchOutcome(
        sha256=hashlib.sha256(payload).hexdigest(),
        size_bytes=len(payload),
        changes=tuple(changes),
    )


__all__ = [
    "PATCHABLE_OPS",
    "InlinePlaceholder",
    "PatchError",
    "PatchOperation",
    "PatchOutcome",
    "PlaceholderExtraction",
    "apply_patch",
    "extract_inline_placeholders",
    "parse_locator",
]
