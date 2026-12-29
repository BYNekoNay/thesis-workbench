"""v1.4.0-rc2：Word 自动编号(w:numPr)解析、明文编号覆盖与同级跳号自检单测。"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

from docx import Document
from docx.oxml import OxmlElement, parse_xml
from docx.oxml.ns import qn

from app.agent.structure_diagnose import (
    HeadingDiagnosis,
    SectionRoleItem,
    StructureDiagnosis,
    normalize_diagnosis_actions,
    normalize_heading_numbering,
    serialize_document,
    validate_structure_diagnosis,
)
from document_ir import NodeKind
from docx_engine import parse_docx
from docx_engine.patches import PatchOperation, apply_patch

_W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"


def _add_numbering_definition(document: Any, num_id: int = 999) -> None:
    root = document.part.numbering_part.element
    abstract = parse_xml(
        f'<w:abstractNum xmlns:w="{_W_NS}" w:abstractNumId="{num_id}">'
        '<w:lvl w:ilvl="0"><w:start w:val="1"/><w:numFmt w:val="decimal"/>'
        '<w:lvlText w:val="%1"/></w:lvl>'
        '<w:lvl w:ilvl="1"><w:start w:val="1"/><w:numFmt w:val="decimal"/>'
        '<w:lvlText w:val="%1.%2"/></w:lvl>'
        "</w:abstractNum>"
    )
    root.insert(0, abstract)
    num = parse_xml(
        f'<w:num xmlns:w="{_W_NS}" w:numId="{num_id}"><w:abstractNumId w:val="{num_id}"/></w:num>'
    )
    root.append(num)


def _set_num_pr(
    element: object,
    *,
    num_id: str,
    ilvl: int,
) -> None:
    p_pr = element.get_or_add_pPr()  # type: ignore[attr-defined]
    num_pr = p_pr.find(qn("w:numPr"))
    if num_pr is None:
        num_pr = OxmlElement("w:numPr")
        p_pr.append(num_pr)
    ilvl_el = OxmlElement("w:ilvl")
    ilvl_el.set(qn("w:val"), str(ilvl))
    num_id_el = OxmlElement("w:numId")
    num_id_el.set(qn("w:val"), num_id)
    num_pr.append(ilvl_el)
    num_pr.append(num_id_el)


def _parse(path: Path):
    return parse_docx(path, filename=path.name, sha256="a" * 64, size_bytes=path.stat().st_size)


def _heading(locator: str, text: str, level: Literal[1, 2, 3] = 2) -> HeadingDiagnosis:
    return HeadingDiagnosis(
        locator=locator,
        level=level,
        current_text=text,
        suggested_text=text,
        action="keep",
        reason="标题",
    )


def test_parser_resolves_paragraph_and_style_inherited_auto_numbers(tmp_path: Path) -> None:
    path = tmp_path / "auto-number.docx"
    document = Document()
    _add_numbering_definition(document)

    first = document.add_paragraph("课题研究背景、意义、现状", style="Heading 2")
    _set_num_pr(first._p, num_id="999", ilvl=1)
    second = document.add_paragraph("不同域上的不可约多项式基本理论", style="Heading 1")
    _set_num_pr(second._p, num_id="999", ilvl=0)
    cancelled = document.add_paragraph("显式取消自动编号", style="Heading 1")
    p_pr = cancelled._p.get_or_add_pPr()
    num_pr = OxmlElement("w:numPr")
    num_id = OxmlElement("w:numId")
    num_id.set(qn("w:val"), "0")
    num_pr.append(num_id)
    p_pr.append(num_pr)

    style = document.styles["Heading 2"]
    _set_num_pr(style.element, num_id="999", ilvl=1)
    document.add_paragraph("样式继承自动编号", style="Heading 2")
    document.save(str(path))

    ir = _parse(path)
    paragraphs = list(ir.of_kind(NodeKind.paragraph))
    assert paragraphs[0].meta["has_auto_num"] is True
    assert paragraphs[0].meta["auto_num"] == "1.1"
    assert paragraphs[0].meta["num_source"] == "paragraph"
    assert paragraphs[1].meta["auto_num"] == "2"
    assert paragraphs[2].meta["has_auto_num"] is False
    assert paragraphs[3].meta["has_auto_num"] is True
    assert paragraphs[3].meta["num_source"] == "style"
    assert paragraphs[3].meta["auto_num"] == "2.1"

    serialized = serialize_document(ir)
    lines = [line for line in serialized.splitlines() if line.startswith("[sec=")]
    assert "[auto_num=1.1]" in lines[0]
    assert "[auto_num=2]" in lines[1]
    assert "auto_num" not in lines[2]
    assert "[auto_num=2.1]" in lines[3]


def test_rewrite_heading_disables_paragraph_level_num_pr(tmp_path: Path) -> None:
    source = tmp_path / "source.docx"
    target = tmp_path / "target.docx"
    document = Document()
    _add_numbering_definition(document)
    paragraph = document.add_paragraph("课题研究背景、意义、现状", style="Heading 2")
    _set_num_pr(paragraph._p, num_id="999", ilvl=1)
    document.save(str(source))

    apply_patch(
        source=source,
        target=target,
        operations=[
            PatchOperation.from_dict(
                {
                    "op": "rewrite_heading_text",
                    "target_locator": "docx:body/p[0]",
                    "old_value": "课题研究背景、意义、现状",
                    "new_value": "1.1 课题研究背景、意义、现状",
                    "rule_id": "structure.heading_text",
                    "confidence": 1.0,
                }
            )
        ],
    )
    patched = Document(str(target)).paragraphs[0]
    assert patched.text == "1.1 课题研究背景、意义、现状"
    p_pr = patched._p.pPr
    assert p_pr is not None
    num_pr = p_pr.find(qn("w:numPr"))
    assert num_pr is not None
    ilvl = num_pr.find(qn("w:ilvl"))
    num_id = num_pr.find(qn("w:numId"))
    assert ilvl is not None and ilvl.get(qn("w:val")) == "0"
    assert num_id is not None and num_id.get(qn("w:val")) == "0"
    patched_ir = _parse(target)
    node = next(iter(patched_ir.of_kind(NodeKind.paragraph)))
    assert node.meta["has_auto_num"] is False


def test_rewrite_heading_overrides_style_inherited_num_pr(tmp_path: Path) -> None:
    source = tmp_path / "style-source.docx"
    target = tmp_path / "style-target.docx"
    document = Document()
    _add_numbering_definition(document)
    style = document.styles["Heading 1"]
    _set_num_pr(style.element, num_id="999", ilvl=0)
    document.add_paragraph("不同域上的不可约多项式基本理论", style="Heading 1")
    document.save(str(source))

    apply_patch(
        source=source,
        target=target,
        operations=[
            PatchOperation.from_dict(
                {
                    "op": "rewrite_heading_text",
                    "target_locator": "docx:body/p[0]",
                    "old_value": "不同域上的不可约多项式基本理论",
                    "new_value": "2 不同域上的不可约多项式基本理论",
                    "rule_id": "structure.heading_text",
                    "confidence": 1.0,
                }
            )
        ],
    )
    patched = Document(str(target)).paragraphs[0]
    assert patched.text == "2 不同域上的不可约多项式基本理论"
    p_pr = patched._p.pPr
    assert p_pr is not None
    num_pr = p_pr.find(qn("w:numPr"))
    assert num_pr is not None
    num_id = num_pr.find(qn("w:numId"))
    ilvl = num_pr.find(qn("w:ilvl"))
    assert num_id is not None and num_id.get(qn("w:val")) == "0"
    assert ilvl is not None and ilvl.get(qn("w:val")) == "0"
    # 样式继承链仍保留自动编号定义，但段落级 numId=0 必须生效覆盖。
    assert style.element.find(qn("w:pPr")) is not None
    patched_ir = _parse(target)
    node = next(iter(patched_ir.of_kind(NodeKind.paragraph)))
    assert node.meta["has_auto_num"] is False


def test_rewrite_heading_with_leading_tab_runs_collapses_extra_spaces(tmp_path: Path) -> None:
    source = tmp_path / "tab-source.docx"
    target = tmp_path / "tab-target.docx"
    document = Document()
    paragraph = document.add_paragraph(style="Heading 1")
    paragraph.add_run().add_tab()
    paragraph.add_run("1  绪论")
    document.save(str(source))

    apply_patch(
        source=source,
        target=target,
        operations=[
            PatchOperation.from_dict(
                {
                    "op": "rewrite_heading_text",
                    "target_locator": "docx:body/p[0]",
                    "old_value": "1  绪论",
                    "new_value": "1 绪论",
                    "rule_id": "structure.heading_text",
                    "confidence": 1.0,
                }
            )
        ],
    )
    patched = Document(str(target)).paragraphs[0]
    assert patched.text == "\t1 绪论"
    assert next(patched._p.iter(qn("w:tab")), None) is not None


def test_validate_and_normalize_same_level_heading_gap(tmp_path: Path) -> None:
    path = tmp_path / "gap.docx"
    document = Document()
    document.add_paragraph("摘要", style="Heading 1")
    document.add_paragraph("5 系统功能实现", style="Heading 1")
    document.add_paragraph("5.1 用户管理", style="Heading 2")
    document.add_paragraph("5.2 角色管理", style="Heading 2")
    document.add_paragraph("5.3 菜单管理", style="Heading 2")
    document.add_paragraph("5.4 博文管理", style="Heading 2")
    document.add_paragraph("5.5 公告信息管理", style="Heading 2")
    document.add_paragraph("5.7 评论信息管理", style="Heading 2")
    document.add_paragraph("5.8 留言信息管理", style="Heading 2")
    document.add_paragraph("参考文献", style="Heading 1")
    document.save(str(path))

    ir = _parse(path)
    paragraphs = list(ir.of_kind(NodeKind.paragraph))
    diagnosis = StructureDiagnosis(
        sections=[SectionRoleItem(section_index=0, role="body", reason="正文")],
        headings=[
            _heading(p.locator.uri, p.text or "", p.level if p.level in (1, 2, 3) else 2)
            for p in paragraphs
        ],
        non_body_locators=[],
    )
    warnings = validate_structure_diagnosis(ir, diagnosis)
    assert any("5.7" in item and "应为 5.6" in item for item in warnings)
    assert any("5.6 评论信息管理" in item for item in warnings)

    normalized = normalize_heading_numbering(ir, diagnosis)
    normalized = normalize_diagnosis_actions(ir, normalized)
    suggestions = {item.current_text: item.suggested_text for item in normalized.headings}
    assert suggestions["5.7 评论信息管理"] == "5.6 评论信息管理"
    assert suggestions["5.8 留言信息管理"] == "5.7 留言信息管理"
    assert suggestions["摘要"] == "摘要"
    assert suggestions["参考文献"] == "参考文献"
    assert validate_structure_diagnosis(ir, normalized) == []
