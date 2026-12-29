"""分节/页眉页脚/页码格式等页面级补丁操作（从 patches.py 抽离）。"""

from __future__ import annotations

import copy
import re
from typing import Any

from docx.oxml.ns import qn
from docx.shared import Mm

from docx_engine.object_guard import PatchError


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


_PART_ATTRIBUTES = {
    ("header", "default"): "header",
    ("header", "first"): "first_page_header",
    ("header", "even"): "even_page_header",
    ("footer", "default"): "footer",
    ("footer", "first"): "first_page_footer",
    ("footer", "even"): "even_page_footer",
}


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
    return getattr(section, _PART_ATTRIBUTES[(kind, variant)])


def _preserve_linked_next_section_part(
    document: Any,
    section_index: int,
    kind: str,
    variant: str,
    source_part: Any,
) -> None:
    """修改第 i 节页眉/页脚前，先把原内容拷贝给链接的下一节，避免共享 part 被清空。"""
    next_index = section_index + 1
    if next_index >= len(document.sections):
        return
    next_part = getattr(document.sections[next_index], _PART_ATTRIBUTES[(kind, variant)])
    if not next_part.is_linked_to_previous:
        return
    # 必须在断链之前深拷贝原内容：断链会让 python-docx 新建一个空白 part。
    source_children = [copy.deepcopy(child) for child in source_part._element]
    next_part.is_linked_to_previous = False
    target_element = next_part._element
    for child in list(target_element):
        target_element.remove(child)
    for child in source_children:
        target_element.append(child)


def _apply_section_op(document: Any, operation: Any, parsed: Any) -> dict[str, Any]:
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
        _preserve_linked_next_section_part(document, parsed.index, kind, variant, part)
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
