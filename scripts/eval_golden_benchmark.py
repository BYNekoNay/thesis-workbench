"""黄金论文评测集：纯本地、确定性、零外部 LLM 依赖的端到端质量门禁。

程序化生成 6 篇代表性合成论文，在临时目录中执行完整闭环：
``parse_docx -> audit(修复前) -> ChangeSet 生成/确认/应用 -> parse_docx -> audit(修复后)
-> generate_redline``。

用法::

    python scripts/eval_golden_benchmark.py            # 输出 6 篇评测表
    python scripts/eval_golden_benchmark.py --json     # 输出结构化 JSON
    python scripts/eval_golden_benchmark.py --strict   # CI 门禁（断言不满足时退出码非 0）
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import sys
import tempfile
import time
import warnings
from pathlib import Path
from typing import Any

warnings.filterwarnings("ignore", message=".*httpx.*starlette.*")
warnings.filterwarnings("ignore", category=DeprecationWarning, module="starlette.testclient")

ROOT = Path(__file__).resolve().parents[1]
for _entry in (str(ROOT), str(ROOT / "packages"), str(ROOT / "apps" / "api")):
    if _entry not in sys.path:
        sys.path.insert(0, _entry)

from docx import Document  # noqa: E402
from docx.enum.section import WD_SECTION  # noqa: E402
from docx.enum.style import WD_STYLE_TYPE  # noqa: E402
from docx.enum.text import WD_ALIGN_PARAGRAPH  # noqa: E402
from docx.oxml import OxmlElement, parse_xml  # noqa: E402
from docx.oxml.ns import qn  # noqa: E402
from docx.shared import Mm, Pt  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.core.config import Settings  # noqa: E402
from app.domain.confirmation import (  # noqa: E402
    ConfirmationKind,
    ConfirmationStatus,
)
from app.main import create_app  # noqa: E402
from app.models.agent import Base  # noqa: E402
from app.persistence.store import TaskStore, utcnow  # noqa: E402
from docx_engine import parse_docx  # noqa: E402
from docx_engine.redline import build_redline_bytes  # noqa: E402
from rule_engine import RulePack, audit_document  # noqa: E402

DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
SIMPLIFIED_ENV_PREFIX = "TSW_"

_PNG_1X1 = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)
_OMML = (
    '<m:oMathPara xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math" '
    'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
    "<m:oMath><m:r><m:t>E=mc2</m:t></m:r></m:oMath></m:oMathPara>"
)
_ALIGN = {
    "left": WD_ALIGN_PARAGRAPH.LEFT,
    "center": WD_ALIGN_PARAGRAPH.CENTER,
    "right": WD_ALIGN_PARAGRAPH.RIGHT,
    "justify": WD_ALIGN_PARAGRAPH.JUSTIFY,
}


# --------------------------------------------------------------------------- docx 构造辅助


def _set_rfonts(r_pr: Any, *, cn: str | None = None, latin: str | None = None) -> None:
    r_fonts = r_pr.find(qn("w:rFonts"))
    if r_fonts is None:
        r_fonts = OxmlElement("w:rFonts")
        r_pr.insert(0, r_fonts)
    for theme_attr in ("asciiTheme", "hAnsiTheme", "eastAsiaTheme", "cstheme"):
        r_fonts.attrib.pop(qn(f"w:{theme_attr}"), None)
    if latin:
        r_fonts.set(qn("w:ascii"), latin)
        r_fonts.set(qn("w:hAnsi"), latin)
    if cn:
        r_fonts.set(qn("w:eastAsia"), cn)


def _configure_styles(
    document: Any,
    *,
    body_cn: str = "宋体",
    body_en: str = "Times New Roman",
    body_size: float = 12.0,
    body_line_multiple: float | None = 1.5,
    body_line_exact: float | None = None,
    body_alignment: str | None = "justify",
    body_indent: float | None = 24.0,
    heading_cn: tuple[str, str, str] = ("黑体", "黑体", "黑体"),
    heading_en: tuple[str, str, str] = (
        "Times New Roman",
        "Times New Roman",
        "Times New Roman",
    ),
    heading_sizes: tuple[float, float, float] = (16.0, 15.0, 14.0),
    heading_bold: tuple[bool, bool, bool] = (False, False, False),
    heading_align: tuple[str, str, str] = ("center", "left", "left"),
    heading_line_exact: float | None = None,
    heading_space_before: float | None = None,
    heading_space_after: float | None = None,
) -> None:
    normal = document.styles["Normal"]
    normal.font.size = Pt(body_size)
    normal.font.bold = False
    normal.paragraph_format.alignment = _ALIGN[body_alignment] if body_alignment else None
    normal.paragraph_format.first_line_indent = Pt(body_indent) if body_indent is not None else None
    if body_line_exact is not None:
        normal.paragraph_format.line_spacing = Pt(body_line_exact)
    elif body_line_multiple is not None:
        normal.paragraph_format.line_spacing = body_line_multiple
    _set_rfonts(normal.element.get_or_add_rPr(), cn=body_cn, latin=body_en)

    for index in range(3):
        level = index + 1
        style = document.styles[f"Heading {level}"]
        style.font.size = Pt(heading_sizes[index])
        style.font.bold = heading_bold[index]
        style.paragraph_format.alignment = _ALIGN[heading_align[index]]
        if heading_line_exact is not None:
            style.paragraph_format.line_spacing = Pt(heading_line_exact)
        if heading_space_before is not None:
            style.paragraph_format.space_before = Pt(heading_space_before)
        if heading_space_after is not None:
            style.paragraph_format.space_after = Pt(heading_space_after)
        _set_rfonts(style.element.get_or_add_rPr(), cn=heading_cn[index], latin=heading_en[index])


def _ensure_caption_style(document: Any) -> Any:
    try:
        return document.styles["DocCaption"]
    except KeyError:
        style = document.styles.add_style("DocCaption", WD_STYLE_TYPE.PARAGRAPH)
        style.base_style = document.styles["Normal"]
        return style


def _add_page_field(footer: Any) -> None:
    paragraph = footer.paragraphs[0]
    for child in list(paragraph._p):
        if child.tag != qn("w:pPr"):
            paragraph._p.remove(child)
    run = paragraph.add_run()
    begin = OxmlElement("w:fldChar")
    begin.set(qn("w:fldCharType"), "begin")
    instr = OxmlElement("w:instrText")
    instr.set(qn("xml:space"), "preserve")
    instr.text = " PAGE "
    end = OxmlElement("w:fldChar")
    end.set(qn("w:fldCharType"), "end")
    run._r.append(begin)
    run._r.append(instr)
    run._r.append(end)


def _configure_section(
    section: Any,
    *,
    margins: dict[str, float],
    page_number: bool,
    number_format: str | None = None,
    page_start: int | None = None,
    header_text: str | None = None,
    header_distance_mm: float | None = None,
    footer_distance_mm: float | None = None,
) -> None:
    section.page_width = Mm(210)
    section.page_height = Mm(297)
    section.top_margin = Mm(margins["top"])
    section.bottom_margin = Mm(margins["bottom"])
    section.left_margin = Mm(margins["left"])
    section.right_margin = Mm(margins["right"])
    if header_distance_mm is not None:
        section.header_distance = Mm(header_distance_mm)
    if footer_distance_mm is not None:
        section.footer_distance = Mm(footer_distance_mm)

    section.header.is_linked_to_previous = False
    for paragraph in section.header.paragraphs:
        for child in list(paragraph._p):
            if child.tag != qn("w:pPr"):
                paragraph._p.remove(child)
    if header_text:
        section.header.paragraphs[0].text = header_text

    section.footer.is_linked_to_previous = False
    if page_number:
        _add_page_field(section.footer)
    else:
        for paragraph in section.footer.paragraphs:
            for child in list(paragraph._p):
                if child.tag != qn("w:pPr"):
                    paragraph._p.remove(child)

    pg_num = section._sectPr.find(qn("w:pgNumType"))
    if pg_num is None and (number_format is not None or page_start is not None):
        pg_num = OxmlElement("w:pgNumType")
        section._sectPr.append(pg_num)
    if pg_num is not None:
        if number_format is not None:
            pg_num.set(qn("w:fmt"), number_format)
        if page_start is not None:
            pg_num.set(qn("w:start"), str(page_start))


def _add_para(
    document: Any,
    text: str = "",
    *,
    style: str | None = None,
    cn: str | None = None,
    latin: str | None = None,
    size: float | None = None,
    bold: bool | None = None,
    alignment: str | None = None,
    line_exact: float | None = None,
    line_multiple: float | None = None,
    first_indent: float | None = None,
    hanging: float | None = None,
    space_before: float | None = None,
    space_after: float | None = None,
) -> Any:
    paragraph = document.add_paragraph(style=style) if style else document.add_paragraph()
    if text:
        run = paragraph.add_run(text)
        if cn or latin:
            _set_rfonts(run._element.get_or_add_rPr(), cn=cn, latin=latin)
        if size is not None:
            run.font.size = Pt(size)
        if bold is not None:
            run.font.bold = bold
    fmt = paragraph.paragraph_format
    if alignment:
        fmt.alignment = _ALIGN[alignment]
    if line_exact is not None:
        fmt.line_spacing = Pt(line_exact)
    elif line_multiple is not None:
        fmt.line_spacing = line_multiple
    if first_indent is not None:
        fmt.first_line_indent = Pt(first_indent)
    if hanging is not None:
        fmt.left_indent = Pt(hanging)
        fmt.first_line_indent = Pt(-hanging)
    if space_before is not None:
        fmt.space_before = Pt(space_before)
    if space_after is not None:
        fmt.space_after = Pt(space_after)
    return paragraph


def _add_heading(document: Any, text: str, level: int, **overrides: Any) -> Any:
    paragraph = document.add_heading(text, level=level)
    for run in paragraph.runs:
        if overrides.get("cn") or overrides.get("latin"):
            _set_rfonts(
                run._element.get_or_add_rPr(), cn=overrides.get("cn"), latin=overrides.get("latin")
            )
        if overrides.get("size") is not None:
            run.font.size = Pt(overrides["size"])
        if overrides.get("bold") is not None:
            run.font.bold = overrides["bold"]
    fmt = paragraph.paragraph_format
    if overrides.get("alignment"):
        fmt.alignment = _ALIGN[overrides["alignment"]]
    if overrides.get("line_exact") is not None:
        fmt.line_spacing = Pt(overrides["line_exact"])
    if overrides.get("space_before") is not None:
        fmt.space_before = Pt(overrides["space_before"])
    if overrides.get("space_after") is not None:
        fmt.space_after = Pt(overrides["space_after"])
    return paragraph


def _write_cell(cell: Any, text: str, **fmt: Any) -> None:
    for extra in cell.paragraphs[1:]:
        extra._element.getparent().remove(extra._element)
    paragraph = cell.paragraphs[0]
    for child in list(paragraph._p):
        if child.tag != qn("w:pPr"):
            paragraph._p.remove(child)
    run = paragraph.add_run(text)
    if fmt.get("cn") or fmt.get("latin"):
        _set_rfonts(run._element.get_or_add_rPr(), cn=fmt.get("cn"), latin=fmt.get("latin"))
    if fmt.get("size") is not None:
        run.font.size = Pt(fmt["size"])
    if fmt.get("bold") is not None:
        run.font.bold = fmt["bold"]
    p_fmt = paragraph.paragraph_format
    if fmt.get("alignment"):
        p_fmt.alignment = _ALIGN[fmt["alignment"]]
    if fmt.get("line_exact") is not None:
        p_fmt.line_spacing = Pt(fmt["line_exact"])


def _set_table_borders(table: Any, *, three_line: bool) -> None:
    tbl_pr = table._tbl.tblPr
    existing = tbl_pr.find(qn("w:tblBorders"))
    if existing is not None:
        tbl_pr.remove(existing)
    borders = OxmlElement("w:tblBorders")
    edges = ("top", "left", "bottom", "right", "insideH", "insideV")
    for edge in edges:
        element = OxmlElement(f"w:{edge}")
        visible = edge in {"top", "bottom"} if three_line else True
        element.set(qn("w:val"), "single" if visible else "nil")
        if visible:
            element.set(qn("w:sz"), "12" if edge in {"top", "bottom"} else "4")
            element.set(qn("w:space"), "0")
            element.set(qn("w:color"), "000000")
        borders.append(element)
    tbl_pr.append(borders)
    if three_line and table.rows:
        for cell in table.rows[0].cells:
            tc_pr = cell._tc.get_or_add_tcPr()
            tc_borders = tc_pr.find(qn("w:tcBorders"))
            if tc_borders is None:
                tc_borders = OxmlElement("w:tcBorders")
                tc_pr.append(tc_borders)
            bottom = OxmlElement("w:bottom")
            bottom.set(qn("w:val"), "single")
            bottom.set(qn("w:sz"), "8")
            bottom.set(qn("w:space"), "0")
            bottom.set(qn("w:color"), "000000")
            tc_borders.append(bottom)


def _set_table_alignment(table: Any, alignment: str) -> None:
    tbl_pr = table._tbl.tblPr
    existing = tbl_pr.find(qn("w:jc"))
    if existing is not None:
        tbl_pr.remove(existing)
    jc = OxmlElement("w:jc")
    jc.set(qn("w:val"), "both" if alignment == "justify" else alignment)
    tbl_pr.append(jc)


def _set_header_repeat(table: Any, enabled: bool) -> None:
    if not enabled or not table.rows:
        return
    tr_pr = table.rows[0]._tr.get_or_add_trPr()
    header = OxmlElement("w:tblHeader")
    header.set(qn("w:val"), "true")
    tr_pr.append(header)


def _add_simple_table(
    document: Any,
    rows_data: list[list[str]],
    *,
    three_line: bool = True,
    alignment: str = "center",
    header_repeat: bool = True,
    cell_fmt: dict[str, Any] | None = None,
) -> Any:
    table = document.add_table(rows=len(rows_data), cols=len(rows_data[0]))
    _set_table_borders(table, three_line=three_line)
    _set_table_alignment(table, alignment)
    _set_header_repeat(table, header_repeat)
    fmt = cell_fmt or {
        "cn": "宋体",
        "latin": "Times New Roman",
        "size": 10.5,
        "alignment": "center",
    }
    for row_index, row in enumerate(rows_data):
        for col_index, text in enumerate(row):
            _write_cell(table.cell(row_index, col_index), text, **fmt)
    return table


def _add_caption(
    document: Any,
    text: str,
    *,
    cn: str = "黑体",
    latin: str = "Times New Roman",
    size: float = 10.5,
    bold: bool = False,
    alignment: str = "center",
) -> Any:
    return _add_para(
        document,
        text,
        style="DocCaption",
        cn=cn,
        latin=latin,
        size=size,
        bold=bold,
        alignment=alignment,
    )


def _add_figure(document: Any, tmp_dir: Path, *, alignment: str = "center") -> None:
    image_path = tmp_dir / "golden-1px.png"
    image_path.write_bytes(_PNG_1X1)
    paragraph = document.add_paragraph()
    paragraph.paragraph_format.alignment = _ALIGN[alignment]
    paragraph.add_run().add_picture(str(image_path), width=Mm(20))
    image_path.unlink(missing_ok=True)


def _add_omml(document: Any, *, alignment: str = "right") -> None:
    paragraph = document.add_paragraph()
    paragraph.paragraph_format.alignment = _ALIGN[alignment]
    paragraph._p.append(parse_xml(_OMML))


def _add_toc_field(document: Any) -> None:
    paragraph = document.add_paragraph()
    field = OxmlElement("w:fldSimple")
    field.set(qn("w:instr"), 'TOC \\o "1-3" \\h \\z \\u')
    paragraph._p.append(field)


def _add_hyperlink_paragraph(document: Any, text: str, url: str) -> Any:
    from docx.opc.constants import RELATIONSHIP_TYPE as RT

    paragraph = document.add_paragraph()
    run = paragraph.add_run(text)
    rel_id = paragraph.part.relate_to(url, RT.HYPERLINK, is_external=True)
    hyperlink = OxmlElement("w:hyperlink")
    hyperlink.set(qn("r:id"), rel_id)
    link_run = OxmlElement("w:r")
    link_text = OxmlElement("w:t")
    link_text.text = "在线规范链接"
    link_run.append(link_text)
    hyperlink.append(link_run)
    paragraph._p.append(hyperlink)
    return paragraph, run


def _clean_environ() -> None:
    for key in list(os.environ):
        if key.startswith(SIMPLIFIED_ENV_PREFIX):
            os.environ.pop(key, None)


def _grant_approval(client: TestClient, task_id: str, kind: str) -> str:
    app = client.app
    with app.state.session_factory() as session:  # type: ignore[attr-defined]
        store = TaskStore(session)
        row = store.create_confirmation(
            task_id=task_id,
            step_id="golden-eval",
            kind=ConfirmationKind(kind),
            title=f"黄金评测授权：{kind}",
            summary="黄金评测：模拟人工批准",
            items=[],
            payload=None,
        )
        row.status = ConfirmationStatus.approved.value
        row.resolved_at = utcnow()
        row.resolved_by = "golden-eval"
        session.commit()
        return str(row.id)


# --------------------------------------------------------------------------- 6 篇黄金样本


def _build_clean_standard(path: Path, tmp_dir: Path) -> Path:
    """符合 GB/T 7713.1 本科规范的完好标准论文：应零 P0/P1 误报。"""
    document = Document()
    _configure_styles(document)
    _ensure_caption_style(document)
    margins = {"top": 25, "bottom": 25, "left": 25, "right": 25}

    _configure_section(document.sections[0], margins=margins, page_number=False)
    _add_para(document, "示例大学本科毕业论文", cn="黑体", size=18, alignment="center")
    _add_para(
        document, "题目：论文格式规范自动审计系统设计", cn="宋体", size=16, alignment="center"
    )

    front = document.add_section(WD_SECTION.NEW_PAGE)
    _configure_section(
        front,
        margins=margins,
        page_number=True,
        number_format="upperRoman",
        header_text="",
    )
    _add_para(document, "摘  要", cn="黑体", size=16, alignment="center")
    _add_para(
        document,
        "本文围绕论文格式规范自动检查方法展开研究，设计规则抽取、结构解析与修订生成流程，"
        "并通过可复现实验验证其有效性，为高校论文格式质量保障提供工程化方案。",
        cn="宋体",
        latin="Times New Roman",
        size=12,
        line_exact=20,
    )
    _add_para(document, "关键词：格式规范；自动审计；论文工作台", cn="宋体", size=12)
    _add_para(
        document,
        "ABSTRACT",
        cn="Times New Roman",
        latin="Times New Roman",
        size=16,
        alignment="center",
    )
    _add_para(
        document,
        "This paper studies automated checking of thesis formatting rules and validates "
        "a deterministic workflow for rule extraction, structure parsing and redline export.",
        latin="Times New Roman",
        size=12,
    )
    _add_para(document, "KEY WORDS: format; audit; thesis", latin="Times New Roman", size=12)
    _add_para(document, "目  录", cn="黑体", size=16, alignment="center")
    _add_toc_field(document)

    body = document.add_section(WD_SECTION.NEW_PAGE)
    _configure_section(
        body,
        margins=margins,
        page_number=True,
        number_format="decimal",
        page_start=1,
        header_text="",
    )
    _add_heading(document, "1 绪论", 1)
    _add_para(document, "本文研究论文格式规范的自动化检查方法，关注规则抽取、审计与修订生成。")
    _add_heading(document, "1.1 研究背景", 2)
    _add_para(document, "高校格式规范分散在模板与手册中，人工核对成本高且容易遗漏。")
    _add_heading(document, "1.1.1 研究方法", 3)
    _add_para(document, "系统以确定性规则引擎为核心，结合结构解析与可复核的补丁变更集。")

    _add_caption(document, "表 1-1 参数配置")
    _add_simple_table(
        document,
        [
            ["参数", "取值", "说明"],
            ["页边距", "25mm", "上下左右一致"],
            ["正文", "小四宋体", "行距 1.5 倍"],
        ],
        three_line=True,
        alignment="center",
        header_repeat=True,
    )
    _add_figure(document, tmp_dir, alignment="center")
    _add_caption(document, "图 1-1 系统流程")
    _add_omml(document, alignment="right")
    _add_caption(document, "式（1-1）质能方程")

    _add_para(document, "参考文献", cn="黑体", size=16, alignment="center")
    _add_para(
        document,
        "[1] 张三. 论文格式规范研究[J]. 教育技术学报, 2024(3): 12-20.",
        cn="宋体",
        latin="Times New Roman",
        size=10.5,
        line_exact=18,
    )
    _add_para(
        document,
        "[2] 李四. 排版规范与自动检查[M]. 北京: 学术出版社, 2023.",
        cn="宋体",
        latin="Times New Roman",
        size=10.5,
        line_exact=18,
    )
    document.save(str(path))
    return path


def _build_engineering_complex(path: Path, tmp_dir: Path) -> Path:
    """工科论文：合并三线表、按章编号、OMML 公式与正文/题注/参考文献格式违规。"""
    document = Document()
    _configure_styles(
        document,
        body_cn="楷体",
        body_size=10.5,
        body_line_multiple=None,
        body_line_exact=16.0,
        body_alignment="left",
        body_indent=0.0,
        heading_cn=("黑体", "黑体", "黑体"),
        heading_sizes=(16.0, 14.0, 12.0),
        heading_align=("center", "left", "left"),
    )
    _ensure_caption_style(document)
    margins = {"top": 20, "bottom": 20, "left": 20, "right": 20}
    _configure_section(
        document.sections[0],
        margins=margins,
        page_number=True,
        number_format="decimal",
        page_start=1,
        header_text="",
        header_distance_mm=15,
        footer_distance_mm=17.5,
    )
    _add_heading(document, "2 系统设计", 1)
    _add_para(document, "本章给出系统的总体结构、参数配置与关键公式说明。")
    _add_heading(document, "2.1 参数建模", 2)
    _add_para(document, "表格参数覆盖温度与压力工况，用于验证三线表与合并单元格的审计鲁棒性。")
    _add_heading(document, "2.1.1 平衡方程", 3)
    _add_para(document, "系统满足能量守恒关系，具体公式如下所示。")

    _add_caption(
        document,
        "表 2-1 参数对照表",
        cn="宋体",
        latin="Arial",
        size=12,
        bold=True,
        alignment="left",
    )
    table = document.add_table(rows=4, cols=4)
    _set_table_borders(table, three_line=False)
    _set_table_alignment(table, "left")
    table.cell(0, 0).merge(table.cell(0, 1))
    table.cell(1, 0).merge(table.cell(2, 0))
    cell_fmt = {"cn": "楷体", "latin": "Arial", "size": 12, "alignment": "left"}
    _write_cell(table.cell(0, 0), "参数类别", **cell_fmt)
    _write_cell(table.cell(0, 2), "取值", **cell_fmt)
    _write_cell(table.cell(0, 3), "说明", **cell_fmt)
    _write_cell(table.cell(1, 0), "基本参数", **cell_fmt)
    _write_cell(table.cell(1, 1), "温度", **cell_fmt)
    _write_cell(table.cell(1, 2), "25", **cell_fmt)
    _write_cell(table.cell(1, 3), "摄氏度", **cell_fmt)
    _write_cell(table.cell(2, 1), "压力", **cell_fmt)
    _write_cell(table.cell(2, 2), "101", **cell_fmt)
    _write_cell(table.cell(2, 3), "kPa", **cell_fmt)
    _write_cell(table.cell(3, 0), "控制变量", **cell_fmt)
    _write_cell(table.cell(3, 1), "流量", **cell_fmt)
    _write_cell(table.cell(3, 2), "3.5", **cell_fmt)
    _write_cell(table.cell(3, 3), "L/min", **cell_fmt)

    _add_figure(document, tmp_dir, alignment="center")
    _add_caption(
        document,
        "图 2-1 系统结构图",
        cn="宋体",
        latin="Arial",
        size=12,
        bold=True,
        alignment="left",
    )
    _add_omml(document, alignment="right")
    _add_caption(document, "式（2-1）平衡方程")

    _add_para(document, "参考文献", cn="黑体", size=16, alignment="center")
    _add_para(
        document,
        "[1] 王五. 工程论文格式规范[J]. 工程设计学报, 2024, 31(2): 45-52.",
        cn="楷体",
        latin="Arial",
        size=12,
        line_exact=22,
    )
    _add_para(
        document,
        "[2] 赵六. 科技写作指南[M]. 北京: 科学出版社, 2022.",
        cn="楷体",
        latin="Arial",
        size=12,
        line_exact=22,
    )
    document.save(str(path))
    return path


def _build_humanities_refs(path: Path, tmp_dir: Path) -> Path:
    """人文社科论文：摘要字数不足、Key words 写法、参考文献悬挂缩进/西文字体违规。"""
    del tmp_dir
    document = Document()
    _configure_styles(
        document,
        body_cn="宋体",
        body_size=12.0,
        body_line_multiple=1.5,
        body_alignment="justify",
        body_indent=24.0,
        heading_cn=("黑体", "黑体", "楷体"),
        heading_sizes=(16.0, 14.0, 12.0),
        heading_bold=(False, False, True),
        heading_align=("center", "left", "left"),
    )
    _ensure_caption_style(document)
    margins = {"top": 25, "bottom": 25, "left": 25, "right": 25}
    _configure_section(
        document.sections[0],
        margins=margins,
        page_number=True,
        number_format="decimal",
        page_start=1,
        header_text="",
    )
    _add_para(document, "摘  要", cn="黑体", size=16, alignment="center")
    _add_para(document, "本文讨论文学叙事与批评方法。", cn="宋体", size=12)  # 过短，触发 min_chars
    _add_para(document, "关键词：文学；叙事；批评", cn="宋体", size=12)
    _add_para(document, "ABSTRACT", latin="Times New Roman", size=16, alignment="center")
    _add_para(
        document,
        "This paper discusses narrative structure and critical methods in literature.",
        latin="Times New Roman",
        size=12,
    )
    _add_para(
        document, "Key words: literature; narrative; criticism", latin="Times New Roman", size=12
    )
    _add_para(document, "目  录", cn="黑体", size=16, alignment="center")

    _add_heading(document, "一、绪论", 1)
    _add_para(document, "文学研究强调文本细读与历史语境的结合，本文据此展开论述。")
    _add_heading(document, "（一）研究背景", 2)
    _add_para(document, "既有研究多关注叙事技巧，对格式规范的自动化检查讨论较少。")
    _add_heading(document, "（二）研究方法", 3)
    _add_para(document, "本文采用文本分析与案例比较相结合的方法。")

    _add_para(document, "参考文献", cn="黑体", size=16, alignment="center")
    for text in (
        "[1] 张三. 叙事结构研究[J]. 文学评论, 2024(3): 12-20.",
        "[2] 李四. 批评理论导论[M]. 北京: 学术出版社, 2023.",
    ):
        _add_para(
            document,
            text,
            cn="黑体",
            latin="Arial",
            size=12,
            line_exact=20,
            first_indent=24,
        )
    document.save(str(path))
    return path


def _build_toc_and_sections(path: Path, tmp_dir: Path) -> Path:
    """自动目录 + 封面/罗马前置/阿拉伯正文分节页码错乱 + H1–H3 标题格式错误。"""
    del tmp_dir
    document = Document()
    _configure_styles(
        document,
        body_cn="宋体",
        body_size=12.0,
        body_line_multiple=1.5,
        body_alignment="justify",
        body_indent=24.0,
        heading_cn=("宋体", "宋体", "楷体"),
        heading_sizes=(18.0, 12.0, 12.0),
        heading_bold=(False, False, False),
        heading_align=("left", "center", "left"),
    )
    _ensure_caption_style(document)
    margins = {"top": 25, "bottom": 25, "left": 25, "right": 25}

    _configure_section(document.sections[0], margins=margins, page_number=True)
    _add_para(document, "示例大学本科毕业论文", cn="黑体", size=18, alignment="center")
    _add_para(document, "题目：目录与分节页码测试", cn="宋体", size=16, alignment="center")

    front = document.add_section(WD_SECTION.NEW_PAGE)
    _configure_section(
        front,
        margins=margins,
        page_number=False,
        number_format="lowerRoman",
    )
    _add_para(document, "摘  要", cn="黑体", size=16, alignment="center")
    _add_para(
        document, "本文用于验证目录域与分节页码设置，并覆盖标题格式检查。", cn="宋体", size=12
    )
    _add_para(document, "关键词：目录；分节；页码", cn="宋体", size=12)
    _add_para(document, "ABSTRACT", latin="Times New Roman", size=16, alignment="center")
    _add_para(
        document,
        "This thesis validates automatic table of contents and multi-section page numbering.",
        latin="Times New Roman",
        size=12,
    )
    _add_para(document, "KEY WORDS: contents; section; page", latin="Times New Roman", size=12)
    _add_para(document, "目  录", cn="黑体", size=16, alignment="center")
    _add_toc_field(document)

    body = document.add_section(WD_SECTION.CONTINUOUS)
    _configure_section(
        body,
        margins=margins,
        page_number=True,
        number_format="lowerRoman",
        page_start=2,
    )
    _add_heading(document, "1 绪论", 1, bold=True)
    _add_para(document, "本章介绍研究背景与论文结构安排。")
    _add_heading(document, "1.1 研究背景", 2)
    _add_para(document, "分节页码错乱是论文排版中的高频问题。")
    _add_heading(document, "1.1.1 研究目标", 3)
    _add_para(document, "验证封面、前置部分与正文的页码规则。")
    _add_para(document, "参考文献", cn="黑体", size=16, alignment="center")
    _add_para(
        document,
        "[1] 周七. 论文分节排版研究[J]. 排版技术, 2024(1): 1-8.",
        cn="宋体",
        latin="Times New Roman",
        size=10.5,
        line_exact=18,
    )
    document.save(str(path))
    return path


def _build_global_numbering_and_guards(path: Path, tmp_dir: Path) -> Path:
    """全文连续编号、参考文献标题干扰项，以及含图片/超链接/批注的受保护段落。"""
    document = Document()
    _configure_styles(
        document,
        body_cn="楷体",
        body_size=10.5,
        body_line_multiple=None,
        body_line_exact=16.0,
        body_alignment="left",
        body_indent=0.0,
        heading_cn=("黑体", "黑体", "黑体"),
        heading_sizes=(16.0, 14.0, 12.0),
        heading_align=("center", "left", "left"),
    )
    _ensure_caption_style(document)
    margins = {"top": 20, "bottom": 20, "left": 20, "right": 20}
    _configure_section(
        document.sections[0],
        margins=margins,
        page_number=True,
        number_format="decimal",
        page_start=1,
        header_text="XX大学本科毕业论文",
        header_distance_mm=15,
        footer_distance_mm=17.5,
    )
    _add_heading(document, "1 绪论", 1)
    _add_para(document, "全文连续编号测试：图1、表1 与 式(1) 采用全局序号。")
    _add_para(document, "参考文献的格式要求如下：进入正式参考文献章节前，本句属于正文段落。")
    _add_heading(document, "1.1 受保护内容", 2)
    protected, comment_run = _add_hyperlink_paragraph(
        document, "含图片、超链接与批注的受保护段落。", "https://example.edu/format-spec"
    )
    _add_figure(document, tmp_dir, alignment="center")  # 额外独立图片，下面再插一张进入受保护段
    # 把图片也嵌入受保护段落，使其同时含 drawing + hyperlink + comment
    image_path = tmp_dir / "guard-1px.png"
    image_path.write_bytes(_PNG_1X1)
    protected.add_run().add_picture(str(image_path), width=Mm(12))
    image_path.unlink(missing_ok=True)
    document.add_comment(comment_run, text="需人工复核的批注", author="golden", initials="G")

    _add_caption(document, "表1 连续编号参数表")
    _add_simple_table(
        document,
        [["参数", "取值"], ["行距", "20 磅"]],
        three_line=True,
        alignment="center",
        header_repeat=True,
        cell_fmt={"cn": "宋体", "latin": "Times New Roman", "size": 10.5, "alignment": "center"},
    )
    _add_caption(document, "图1 连续编号流程图")
    _add_omml(document, alignment="right")
    _add_caption(document, "式(1) 连续编号公式")

    _add_para(document, "参考文献", cn="黑体", size=16, alignment="center")
    _add_para(
        document,
        "[1] 孙八. 连续编号规范研究[J]. 标准科学, 2024(2): 10-16.",
        cn="楷体",
        latin="Arial",
        size=12,
        line_exact=22,
    )
    document.save(str(path))
    return path


def _build_mixed_dirty_thesis(path: Path, tmp_dir: Path) -> Path:
    """综合脏样本：同时触发版面、标题、题注、表格与参考文献问题。"""
    document = Document()
    _configure_styles(
        document,
        body_cn="楷体",
        body_size=10.5,
        body_line_multiple=1.25,
        body_alignment="left",
        body_indent=0.0,
        heading_cn=("宋体", "楷体", "宋体"),
        heading_sizes=(18.0, 13.0, 12.0),
        heading_bold=(False, False, False),
        heading_align=("left", "center", "left"),
    )
    _ensure_caption_style(document)
    margins = {"top": 15, "bottom": 15, "left": 15, "right": 15}

    _configure_section(document.sections[0], margins=margins, page_number=True)
    _add_para(document, "综合脏论文封面", cn="宋体", size=18, alignment="center")

    front = document.add_section(WD_SECTION.NEW_PAGE)
    _configure_section(front, margins=margins, page_number=False, number_format="lowerRoman")
    _add_para(document, "摘  要", cn="宋体", size=16)
    _add_para(
        document,
        "本文同时覆盖版面、标题、题注、表格和参考文献等多类格式问题，用于验证审计与批量修复能力。",
        cn="楷体",
        size=10.5,
    )
    _add_para(document, "关键词：综合；脏样本", cn="宋体", size=12)
    _add_para(document, "ABSTRACT", latin="Times New Roman", size=16)
    _add_para(
        document,
        "This mixed dirty thesis triggers multiple layout, heading, caption and reference issues.",
        latin="Times New Roman",
        size=12,
    )
    _add_para(document, "Key words: mixed; dirty; thesis", latin="Times New Roman", size=12)
    _add_para(document, "目  录", cn="黑体", size=16)

    body = document.add_section(WD_SECTION.NEW_PAGE)
    _configure_section(
        body, margins=margins, page_number=True, number_format="decimal", page_start=1
    )
    _add_heading(document, "1 绪论", 1, bold=True)
    _add_para(document, "正文段落用于触发正文字体、字号、行距、缩进与对齐问题。")
    _add_heading(document, "1.1 研究背景", 2)
    _add_para(document, "表格与图片题注位置、字体、字号和表格三线表均被刻意破坏。")
    _add_heading(document, "1.1.1 研究内容", 3)
    _add_para(document, "参考文献条目也存在字体、字号与行距偏差。")
    _add_caption(
        document,
        "表 1-1 混合脏样本参数表",
        cn="宋体",
        latin="Arial",
        size=12,
        bold=True,
        alignment="left",
    )
    _add_simple_table(
        document,
        [["参数", "取值"], ["格式", "脏样本"]],
        three_line=False,
        alignment="left",
        header_repeat=False,
        cell_fmt={"cn": "楷体", "latin": "Arial", "size": 12, "alignment": "left"},
    )
    _add_figure(document, tmp_dir, alignment="center")
    _add_caption(document, "图 1-1 混合脏样本流程图", cn="宋体", size=12, alignment="left")
    _add_omml(document, alignment="left")
    _add_caption(document, "图 1-2 错误前缀公式题注", cn="宋体", size=12)

    _add_para(document, "参考文献", cn="宋体", size=16)
    _add_para(
        document,
        "[1] 吴九. 论文格式综合研究[J]. 教育技术学报, 2024(4): 20-28.",
        cn="楷体",
        latin="Arial",
        size=12,
        line_exact=22,
    )
    document.save(str(path))
    return path


SAMPLES: tuple[tuple[str, str, Any], ...] = (
    ("clean_standard", "gb_t_7713_1_undergrad", _build_clean_standard),
    ("engineering_complex", "engineering_thesis_general", _build_engineering_complex),
    ("humanities_refs", "humanities_thesis_general", _build_humanities_refs),
    ("toc_and_sections", "gb_t_7713_1_undergrad", _build_toc_and_sections),
    (
        "global_numbering_and_guards",
        "engineering_thesis_general",
        _build_global_numbering_and_guards,
    ),
    ("mixed_dirty_thesis", "gb_t_7713_1_undergrad", _build_mixed_dirty_thesis),
)


# --------------------------------------------------------------------------- 单篇端到端评测


def _create_app_client(case_dir: Path) -> TestClient:
    settings = Settings(
        **{
            "_env_file": None,
            "app_env": "test",
            "database_url": f"sqlite:///{case_dir / 'eval.db'}",
            "redis_url": None,
            "model_provider": "mock",
            "artifact_root": case_dir / "artifacts",
            "log_level": "critical",
        }
    )
    app = create_app(settings)
    Base.metadata.create_all(app.state.engine)
    return TestClient(app)


def _api_json(response: Any, *, expected: int, action: str) -> Any:
    if response.status_code != expected:
        raise RuntimeError(f"{action} 失败：HTTP {response.status_code} {response.text[:500]}")
    return response.json()


def _parse_file(path: Path) -> Any:
    payload = path.read_bytes()
    return parse_docx(
        path,
        filename=path.name,
        sha256=hashlib.sha256(payload).hexdigest(),
        size_bytes=len(payload),
    )


def _guard_nodes_preserved(ir: Any) -> bool:
    for node in ir.nodes:
        meta = node.meta if isinstance(node.meta, dict) else {}
        if meta.get("has_object") and meta.get("has_hyperlink") and meta.get("has_comment"):
            return True
    return False


def _evaluate_sample(name: str, pack_id: str, builder: Any, root: Path) -> dict[str, Any]:
    case_dir = root / name
    case_dir.mkdir(parents=True, exist_ok=True)
    errors: list[str] = []
    source_path = builder(case_dir / f"{name}.docx", case_dir)

    client = _create_app_client(case_dir)
    with client:
        task = _api_json(
            client.post("/api/v1/tasks", json={"goal": f"golden benchmark: {name}"}),
            expected=201,
            action="创建任务",
        )
        task_id = str(task["task"]["id"])
        with source_path.open("rb") as handle:
            _api_json(
                client.post(
                    f"/api/v1/tasks/{task_id}/artifacts",
                    files={"file": (source_path.name, handle, DOCX_MIME)},
                    data={"role": "thesis"},
                ),
                expected=201,
                action="上传论文",
            )
        _api_json(
            client.post(f"/api/v1/tasks/{task_id}/rules/school", json={"preset": pack_id}),
            expected=200,
            action="载入内置规则包",
        )
        _grant_approval(client, task_id, "rule_batch")
        _api_json(
            client.post(f"/api/v1/tasks/{task_id}/rules/confirm"),
            expected=200,
            action="确认规则包",
        )
        pack_json = _api_json(
            client.get(f"/api/v1/tasks/{task_id}/rules"),
            expected=200,
            action="读取规则包",
        )
        pack = RulePack.from_dict(pack_json)

        before_resp = _api_json(
            client.post(f"/api/v1/tasks/{task_id}/audit/run"),
            expected=200,
            action="修复前审计",
        )
        before_report = before_resp["report"]
        before_findings = before_report["findings"]
        before_fixable = sum(1 for item in before_findings if item.get("fixable"))
        before_counts = before_resp["counts"]

        changeset_id: str | None = None
        verify_checksum = str(before_resp["checksum"])
        derived_path = case_dir / "derived.docx"
        redline_items: list[dict[str, Any]] | None = None

        if before_fixable > 0:
            created = _api_json(
                client.post(
                    f"/api/v1/tasks/{task_id}/changesets",
                    json={
                        "kind": "layout",
                        "title": f"黄金评测自动修复：{name}",
                        "summary": f"{name} 自动生成排版修复变更集",
                    },
                ),
                expected=201,
                action="创建 ChangeSet",
            )
            changeset_id = str(created["id"])
            if not created.get("items"):
                raise RuntimeError(f"{name}: ChangeSet 未生成任何修复条目")
            confirmed = _api_json(
                client.post(f"/api/v1/changesets/{changeset_id}/confirm"),
                expected=200,
                action="确认 ChangeSet",
            )
            confirmation_id = str(confirmed["confirmation_id"])
            _api_json(
                client.post(
                    f"/api/v1/tasks/{task_id}/confirmations/{confirmation_id}",
                    json={"decision": "approved"},
                ),
                expected=200,
                action="批准 changeset_review",
            )
            applied = _api_json(
                client.post(f"/api/v1/changesets/{changeset_id}/apply"),
                expected=200,
                action="应用 ChangeSet",
            )
            artifact = applied["artifact"]
            artifact_id = str(artifact["id"])
            verified = _api_json(
                client.post(f"/api/v1/changesets/{changeset_id}/verify"),
                expected=200,
                action="复核 ChangeSet",
            )
            verify_checksum = str(verified["checksum"])
            redline_items = [
                {
                    "locator": item.get("locator"),
                    "operation": item.get("operation") or item.get("op"),
                    "before": item.get("before"),
                    "after": item.get("after"),
                    "reason": item.get("reason"),
                }
                for item in (applied.get("changes") or [])
            ]
            download = client.get(f"/api/v1/artifacts/{artifact_id}/download")
            if download.status_code != 200:
                raise RuntimeError(
                    f"{name}: 下载派生稿失败 HTTP {download.status_code} {download.text[:200]}"
                )
            derived_path.write_bytes(download.content)
        else:
            derived_path.write_bytes(source_path.read_bytes())

    ooxml_valid = False
    after_findings: list[dict[str, Any]] = []
    after_counts: dict[str, int] = {}
    derived_ir: Any = None
    try:
        Document(str(derived_path))  # python-docx 重新打开
        derived_ir = _parse_file(derived_path)  # parse_docx 重新解析
        ooxml_valid = True
        after_report = audit_document(derived_ir, pack)
        after_counts = after_report.counts
        after_findings = [item.to_dict() for item in after_report.findings]
    except Exception as exc:  # 评测脚本需记录任何解析失败
        errors.append(f"派生稿解析/审计失败：{type(exc).__name__}: {exc}")

    redline_valid = False
    redline_meta: dict[str, Any] = {}
    try:
        redline_bytes, redline_result = build_redline_bytes(
            source_path.read_bytes(),
            derived_path.read_bytes(),
            changeset_items=redline_items,
            author="thesis-workbench",
            timestamp="2026-01-01T00:00:00Z",
        )
        redline_path = case_dir / "redline-diff.docx"
        redline_path.write_bytes(redline_bytes)
        Document(str(redline_path))
        _parse_file(redline_path)
        redline_valid = True
        redline_meta = redline_result.to_metadata()
    except Exception as exc:
        errors.append(f"修订对比稿生成/解析失败：{type(exc).__name__}: {exc}")

    before_total = len(before_findings)
    after_total = len(after_findings)
    after_fixable = sum(1 for item in after_findings if item.get("fixable"))
    if before_fixable == 0:
        reduction_rate = 1.0 if after_fixable == 0 else 0.0
    else:
        reduction_rate = round((before_fixable - after_fixable) / before_fixable, 4)

    guards_ok = True
    if name == "global_numbering_and_guards":
        guards_ok = derived_ir is not None and _guard_nodes_preserved(derived_ir)
        if not guards_ok:
            errors.append("受保护段落（drawing/hyperlink/comment）未在派生稿中完整保留")

    p0_p1 = int(before_counts.get("P0", 0)) + int(before_counts.get("P1", 0))
    if name == "clean_standard" and p0_p1 != 0:
        errors.append(f"clean_standard 存在 P0/P1 误报：{p0_p1}")
    if name != "clean_standard":
        if before_fixable == 0:
            errors.append("脏样本修复前没有可自动修复违规")
        elif after_fixable >= before_fixable:
            errors.append(f"修复后可修复违规未下降：{before_fixable} -> {after_fixable}")
    if not ooxml_valid:
        errors.append("派生稿 OOXML 校验未通过")
    if not redline_valid:
        errors.append("redline-diff.docx 校验未通过")

    return {
        "name": name,
        "rule_pack": pack_id,
        "before_findings": before_total,
        "after_findings": after_total,
        "before_fixable": before_fixable,
        "after_fixable": after_fixable,
        "before_counts": {key: int(before_counts.get(key, 0)) for key in ("P0", "P1", "P2", "P3")},
        "after_counts": {key: int(after_counts.get(key, 0)) for key in ("P0", "P1", "P2", "P3")},
        "fix_reduction_rate": reduction_rate,
        "ooxml_valid": ooxml_valid,
        "redline_valid": redline_valid,
        "changeset_id": changeset_id,
        "verify_checksum": verify_checksum,
        "redline": redline_meta,
        "after_residual_rules": sorted({str(item.get("rule_path")) for item in after_findings}),
        "guards_ok": guards_ok,
        "status": "pass" if not errors else "fail",
        "errors": errors,
    }


def run_benchmark() -> dict[str, Any]:
    _clean_environ()
    started = time.perf_counter()
    results: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory(prefix="tsw-golden-eval-") as tmp:
        root = Path(tmp)
        for name, pack_id, builder in SAMPLES:
            try:
                results.append(_evaluate_sample(name, pack_id, builder, root))
            except Exception as exc:  # 单篇失败也要产出结构化结果
                results.append(
                    {
                        "name": name,
                        "rule_pack": pack_id,
                        "before_findings": 0,
                        "after_findings": 0,
                        "before_fixable": 0,
                        "after_fixable": 0,
                        "before_counts": {"P0": 0, "P1": 0, "P2": 0, "P3": 0},
                        "after_counts": {"P0": 0, "P1": 0, "P2": 0, "P3": 0},
                        "fix_reduction_rate": 0.0,
                        "ooxml_valid": False,
                        "redline_valid": False,
                        "changeset_id": None,
                        "verify_checksum": "",
                        "redline": {},
                        "guards_ok": False,
                        "status": "fail",
                        "errors": [f"{type(exc).__name__}: {exc}"],
                    }
                )
    elapsed_ms = int((time.perf_counter() - started) * 1000)
    strict_passed = all(item["status"] == "pass" for item in results) and len(results) == len(
        SAMPLES
    )
    return {
        "benchmark": "golden-thesis-eval",
        "version": 1,
        "pure_local": True,
        "elapsed_ms": elapsed_ms,
        "strict_passed": strict_passed,
        "samples": results,
    }


def _print_table(summary: dict[str, Any]) -> None:
    print(
        f"黄金论文评测集（{len(summary['samples'])} 篇，耗时 {summary['elapsed_ms']} ms，"
        "纯本地确定性）"
    )
    header = (
        f"{'样本':<28} {'规则包':<30} {'修复前(可修/总)':>15} {'修复后(可修/总)':>15} "
        f"{'降幅':>8} {'OOXML':>6} {'Redline':>8} {'状态':>6}"
    )
    print(header)
    print("-" * len(header))
    for item in summary["samples"]:
        state = "PASS" if item["status"] == "pass" else "FAIL"
        print(
            f"{item['name']:<28} {item['rule_pack']:<30} "
            f"{str(item['before_fixable']) + '/' + str(item['before_findings']):>15} "
            f"{str(item['after_fixable']) + '/' + str(item['after_findings']):>15} "
            f"{item['fix_reduction_rate'] * 100:>7.1f}% "
            f"{'OK' if item['ooxml_valid'] else 'FAIL':>6} "
            f"{'OK' if item['redline_valid'] else 'FAIL':>8} {state:>6}"
        )
        residual = item.get("after_residual_rules") or []
        if residual:
            print(f"    残余规则：{', '.join(residual)}")
        for error in item["errors"]:
            print(f"    - {error}")
    print(f"strict_passed={summary['strict_passed']}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="黄金论文评测集与 CI 质量门禁")
    parser.add_argument("--json", action="store_true", help="输出结构化 JSON")
    parser.add_argument(
        "--strict",
        action="store_true",
        help="严格模式：断言不满足时退出码非 0（用于 CI 门禁）",
    )
    args = parser.parse_args(argv)

    summary = run_benchmark()
    if args.json:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    else:
        _print_table(summary)
    if args.strict and not summary["strict_passed"]:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
