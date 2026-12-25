"""DOCX 补丁引擎：只改计划内节点，失败不留半成品。

约束（计划 R-009 / KTD-004 / 0.4 验收）：

- 输入永远是**原稿**，输出写到给定目标路径；调用方负责原子落盘；
- 每个操作都有 locator 与旧值/新值，变更清单可逐条核对；
- 任何一步失败立即抛错并删除目标文件，原稿一个字节都不动；
- 同一份原稿 + 同一份计划 → 同一份字节（幂等，无漂移）。
"""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import docx
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml.ns import qn
from docx.shared import Mm, Pt

PATCHABLE_OPS = (
    "set_margins",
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


def parse_locator(locator: str) -> tuple[str, int]:
    if not locator.startswith("docx:"):
        raise PatchError("invalid_locator", f"只支持 docx 定位符，收到 {locator!r}")
    body = locator.removeprefix("docx:")
    for prefix, kind in (("body/p[", "paragraph"), ("body/tbl[", "table"), ("section[", "section")):
        if body.startswith(prefix) and body.endswith("]"):
            try:
                return kind, int(body[len(prefix) : -1])
            except ValueError as exc:
                raise PatchError("invalid_locator", f"定位符索引不是整数：{locator!r}") from exc
    raise PatchError("invalid_locator", f"无法解析定位符：{locator!r}")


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
        r_pr.append(r_fonts)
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

    # 表头下线是第三条线；放在首行每个单元格的下边框上，不影响其他内部行。
    for cell in table.rows[0].cells:
        tc_pr = cell._tc.get_or_add_tcPr()
        tc_borders = tc_pr.find(qn("w:tcBorders"))
        if tc_borders is None:
            tc_borders = OxmlElement("w:tcBorders")
            for predecessor in ("w:vMerge", "w:gridSpan", "w:tcW", "w:cnfStyle"):
                anchor = tc_pr.find(qn(predecessor))
                if anchor is not None:
                    anchor.addnext(tc_borders)
                    break
            else:
                tc_pr.insert(0, tc_borders)
        bottom = tc_borders.find(qn("w:bottom"))
        if bottom is None:
            from docx.oxml import OxmlElement as _Element

            bottom = _Element("w:bottom")
            tc_borders.append(bottom)
        bottom.set(qn("w:val"), "single")
        bottom.set(qn("w:sz"), "8")
        bottom.set(qn("w:color"), "000000")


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
    # 不拦“非空文字”的删除：用户在预览里明确接受了对某一段的删除，
    # 正文内容是他看见的；这里只拦那些仅凭文字看不出来的结构/对象。
    return None


def _apply_one(document: Any, operation: PatchOperation) -> dict[str, Any]:
    kind, index = parse_locator(operation.target_locator)
    value = operation.new_value

    if operation.op == "set_margins":
        if kind != "section":
            raise PatchError("invalid_locator", "set_margins 只能作用于 section")
        if index >= len(document.sections):
            raise PatchError("invalid_locator", f"section[{index}] 不存在")
        section = document.sections[index]
        for side in ("top", "bottom", "left", "right"):
            if isinstance(value, dict) and value.get(side) is not None:
                setattr(section, f"{side}_margin", Mm(float(value[side])))
        return {
            "locator": operation.target_locator,
            "op": operation.op,
            "old": operation.old_value,
            "new": value,
        }

    paragraphs, tables = _blocks(document)
    if kind == "table":
        if index >= len(tables):
            raise PatchError("invalid_locator", f"body/tbl[{index}] 不存在")
        target = tables[index]
    else:
        if index >= len(paragraphs):
            raise PatchError(
                "invalid_locator",
                f"{operation.target_locator} 超出文档范围（共 {len(paragraphs)} 段）",
            )
        target = paragraphs[index]

    if operation.op == "set_paragraph_style":
        name = str(value)
        try:
            target.style = document.styles[name]
        except KeyError as exc:
            raise PatchError("unknown_style", f"样式 {name!r} 不存在") from exc
    elif operation.op == "set_line_spacing":
        if kind != "paragraph":
            raise PatchError("invalid_target", "set_line_spacing 只能作用于正文段落")
        if isinstance(value, dict) and value.get("exact_pt") is not None:
            # 固定值行距（如学校要求 20 磅）：pt 值交给 python-docx 解释为"恰好"行距。
            target.paragraph_format.line_spacing = Pt(float(str(value["exact_pt"])))
        else:
            target.paragraph_format.line_spacing = float(str(value))
    elif operation.op == "set_paragraph_format":
        if kind != "paragraph":
            raise PatchError("invalid_target", "set_paragraph_format 只能作用于正文段落")
        spec: dict[str, Any] = value if isinstance(value, dict) else {}
        fmt = target.paragraph_format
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
        if spec.get("keep_with_next") is not None:
            fmt.keep_with_next = bool(spec["keep_with_next"])
    elif operation.op == "set_table_alignment":
        if kind != "table":
            raise PatchError("invalid_target", "set_table_alignment 只能作用于表格")
        name = str(value).lower()
        if name not in {"left", "center", "right", "justify"}:
            raise PatchError("invalid_value", f"不支持的表格对齐方式 {value!r}")
        jc = _tbl_pr(target).get_or_add_jc()
        jc.set(qn("w:val"), "both" if name == "justify" else name)
    elif operation.op == "set_table_header_repeat":
        if kind != "table":
            raise PatchError("invalid_target", "set_table_header_repeat 只能作用于表格")
        if not target.rows:
            raise PatchError("invalid_target", "空表格不能设置重复标题行")
        tr_pr = target.rows[0]._tr.get_or_add_trPr()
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
        _set_three_line_borders(target)
    elif operation.op == "set_run_font":
        if not hasattr(target, "runs"):
            raise PatchError("invalid_target", "set_run_font 不能作用于表格")
        spec: dict[str, Any] = value if isinstance(value, dict) else {"size_pt": value}
        for run in target.runs:
            if spec.get("size_pt") is not None:
                run.font.size = Pt(float(spec["size_pt"]))
            if spec.get("font_cn"):
                _set_east_asia(run, str(spec["font_cn"]))
            if spec.get("font_en"):
                run.font.name = str(spec["font_en"])
    elif operation.op == "rewrite_paragraph":
        if kind != "paragraph" or not hasattr(target, "runs"):
            raise PatchError("invalid_target", "rewrite_paragraph 只能作用于正文段落")
        text = str(value)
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
        # 图题注可能被放进浮动文本框（w:txbxContent），它不是正文段落的一部分。
        # 这里按"旧文字"在该段落的所有文本框里定位并改写；AlternateContent 的
        # Choice/Fallback 两份副本都要改，否则 Word 可能显示没改的那份。
        if kind != "paragraph" or not hasattr(target, "runs"):
            raise PatchError("invalid_target", "rewrite_textbox 只能作用于正文段落")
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
                        extra.text = ""
                else:
                    from docx.text.paragraph import Paragraph

                    Paragraph(candidate, target._parent).add_run(new)
                rewritten += 1
        if rewritten == 0:
            raise PatchError("textbox_caption_missing", f"文本框里找不到题注 {old!r}")
    elif operation.op == "delete_paragraph":
        if kind != "paragraph":
            raise PatchError("invalid_target", "delete_paragraph 只能作用于正文段落")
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
    }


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
    with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_DEFLATED) as target_zip:
        for name, data in items:
            info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o600 << 16
            target_zip.writestr(info, data)
    os.replace(tmp, path)


def apply_patch(*, source: Path, target: Path, operations: list[PatchOperation]) -> PatchOutcome:
    """把 operations 应用到 source，写出 target。失败时删除 target。"""
    if not operations:
        raise PatchError("empty_plan", "补丁计划为空")

    document = docx.Document(str(source))
    changes = []
    try:
        for operation in operations:
            changes.append(_apply_one(document, operation))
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
    "PatchError",
    "PatchOperation",
    "PatchOutcome",
    "apply_patch",
    "parse_locator",
]
