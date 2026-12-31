"""DOCX 样例生成器。

覆盖 U-004 要求的结构：命名样式、页边距、标题、正文、表格、内嵌图片、
OMML 公式、题注、页眉页脚；另外生成"坏文件"和"假加密文件"用于错误路径。
"""

from __future__ import annotations

import base64
import contextlib
from pathlib import Path
from typing import Any

from docx import Document
from docx.oxml import OxmlElement, parse_xml
from docx.oxml.ns import qn
from docx.shared import Mm, Pt

# 1x1 透明 PNG，避免依赖 Pillow 或外部图片文件
_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)

_OMML = (
    '<m:oMathPara xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math" '
    'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
    "<m:oMath><m:r><m:t>E=mc2</m:t></m:r></m:oMath></m:oMathPara>"
)

_MARGINS_MM = {"top": 25, "bottom": 25, "left": 30, "right": 25}


def build_thesis_docx(path: Path) -> Path:
    document = Document()

    section = document.sections[0]
    section.page_width = Mm(210)
    section.page_height = Mm(297)
    section.top_margin = Mm(_MARGINS_MM["top"])
    section.bottom_margin = Mm(_MARGINS_MM["bottom"])
    section.left_margin = Mm(_MARGINS_MM["left"])
    section.right_margin = Mm(_MARGINS_MM["right"])
    section.header.paragraphs[0].text = "示例大学硕士学位论文"
    section.footer.paragraphs[0].text = "第 1 页"

    document.add_heading("第一章 绪论", level=1)
    document.add_paragraph("本文研究论文格式规范的自动化检查方法。" * 3)
    document.add_heading("1.1 研究背景", level=2)
    document.add_paragraph("高校规范分散在模板与手册中，人工核对成本很高。")

    table = document.add_table(rows=2, cols=3)
    headers = ["项目", "要求", "备注"]
    values = ["页边距", "上下 25mm", "以模板为准"]
    for column, text in enumerate(headers):
        table.cell(0, column).text = text
    for column, text in enumerate(values):
        table.cell(1, column).text = text

    image_path = path.parent / "fixture-1px.png"
    image_path.write_bytes(_PNG)
    document.add_picture(str(image_path))
    document.add_paragraph("图 1-1 系统结构示意")

    equation_paragraph = document.add_paragraph()
    equation_paragraph._p.append(parse_xml(_OMML))
    document.add_paragraph("式（1-1）质能方程")

    document.save(str(path))
    image_path.unlink(missing_ok=True)
    return path


def build_broken_zip_docx(path: Path) -> Path:
    """有 ZIP 魔数但不是合法 OOXML：签名校验放行，解析阶段失败。"""
    path.write_bytes(b"PK\x03\x04" + b"this-is-not-a-real-zip" * 8)
    return path


def build_ole_docx(path: Path) -> Path:
    """OLE 复合文档头：很像被密码保护/加密的旧式 Word 文件。"""
    path.write_bytes(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 128)
    return path


def build_plain_text(path: Path) -> Path:
    path.write_text("这不是文档", encoding="utf-8")
    return path


# ---------------------------------------------------------------- 规则审计样例

_GOOD_MARGINS = {"top": 25, "bottom": 25, "left": 30, "right": 25}


def _set_east_asia(style: Any, font: str) -> None:
    r_pr = style.element.get_or_add_rPr()
    r_fonts = r_pr.find(qn("w:rFonts"))
    if r_fonts is None:
        r_fonts = OxmlElement("w:rFonts")
        r_pr.append(r_fonts)
    r_fonts.set(qn("w:eastAsia"), font)


def _configure_styles(document: Any, *, body_font: str = "宋体", body_size: float = 12.0) -> None:
    normal = document.styles["Normal"]
    normal.font.name = "Times New Roman"
    normal.font.size = Pt(body_size)
    _set_east_asia(normal, body_font)
    normal.paragraph_format.line_spacing = 1.5

    for level, size in ((1, 16.0), (2, 14.0), (3, 12.0)):
        style = document.styles[f"Heading {level}"]
        style.font.name = "Arial"
        style.font.size = Pt(size)
        style.font.bold = True
        _set_east_asia(style, "黑体")
        style.paragraph_format.line_spacing = 1.5


def _apply_margins(document: Any, margins: dict[str, int]) -> None:
    section = document.sections[0]
    section.page_width = Mm(210)
    section.page_height = Mm(297)
    section.top_margin = Mm(margins["top"])
    section.bottom_margin = Mm(margins["bottom"])
    section.left_margin = Mm(margins["left"])
    section.right_margin = Mm(margins["right"])


def _add_picture_and_caption(document: Any, image_path: Path, *, caption_first: bool) -> None:
    if caption_first:
        document.add_paragraph("图 1-1 系统结构示意")
        document.add_picture(str(image_path))
    else:
        document.add_picture(str(image_path))
        document.add_paragraph("图 1-1 系统结构示意")


def _add_table_with_caption(document: Any, *, caption_first: bool) -> None:
    if caption_first:
        document.add_paragraph("表 2-1 参数表")
    table = document.add_table(rows=2, cols=2)
    table.cell(0, 0).text = "参数"
    table.cell(0, 1).text = "取值"
    table.cell(1, 0).text = "页边距"
    table.cell(1, 1).text = "25mm"
    if not caption_first:
        document.add_paragraph("表 2-1 参数表")


def build_template_docx(path: Path) -> Path:
    """学校模板：页边距 25/25/30/25、宋体 12pt、黑体标题、题注图下表上。"""
    document = Document()
    _configure_styles(document)
    _apply_margins(document, _GOOD_MARGINS)

    document.add_heading("第一章 绪论", level=1)
    document.add_paragraph("这里是模板正文示例。")
    document.add_heading("1.1 研究背景", level=2)
    document.add_paragraph("这里是二级标题下的正文。")

    image_path = path.parent / "fixture-template.png"
    image_path.write_bytes(_PNG)
    _add_picture_and_caption(document, image_path, caption_first=False)
    _add_table_with_caption(document, caption_first=True)

    document.save(str(path))
    image_path.unlink(missing_ok=True)
    return path


def build_good_thesis(path: Path) -> Path:
    """完全符合模板规则的论文：审计应零问题。"""
    document = Document()
    _configure_styles(document)
    _apply_margins(document, _GOOD_MARGINS)

    document.add_heading("第一章 绪论", level=1)
    document.add_paragraph("本文研究论文格式规范的自动化检查方法。")
    document.add_heading("1.1 研究背景", level=2)
    document.add_paragraph("高校规范分散在模板与手册中。")

    image_path = path.parent / "fixture-good.png"
    image_path.write_bytes(_PNG)
    _add_picture_and_caption(document, image_path, caption_first=False)
    _add_table_with_caption(document, caption_first=True)

    document.save(str(path))
    image_path.unlink(missing_ok=True)
    return path


def build_bad_thesis(path: Path) -> Path:
    """违反多条规则：页边距、正文字号、中文字体、标题跳级、题注位置。"""
    document = Document()
    _configure_styles(document, body_font="楷体", body_size=10.5)
    _apply_margins(document, {"top": 20, "bottom": 20, "left": 20, "right": 20})

    document.add_heading("第一章 绪论", level=1)
    document.add_paragraph("本文研究论文格式规范的自动化检查方法。")
    # H1 直接跳到 H3
    document.add_heading("1.1.1 研究背景", level=3)
    document.add_paragraph("高校规范分散在模板与手册中。")

    image_path = path.parent / "fixture-bad.png"
    image_path.write_bytes(_PNG)
    _add_picture_and_caption(document, image_path, caption_first=True)
    _add_table_with_caption(document, caption_first=False)

    document.save(str(path))
    image_path.unlink(missing_ok=True)
    return path


_WP_NS = "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"


def _add_floating_picture(document: Any, image_path: Path) -> None:
    """把 python-docx 生成的 inline 图片改成 wp:anchor（浮动对象）。"""
    paragraph = document.add_paragraph()
    paragraph.add_run().add_picture(str(image_path))
    drawing = paragraph._p.findall(".//" + qn("w:drawing"))[0]
    inline = drawing[0]
    children = {child.tag.rsplit("}", 1)[-1]: child for child in inline}

    anchor = parse_xml(
        f'<wp:anchor xmlns:wp="{_WP_NS}" distT="0" distB="0" distL="114300" distR="114300" '
        'simplePos="0" relativeHeight="251658240" behindDoc="0" locked="0" '
        'layoutInCell="1" allowOverlap="1"/>'
    )
    anchor.append(parse_xml(f'<wp:simplePos xmlns:wp="{_WP_NS}" x="0" y="0"/>'))
    anchor.append(
        parse_xml(
            f'<wp:positionH xmlns:wp="{_WP_NS}" relativeFrom="column">'
            "<wp:posOffset>0</wp:posOffset></wp:positionH>"
        )
    )
    anchor.append(
        parse_xml(
            f'<wp:positionV xmlns:wp="{_WP_NS}" relativeFrom="paragraph">'
            "<wp:posOffset>0</wp:posOffset></wp:positionV>"
        )
    )
    anchor.append(children["extent"])
    if "effectExtent" in children:
        anchor.append(children["effectExtent"])
    anchor.append(parse_xml(f'<wp:wrapNone xmlns:wp="{_WP_NS}"/>'))
    anchor.append(children["docPr"])
    if "cNvGraphicFramePr" in children:
        anchor.append(children["cNvGraphicFramePr"])
    anchor.append(children["graphic"])

    drawing.remove(inline)
    drawing.append(anchor)


def build_floating_figure_thesis(path: Path) -> Path:
    """U-007 样例：浮动图片（wp:anchor）也要被识别为图对象，而不只认 inline。"""
    document = Document()
    _configure_styles(document)
    _apply_margins(document, _GOOD_MARGINS)

    document.add_heading("第三章 实现", level=1)
    document.add_paragraph("如图 3-1 所示，浮动图片同样需要参与编号与引用检查。")
    image_path = path.parent / "fixture-floating.png"
    image_path.write_bytes(_PNG)
    _add_floating_picture(document, image_path)
    document.add_paragraph("图 3-1 浮动结构图")

    document.save(str(path))
    image_path.unlink(missing_ok=True)
    return path


def build_image_equation_thesis(path: Path) -> Path:
    """U-007 边界样例：公式由图片承载（没有 OMML），题注齐全。

    解析器只能看到"一张图 + 一行式题注"，无法校验公式内容；
    关系图应把它登记为图片公式候选并标记 needs_review，而不是当成普通插图。
    """
    document = Document()
    _configure_styles(document)
    _apply_margins(document, _GOOD_MARGINS)

    document.add_heading("第二章 方法", level=1)
    document.add_paragraph("本文的核心计算关系如下图所示，推导过程见正文说明。")
    image_path = path.parent / "fixture-image-equation.png"
    image_path.write_bytes(_PNG)
    document.add_picture(str(image_path))
    document.add_paragraph("式（2-1）图像公式")

    document.save(str(path))
    image_path.unlink(missing_ok=True)
    return path


def build_long_table_thesis(path: Path) -> Path:
    """版式估算样例：一张 30 行的长表，估算高度超过一页可用高度。"""
    document = Document()
    _configure_styles(document)
    _apply_margins(document, _GOOD_MARGINS)

    document.add_heading("第一章 绪论", level=1)
    document.add_paragraph("下表列出参数对照，用于验证长表可能跨页的保守提示。")
    document.add_paragraph("表 1-1 参数对照表")
    table = document.add_table(rows=30, cols=3)
    for row_index in range(30):
        table.cell(row_index, 0).text = f"参数 {row_index + 1}"
        table.cell(row_index, 1).text = "取值说明"
        table.cell(row_index, 2).text = "备注"

    document.save(str(path))
    return path


_TEXTBOX_RUN = (
    '<w:r xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
    'xmlns:v="urn:schemas-microsoft-com:vml">'
    '<w:pict><v:shape id="CaptionTextBox" style="width:200pt;height:20pt">'
    "<v:textbox><w:txbxContent><w:p><w:r><w:t>{text}</w:t></w:r></w:p></w:txbxContent>"
    "</v:textbox></v:shape></w:pict></w:r>"
)


def add_textbox_caption(document: Any, text: str) -> None:
    """在空段落里放一个浮动文本框题注（模拟模板把图题注放进文本框）。"""
    paragraph = document.add_paragraph()
    paragraph._p.append(parse_xml(_TEXTBOX_RUN.format(text=text)))


def build_caption_split_thesis(path: Path) -> Path:
    """版式估算样例：题注留在页尾，表格被整体推到下一页。

    表前约 206.7mm（可用 247mm）→ 题注稳定在第 1 页；
    12 行表约 96mm 装不下剩余空间 → 整表换页到第 2 页，稳定触发 caption_cross_page；
    96 / 247 ≈ 0.39 远低于跨页阈值，不会混进 table_cross_page。
    """
    document = Document()
    _configure_styles(document)
    _apply_margins(document, _GOOD_MARGINS)

    document.add_heading("第一章 绪论", level=1)
    for index in range(1, 25):
        document.add_paragraph(f"第{index}段：参数对照说明见下表，正文不参与分页校验。")
    document.add_paragraph("表 1-1 参数对照表")
    table = document.add_table(rows=12, cols=2)
    for row_index in range(12):
        table.cell(row_index, 0).text = f"参数 {row_index + 1}"
        table.cell(row_index, 1).text = "取值说明"

    document.save(str(path))
    return path


def build_long_paragraph_thesis(path: Path) -> Path:
    """版式估算样例：30 个长正文段落，估算页数应大于 1。"""
    document = Document()
    _configure_styles(document)
    _apply_margins(document, _GOOD_MARGINS)

    document.add_heading("第一章 绪论", level=1)
    for index in range(1, 31):
        document.add_paragraph(
            f"第{index}段：本文讨论论文格式规范的自动化检查方法、证据定位与修复边界，"
            "并给出可复现的测试说明与人工复核入口。"
        )

    document.save(str(path))
    return path


def build_multi_section_thesis(path: Path) -> Path:
    """U-007 范围选择样例：两个章节，每章多个长正文段落。"""
    document = Document()
    _configure_styles(document)
    _apply_margins(document, _GOOD_MARGINS)

    document.add_heading("第一章 绪论", level=1)
    for index in range(1, 5):
        document.add_paragraph(
            f"第一章第{index}段：本文讨论论文格式规范的自动化检查方法与实现细节。"
        )
    document.add_heading("第二章 方法", level=1)
    for index in range(1, 5):
        document.add_paragraph(f"第二章第{index}段：本文给出规则提取、审计与修复的具体方法说明。")

    document.save(str(path))
    return path


def build_complex_thesis(path: Path) -> Path:
    """U-007 样例：重复编号、编号缺失、悬空引用、未引用对象、参考文献不匹配。"""
    document = Document()
    _configure_styles(document)
    _apply_margins(document, _GOOD_MARGINS)

    document.add_heading("第一章 绪论", level=1)
    document.add_paragraph("如图 1-1 所示，系统结构清晰；见表 2-3 与式（1-4）。前人研究[1]与[3]。")

    image_path = path.parent / "fixture-complex.png"
    image_path.write_bytes(_PNG)

    document.add_picture(str(image_path))
    document.add_paragraph("图 1-1 系统结构")
    document.add_picture(str(image_path))
    document.add_paragraph("图 1-1 重复编号")

    document.add_paragraph("表 2-1 参数表")
    table = document.add_table(rows=2, cols=2)
    table.cell(0, 0).text = "参数"
    table.cell(0, 1).text = "取值"
    table.cell(1, 0).text = "页边距"
    table.cell(1, 1).text = "25mm"

    first_equation = document.add_paragraph()
    first_equation._p.append(
        parse_xml(
            '<m:oMathPara xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math" '
            'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            "<m:oMath><m:r><m:t>E=mc2</m:t></m:r></m:oMath></m:oMathPara>"
        )
    )
    document.add_paragraph("式（1-1）质能方程")

    second_equation = document.add_paragraph()
    second_equation._p.append(
        parse_xml(
            '<m:oMathPara xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math" '
            'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            "<m:oMath><m:r><m:t>a2+b2=c2</m:t></m:r></m:oMath></m:oMathPara>"
        )
    )
    document.add_paragraph("式（1-3）勾股定理")

    document.add_paragraph("[1] 张三. 论文格式研究. 2024.")
    document.add_paragraph("[2] 李四. 排版规范. 2023.")

    document.save(str(path))
    image_path.unlink(missing_ok=True)
    return path


def _set_comment_date(comment: Any, value: str) -> None:
    """python-docx 不暴露批注时间属性，直接写 OOXML（失败不影响样例可用性）。"""

    with contextlib.suppress(AttributeError):  # 仅防御不同 python-docx 小版本
        comment._element.set(qn("w:date"), value)


def build_commented_thesis(path: Path) -> Path:
    """v1.7 扩展技能样例：导师批注 + 中英文摘要 + 参考文献 + 口语化表述。

    覆盖三条批注形态：
    - 跨 run 的替换指令（可确定性生成提案）；
    - 圈定片段的删除指令（可确定性生成提案）；
    - 无确定性指令的意见（只能人工补齐改写文本）。
    """

    document = Document()
    _configure_styles(document)
    _apply_margins(document, _GOOD_MARGINS)

    document.add_heading("摘要", level=1)
    document.add_paragraph("本文研究论文格式规范的自动化检查方法与证据定位。")
    document.add_paragraph("关键词：论文格式；规则引擎；自动化检查")

    document.add_heading("Abstract", level=1)
    document.add_paragraph("This thesis studies automatic checking of thesis formatting rules.")
    document.add_paragraph("Keywords: thesis formatting; rule engine")

    document.add_heading("第一章 绪论", level=1)
    first = document.add_paragraph()
    first_head = first.add_run("我觉得这个方法")
    first_tail = first.add_run("非常好用")
    first.add_run("，值得在学院推广。")
    comment_one = document.add_comment(
        [first_head, first_tail],
        text="此处表述口语化，请改为“本文认为该方法具有较好的适用性”",
        author="张老师",
        initials="ZS",
    )
    _set_comment_date(comment_one, "2026-12-20T09:00:00Z")

    second = document.add_paragraph("众所周知，格式检查很容易出错，")
    second_target = second.add_run("这部分内容与主题无关")
    second.add_run("，建议删除。")
    comment_two = document.add_comment(
        second_target,
        text="删除",
        author="张老师",
        initials="ZS",
    )
    _set_comment_date(comment_two, "2026-12-20T09:05:00Z")

    third = document.add_paragraph("实验数据见下表，")
    third_target = third.add_run("需要补充对比实验")
    third.add_run("。")
    comment_three = document.add_comment(
        third_target,
        text="请补充与基线方法的对比实验数据",
        author="李老师",
        initials="LS",
    )
    _set_comment_date(comment_three, "2026-12-20T09:10:00Z")

    document.add_heading("参考文献", level=1)
    document.add_paragraph("［１］ 张三．论文格式研究［Ｊ］．")
    document.add_paragraph("[2] 李四. 排版规范研究[J]. 2023.")

    document.save(str(path))
    return path
