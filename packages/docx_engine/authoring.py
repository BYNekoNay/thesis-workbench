"""在线结构化论文草稿模型与 DOCX 编译引擎（M5-B）。

本模块把前端/在线写作使用的结构化 ``ThesisDraftDocument`` 编译成符合目标规则包
的论文 DOCX。编译阶段统一复用 :mod:`docx_engine.patches` 里已验证的 OOXML
原语（分节、页眉页脚、页码域、三线表、字体、更新域、zip 归一化），避免在线写作
与上传修复两条链路出现两套排版写法。

硬不变量：对内置 5 套学校/通用规则包执行
``build_scaffold_draft -> compile_draft_to_docx -> parse_docx -> audit_document``，
可自动修复的排版违规数必须为 0（见 ``tests/unit/test_authoring.py``）。
"""

from __future__ import annotations

import base64
import io
import tempfile
from pathlib import Path
from typing import Any, Literal

import docx
from docx.enum.section import WD_SECTION
from docx.enum.style import WD_STYLE_TYPE
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Mm, Pt
from pydantic import BaseModel, ConfigDict, Field, field_validator

from docx_engine.patches import (
    PatchOperation,
    PatchTarget,
    _apply_section_op,
    _enable_update_fields,
    _normalize_zip,
    _set_east_asia,
    _set_three_line_borders,
)
from rule_engine.models import RulePack

RuleSet = RulePack

# 1x1 白色 PNG：仅作为 fig 占位块的合法图片源，显示尺寸由编译引擎控制。
_PLACEHOLDER_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8"
    "/8DwHwAFBQIAX8jx0gAAAABJRU5ErkJggg=="
)

DEFAULT_ABSTRACT_ZH = (
    "本文围绕高校毕业论文格式审查依赖人工、标准难以统一的问题，设计并实现了一套基于规则引擎的"
    "论文格式自动审查系统。系统首先将学校规范文档中的版式要求抽取为带原文证据的结构化规则包，"
    "并通过文档中间表示统一解析段落、标题、页面设置、图表题注与参考文献等要素；随后由确定性"
    "检查器逐项定位违规位置，生成可追溯的问题清单，并在保证原文内容与公式对象完整性的前提下"
    "自动修复可处理的排版问题。实验结果表明，该方法能够有效降低人工核对成本，提升论文格式审查"
    "的一致性与可复现性，为在线写作与修订对比提供可靠基础。系统同时保留了文档中的图片、公式与表格等非文字对象，避免自动修复破坏原文信息。"
)
DEFAULT_ABSTRACT_EN = (
    "This thesis designs and implements a rule-based automatic format auditing system "
    "for university graduation theses. Formatting requirements are extracted from official "
    "specification documents into structured rule packs with source evidence, and a unified "
    "document intermediate representation is used to parse paragraphs, headings, page setup, "
    "captions, tables and references. Deterministic checkers locate violations with traceable "
    "locators and repair safe layout issues while preserving text and embedded objects. "
    "Experimental results show that the approach improves consistency and reproducibility."
)
DEFAULT_REFERENCES = [
    "[1] 张三. 论文格式自动审计方法研究[J]. 计算机工程与应用, 2024, 60(12): 1-10.",
    "[2] 李四. 结构化文档排版原理[M]. 北京: 高等教育出版社, 2023: 45-67.",
    "[3] 王五. 高校毕业论文规范数字化实践[J]. 现代教育技术, 2024, 34(3): 88-96.",
]
DEFAULT_ACKNOWLEDGEMENT = (
    "感谢指导教师在选题、系统设计与论文写作过程中给予的悉心指导，感谢同学与家人的支持与帮助。"
)


class DraftMeta(BaseModel):
    """论文封面元信息。"""

    model_config = ConfigDict(extra="ignore")

    title_zh: str = "基于规则引擎的论文格式自动审查系统设计与实现"
    title_en: str = "Design and Implementation of a Rule-Based Thesis Format Auditing System"
    author: str = "作者姓名"
    student_id: str = "2023000001"
    college: str = "计算机学院"
    major: str = "软件工程"
    advisor: str = "指导教师"
    date: str = "二〇二六年十二月"


class DraftBlock(BaseModel):
    """章节内的一个内容块：段落 / 表格 / 图题占位 / 公式。"""

    model_config = ConfigDict(extra="ignore")

    kind: Literal["paragraph", "table", "figure", "equation"] = "paragraph"
    text: str = ""
    caption: str | None = None
    headers: list[str] = Field(default_factory=list)
    rows: list[list[str]] = Field(default_factory=list)
    formula: str | None = None


class DraftSection(BaseModel):
    """章节树（1~3 级），标题只存纯标题，编号由编译引擎按规则包自动生成。"""

    model_config = ConfigDict(extra="ignore")

    id: str = ""
    title: str = ""
    level: int = 1
    blocks: list[DraftBlock] = Field(default_factory=list)
    children: list[DraftSection] = Field(default_factory=list)

    @field_validator("level")
    @classmethod
    def _level_range(cls, value: int) -> int:
        if value < 1 or value > 3:
            raise ValueError("章节层级只支持 1~3 级")
        return value


class ThesisDraftDocument(BaseModel):
    """可编辑、可持久化的结构化论文草稿。"""

    model_config = ConfigDict(extra="ignore")

    meta: DraftMeta = Field(default_factory=DraftMeta)
    abstract_zh: str = DEFAULT_ABSTRACT_ZH
    keywords_zh: list[str] = Field(default_factory=lambda: ["格式规范", "论文排版", "自动审计"])
    abstract_en: str = DEFAULT_ABSTRACT_EN
    keywords_en: list[str] = Field(
        default_factory=lambda: ["thesis formatting", "automated audit", "document automation"]
    )
    sections: list[DraftSection] = Field(default_factory=list)
    references: list[str] = Field(default_factory=lambda: list(DEFAULT_REFERENCES))
    acknowledgement: str = DEFAULT_ACKNOWLEDGEMENT
    template_id: str | None = None


def _default_sections() -> list[DraftSection]:
    intro_body = (
        "本章介绍课题的研究背景、研究内容与论文组织结构，说明开展论文格式自动审查研究的"
        "现实意义与工程价值。"
    )
    return [
        DraftSection(
            id="sec-1",
            title="绪论",
            level=1,
            blocks=[DraftBlock(kind="paragraph", text=intro_body)],
            children=[
                DraftSection(
                    id="sec-1-1",
                    title="研究背景",
                    level=2,
                    blocks=[
                        DraftBlock(
                            kind="paragraph",
                            text="高校毕业论文格式规范条款繁多，人工核对成本高且结果难以复现，需要借助自动化工具统一审查口径。",
                        )
                    ],
                ),
                DraftSection(
                    id="sec-1-2",
                    title="研究内容与技术路线",
                    level=2,
                    blocks=[
                        DraftBlock(
                            kind="paragraph",
                            text="本文围绕规则抽取、文档解析、确定性审计与在线写作四部分展开，形成可追溯的格式审查闭环。",
                        )
                    ],
                    children=[
                        DraftSection(
                            id="sec-1-2-1",
                            title="技术路线",
                            level=3,
                            blocks=[
                                DraftBlock(
                                    kind="paragraph",
                                    text="系统以规则包为核心驱动，通过统一文档中间表示连接解析、审计、修复与导出链路。",
                                )
                            ],
                        )
                    ],
                ),
            ],
        ),
        DraftSection(
            id="sec-2",
            title="相关技术与理论基础",
            level=1,
            blocks=[
                DraftBlock(
                    kind="paragraph",
                    text="本章梳理文档中间表示、规则引擎与自动化审计的相关研究，为系统设计提供理论依据。",
                )
            ],
        ),
        DraftSection(
            id="sec-3",
            title="系统设计与实现",
            level=1,
            blocks=[
                DraftBlock(
                    kind="paragraph",
                    text="系统采用分层架构，将规范规则、文档解析、审计检查与结构化写作能力解耦，便于扩展与测试。",
                ),
                DraftBlock(
                    kind="table",
                    caption="系统模块与职责示例表",
                    headers=["模块", "核心职责", "输出"],
                    rows=[
                        ["规则引擎", "读取并审计规则包", "问题清单"],
                        ["文档引擎", "解析与编译 DOCX", "文档中间表示"],
                        ["写作服务", "编辑草稿并编译", "论文原稿"],
                    ],
                ),
            ],
        ),
        DraftSection(
            id="sec-4",
            title="实验与结果分析",
            level=1,
            blocks=[
                DraftBlock(
                    kind="paragraph",
                    text="实验从审计准确性、排版合规性与大图量稳定性三个方面验证系统效果。",
                ),
                DraftBlock(
                    kind="figure",
                    caption="系统总体架构示意图",
                ),
            ],
        ),
        DraftSection(
            id="sec-5",
            title="结论与展望",
            level=1,
            blocks=[
                DraftBlock(
                    kind="paragraph",
                    text="本文完成了论文格式自动审查系统的设计与实现，后续可继续扩展在线协同写作与多端修订对比能力。",
                )
            ],
        ),
    ]


def build_scaffold_draft(
    rule_set: RuleSet,
    *,
    title: str | None = None,
    template_id: str | None = None,
) -> ThesisDraftDocument:
    """根据目标规则包生成一份结构完整、排版即可合规的论文骨架草稿。"""

    meta = DraftMeta()
    if title and title.strip():
        meta.title_zh = title.strip()
    return ThesisDraftDocument(
        meta=meta,
        sections=_default_sections(),
        template_id=template_id,
    )


# ------------------------------------------------------------------ 规则读取


def _confirmed_rules(pack: RuleSet) -> dict[str, Any]:
    return {
        path: rule.value for path, rule in pack.rules.items() if rule.status.value == "confirmed"
    }


def _val(rules: dict[str, Any], path: str, default: Any = None) -> Any:
    value = rules.get(path)
    return default if value is None else value


def _role_value(raw: Any, role: str) -> Any:
    if isinstance(raw, dict):
        for key in (role, "default"):
            if key in raw and raw[key] is not None:
                return raw[key]
        return None
    return raw


def _heading_rule(rules: dict[str, Any], level: int) -> dict[str, Any]:
    """读取 styles.heading_1/2/3 下的规则（兼容 styles.heading1 / headings... 写法）。"""

    defaults: dict[int, dict[str, Any]] = {
        1: {
            "size_pt": 16.0,
            "font_cn": "黑体",
            "font_en": "Times New Roman",
            "alignment": "center",
        },
        2: {"size_pt": 14.0, "font_cn": "黑体", "font_en": "Times New Roman", "alignment": "left"},
        3: {"size_pt": 12.0, "font_cn": "黑体", "font_en": "Times New Roman", "alignment": "left"},
    }
    merged = dict(defaults[level])
    prefixes = (f"styles.heading_{level}.", f"styles.heading{level}.")
    for path, value in rules.items():
        for prefix in prefixes:
            if path.startswith(prefix):
                merged[path[len(prefix) :]] = value
    return merged


def _alignment(value: Any, default: WD_ALIGN_PARAGRAPH) -> WD_ALIGN_PARAGRAPH:
    raw = str(value or "").strip().lower()
    return {
        "left": WD_ALIGN_PARAGRAPH.LEFT,
        "center": WD_ALIGN_PARAGRAPH.CENTER,
        "right": WD_ALIGN_PARAGRAPH.RIGHT,
        "justify": WD_ALIGN_PARAGRAPH.JUSTIFY,
        "both": WD_ALIGN_PARAGRAPH.JUSTIFY,
    }.get(raw, default)


def _apply_line_spacing(
    target: Any,
    *,
    exact_pt: float | None,
    multiple: float | None,
    fallback_exact: float | None,
) -> None:
    fmt = target.paragraph_format if hasattr(target, "paragraph_format") else target
    if exact_pt is not None and exact_pt > 0:
        fmt.line_spacing = Pt(float(exact_pt))
    elif multiple is not None and multiple > 0:
        fmt.line_spacing = float(multiple)
    elif fallback_exact is not None and fallback_exact > 0:
        fmt.line_spacing = Pt(float(fallback_exact))


def _style_font(
    style: Any,
    *,
    cn: str,
    latin: str,
    size_pt: float,
    bold: bool | None = None,
) -> None:
    style.font.name = latin
    style.font.size = Pt(float(size_pt))
    if bold is not None:
        style.font.bold = bold
    r_pr = style.element.get_or_add_rPr()
    r_fonts = r_pr.find(qn("w:rFonts"))
    if r_fonts is None:
        r_fonts = OxmlElement("w:rFonts")
        r_pr.insert(0, r_fonts)
    r_fonts.set(qn("w:ascii"), latin)
    r_fonts.set(qn("w:hAnsi"), latin)
    r_fonts.set(qn("w:eastAsia"), cn)


def _ensure_style(document: Any, name: str) -> Any:
    try:
        return document.styles[name]
    except KeyError:
        return document.styles.add_style(name, WD_STYLE_TYPE.PARAGRAPH)


def _configure_styles(document: Any, rules: dict[str, Any]) -> None:
    # 正文（Normal）：只有 Normal 样式的正文区域段落会被 body 规则检查。
    normal = _ensure_style(document, "Normal")
    body_cn = str(_val(rules, "styles.body.font_cn", "宋体"))
    body_en = str(_val(rules, "styles.body.font_en", "Times New Roman"))
    body_size = float(_val(rules, "styles.body.size_pt", 12.0))
    _style_font(normal, cn=body_cn, latin=body_en, size_pt=body_size, bold=False)
    body_fmt = normal.paragraph_format
    body_fmt.alignment = _alignment(
        _val(rules, "styles.body.alignment", "justify"), WD_ALIGN_PARAGRAPH.JUSTIFY
    )
    body_fmt.first_line_indent = Pt(float(_val(rules, "styles.body.first_line_indent_pt", 24.0)))
    body_fmt.space_before = Pt(float(_val(rules, "styles.body.space_before_pt", 0.0)))
    body_fmt.space_after = Pt(float(_val(rules, "styles.body.space_after_pt", 0.0)))
    _apply_line_spacing(
        body_fmt,
        exact_pt=_val(rules, "styles.body.line_spacing_pt"),
        multiple=_val(rules, "styles.body.line_spacing"),
        fallback_exact=20.0,
    )

    # 各级标题
    for level in (1, 2, 3):
        style = _ensure_style(document, f"Heading {level}")
        hr = _heading_rule(rules, level)
        font_cn = str(hr.get("font_cn") or "黑体")
        font_en = str(hr.get("font_en") or "Times New Roman")
        size_pt = float(hr.get("size_pt") or {1: 16.0, 2: 14.0, 3: 12.0}[level])
        bold_raw = hr.get("bold")
        bold = bool(bold_raw) if bold_raw is not None else False
        _style_font(style, cn=font_cn, latin=font_en, size_pt=size_pt, bold=bold)
        fmt = style.paragraph_format
        fmt.alignment = _alignment(
            hr.get("alignment"),
            WD_ALIGN_PARAGRAPH.CENTER if level == 1 else WD_ALIGN_PARAGRAPH.LEFT,
        )
        fmt.first_line_indent = Pt(0)
        fmt.space_before = Pt(float(hr.get("space_before_pt") or 0.0))
        fmt.space_after = Pt(float(hr.get("space_after_pt") or 0.0))
        _apply_line_spacing(
            fmt,
            exact_pt=hr.get("line_spacing_pt"),
            multiple=hr.get("line_spacing"),
            fallback_exact=20.0,
        )
        keep_raw = hr.get("keep_with_next")
        fmt.keep_with_next = True if keep_raw is None else bool(keep_raw)

    # 中英文摘要
    for style_name, prefix, default_cn, default_en in (
        ("Abstract ZH", "styles.abstract.zh", "宋体", "Times New Roman"),
        ("Abstract EN", "styles.abstract.en", "Times New Roman", "Times New Roman"),
    ):
        style = _ensure_style(document, style_name)
        cn = str(_val(rules, f"{prefix}.font_cn", default_cn))
        en = str(_val(rules, f"{prefix}.font_en", default_en))
        size = float(_val(rules, f"{prefix}.size_pt", 12.0))
        _style_font(style, cn=cn, latin=en, size_pt=size, bold=False)
        fmt = style.paragraph_format
        fmt.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
        fmt.first_line_indent = Pt(float(_val(rules, f"{prefix}.first_line_indent_pt", 0.0)))
        fmt.space_before = Pt(0)
        fmt.space_after = Pt(0)
        _apply_line_spacing(
            fmt,
            exact_pt=_val(rules, f"{prefix}.line_spacing_pt"),
            multiple=_val(rules, f"{prefix}.line_spacing"),
            fallback_exact=20.0,
        )

    # 关键词
    for style_name, prefix, default_cn, default_en in (
        ("Keywords ZH", "styles.keywords.zh", "宋体", "Times New Roman"),
        ("Keywords EN", "styles.keywords.en", "Times New Roman", "Times New Roman"),
    ):
        style = _ensure_style(document, style_name)
        cn = str(_val(rules, f"{prefix}.font_cn", default_cn))
        en = str(_val(rules, f"{prefix}.font_en", default_en))
        size = float(_val(rules, f"{prefix}.size_pt", 12.0))
        _style_font(style, cn=cn, latin=en, size_pt=size, bold=False)
        fmt = style.paragraph_format
        fmt.alignment = WD_ALIGN_PARAGRAPH.LEFT
        fmt.first_line_indent = Pt(0)
        fmt.space_before = Pt(0)
        fmt.space_after = Pt(0)
        _apply_line_spacing(
            fmt,
            exact_pt=_val(rules, f"{prefix}.line_spacing_pt"),
            multiple=_val(rules, f"{prefix}.line_spacing"),
            fallback_exact=20.0,
        )

    # 图表题注
    caption = _ensure_style(document, "Caption")
    cap_cn = str(_val(rules, "styles.caption.font_cn", "黑体"))
    cap_en = str(_val(rules, "styles.caption.font_en", "Times New Roman"))
    cap_size = float(_val(rules, "styles.caption.size_pt", 10.5))
    cap_bold = _val(rules, "styles.caption.bold")
    _style_font(
        caption,
        cn=cap_cn,
        latin=cap_en,
        size_pt=cap_size,
        bold=bool(cap_bold) if cap_bold is not None else False,
    )
    cap_fmt = caption.paragraph_format
    cap_fmt.alignment = WD_ALIGN_PARAGRAPH.CENTER
    cap_fmt.first_line_indent = Pt(0)
    cap_fmt.space_before = Pt(float(_val(rules, "styles.caption.space_before_pt", 0.0)))
    cap_fmt.space_after = Pt(float(_val(rules, "styles.caption.space_after_pt", 0.0)))
    _apply_line_spacing(
        cap_fmt,
        exact_pt=_val(rules, "styles.caption.line_spacing_pt"),
        multiple=_val(rules, "styles.caption.line_spacing"),
        fallback_exact=20.0,
    )

    # 参考文献条目
    ref = _ensure_style(document, "Reference Entry")
    ref_cn = str(
        _val(rules, "references.entry.font_cn", _val(rules, "styles.references.font_cn", "宋体"))
    )
    ref_en = str(
        _val(
            rules,
            "references.entry.font_en",
            _val(rules, "styles.references.font_en", "Times New Roman"),
        )
    )
    ref_size = float(
        _val(rules, "references.entry.size_pt", _val(rules, "styles.references.size_pt", 10.5))
    )
    _style_font(ref, cn=ref_cn, latin=ref_en, size_pt=ref_size, bold=False)
    ref_fmt = ref.paragraph_format
    ref_fmt.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
    hanging = _val(
        rules,
        "references.entry.hanging_indent_pt",
        _val(rules, "styles.references.hanging_indent_pt"),
    )
    if hanging is not None:
        hanging_pt = float(hanging)
        ref_fmt.left_indent = Pt(hanging_pt)
        ref_fmt.first_line_indent = Pt(-hanging_pt)
    ref_fmt.space_before = Pt(0)
    ref_fmt.space_after = Pt(0)
    _apply_line_spacing(
        ref_fmt,
        exact_pt=_val(
            rules,
            "references.entry.line_spacing_pt",
            _val(rules, "styles.references.line_spacing_pt"),
        ),
        multiple=_val(
            rules, "references.entry.line_spacing", _val(rules, "styles.references.line_spacing")
        ),
        fallback_exact=18.0,
    )

    # 前后置标题（摘要/目录/参考文献/致谢）：不是 Heading 样式，不参与标题规则。
    for style_name, cn, size_pt in (
        ("Front Matter Label", "黑体", 16.0),
        ("Back Matter Label", "黑体", 16.0),
        ("Cover Main", "黑体", 22.0),
        ("Cover Info", "宋体", 14.0),
        ("Equation", "宋体", 12.0),
    ):
        style = _ensure_style(document, style_name)
        _style_font(
            style,
            cn=cn,
            latin="Times New Roman",
            size_pt=size_pt,
            bold=style_name == "Cover Main",
        )
        fmt = style.paragraph_format
        fmt.alignment = WD_ALIGN_PARAGRAPH.CENTER
        fmt.first_line_indent = Pt(0)
        fmt.space_before = Pt(0)
        fmt.space_after = Pt(0)
        _apply_line_spacing(fmt, exact_pt=20.0, multiple=None, fallback_exact=20.0)


# ------------------------------------------------------------------ 内容写入


def _add_text_paragraph(document: Any, text: str, style_name: str) -> Any:
    paragraph = document.add_paragraph(style=style_name)
    if text:
        paragraph.add_run(text)
    return paragraph


def _add_front_title(document: Any, text: str) -> Any:
    return _add_text_paragraph(document, text, "Front Matter Label")


def _add_back_title(document: Any, text: str) -> Any:
    return _add_text_paragraph(document, text, "Back Matter Label")


def _add_toc(document: Any) -> None:
    _add_front_title(document, "目 录")
    paragraph = document.add_paragraph()
    paragraph.paragraph_format.first_line_indent = Pt(0)
    run = paragraph.add_run()
    begin = OxmlElement("w:fldChar")
    begin.set(qn("w:fldCharType"), "begin")
    instr = OxmlElement("w:instrText")
    instr.set(qn("xml:space"), "preserve")
    instr.text = ' TOC \\o "1-3" \\h \\z \\u '
    separate = OxmlElement("w:fldChar")
    separate.set(qn("w:fldCharType"), "separate")
    placeholder = OxmlElement("w:t")
    placeholder.text = "（请在 Word 中右键更新目录）"
    end = OxmlElement("w:fldChar")
    end.set(qn("w:fldCharType"), "end")
    run._r.append(begin)
    run._r.append(instr)
    run._r.append(separate)
    run._r.append(placeholder)
    run._r.append(end)


def _apply_page_setup(document: Any, rules: dict[str, Any]) -> None:
    """按规则包设置三节（封面 / 前置 / 正文）的纸张、页边距、页眉页脚与页码。"""

    footer_spec = _val(rules, "page.footer.page_number", None)
    header_spec = _val(rules, "page.header.text", None)
    number_format_spec = _val(rules, "page.footer.number_format", None)
    page_start_spec = _val(rules, "page.sections.body_page_number_start", None)
    generic_start = _val(rules, "page.sections.page_number_start", None)
    start_new_page = _val(rules, "page.sections.start_new_page", True)
    header_distance = _val(rules, "page.header.distance_mm", None)
    footer_distance = _val(rules, "page.footer.distance_mm", None)
    page_size = _val(rules, "page.size", "A4")
    margins = {
        side: _val(rules, f"page.margins.{side}_mm", 25.0)
        for side in ("top", "bottom", "left", "right")
    }
    roles = ("cover", "front_matter", "body")
    for index, role in enumerate(roles):
        if index >= len(document.sections):
            break
        section = document.sections[index]
        for op, value in (
            ("set_page_size", page_size),
            ("set_margins", margins),
        ):
            _apply_section_op(
                document,
                PatchOperation(
                    op=op,
                    target_locator=f"section[{index}]",
                    old_value=None,
                    new_value=value,
                    rule_id="authoring",
                ),
                PatchTarget(kind="section", index=index),
            )
        _apply_section_op(
            document,
            PatchOperation(
                op="set_section_start_type",
                target_locator=f"section[{index}]",
                old_value=None,
                new_value=(
                    "new_page" if start_new_page is True or role == "cover" else str(start_new_page)
                ),
                rule_id="authoring",
            ),
            PatchTarget(kind="section", index=index),
        )
        if header_distance is not None:
            section.header_distance = Mm(float(header_distance))
        if footer_distance is not None:
            section.footer_distance = Mm(float(footer_distance))

        header_value = _role_value(header_spec, role) if header_spec is not None else None
        if header_value:
            _apply_section_op(
                document,
                PatchOperation(
                    op="set_section_header",
                    target_locator=f"section[{index}]",
                    old_value=None,
                    new_value={"text": str(header_value)},
                    rule_id="authoring",
                ),
                PatchTarget(kind="section", index=index),
            )

        page_number_expected = _role_value(footer_spec, role) if footer_spec is not None else None
        if footer_spec is not None:
            _apply_section_op(
                document,
                PatchOperation(
                    op="set_section_footer",
                    target_locator=f"section[{index}]",
                    old_value=None,
                    new_value={"page_number": bool(page_number_expected)},
                    rule_id="authoring",
                ),
                PatchTarget(kind="section", index=index),
            )

        fmt_value = (
            _role_value(number_format_spec, role) if number_format_spec is not None else None
        )
        spec: dict[str, Any] = {}
        if fmt_value:
            spec["format"] = str(fmt_value)
        start_value: Any = None
        if role == "body" and page_start_spec is not None:
            start_value = (
                _role_value(page_start_spec, role)
                if isinstance(page_start_spec, dict)
                else page_start_spec
            )
        elif generic_start is not None:
            start_value = (
                _role_value(generic_start, role)
                if isinstance(generic_start, dict)
                else generic_start
            )
        if start_value is not None:
            spec["start"] = int(start_value)
        if spec:
            _apply_section_op(
                document,
                PatchOperation(
                    op="set_page_number_format",
                    target_locator=f"section[{index}]",
                    old_value=None,
                    new_value=spec,
                    rule_id="authoring",
                ),
                PatchTarget(kind="section", index=index),
            )


def _numbering_mode(rules: dict[str, Any]) -> str:
    raw = str(_val(rules, "headings.numbering", "arabic-multilevel") or "").strip().lower()
    if raw in {"chinese-multilevel", "chinese", "chinese_hierarchical"}:
        return "chinese"
    return "arabic"


_CN_NUMERALS = (
    "零",
    "一",
    "二",
    "三",
    "四",
    "五",
    "六",
    "七",
    "八",
    "九",
    "十",
    "十一",
    "十二",
    "十三",
    "十四",
    "十五",
    "十六",
    "十七",
    "十八",
    "十九",
    "二十",
)


def _cn_numeral(index: int) -> str:
    if 0 < index < len(_CN_NUMERALS):
        return _CN_NUMERALS[index]
    return str(index)


def _heading_text(title: str, *, mode: str, counters: list[int], level: int) -> str:
    clean = (title or "").strip()
    if mode == "chinese":
        if level == 1:
            return (
                clean
                if clean.startswith("第") and "章" in clean
                else f"第{_cn_numeral(counters[0])}章 {clean}"
            )
        if level == 2:
            return (
                clean
                if clean.startswith("一、") or clean[:1] in "一二三四五六七八九十"
                else f"{_cn_numeral(counters[1])}、{clean}"
            )
        return clean if clean.startswith("（") else f"（{_cn_numeral(counters[2])}）{clean}"
    prefix = ".".join(str(counters[i]) for i in range(level))
    if clean.startswith(prefix + " ") or clean.startswith(prefix + "\t"):
        return clean
    # 已带阿拉伯编号（如 "1.1 标题"）时避免重复编号。
    if clean and clean[0].isdigit() and any(ch in clean[:8] for ch in " .\t"):
        return clean
    return f"{prefix} {clean}"


def _add_table_block(document: Any, block: DraftBlock, caption: str) -> None:
    _add_text_paragraph(document, caption, "Caption")
    headers = block.headers or ["列一", "列二"]
    rows = block.rows or [["示例内容", "示例说明"]]
    columns = max(len(headers), *(len(row) for row in rows))
    table = document.add_table(rows=1 + len(rows), cols=columns)
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    table.style = "Table Grid"
    _set_three_line_borders(table)
    # 表头重复
    tr_pr = table.rows[0]._tr.get_or_add_trPr()
    tbl_header = OxmlElement("w:tblHeader")
    tbl_header.set(qn("w:val"), "true")
    tr_pr.append(tbl_header)
    all_rows = [headers, *rows]
    for row_index, values in enumerate(all_rows):
        for col_index in range(columns):
            cell = table.cell(row_index, col_index)
            value = values[col_index] if col_index < len(values) else ""
            paragraph = cell.paragraphs[0]
            paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
            paragraph.paragraph_format.first_line_indent = Pt(0)
            paragraph.paragraph_format.line_spacing = Pt(20.0)
            run = paragraph.add_run(str(value))
            run.font.size = Pt(10.5)
            run.font.bold = False
            run.font.name = "Times New Roman"
            _set_east_asia(run, "宋体")


def _add_figure_block(document: Any, caption: str) -> None:
    paragraph = document.add_paragraph()
    paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
    paragraph.paragraph_format.first_line_indent = Pt(0)
    paragraph.paragraph_format.keep_with_next = True
    run = paragraph.add_run()
    run.add_picture(io.BytesIO(_PLACEHOLDER_PNG), width=Mm(100), height=Mm(60))
    _add_text_paragraph(document, caption, "Caption")


def _add_block(
    document: Any,
    block: DraftBlock,
    *,
    chapter_no: int,
    table_seq: int,
    figure_seq: int,
) -> tuple[int, int]:
    kind = block.kind
    if kind == "table":
        table_seq += 1
        caption = (block.caption or "示例表").strip()
        if not caption.startswith("表"):
            caption = f"表 {chapter_no}-{table_seq} {caption}"
        _add_table_block(document, block, caption)
        return table_seq, figure_seq
    if kind == "figure":
        figure_seq += 1
        caption = (block.caption or block.text or "示意图").strip()
        if not caption.startswith("图"):
            caption = f"图 {chapter_no}-{figure_seq} {caption}"
        _add_figure_block(document, caption)
        return table_seq, figure_seq
    if kind == "equation":
        formula = (block.formula or block.text or "E = mc^2").strip()
        _add_text_paragraph(document, formula, "Equation")
        return table_seq, figure_seq
    text = block.text.strip()
    if text:
        _add_text_paragraph(document, text, "Normal")
    return table_seq, figure_seq


def _add_section(
    document: Any,
    section: DraftSection,
    *,
    mode: str,
    counters: list[int],
    level: int,
    chapter_no: int,
    table_seq: int,
    figure_seq: int,
) -> tuple[int, int]:
    if level > 3:
        return table_seq, figure_seq
    counters[level - 1] += 1
    for index in range(level, 3):
        counters[index] = 0
    title = _heading_text(section.title or "未命名章节", mode=mode, counters=counters, level=level)
    paragraph = document.add_paragraph(style=f"Heading {level}")
    paragraph.add_run(title)
    if level == 1:
        chapter_no = counters[0]
        table_seq = 0
        figure_seq = 0
    for block in section.blocks:
        table_seq, figure_seq = _add_block(
            document,
            block,
            chapter_no=chapter_no,
            table_seq=table_seq,
            figure_seq=figure_seq,
        )
    for child in section.children:
        # 子节点层级以模型自身 level 为准（允许缺省推算）。
        child_level = child.level if child.level > level else min(3, level + 1)
        table_seq, figure_seq = _add_section(
            document,
            child,
            mode=mode,
            counters=counters,
            level=child_level,
            chapter_no=chapter_no,
            table_seq=table_seq,
            figure_seq=figure_seq,
        )
    return table_seq, figure_seq


def compile_draft_to_docx(
    draft: ThesisDraftDocument,
    rule_set: RuleSet,
) -> bytes:
    """将结构化草稿编译为字节稳定的论文 DOCX。"""

    rules = _confirmed_rules(rule_set)
    document = docx.Document()
    _configure_styles(document, rules)

    # 封面节（section 0）
    _add_text_paragraph(document, draft.meta.title_zh or "本科毕业论文", "Cover Main")
    _add_text_paragraph(document, draft.meta.title_en or "", "Cover Info")
    for label, value in (
        ("作者", draft.meta.author),
        ("学号", draft.meta.student_id),
        ("学院", draft.meta.college),
        ("专业", draft.meta.major),
        ("指导教师", draft.meta.advisor),
        ("日期", draft.meta.date),
    ):
        if value:
            _add_text_paragraph(document, f"{label}：{value}", "Cover Info")

    # 前置节（section 1）：中英文摘要、关键词、目录
    document.add_section(WD_SECTION.NEW_PAGE)
    _add_front_title(document, "摘 要")
    abstract_zh = draft.abstract_zh.strip() or DEFAULT_ABSTRACT_ZH
    _add_text_paragraph(document, abstract_zh, "Abstract ZH")
    zh_sep = str(_val(rules, "keywords.zh.separator", "；") or "；")
    keywords_zh = draft.keywords_zh or ["格式规范", "论文排版", "自动审计"]
    _add_text_paragraph(document, "关键词：" + zh_sep.join(keywords_zh), "Keywords ZH")
    _add_front_title(document, "ABSTRACT")
    abstract_en = draft.abstract_en.strip() or DEFAULT_ABSTRACT_EN
    _add_text_paragraph(document, abstract_en, "Abstract EN")
    en_sep = str(_val(rules, "keywords.en.separator", "; ") or "; ")
    keywords_en = draft.keywords_en or ["thesis formatting", "automated audit"]
    _add_text_paragraph(document, "KEY WORDS: " + en_sep.join(keywords_en), "Keywords EN")
    _add_toc(document)

    # 正文节（section 2）：章节、参考文献、致谢
    document.add_section(WD_SECTION.NEW_PAGE)
    mode = _numbering_mode(rules)
    counters = [0, 0, 0]
    chapter_no = 0
    table_seq = 0
    figure_seq = 0
    for section in draft.sections:
        table_seq, figure_seq = _add_section(
            document,
            section,
            mode=mode,
            counters=counters,
            level=max(1, min(3, section.level)),
            chapter_no=chapter_no,
            table_seq=table_seq,
            figure_seq=figure_seq,
        )
    _add_back_title(document, "参考文献")
    for entry in draft.references or DEFAULT_REFERENCES:
        _add_text_paragraph(document, entry.strip(), "Reference Entry")
    _add_back_title(document, "致 谢")
    acknowledgement = draft.acknowledgement.strip() or DEFAULT_ACKNOWLEDGEMENT
    _add_text_paragraph(document, acknowledgement, "Normal")

    _apply_page_setup(document, rules)
    _enable_update_fields(document)
    with tempfile.TemporaryDirectory(prefix="tsw-authoring-") as tmp:
        target = Path(tmp) / "thesis.docx"
        document.save(str(target))
        _normalize_zip(target)
        return target.read_bytes()


__all__ = [
    "DEFAULT_ABSTRACT_EN",
    "DEFAULT_ABSTRACT_ZH",
    "DEFAULT_ACKNOWLEDGEMENT",
    "DEFAULT_REFERENCES",
    "DraftBlock",
    "DraftMeta",
    "DraftSection",
    "RuleSet",
    "ThesisDraftDocument",
    "build_scaffold_draft",
    "compile_draft_to_docx",
]
