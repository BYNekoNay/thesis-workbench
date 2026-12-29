"""DOCX 对象守卫：行内公式/OLE/VML 占位符提取、混合段落保真重写与保存前完整性校验。

从 :mod:`docx_engine.patches` 抽离，供 patches 继续重导出所有公开符号。
"""

from __future__ import annotations

import copy
import hashlib
import re
from dataclasses import dataclass
from typing import Any

from docx.oxml import OxmlElement
from docx.oxml.ns import qn


class PatchError(Exception):
    def __init__(self, code: str, message: str, *, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}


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


def _rewrite_mixed_paragraph(target: Any, text: str, operation: Any) -> None:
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


def _paragraph_line_spacing_guard_reason(paragraph: Any, document: Any) -> str | None:
    """返回行距防切图原因码；普通插图与公式图同样保护，仅细分原因。"""
    from docx_engine.parser import _paragraph_image_objects

    objects = _paragraph_image_objects(paragraph, document)
    if not objects:
        return None
    text = (paragraph.text or "").strip()
    has_embedded_figure = False
    for obj in objects:
        role = obj.get("role")
        if role in ("inline_formula", "display_formula"):
            return "inline_formula_fixed_line_spacing"
        if role == "figure" and not obj.get("is_floating") and text:
            has_embedded_figure = True
    if has_embedded_figure:
        return "embedded_object_fixed_line_spacing"
    return None


def _paragraph_needs_line_spacing_guard(paragraph: Any, document: Any) -> bool:
    """兼容旧调用：段落是否需要行距防切图保护。"""
    return _paragraph_line_spacing_guard_reason(paragraph, document) is not None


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


__all__ = [
    "InlinePlaceholder",
    "PatchError",
    "PlaceholderExtraction",
    "extract_inline_placeholders",
]
