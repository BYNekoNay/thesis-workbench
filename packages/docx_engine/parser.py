"""DOCX 解析：节、页边距、命名样式、段落、表格、图片、公式、页眉页脚。

只做**结构读取**，不做判断：标题层级、题注候选、公式存在性都是"观察到的事实"，
是否合格由规则引擎（U-005）决定。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from zipfile import BadZipFile

import docx
from docx.enum.style import WD_STYLE_TYPE
from docx.enum.text import WD_LINE_SPACING
from docx.opc.exceptions import PackageNotFoundError
from docx.oxml.ns import qn
from docx.table import Table, _Cell
from docx.text.paragraph import Paragraph

from document_ir import (
    DocumentIR,
    DocumentNode,
    DocumentParseError,
    NodeKind,
    SectionInfo,
    SourceInfo,
    SourceLocator,
)

PARSER = "python-docx"
PARSER_VERSION = getattr(docx, "__version__", "1.1")
MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
MAX_NODES = 4000
MAX_TEXT = 2000

_HEADING_HINT = re.compile(r"(heading|标题|title)", re.IGNORECASE)
_CAPTION_HINT = re.compile(r"^\s*(图|表|式)\s*[（(]?[\d一二三四五六七八九十]")
# PAGE 域（不含 NUMPAGES）；页码缺失是常见的人工项。
_PAGE_FIELD = re.compile(r"\bPAGE\b", re.IGNORECASE)
# TOC 域：自动目录；只有文字“目录”不代表目录能更新。
_TOC_FIELD = re.compile(r"\bTOC\b", re.IGNORECASE)


def _emu_to_mm(value: Any) -> float | None:
    if value is None:
        return None
    try:
        return round(int(value) / 36000, 1)
    except (TypeError, ValueError):
        return None


def _start_type_name(value: Any) -> str | None:
    """分节起始方式统一成小写名字（new_page/continuous/even_page/...）。"""
    if value is None:
        return None
    return str(getattr(value, "name", None) or value).lower()


def _part_has_page_field(part: Any) -> bool:
    """页眉/页脚里是否有 PAGE 域；NUMPAGES 不算页码。"""
    element = part._element
    for instr in element.iter(qn("w:instrText")):
        if _PAGE_FIELD.search(instr.text or ""):
            return True
    for simple in element.iter(qn("w:fldSimple")):
        if _PAGE_FIELD.search(simple.get(qn("w:instr")) or ""):
            return True
    return False


def _page_number_format(section: Any, *, has_page_number: bool = True) -> str | None:
    """页码格式；无 pgNumType 时：有页码的节按 Word 默认 decimal，无页码节返回 None。"""
    node = section._sectPr.find(qn("w:pgNumType"))
    if node is None:
        return "decimal" if has_page_number else None
    value = node.get(qn("w:fmt"))
    return str(value).lower() if value else ("decimal" if has_page_number else None)


def _page_number_start(section: Any) -> int | None:
    node = section._sectPr.find(qn("w:pgNumType"))
    if node is None:
        return None
    value = node.get(qn("w:start"))
    return int(value) if value is not None and value.lstrip("-").isdigit() else None


def _part_text(part: Any) -> str:
    return " ".join(p.text.strip() for p in part.paragraphs if p.text.strip())


def _has_even_odd_headers(document: Any) -> bool:
    node = document.settings.element.find(qn("w:evenAndOddHeaders"))
    if node is None:
        return False
    return (node.get(qn("w:val")) or "true").lower() not in _NIL_BORDERS


def _has_toc_field(document: Any) -> bool:
    body = document.element.body
    for instr in body.iter(qn("w:instrText")):
        if _TOC_FIELD.search(instr.text or ""):
            return True
    for simple in body.iter(qn("w:fldSimple")):
        if _TOC_FIELD.search(simple.get(qn("w:instr")) or ""):
            return True
    return False


def _effective_footer(sections: Any, index: int) -> Any:
    """返回第 index 节实际生效的页脚：链接到前一节时沿链回溯。"""
    current = index
    while current > 0:
        footer = sections[current].footer
        if not footer.is_linked_to_previous:
            return footer
        current -= 1
    return sections[current].footer


def _line_rule_name(value: Any) -> str | None:
    if value is None:
        return None
    name = getattr(value, "name", None) or str(value)
    return str(name).lower()


def _outline_level_from_element(element: Any) -> int | None:
    p_pr = getattr(element, "pPr", None)
    if p_pr is None:
        return None
    outline = p_pr.find(qn("w:outlineLvl"))
    if outline is None:
        return None
    value = outline.get(qn("w:val"))
    if value is not None and value.isdigit():
        return int(value) + 1
    return None


def _heading_level(paragraph: Paragraph) -> int | None:
    style = paragraph.style
    if style is None:
        return None
    name = style.name or ""
    if _HEADING_HINT.search(name):
        match = re.search(r"(\d+)", name)
        return int(match.group(1)) if match else 1
    p_pr = paragraph._p.pPr
    if p_pr is not None:
        outline = p_pr.find(qn("w:outlineLvl"))
        if outline is not None:
            value = outline.get(qn("w:val"))
            if value is not None and value.isdigit():
                return int(value) + 1
    current: Any = style
    seen: set[int] = set()
    while current is not None and id(current.element) not in seen:
        seen.add(id(current.element))
        level = _outline_level_from_element(current.element)
        if level is not None:
            return level
        current = current.base_style
    return None


def _length_pt(value: Any) -> float | None:
    if value is None:
        return None
    try:
        return round(float(value.pt), 2)  # type: ignore[attr-defined]
    except (AttributeError, TypeError, ValueError):
        return None


def _rfonts(element: Any) -> tuple[str | None, str | None]:
    """返回 (拉丁字体, 中文字体)。OOXML 把中文字体单独放在 w:eastAsia。"""
    r_pr = getattr(element, "rPr", None)
    if r_pr is None:
        return None, None
    r_fonts = r_pr.find(qn("w:rFonts"))
    if r_fonts is None:
        return None, None
    return r_fonts.get(qn("w:ascii")), r_fonts.get(qn("w:eastAsia"))


def _alignment_name(value: Any) -> str | None:
    """对齐方式统一成小写名字（left/center/right/justify）；未设置时为 None。"""
    if value is None:
        return None
    name = getattr(value, "name", None) or str(value)
    return str(name).lower()


def _style_own_typography(style: Any) -> dict[str, Any]:
    latin, east = _rfonts(style.element)
    fmt = style.paragraph_format
    line = fmt.line_spacing
    exact = fmt.line_spacing_rule == WD_LINE_SPACING.EXACTLY
    return {
        "font_latin": latin or style.font.name,
        "font_cn": east,
        "size_pt": _length_pt(style.font.size),
        "bold": style.font.bold,
        "line_spacing": line if isinstance(line, float) else None,
        "line_spacing_pt": _length_pt(line) if exact else None,
        "line_spacing_rule": _line_rule_name(fmt.line_spacing_rule),
        "first_line_indent_pt": _length_pt(fmt.first_line_indent),
        "left_indent_pt": _length_pt(fmt.left_indent),
        "hanging_indent_pt": (
            -float(fmt.first_line_indent.pt)
            if fmt.first_line_indent is not None and fmt.first_line_indent.pt < 0
            else None
        ),
        "alignment": _alignment_name(fmt.alignment),
        "space_before_pt": _length_pt(fmt.space_before),
        "space_after_pt": _length_pt(fmt.space_after),
        "keep_with_next": fmt.keep_with_next,
    }


def _doc_defaults(document: Any) -> dict[str, Any]:
    """解析 w:docDefaults 的字号/字体与段落格式，作为样式链末端兜底。"""
    defaults: dict[str, Any] = {}
    styles_element = document.styles.element
    doc_defaults = styles_element.find(qn("w:docDefaults"))
    if doc_defaults is None:
        return defaults
    r_pr_default = doc_defaults.find(qn("w:rPrDefault"))
    if r_pr_default is not None:
        r_pr = r_pr_default.find(qn("w:rPr"))
        if r_pr is not None:
            r_fonts = r_pr.find(qn("w:rFonts"))
            if r_fonts is not None:
                defaults["font_latin"] = r_fonts.get(qn("w:ascii"))
                defaults["font_cn"] = r_fonts.get(qn("w:eastAsia"))
            size = r_pr.find(qn("w:sz"))
            if size is not None and (size.get(qn("w:val")) or "").isdigit():
                defaults["size_pt"] = round(float(size.get(qn("w:val")) or 0) / 2, 2)
            bold = r_pr.find(qn("w:b"))
            if bold is not None:
                defaults["bold"] = (bold.get(qn("w:val")) or "true").lower() not in {
                    "0",
                    "false",
                    "off",
                }
    p_pr_default = doc_defaults.find(qn("w:pPrDefault"))
    if p_pr_default is not None:
        p_pr = p_pr_default.find(qn("w:pPr"))
        if p_pr is not None:
            spacing = p_pr.find(qn("w:spacing"))
            if spacing is not None:
                line = spacing.get(qn("w:line"))
                line_rule = spacing.get(qn("w:lineRule")) or "auto"
                if line is not None and line.isdigit():
                    if line_rule == "exact":
                        defaults["line_spacing_pt"] = round(float(line) / 20, 2)
                        defaults["line_spacing_rule"] = "exactly"
                    elif line_rule == "auto":
                        defaults["line_spacing"] = round(float(line) / 240, 2)
            jc = p_pr.find(qn("w:jc"))
            if jc is not None:
                defaults["alignment"] = _TABLE_JC.get(str(jc.get(qn("w:val")) or "").lower())
    return defaults


def _style_typography(style: Any, doc_defaults: dict[str, Any] | None = None) -> dict[str, Any]:
    chain: list[Any] = []
    current: Any = style
    seen: set[int] = set()
    while current is not None and id(current.element) not in seen:
        seen.add(id(current.element))
        chain.append(current)
        current = current.base_style
    merged: dict[str, Any] = {}
    if doc_defaults:
        merged.update({key: value for key, value in doc_defaults.items() if value is not None})
    for item in reversed(chain):
        own = _style_own_typography(item)
        for key, value in own.items():
            if value is not None:
                merged[key] = value
    return {
        "font_latin": merged.get("font_latin"),
        "font_cn": merged.get("font_cn"),
        "size_pt": merged.get("size_pt"),
        "bold": merged.get("bold"),
        "line_spacing": merged.get("line_spacing"),
        "line_spacing_pt": merged.get("line_spacing_pt"),
        "line_spacing_rule": merged.get("line_spacing_rule"),
        "first_line_indent_pt": merged.get("first_line_indent_pt"),
        "left_indent_pt": merged.get("left_indent_pt"),
        "hanging_indent_pt": merged.get("hanging_indent_pt"),
        "alignment": merged.get("alignment"),
        "space_before_pt": merged.get("space_before_pt"),
        "space_after_pt": merged.get("space_after_pt"),
        "keep_with_next": merged.get("keep_with_next"),
    }


def _paragraph_typography(paragraph: Paragraph) -> dict[str, Any]:
    fonts_cn: list[str] = []
    fonts_latin: list[str] = []
    sizes: list[float] = []
    bold_values: list[bool] = []
    for run in paragraph.runs:
        latin, east = _rfonts(run._element)
        if east:
            fonts_cn.append(east)
        if latin:
            fonts_latin.append(latin)
        if run.font.name:
            fonts_latin.append(run.font.name)
        size = _length_pt(run.font.size)
        if size is not None:
            sizes.append(size)
        if run.font.bold is not None:
            bold_values.append(bool(run.font.bold))

    fmt = paragraph.paragraph_format
    line = fmt.line_spacing
    exact = fmt.line_spacing_rule == WD_LINE_SPACING.EXACTLY
    alignment = _alignment_name(fmt.alignment)
    if alignment is None and paragraph.style is not None:
        alignment = _alignment_name(paragraph.style.paragraph_format.alignment)
    first_indent = _length_pt(fmt.first_line_indent)
    return {
        "fonts_cn": sorted(set(fonts_cn)),
        "fonts_latin": sorted(set(fonts_latin)),
        "sizes_pt": sorted(set(sizes)),
        "bold_any": any(bold_values),
        # 显式设置 w:b w:val="0" 时 bold_values 全为 False；必须记下“显式取消”，
        # 否则审计会误回退到父样式 Heading 1 的 bold=True，反复报“不应加粗”。
        "bold_all": all(bold_values) if bold_values else None,
        "line_spacing": line if isinstance(line, float) else None,
        "line_spacing_pt": _length_pt(line) if exact else None,
        "line_spacing_rule": _line_rule_name(fmt.line_spacing_rule),
        "first_line_indent_pt": first_indent,
        "left_indent_pt": _length_pt(fmt.left_indent),
        "hanging_indent_pt": -first_indent
        if first_indent is not None and first_indent < 0
        else None,
        "alignment": alignment,
        "space_before_pt": _length_pt(fmt.space_before),
        "space_after_pt": _length_pt(fmt.space_after),
        "keep_with_next": fmt.keep_with_next,
    }


def _caption_candidate(text: str) -> bool:
    """题注候选：短、不带句末标点、以 图/表/式 开头。

    长句子（如"式（3.2）表示的线性规划，称为……"）是正文，不是题注。
    """
    raw = (text or "").strip()
    if not raw or len(raw) > 40:
        return False
    if raw.endswith(("。", "；", "，", ",", "：", ":", "！", "？", "?")):
        return False
    return bool(_CAPTION_HINT.match(raw))


def _textbox_captions(paragraph: Paragraph) -> list[str]:
    """提取段落里图形文本框中的题注文字。

    有些学校的模板把图题注放进浮动文本框（``w:txbxContent``），它不属于正文段落，
    常规解析看不到。这里只登记"像题注"的文字，供编号检查/修复改写文本框内容。
    ``mc:AlternateContent`` 会同时保留 Choice 与 Fallback 两份，按文字去重。
    """
    captions: list[str] = []
    for box in paragraph._p.iter(qn("w:txbxContent")):
        for candidate in box.findall(qn("w:p")):
            text = "".join(node.text or "" for node in candidate.iter(qn("w:t"))).strip()
            if text and _caption_candidate(text) and text not in captions:
                captions.append(text)
    return captions


_TABLE_JC = {
    "left": "left",
    "start": "left",
    "center": "center",
    "right": "right",
    "end": "right",
    "both": "justify",
    "distribute": "distribute",
}
_NIL_BORDERS = {"nil", "none", "0", "false", "off"}


_MC_FALLBACK_TAG = "{http://schemas.openxmlformats.org/markup-compatibility/2006}Fallback"


def _in_mc_fallback(element: Any) -> bool:
    parent = element.getparent()
    while parent is not None:
        if parent.tag == _MC_FALLBACK_TAG:
            return True
        parent = parent.getparent()
    return False


_VML_IMAGE_TAG = "{urn:schemas-microsoft-com:vml}imagedata"
_VML_SHAPE_TAG = "{urn:schemas-microsoft-com:vml}shape"
_OLE_OBJECT_TAG = "{urn:schemas-microsoft-com:office:office}OLEObject"
_TXBX_TAG = qn("w:txbxContent")
_ANCHOR_TAG = qn("wp:anchor")
_INLINE_TAG = qn("wp:inline")
_OBJECT_TAGS = (qn("pic:pic"), qn("w:pict"), qn("w:object"))

# 行内公式图判定阈值（单位 pt）：高 ≤ 50、宽 ≤ 300 的小对象视为“公式型”对象；
# MathType/WPS 常见的 OLE 对象与 .wmf/.emf 矢量预览同样按公式型处理。
_FORMULA_MAX_HEIGHT_PT = 50.0
_FORMULA_MAX_WIDTH_PT = 300.0
_FORMULA_MEDIA_EXTS = {".wmf", ".emf"}
_EQUATION_NUMBER_ONLY_RE = re.compile(r"^[（(]\s*\d+(?:\s*[-–—.]\s*\d+)*\s*[）)]$")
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


def _run_position(run: Any) -> int | None:
    """读取承载对象的 run 上的 ``w:rPr/w:position``（半磅，下沉为正/上浮为负）。"""
    if run is None:
        return None
    r_pr = run.find(qn("w:rPr"))
    if r_pr is None:
        return None
    node = r_pr.find(qn("w:position"))
    if node is None:
        return None
    raw = node.get(qn("w:val"))
    if raw is None:
        return None
    try:
        return int(float(raw))
    except ValueError:
        return None


def _vml_style_size(style: str | None) -> tuple[float | None, float | None]:
    if not style:
        return None, None
    found: dict[str, float] = {}
    for match in _VML_LENGTH_RE.finditer(style):
        unit = (match.group(3) or "pt").lower()
        try:
            found[match.group(1).lower()] = float(match.group(2)) * _VML_PT_FACTOR[unit]
        except (ValueError, KeyError):
            continue
    return found.get("width"), found.get("height")


def _media_path(document: Any, rel_id: str | None) -> str | None:
    if not rel_id:
        return None
    related = getattr(getattr(document, "part", None), "related_parts", None)
    if related is None:
        return None
    part = related.get(rel_id)
    if part is None:
        return None
    name = str(part.partname)
    return name[len("/word/") :] if name.startswith("/word/") else name.lstrip("/")


def _media_ext(source: str | None) -> str | None:
    if not source:
        return None
    lowered = source.lower()
    for ext in (
        ".emf",
        ".wmf",
        ".png",
        ".jpg",
        ".jpeg",
        ".gif",
        ".bmp",
        ".tiff",
        ".tif",
        ".svg",
        ".bin",
    ):
        if lowered.endswith(ext):
            return ".jpg" if ext == ".jpeg" else ext
    return None


def _ancestor_tag(element: Any, tags: tuple[str, ...], stop: Any) -> Any | None:
    parent = element.getparent()
    while parent is not None and parent is not stop:
        if parent.tag in tags:
            return parent
        parent = parent.getparent()
    return None


def _drawing_extent_pt(
    element: Any, paragraph: Paragraph, in_textbox: bool
) -> tuple[float | None, float | None]:
    container = _ancestor_tag(element, (_ANCHOR_TAG, _INLINE_TAG), paragraph._p)
    if in_textbox:
        # 文本框内图片只认文本框内部自己的 inline/anchor，不继承外层文本框形状的尺寸。
        parent = element.getparent()
        txbx = _ancestor_tag(element, (_TXBX_TAG,), paragraph._p)
        container = None
        while parent is not None and parent is not paragraph._p and parent is not txbx:
            if parent.tag in (_ANCHOR_TAG, _INLINE_TAG):
                container = parent
                break
            parent = parent.getparent()
    if container is not None:
        extent = container.find(qn("wp:extent"))
        if extent is not None:
            cx, cy = extent.get("cx"), extent.get("cy")
            if cx is not None or cy is not None:
                width = float(cx) / 12700.0 if cx is not None else None
                height = float(cy) / 12700.0 if cy is not None else None
                return width, height
    for ext_el in element.iter(qn("a:ext")):
        cx, cy = ext_el.get("cx"), ext_el.get("cy")
        if cx is not None and cy is not None:
            return float(cx) / 12700.0, float(cy) / 12700.0
    return None, None


def _vml_size_near(element: Any, paragraph: Paragraph) -> tuple[float | None, float | None]:
    shape: Any = None
    if element.tag == _VML_SHAPE_TAG:
        shape = element
    else:
        shape = next(element.iter(_VML_SHAPE_TAG), None)
        if shape is None:
            shape = _ancestor_tag(element, (_VML_SHAPE_TAG,), paragraph._p)
    if shape is not None:
        width, height = _vml_style_size(shape.get("style"))
        if width is not None or height is not None:
            return width, height
    return None, None


def _is_formula_like(
    kind: str, ext: str | None, width_pt: float | None, height_pt: float | None
) -> bool:
    if kind == "ole" or (ext or "") in _FORMULA_MEDIA_EXTS:
        return True
    if height_pt is not None and height_pt <= _FORMULA_MAX_HEIGHT_PT:
        return width_pt is None or width_pt <= _FORMULA_MAX_WIDTH_PT
    return False


def _classify_object_role(
    *,
    kind: str,
    ext: str | None,
    width_pt: float | None,
    height_pt: float | None,
    is_floating: bool,
    in_textbox: bool,
    paragraph_text: str,
) -> str:
    """按位置与尺寸把段落内图片对象分为 inline_formula / display_formula / figure。

    - 文本框里的图、浮动的大图按普通插图处理；
    - OLE 对象（老版 MathType/WPS）、.wmf/.emf 矢量预览或高 ≤50pt 且宽 ≤300pt 的小对象为“公式型”；
    - 公式型对象夹在正文文字中（前后有正文而非只有式号）→ inline_formula；
    - 公式型对象独行、仅带 ``(3-1)`` 式号，或独立成段的公式图 → display_formula；
    - 其余（尺寸较大的普通插图）→ figure。
    """
    if in_textbox:
        return "figure"
    text = (paragraph_text or "").strip()
    number_only = bool(_EQUATION_NUMBER_ONLY_RE.fullmatch(text))
    has_surrounding_prose = bool(text) and not number_only
    formula_like = _is_formula_like(kind, ext, width_pt, height_pt)
    if is_floating:
        # 浮动公式对象（少见）仍按公式处理，其余浮动图归普通插图。
        return (
            "display_formula"
            if formula_like and text and (number_only or ext in _FORMULA_MEDIA_EXTS)
            else "figure"
        )
    if formula_like:
        if has_surrounding_prose:
            return "inline_formula"
        return "display_formula"
    if number_only:
        # 独行对象 + 仅有 (3-1) 式号的段落，按独立公式图处理。
        return "display_formula"
    return "figure"


def _paragraph_image_objects(paragraph: Paragraph, document: Any) -> list[dict[str, Any]]:
    """按 OOXML 顺序识别段落内全部图片类对象（wp:inline / wp:anchor / VML / OLE / 文本框内图）。

    忽略 mc:Fallback 重复副本，避免 Word 兼容副本导致重复计数。
    """
    objects: list[dict[str, Any]] = []
    paragraph_text = paragraph.text or ""
    for element in paragraph._p.iter(*_OBJECT_TAGS):
        if _in_mc_fallback(element):
            continue
        tag = element.tag
        if tag == qn("pic:pic"):
            if _ancestor_tag(element, (qn("w:pict"), qn("w:object")), paragraph._p) is not None:
                continue
            kind = "picture"
        elif tag == qn("w:pict"):
            if any(True for _ in element.iter(_OLE_OBJECT_TAG)):
                # w:pict 包裹 OLE 时以 w:object 为准，避免重复计数。
                continue
            if _ancestor_tag(element, (qn("w:object"),), paragraph._p) is not None:
                continue
            kind = "vml"
        else:
            kind = "ole"

        in_textbox = _ancestor_tag(element, (_TXBX_TAG,), paragraph._p) is not None
        is_floating = in_textbox
        if not is_floating:
            if _ancestor_tag(element, (_ANCHOR_TAG,), paragraph._p) is not None:
                is_floating = True
            else:
                for shape in element.iter(_VML_SHAPE_TAG):
                    style = (shape.get("style") or "").replace(" ", "").lower()
                    if "position:absolute" in style or "mso-position-horizontal" in style:
                        is_floating = True
                    break

        source: str | None = None
        prog_id: str | None = None
        width_pt: float | None = None
        height_pt: float | None = None
        if kind == "picture":
            blips = list(element.iter(qn("a:blip")))
            embed = blips[0].get(qn("r:embed")) if blips else None
            source = _media_path(document, embed)
            width_pt, height_pt = _drawing_extent_pt(element, paragraph, in_textbox)
        elif kind == "vml":
            imagedata = list(element.iter(_VML_IMAGE_TAG))
            embed = imagedata[0].get(qn("r:id")) if imagedata else None
            source = _media_path(document, embed)
            style = element.get("style") or ""
            width_pt, height_pt = _vml_style_size(style)
            if width_pt is None and height_pt is None:
                width_pt, height_pt = _vml_size_near(element, paragraph)
        else:
            ole = next(element.iter(_OLE_OBJECT_TAG), None)
            prog_id = ole.get("ProgID") if ole is not None else None
            embed = ole.get(qn("r:id")) if ole is not None else None
            source = _media_path(document, embed)
            imagedata = list(element.iter(_VML_IMAGE_TAG))
            preview = _media_path(document, imagedata[0].get(qn("r:id"))) if imagedata else None
            width_pt, height_pt = _vml_size_near(element, paragraph)
            if width_pt is None and height_pt is None:
                width_pt, height_pt = _drawing_extent_pt(element, paragraph, in_textbox)
            # 优先保留公式对象本身的嵌入指针（embeddings/...），preview 存于 image_preview。
            if preview and source is None:
                source = preview
        run = _ancestor_tag(element, (qn("w:r"),), paragraph._p)
        position_half_pt = _run_position(run)
        ext = _media_ext(source)
        if ext is None and kind == "ole":
            ext = ".ole"
        role = _classify_object_role(
            kind=kind,
            ext=ext,
            width_pt=width_pt,
            height_pt=height_pt,
            is_floating=is_floating,
            in_textbox=in_textbox,
            paragraph_text=paragraph_text,
        )
        objects.append(
            {
                "kind": kind,
                "source": source,
                "ext": ext,
                "prog_id": prog_id,
                "width_pt": round(width_pt, 2) if width_pt is not None else None,
                "height_pt": round(height_pt, 2) if height_pt is not None else None,
                "width_mm": round(width_pt * 25.4 / 72.0, 2) if width_pt is not None else None,
                "height_mm": round(height_pt * 25.4 / 72.0, 2) if height_pt is not None else None,
                "is_floating": is_floating,
                "in_textbox": in_textbox,
                "position_half_pt": position_half_pt,
                "role": role,
            }
        )
    return objects


def _paragraph_figure_sources(paragraph: Paragraph, document: Any) -> list[str | None]:
    """按 OOXML 顺序列段落内每张图（忽略 mc:Fallback 重复副本）。

    返回包内路径（如 ``media/image1.png``）；VML/OLE 无预览图时可能为 None，
    仍保留一个占位对象，保证 parser 与预览计数一致。
    """
    return [obj.get("source") for obj in _paragraph_image_objects(paragraph, document)]


def _image_extents(paragraph: Paragraph) -> list[dict[str, float | None]]:
    """段落里每个图片对象的显示尺寸（mm）；无法读取尺寸时保留 None 占位。"""
    extents: list[dict[str, float | None]] = []
    for extent in paragraph._p.iter(qn("wp:extent")):
        if _in_mc_fallback(extent):
            continue
        extents.append(
            {
                "width_mm": _emu_to_mm(extent.get("cx")),
                "height_mm": _emu_to_mm(extent.get("cy")),
            }
        )
    return extents


def _header_repeat(table: Table) -> bool:
    """首行是否设置了“跨页重复标题行”（w:tblHeader）。"""
    if not table.rows:
        return False
    tr_pr = table.rows[0]._tr.find(qn("w:trPr"))
    if tr_pr is None:
        return False
    node = tr_pr.find(qn("w:tblHeader"))
    if node is None:
        return False
    return (node.get(qn("w:val")) or "true").lower() not in _NIL_BORDERS


def _table_borders(table: Table) -> dict[str, str | None]:
    """返回表格显式边框设置；未设置时为空字典（继承表格样式）。"""
    tbl_pr = table._tbl.tblPr
    node = tbl_pr.find(qn("w:tblBorders")) if tbl_pr is not None else None
    if node is None:
        return {}
    borders: dict[str, str | None] = {}
    for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
        item = node.find(qn(f"w:{edge}"))
        borders[edge] = item.get(qn("w:val")) if item is not None else None
    return borders


def _visible_border(borders: dict[str, str | None], edge: str) -> bool:
    value = borders.get(edge)
    return value is not None and str(value).lower() not in _NIL_BORDERS


def _first_row_has_bottom_border(table: Table) -> bool:
    if not table.rows:
        return False
    for cell in table.rows[0].cells:
        tc_pr = cell._tc.tcPr
        if tc_pr is None:
            continue
        tc_borders = tc_pr.find(qn("w:tcBorders"))
        if tc_borders is None:
            continue
        bottom = tc_borders.find(qn("w:bottom"))
        if bottom is not None:
            value = bottom.get(qn("w:val"))
            if value is not None and str(value).lower() not in _NIL_BORDERS:
                return True
    return False


def _is_three_line_table(table: Table, borders: dict[str, str | None]) -> bool:
    """三线表：只有顶线、表头下线、底线，没有左右/内部竖线。

    这里只认显式边框；依赖表格样式的表格返回 False（需要人工确认）。
    """
    if not table.rows:
        return False
    no_verticals = not any(_visible_border(borders, edge) for edge in ("left", "right", "insideV"))
    no_inner_rows = not _visible_border(borders, "insideH")
    has_outer = _visible_border(borders, "top") and _visible_border(borders, "bottom")
    return no_verticals and no_inner_rows and has_outer and _first_row_has_bottom_border(table)


def _table_row_elements(table: Table) -> list[Any]:
    return list(table._tbl.findall(qn("w:tr")))


def _cell_grid_span(tc: Any) -> int:
    tc_pr = tc.find(qn("w:tcPr"))
    if tc_pr is None:
        return 1
    span = tc_pr.find(qn("w:gridSpan"))
    if span is None:
        return 1
    value = span.get(qn("w:val"))
    return int(value) if value and value.isdigit() and int(value) > 0 else 1


def _cell_vmerge(tc: Any) -> str | None:
    """返回 ``restart`` / ``continue`` / None。"""
    tc_pr = tc.find(qn("w:tcPr"))
    if tc_pr is None:
        return None
    merge = tc_pr.find(qn("w:vMerge"))
    if merge is None:
        return None
    value = (merge.get(qn("w:val")) or "continue").lower()
    return value


def _tc_text(tc: Any) -> str:
    return "".join(node.text or "" for node in tc.iter(qn("w:t"))).strip()


def _table_rows_clean(table: Table) -> list[list[str]]:
    """逻辑表格行列；vMerge 续行只留空占位，纵向/横向合并各只保留一个起始格。"""
    rows: list[list[str]] = []
    for tr in _table_row_elements(table):
        row: list[str] = []
        for tc in tr.findall(qn("w:tc")):
            if _cell_vmerge(tc) == "continue":
                row.append("")
                continue
            row.append(_tc_text(tc))
        rows.append(row)
    return rows


def _merged_cell_count(table: Table) -> int:
    """合并单元格数量：仅统计直属单元格，忽略嵌套表格，vMerge 续格不重复计。"""
    count = 0
    for tr in _table_row_elements(table):
        for cell in tr.findall(qn("w:tc")):
            tc_pr = cell.find(qn("w:tcPr"))
            if tc_pr is None:
                continue
            has_span = False
            grid_span = tc_pr.find(qn("w:gridSpan"))
            if grid_span is not None:
                value = grid_span.get(qn("w:val"))
                if value is None or (value.isdigit() and int(value) > 1):
                    has_span = True
            v_merge = tc_pr.find(qn("w:vMerge"))
            is_merge_start = v_merge is not None and (
                (v_merge.get(qn("w:val")) or "continue").lower() != "continue"
            )
            if has_span or is_merge_start:
                count += 1
    return count


def _table_columns(table: Table) -> int:
    max_columns = 0
    for tr in _table_row_elements(table):
        columns = sum(_cell_grid_span(tc) for tc in tr.findall(qn("w:tc")))
        max_columns = max(max_columns, columns)
    return max_columns


def _cell_row_span(rows: list[Any], row_index: int, column: int, span: int) -> int:
    count = 1
    for tr in rows[row_index + 1 :]:
        current = 0
        continued = False
        for tc in tr.findall(qn("w:tc")):
            tc_span = _cell_grid_span(tc)
            if current == column and tc_span == span and _cell_vmerge(tc) == "continue":
                continued = True
                break
            current += tc_span
        if not continued:
            break
        count += 1
    return count


def _table_cell_typography(table: Table) -> list[dict[str, Any]]:
    cells: list[dict[str, Any]] = []
    rows = _table_row_elements(table)
    for row_index, tr in enumerate(rows):
        column = 0
        for tc in tr.findall(qn("w:tc")):
            span = _cell_grid_span(tc)
            if _cell_vmerge(tc) != "continue":
                cell = _Cell(tc, table)
                text_parts = [p.text.strip() for p in cell.paragraphs if p.text.strip()]
                if text_parts:
                    fonts_cn: set[str] = set()
                    fonts_latin: set[str] = set()
                    sizes: set[float] = set()
                    bold_any = False
                    alignments: list[str] = []
                    line_spacing_pt: list[float] = []
                    for paragraph in cell.paragraphs:
                        typography = _paragraph_typography(paragraph)
                        fonts_cn.update(str(item) for item in typography.get("fonts_cn") or [])
                        fonts_latin.update(
                            str(item) for item in typography.get("fonts_latin") or []
                        )
                        sizes.update(float(item) for item in typography.get("sizes_pt") or [])
                        bold_any = bold_any or bool(typography.get("bold_any"))
                        if typography.get("alignment"):
                            alignments.append(str(typography["alignment"]))
                        spacing = typography.get("line_spacing_pt")
                        if spacing is not None:
                            line_spacing_pt.append(float(spacing))
                    cells.append(
                        {
                            "row": row_index,
                            "col": column,
                            "rowspan": _cell_row_span(rows, row_index, column, span),
                            "colspan": span,
                            "fonts_cn": sorted(fonts_cn),
                            "fonts_latin": sorted(fonts_latin),
                            "sizes_pt": sorted(sizes),
                            "bold_any": bold_any,
                            "alignment": alignments[0] if alignments else None,
                            "line_spacing_pt": line_spacing_pt[0] if line_spacing_pt else None,
                        }
                    )
            column += span
    return cells


def _table_alignment(table: Table) -> str:
    """表格对齐；OOXML 未设置时默认左对齐。"""
    tbl_pr = table._tbl.tblPr
    node = tbl_pr.find(qn("w:jc")) if tbl_pr is not None else None
    if node is None:
        return "left"
    return _TABLE_JC.get(str(node.get(qn("w:val")) or "").lower(), "left")


def _has_list_numbering(paragraph: Paragraph) -> bool:
    def has_nonzero_num(element: Any) -> bool:
        for num_pr in element.iter(qn("w:numPr")):
            num_id = num_pr.find(qn("w:numId"))
            if num_id is not None and (num_id.get(qn("w:val")) or "") not in {"", "0"}:
                return True
        return False

    if has_nonzero_num(paragraph._p):
        return True
    current: Any = paragraph.style
    seen: set[int] = set()
    while current is not None and id(current.element) not in seen:
        seen.add(id(current.element))
        if has_nonzero_num(current.element):
            return True
        current = current.base_style
    return False


@dataclass(frozen=True, slots=True)
class _NumberingLevel:
    start: int
    num_fmt: str
    lvl_text: str


def _num_pr_fields(element: Any) -> tuple[str | None, int | None]:
    """读取元素自身 pPr/numPr 的 (numId, ilvl)，没有则返回 (None, None)。"""
    p_pr = element.find(qn("w:pPr"))
    if p_pr is None:
        return None, None
    num_pr = p_pr.find(qn("w:numPr"))
    if num_pr is None:
        return None, None
    num_id_el = num_pr.find(qn("w:numId"))
    ilvl_el = num_pr.find(qn("w:ilvl"))
    num_id = num_id_el.get(qn("w:val")) if num_id_el is not None else None
    ilvl_raw = ilvl_el.get(qn("w:val")) if ilvl_el is not None else None
    try:
        ilvl = int(ilvl_raw) if ilvl_raw is not None else None
    except (TypeError, ValueError):
        ilvl = None
    return (str(num_id) if num_id is not None else None, ilvl)


def _num_val(element: Any, tag: str) -> str | None:
    child = element.find(qn(tag))
    if child is None:
        return None
    value = child.get(qn("w:val"))
    return str(value) if value is not None else None


def _parse_numbering_level(element: Any) -> _NumberingLevel | None:
    try:
        start = int(_num_val(element, "w:start") or "1")
    except ValueError:
        start = 1
    num_fmt = (_num_val(element, "w:numFmt") or "decimal").strip().lower()
    lvl_text = _num_val(element, "w:lvlText") or ""
    return _NumberingLevel(start=start, num_fmt=num_fmt, lvl_text=lvl_text)


def _to_roman(value: int, *, upper: bool) -> str:
    if value <= 0 or value >= 4000:
        return str(value)
    numerals = (
        (1000, "m"),
        (900, "cm"),
        (500, "d"),
        (400, "cd"),
        (100, "c"),
        (90, "xc"),
        (50, "l"),
        (40, "xl"),
        (10, "x"),
        (9, "ix"),
        (5, "v"),
        (4, "iv"),
        (1, "i"),
    )
    result: list[str] = []
    remaining = value
    for amount, token in numerals:
        while remaining >= amount:
            result.append(token)
            remaining -= amount
    text = "".join(result)
    return text.upper() if upper else text


def _to_letter(value: int, *, upper: bool) -> str:
    if value <= 0:
        return str(value)
    # Word 列表字母编号：1->a ... 26->z, 27->aa ...
    index = value
    chars: list[str] = []
    while index > 0:
        index, rem = divmod(index - 1, 26)
        chars.append(chr(ord("a") + rem))
    text = "".join(reversed(chars))
    return text.upper() if upper else text


def _to_chinese_number(value: int) -> str:
    digits = "零一二三四五六七八九"
    if value <= 0:
        return str(value)
    if value < 10:
        return digits[value]
    if value < 20:
        return "十" + (digits[value - 10] if value > 10 else "")
    if value < 100:
        tens, ones = divmod(value, 10)
        return digits[tens] + "十" + (digits[ones] if ones else "")
    if value < 1000:
        hundreds, rest = divmod(value, 100)
        if rest == 0:
            return digits[hundreds] + "百"
        if rest < 10:
            return digits[hundreds] + "百零" + digits[rest]
        tail = _to_chinese_number(rest)
        return digits[hundreds] + "百" + tail
    return str(value)


def _format_number_value(value: int, num_fmt: str) -> str:
    fmt = (num_fmt or "decimal").strip().lower()
    if fmt in {"decimal", "decimalhalfwidth", "decimalfullwidth"}:
        return str(value)
    if fmt == "decimalzero":
        return f"{value:02d}"
    if fmt == "lowerletter":
        return _to_letter(value, upper=False)
    if fmt == "upperletter":
        return _to_letter(value, upper=True)
    if fmt == "lowerroman":
        return _to_roman(value, upper=False)
    if fmt == "upperroman":
        return _to_roman(value, upper=True)
    if any(token in fmt for token in ("chinese", "ideograph", "japanese", "taiwanese")):
        return _to_chinese_number(value)
    return str(value)


class _NumberingResolver:
    """按文档顺序解析段落自身/样式链 w:numPr 与 numbering.xml，计算显示用自动编号。"""

    def __init__(self, document: Any) -> None:
        self._levels: dict[int, dict[int, _NumberingLevel]] = {}
        self._counters: dict[int, list[int]] = {}
        self._load(document)

    def _load(self, document: Any) -> None:
        try:
            root = document.part.numbering_part.element
        except Exception:
            return
        abstract_levels: dict[str, dict[int, _NumberingLevel]] = {}
        for abstract in root.findall(qn("w:abstractNum")):
            abstract_id = abstract.get(qn("w:abstractNumId"))
            if abstract_id is None:
                continue
            levels: dict[int, _NumberingLevel] = {}
            for lvl in abstract.findall(qn("w:lvl")):
                ilvl_raw = lvl.get(qn("w:ilvl"))
                try:
                    ilvl = int(ilvl_raw) if ilvl_raw is not None else -1
                except ValueError:
                    ilvl = -1
                if ilvl < 0:
                    continue
                parsed = _parse_numbering_level(lvl)
                if parsed is not None:
                    levels[ilvl] = parsed
            abstract_levels[str(abstract_id)] = levels
        for num in root.findall(qn("w:num")):
            num_id_raw = num.get(qn("w:numId"))
            if num_id_raw is None:
                continue
            try:
                num_id = int(num_id_raw)
            except ValueError:
                continue
            abstract_id_el = num.find(qn("w:abstractNumId"))
            abstract_id = abstract_id_el.get(qn("w:val")) if abstract_id_el is not None else None
            levels = dict(abstract_levels.get(str(abstract_id), {}))
            for override in num.findall(qn("w:lvlOverride")):
                ilvl_raw = override.get(qn("w:ilvl"))
                try:
                    ilvl = int(ilvl_raw) if ilvl_raw is not None else -1
                except ValueError:
                    ilvl = -1
                if ilvl < 0:
                    continue
                lvl_el = override.find(qn("w:lvl"))
                if lvl_el is not None:
                    parsed = _parse_numbering_level(lvl_el)
                    if parsed is not None:
                        levels[ilvl] = parsed
                start_raw = _num_val(override, "w:startOverride")
                if start_raw is not None:
                    try:
                        start_override = int(start_raw)
                    except ValueError:
                        start_override = None
                    if start_override is not None:
                        base = levels.get(ilvl)
                        if base is not None:
                            levels[ilvl] = _NumberingLevel(
                                start=start_override,
                                num_fmt=base.num_fmt,
                                lvl_text=base.lvl_text,
                            )
            self._levels[num_id] = levels

    def _resolve_binding(self, paragraph: Paragraph) -> tuple[int, int, str] | None:
        num_id: int | None = None
        ilvl: int | None = None
        source = "paragraph"
        scopes: list[tuple[str, Any]] = []
        for element in (paragraph._p,):
            scopes.append(("paragraph", element))
        current: Any = paragraph.style
        seen: set[int] = set()
        while current is not None and id(current.element) not in seen:
            seen.add(id(current.element))
            scopes.append(("style", current.element))
            current = current.base_style
        for scope, element in scopes:
            raw_num_id, scope_ilvl = _num_pr_fields(element)
            if scope_ilvl is not None and ilvl is None:
                ilvl = scope_ilvl
            if raw_num_id is None:
                continue
            if raw_num_id in {"", "0"}:
                # 显式 numId=0 表示取消编号（包括覆盖样式继承的自动编号）。
                if num_id is None:
                    return None
                continue
            if num_id is None:
                try:
                    num_id = int(raw_num_id)
                except ValueError:
                    return None
                source = scope
        if num_id is None:
            return None
        return num_id, 0 if ilvl is None else ilvl, source

    def consume(self, paragraph: Paragraph) -> dict[str, Any]:
        meta: dict[str, Any] = {
            "has_auto_num": False,
            "auto_num": None,
            "num_id": None,
            "ilvl": None,
            "num_source": None,
        }
        binding = self._resolve_binding(paragraph)
        if binding is None:
            return meta
        num_id, ilvl, source = binding
        meta.update(
            {
                "has_auto_num": True,
                "num_id": num_id,
                "ilvl": ilvl,
                "num_source": source,
            }
        )
        levels = self._levels.get(num_id)
        if not levels:
            return meta
        current_level = levels.get(ilvl)
        if current_level is None or ilvl >= 9:
            return meta
        counters = self._counters.setdefault(num_id, [0] * 9)
        for upper in range(ilvl):
            if counters[upper] == 0:
                upper_level = levels.get(upper)
                counters[upper] = upper_level.start if upper_level is not None else 1
        if counters[ilvl] == 0:
            counters[ilvl] = current_level.start
        else:
            counters[ilvl] += 1
        for deeper in range(ilvl + 1, 9):
            counters[deeper] = 0
        if current_level.num_fmt in {"bullet", "none"} or not current_level.lvl_text:
            return meta

        def replace_token(match: re.Match[str]) -> str:
            level_index = int(match.group(1)) - 1
            if level_index < 0 or level_index >= 9:
                return ""
            value = counters[level_index]
            if value <= 0:
                target_level = levels.get(level_index)
                value = target_level.start if target_level is not None else 1
            target_level = levels.get(level_index)
            num_fmt = target_level.num_fmt if target_level is not None else current_level.num_fmt
            return _format_number_value(value, num_fmt)

        rendered = re.sub(r"%([1-9])", replace_token, current_level.lvl_text).strip()
        if rendered:
            meta["auto_num"] = rendered
        return meta


def _is_toc_paragraph(paragraph: Paragraph) -> bool:
    style_name = (paragraph.style.name if paragraph.style is not None else "") or ""
    lowered = style_name.lower()
    if lowered.startswith("toc") or "目录" in style_name or "toc" in lowered:
        return True
    text = paragraph.text or ""
    if "\t" in text and re.search(r"\t\s*[0-9IVXLivxl]+\s*$", text):
        return True
    parent = paragraph._p.getparent()
    while parent is not None:
        if parent.tag == qn("w:sdt"):
            for instr in parent.iter(qn("w:instrText")):
                if _TOC_FIELD.search(instr.text or ""):
                    return True
            for simple in parent.iter(qn("w:fldSimple")):
                if _TOC_FIELD.search(simple.get(qn("w:instr")) or ""):
                    return True
        parent = parent.getparent()
    return False


def _paragraph_facts(
    paragraph: Paragraph,
    document: Any,
    numbering_resolver: _NumberingResolver | None = None,
) -> dict[str, Any]:
    objects = _paragraph_image_objects(paragraph, document)
    images = len(objects)
    equations = sum(
        1 for element in paragraph._p.iter(qn("m:oMath")) if not _in_mc_fallback(element)
    )
    page_break = any(node.get(qn("w:type")) == "page" for node in paragraph._p.iter(qn("w:br")))
    num_meta = (
        numbering_resolver.consume(paragraph)
        if numbering_resolver is not None
        else {
            "has_auto_num": False,
            "auto_num": None,
            "num_id": None,
            "ilvl": None,
            "num_source": None,
        }
    )
    numbered_list = (
        bool(num_meta.get("has_auto_num"))
        if numbering_resolver is not None
        else _has_list_numbering(paragraph)
    )
    facts: dict[str, Any] = {
        "images": images,
        "image_objects": objects,
        "image_extents": [
            {"width_mm": obj.get("width_mm"), "height_mm": obj.get("height_mm")} for obj in objects
        ],
        "inline_formula_images": sum(1 for obj in objects if obj.get("role") == "inline_formula"),
        "display_formula_images": sum(1 for obj in objects if obj.get("role") == "display_formula"),
        "figure_images": sum(1 for obj in objects if obj.get("role") == "figure"),
        "equations": equations,
        "caption_candidate": _caption_candidate(paragraph.text or ""),
        "numbered_list": numbered_list,
        "has_auto_num": bool(num_meta.get("has_auto_num")),
        "auto_num": num_meta.get("auto_num"),
        "num_id": num_meta.get("num_id"),
        "ilvl": num_meta.get("ilvl"),
        "num_source": num_meta.get("num_source"),
        "is_toc": _is_toc_paragraph(paragraph),
        "runs": len(paragraph.runs),
        "typography": _paragraph_typography(paragraph),
        # 删除空标题/空段落前必须看的“不可删”事实：这些内容不属于正文文字，
        # 删掉会破坏分节、分页、域或浮动对象，且原稿不可恢复。
        "has_section_break": any(True for _ in paragraph._p.iter(qn("w:sectPr"))),
        "has_page_break": page_break,
        "has_object": images > 0 or equations > 0,
        "has_field": any(
            True
            for _ in list(paragraph._p.iter(qn("w:fldSimple")))
            + list(paragraph._p.iter(qn("w:instrText")))
        ),
        "has_bookmark": any(True for _ in paragraph._p.iter(qn("w:bookmarkStart"))),
        "has_textbox": any(True for _ in paragraph._p.iter(qn("w:txbxContent"))),
        "has_footnote": any(
            True
            for tag in ("w:footnoteReference", "w:endnoteReference")
            for _ in paragraph._p.iter(qn(tag))
        ),
        "has_comment": any(
            True
            for tag in ("w:commentRangeStart", "w:commentRangeEnd", "w:commentReference")
            for _ in paragraph._p.iter(qn(tag))
        ),
        "has_tracked_change": any(
            True for tag in ("w:ins", "w:del") for _ in paragraph._p.iter(qn(tag))
        ),
        "has_hyperlink": any(True for _ in paragraph._p.iter(qn("w:hyperlink"))),
        "has_sdt": any(True for _ in paragraph._p.iter(qn("w:sdt"))),
        "has_non_whitespace_run": bool((paragraph.text or "").strip()),
    }
    textbox_captions = _textbox_captions(paragraph)
    if textbox_captions:
        facts["textbox_captions"] = textbox_captions
    return facts


def parse_docx(path: Path, *, filename: str, sha256: str, size_bytes: int) -> DocumentIR:
    try:
        document = docx.Document(str(path))
    except PackageNotFoundError as exc:
        raise DocumentParseError(
            "corrupted_file",
            "不是有效的 DOCX（缺少 OOXML 包结构），可能是损坏文件或被加密的文件",
            details={"filename": filename},
        ) from exc
    except (KeyError, ValueError, OSError, BadZipFile) as exc:
        raise DocumentParseError(
            "corrupted_file",
            f"DOCX 解析失败：{type(exc).__name__}",
            details={"filename": filename},
        ) from exc

    nodes: list[DocumentNode] = []
    warnings: list[str] = []
    truncated = False

    def add(kind: NodeKind, locator: SourceLocator, **kwargs: Any) -> None:
        nonlocal truncated
        if len(nodes) >= MAX_NODES:
            truncated = True
            return
        nodes.append(DocumentNode.create(kind, locator, **kwargs))

    sections: list[SectionInfo] = []
    even_odd_headers = _has_even_odd_headers(document)
    for index, section in enumerate(document.sections):
        header_text = _part_text(section.header)
        footer_text = _part_text(section.footer)
        has_page_number = _part_has_page_field(_effective_footer(document.sections, index))
        different_first = bool(section.different_first_page_header_footer)
        first_header_text = _part_text(section.first_page_header) if different_first else ""
        first_footer = section.first_page_footer if different_first else None
        first_footer_text = _part_text(section.first_page_footer) if different_first else ""
        first_has_page_number = (
            _part_has_page_field(first_footer) if first_footer is not None else None
        )
        even_header_text = (
            _part_text(section.even_page_header)
            if even_odd_headers and hasattr(section, "even_page_header")
            else ""
        )
        even_footer = (
            section.even_page_footer
            if even_odd_headers and hasattr(section, "even_page_footer")
            else None
        )
        even_footer_text = (
            _part_text(section.even_page_footer)
            if even_odd_headers and hasattr(section, "even_page_footer")
            else ""
        )
        even_has_page_number = (
            _part_has_page_field(even_footer) if even_footer is not None else None
        )
        locator = SourceLocator("docx", f"section[{index}]")
        sections.append(
            SectionInfo(
                index=index,
                locator=locator,
                page_width_mm=_emu_to_mm(section.page_width),
                page_height_mm=_emu_to_mm(section.page_height),
                margins_mm={
                    "top": _emu_to_mm(section.top_margin),
                    "bottom": _emu_to_mm(section.bottom_margin),
                    "left": _emu_to_mm(section.left_margin),
                    "right": _emu_to_mm(section.right_margin),
                },
                header_text=header_text or None,
                footer_text=footer_text or None,
                start_type=_start_type_name(section.start_type),
                header_distance_mm=_emu_to_mm(section.header_distance),
                footer_distance_mm=_emu_to_mm(section.footer_distance),
                has_page_number=has_page_number,
                page_number_format=_page_number_format(section, has_page_number=has_page_number),
                page_number_start=_page_number_start(section),
                different_first_page=different_first,
                even_odd_headers=even_odd_headers,
                first_page_header_text=first_header_text or None if different_first else None,
                first_page_footer_text=first_footer_text or None if different_first else None,
                first_page_has_page_number=first_has_page_number,
                even_page_header_text=((even_header_text or None) if even_odd_headers else None),
                even_page_footer_text=((even_footer_text or None) if even_odd_headers else None),
                even_page_has_page_number=even_has_page_number if even_odd_headers else None,
            )
        )
        if header_text:
            add(NodeKind.header, SourceLocator("docx", f"header[{index}]"), text=header_text)
        if footer_text:
            add(NodeKind.footer, SourceLocator("docx", f"footer[{index}]"), text=footer_text)

    styles = [
        style.name
        for style in document.styles
        if getattr(style, "type", None) == WD_STYLE_TYPE.PARAGRAPH and style.name
    ]
    doc_defaults = _doc_defaults(document)
    styles_detail = {
        style.name: _style_typography(style, doc_defaults)
        for style in document.styles
        if getattr(style, "type", None) == WD_STYLE_TYPE.PARAGRAPH and style.name
    }

    paragraph_index = 0
    table_index = 0
    section_index = 0
    max_section_index = max(len(sections) - 1, 0)
    numbering_resolver = _NumberingResolver(document)
    for child in document.element.body.iterchildren():
        tag = child.tag.rsplit("}", 1)[-1]
        if tag == "p":
            paragraph = Paragraph(child, document)
            text = (paragraph.text or "").strip()
            facts = _paragraph_facts(paragraph, document, numbering_resolver)
            facts["section_index"] = section_index
            p_locator = SourceLocator("docx", f"body/p[{paragraph_index}]")
            add(
                NodeKind.paragraph,
                p_locator,
                text=text[:MAX_TEXT] or None,
                style=paragraph.style.name if paragraph.style is not None else None,
                level=_heading_level(paragraph),
                meta=facts,
            )
            objects = list(facts["image_objects"])
            for image_index, obj in enumerate(objects):
                role = str(obj.get("role") or "figure")
                add(
                    NodeKind.figure,
                    SourceLocator("docx", f"body/p[{paragraph_index}]/figure[{image_index}]"),
                    text=text[:MAX_TEXT] or None,
                    meta={
                        "paragraph": paragraph_index,
                        "caption_candidate": facts["caption_candidate"],
                        # OOXML 未设置段落对齐时默认左对齐。
                        "alignment": facts["typography"].get("alignment") or "left",
                        "width_mm": obj.get("width_mm"),
                        "height_mm": obj.get("height_mm"),
                        "width_pt": obj.get("width_pt"),
                        "height_pt": obj.get("height_pt"),
                        "image_id": obj.get("source"),
                        "ext": obj.get("ext"),
                        "kind": obj.get("kind"),
                        "prog_id": obj.get("prog_id"),
                        "is_floating": bool(obj.get("is_floating")),
                        "in_textbox": bool(obj.get("in_textbox")),
                        "position_half_pt": obj.get("position_half_pt"),
                        "object_role": role,
                        "inline_formula": role == "inline_formula",
                        "display_formula": role == "display_formula",
                    },
                )
            for equation_index in range(int(facts["equations"])):
                add(
                    NodeKind.equation,
                    SourceLocator("docx", f"body/p[{paragraph_index}]/equation[{equation_index}]"),
                    text=text[:MAX_TEXT] or None,
                    meta={"omml": True, "paragraph": paragraph_index},
                )
            paragraph_index += 1
            if facts.get("has_section_break"):
                section_index = min(section_index + 1, max_section_index)
        elif tag == "tbl":
            table = Table(child, document)
            rows = len(_table_row_elements(table))
            columns = _table_columns(table)
            clean_rows = _table_rows_clean(table)
            first_row = " | ".join(clean_rows[0]) if clean_rows else ""
            borders = _table_borders(table)
            merged_cells = _merged_cell_count(table)
            add(
                NodeKind.table,
                SourceLocator("docx", f"body/tbl[{table_index}]"),
                text=first_row[:MAX_TEXT] or None,
                meta={
                    "section_index": section_index,
                    "rows": rows,
                    "cols": columns,
                    "cells": max(0, rows * columns - merged_cells),
                    "alignment": _table_alignment(table),
                    "header_repeat": _header_repeat(table),
                    "merged_cells": merged_cells,
                    "borders": borders,
                    "three_line": _is_three_line_table(table, borders),
                    "cell_typography": _table_cell_typography(table),
                },
            )
            for row_index, tr in enumerate(_table_row_elements(table)):
                local_col = 0
                for tc in tr.findall(qn("w:tc")):
                    span = _cell_grid_span(tc)
                    if _cell_vmerge(tc) != "continue":
                        eq_index = 0
                        fig_index = 0
                        for paragraph_element in tc.iter(qn("w:p")):
                            paragraph = Paragraph(paragraph_element, table)
                            for _ in range(
                                sum(
                                    1
                                    for element in paragraph._p.iter(qn("m:oMath"))
                                    if not _in_mc_fallback(element)
                                )
                            ):
                                add(
                                    NodeKind.equation,
                                    SourceLocator(
                                        "docx",
                                        f"body/tbl[{table_index}]/cell[{row_index},{local_col}]/equation[{eq_index}]",
                                    ),
                                    text=(paragraph.text or "").strip()[:MAX_TEXT] or None,
                                    meta={"omml": True, "table": table_index},
                                )
                                eq_index += 1
                            for obj in _paragraph_image_objects(paragraph, document):
                                role = str(obj.get("role") or "figure")
                                add(
                                    NodeKind.figure,
                                    SourceLocator(
                                        "docx",
                                        f"body/tbl[{table_index}]/cell[{row_index},{local_col}]/figure[{fig_index}]",
                                    ),
                                    text=(paragraph.text or "").strip()[:MAX_TEXT] or None,
                                    meta={
                                        "table": table_index,
                                        "image_id": obj.get("source"),
                                        "ext": obj.get("ext"),
                                        "kind": obj.get("kind"),
                                        "width_mm": obj.get("width_mm"),
                                        "height_mm": obj.get("height_mm"),
                                        "width_pt": obj.get("width_pt"),
                                        "height_pt": obj.get("height_pt"),
                                        "is_floating": bool(obj.get("is_floating")),
                                        "position_half_pt": obj.get("position_half_pt"),
                                        "object_role": role,
                                        "inline_formula": role == "inline_formula",
                                        "display_formula": role == "display_formula",
                                        "alignment": _paragraph_typography(paragraph).get(
                                            "alignment"
                                        )
                                        or "left",
                                    },
                                )
                                fig_index += 1
                    local_col += span
            table_index += 1

    if truncated:
        warnings.append(f"节点数超过 {MAX_NODES}，IR 已截断；请人工确认是否遗漏长尾内容")
    if not nodes:
        warnings.append("正文没有可读取的块（可能是空文档或内容都在文本框里）")

    return DocumentIR(
        source=SourceInfo(
            filename=filename,
            sha256=sha256,
            size_bytes=size_bytes,
            media_type=MEDIA_TYPE,
            parser=PARSER,
            parser_version=PARSER_VERSION,
            page_count=None,
            has_toc=_has_toc_field(document),
        ),
        sections=sections,
        nodes=nodes,
        styles=styles,
        styles_detail=styles_detail,
        warnings=warnings,
    )


__all__ = ["MAX_NODES", "MEDIA_TYPE", "PARSER", "PARSER_VERSION", "parse_docx"]
