"""v1.4.1：长文档 locator 区间、题注 keepNext、裸图题与目录空页清理单测。"""

from __future__ import annotations

import base64
from io import BytesIO
from pathlib import Path
from typing import Any

import pytest
from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn

from app.agent.structure_diagnose import (
    DEFAULT_STRUCTURE_DIAGNOSE_MAX_TOKENS,
    HeadingDiagnosis,
    SectionRoleItem,
    StructureDiagnosis,
    build_caption_diagnosis,
    diagnose_structure,
    is_fixed_unnumbered_heading,
    normalize_diagnosis_actions,
    normalize_heading_numbering,
    normalize_non_body_locators,
    validate_structure_diagnosis,
)
from app.core.config import Settings
from app.domain.errors import DomainError
from app.services.structure import _validate_heading_change
from document_ir import NodeKind
from document_ir.layout import estimate_layout
from docx_engine import parse_docx
from docx_engine.patches import (
    PatchError,
    PatchOperation,
    apply_patch,
    trim_redundant_toc_gap_pages,
)
from model_gateway.providers.mock import MockProvider
from model_gateway.types import ModelRequest, ModelResponse

_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
)


def _parse(path: Path):
    return parse_docx(path, filename=path.name, sha256="a" * 64, size_bytes=path.stat().st_size)


def _has_keep_next(paragraph: Any) -> bool:
    p_pr = paragraph._p.pPr
    if p_pr is None:
        return False
    keep = p_pr.find(qn("w:keepNext"))
    if keep is None:
        return False
    return keep.get(qn("w:val")) not in {"0", "false", "off"}


def test_p0_interval_locators_expand_dedupe_and_reject_invalid(tmp_path: Path) -> None:
    path = tmp_path / "locators.docx"
    document = Document()
    for index in range(6):
        document.add_paragraph(f"第 {index} 段")
    document.save(str(path))
    ir = _parse(path)
    paragraphs = list(ir.of_kind(NodeKind.paragraph))
    diagnosis = StructureDiagnosis(
        sections=[SectionRoleItem(section_index=0, role="body", reason="正文")],
        headings=[
            HeadingDiagnosis(
                locator=paragraphs[0].locator.uri,
                level=1,
                current_text=paragraphs[0].text or "",
                suggested_text=paragraphs[0].text or "",
                action="keep",
                reason="标题",
            )
        ],
        non_body_locators=[
            "docx:body/p[1]-docx:body/p[3]",
            "p[2]",
            "p[3]-p[1]",
            "p[0]-p[9]",
            "p[9]",
        ],
    )

    warnings = normalize_non_body_locators(ir, diagnosis)

    assert diagnosis.non_body_locators == [
        "docx:body/p[1]",
        "docx:body/p[2]",
        "docx:body/p[3]",
    ]
    assert any("倒序" in item for item in warnings)
    assert any("越界" in item for item in warnings)


def test_p0_max_tokens_default_override_and_none_passthrough(tmp_path: Path) -> None:
    path = tmp_path / "tokens.docx"
    document = Document()
    document.add_paragraph("1 绪论", style="Heading 1")
    document.add_paragraph("正文内容。")
    document.save(str(path))
    ir = _parse(path)

    captured: list[int | None] = []

    class _Gateway:
        def complete(self, request: ModelRequest, task_id: str | None = None) -> ModelResponse:
            captured.append(request.max_tokens)
            return MockProvider().complete(request)

    assert DEFAULT_STRUCTURE_DIAGNOSE_MAX_TOKENS == 32768
    assert Settings().structure_diagnose_max_tokens == 32768
    assert Settings().default_max_llm_tokens == 240000

    diagnose_structure(ir, _Gateway())
    diagnose_structure(ir, _Gateway(), max_tokens=65536)
    diagnose_structure(ir, _Gateway(), max_tokens=None)
    assert captured[:2] == [32768, 65536]
    assert captured[2] is None


def test_p1_rewrite_caption_sets_keep_next_for_table_and_figure(tmp_path: Path) -> None:
    source = tmp_path / "captions.docx"
    target = tmp_path / "captions-patched.docx"
    document = Document()
    image_paragraph = document.add_paragraph()
    image_paragraph.add_run().add_picture(BytesIO(_PNG))
    document.add_paragraph("图4.3 旧图题")
    document.add_paragraph("表4.1 旧表题")
    table = document.add_table(rows=2, cols=2)
    table.cell(0, 0).text = "字段"
    document.save(str(source))

    apply_patch(
        source=source,
        target=target,
        operations=[
            PatchOperation.from_dict(
                {
                    "op": "rewrite_caption_text",
                    "target_locator": "docx:body/p[1]",
                    "old_value": "图4.3 旧图题",
                    "new_value": "图 4.3 旧图题",
                    "rule_id": "structure.caption_renumber",
                    "confidence": 1.0,
                }
            ),
            PatchOperation.from_dict(
                {
                    "op": "rewrite_caption_text",
                    "target_locator": "docx:body/p[2]",
                    "old_value": "表4.1 旧表题",
                    "new_value": "表 4.1 旧表题",
                    "rule_id": "structure.caption_renumber",
                    "confidence": 1.0,
                }
            ),
        ],
    )

    patched = Document(str(target))
    assert patched.paragraphs[0].text == ""
    assert len(patched.inline_shapes) == 1
    assert _has_keep_next(patched.paragraphs[0])
    assert not _has_keep_next(patched.paragraphs[1])
    assert _has_keep_next(patched.paragraphs[2])
    assert patched.paragraphs[1].text == "图 4.3 旧图题"
    assert patched.paragraphs[2].text == "表 4.1 旧表题"


def test_p1_layout_estimator_keeps_table_caption_with_table(tmp_path: Path) -> None:
    source = tmp_path / "layout-source.docx"
    target = tmp_path / "layout-target.docx"
    document = Document()
    for _ in range(41):
        document.add_paragraph("测试")
    document.add_paragraph("表 1.1 测试表")
    table = document.add_table(rows=2, cols=2)
    table.cell(0, 0).text = "字段"
    document.save(str(source))

    before_ir = _parse(source)
    before_layout = estimate_layout(before_ir)
    caption_before = next(node for node in before_ir.nodes if (node.text or "") == "表 1.1 测试表")
    table_before = next(node for node in before_ir.nodes if node.kind is NodeKind.table)
    assert before_layout.page_of(caption_before.id) != before_layout.page_of(table_before.id)

    apply_patch(
        source=source,
        target=target,
        operations=[
            PatchOperation.from_dict(
                {
                    "op": "set_keep_with_next",
                    "target_locator": "docx:body/p[41]",
                    "old_value": False,
                    "new_value": True,
                    "rule_id": "structure.caption_keep_next",
                    "confidence": 1.0,
                }
            )
        ],
    )

    after_ir = _parse(target)
    after_layout = estimate_layout(after_ir)
    caption_after = next(node for node in after_ir.nodes if (node.text or "") == "表 1.1 测试表")
    table_after = next(node for node in after_ir.nodes if node.kind is NodeKind.table)
    assert after_layout.page_of(caption_after.id) == after_layout.page_of(table_after.id)


def test_p2_bare_numbered_figure_caption_gets_prefix_without_collision(tmp_path: Path) -> None:
    source = tmp_path / "bare-source.docx"
    target = tmp_path / "bare-target.docx"
    document = Document()
    document.add_paragraph("5 系统实现", style="Heading 1")
    for index in range(1, 8):
        image = document.add_paragraph()
        image.add_run().add_picture(BytesIO(_PNG))
        document.add_paragraph(f"图 5.{index} 界面{index}")
    bare_image = document.add_paragraph()
    bare_image.add_run().add_picture(BytesIO(_PNG))
    document.add_paragraph("5.8 已审核的资源管理界面")
    document.add_paragraph("5.8 发布资源及资源文件上传", style="Heading 2")
    document.save(str(source))

    ir = _parse(source)
    paragraphs = list(ir.of_kind(NodeKind.paragraph))
    heading_node = paragraphs[0]
    bare_node = paragraphs[16]
    diagnosis = StructureDiagnosis(
        sections=[SectionRoleItem(section_index=0, role="body", reason="正文")],
        headings=[
            HeadingDiagnosis(
                locator=heading_node.locator.uri,
                level=1,
                current_text=heading_node.text or "",
                suggested_text=heading_node.text or "",
                action="keep",
                reason="章标题",
            ),
            HeadingDiagnosis(
                locator=bare_node.locator.uri,
                level=2,
                current_text=bare_node.text or "",
                suggested_text="5.7 已审核的资源管理界面",
                action="restyle_and_rename",
                reason="模型误判为标题",
            ),
        ],
        non_body_locators=[],
    )

    diagnosis = normalize_diagnosis_actions(ir, diagnosis)
    assert all(item.locator != bare_node.locator.uri for item in diagnosis.headings)
    captions, _references = build_caption_diagnosis(ir, diagnosis)
    bare = [item for item in captions if item.current_text == "5.8 已审核的资源管理界面"]
    assert len(bare) == 1
    assert bare[0].kind == "figure"
    assert bare[0].new_number == "5.8"
    assert bare[0].suggested_text == "图 5.8 已审核的资源管理界面"
    assert all("发布资源及资源文件上传" not in item.current_text for item in captions)

    bare_locator = bare[0].locator
    apply_patch(
        source=source,
        target=target,
        operations=[
            PatchOperation.from_dict(
                {
                    "op": "rewrite_caption_text",
                    "target_locator": bare_locator,
                    "old_value": "5.8 已审核的资源管理界面",
                    "new_value": "图 5.8 已审核的资源管理界面",
                    "rule_id": "structure.caption_renumber",
                    "confidence": 1.0,
                }
            )
        ],
    )
    patched = Document(str(target))
    bare_paragraph = next(
        paragraph
        for paragraph in patched.paragraphs
        if paragraph.text == "图 5.8 已审核的资源管理界面"
    )
    assert bare_paragraph is not None
    # 上方图片段（bare_locator 前一段）应写入 keepNext。
    assert _has_keep_next(patched.paragraphs[15])


def test_p2_heading_number_spacing_normalized(tmp_path: Path) -> None:
    path = tmp_path / "heading-space.docx"
    document = Document()
    document.add_paragraph("1  绪论", style="Heading 1")
    document.add_paragraph("2 系统设计", style="Heading 1")
    document.add_paragraph("3  复数域上的不可约多项式", style="Heading 1")
    document.add_paragraph("2.1.1 JavaScript语言简介", style="Heading 2")
    document.save(str(path))
    ir = _parse(path)
    paragraphs = list(ir.of_kind(NodeKind.paragraph))
    headings = []
    for node in paragraphs:
        suggested = node.text or ""
        if suggested == "2 系统设计":
            # 模拟模型在标题内部擅自添加空格，编号归一后必须回落为原稿核心标题。
            suggested = "2 系统 设计"
        headings.append(
            HeadingDiagnosis(
                locator=node.locator.uri,
                level=1 if node.style == "Heading 1" else 2,
                current_text=node.text or "",
                suggested_text=suggested,
                action="keep",
                reason="章标题",
            )
        )
    diagnosis = StructureDiagnosis(
        sections=[SectionRoleItem(section_index=0, role="body", reason="正文")],
        headings=headings,
        non_body_locators=[],
    )
    normalized = normalize_heading_numbering(ir, diagnosis)
    suggestions = [item.suggested_text for item in normalized.headings]
    assert suggestions == [
        "1 绪论",
        "2 系统设计",
        "3 复数域上的不可约多项式",
        "2.1.1 JavaScript语言简介",
    ]


def test_p2_trim_toc_gap_pure_blank_page_break(tmp_path: Path) -> None:
    path = tmp_path / "toc-gap.docx"
    document = Document()
    document.add_paragraph("目  录")
    toc_field = document.add_paragraph()
    run = toc_field.add_run()
    instr = OxmlElement("w:instrText")
    instr.set(qn("xml:space"), "preserve")
    instr.text = 'TOC \\o "1-3"'
    run._r.append(instr)
    blank_one = document.add_paragraph()
    blank_one.paragraph_format.page_break_before = True
    blank_two = document.add_paragraph()
    blank_two.paragraph_format.page_break_before = True
    document.add_paragraph("1  绪论", style="Heading 1")
    document.add_paragraph("正文。")
    document.save(str(path))

    removed = trim_redundant_toc_gap_pages(path)

    assert len(removed) == 1
    cleaned = Document(str(path))
    texts = [paragraph.text for paragraph in cleaned.paragraphs]
    assert texts[0] == "目  录"
    assert "1  绪论" in texts
    assert "正文。" in texts
    assert sum(1 for p in cleaned.paragraphs if p.paragraph_format.page_break_before) == 1


def test_p2_trim_toc_gap_keeps_section_break_and_all_pages(tmp_path: Path) -> None:
    path = tmp_path / "toc-sect.docx"
    document = Document()
    document.add_paragraph("目录")
    document.add_paragraph("1 绪论 .... 1")
    blank = document.add_paragraph()
    blank.paragraph_format.page_break_before = True
    # 模拟含分节符的空段：绝对不能删除。
    sect_pr = blank._p.get_or_add_pPr()
    sect_pr.append(document.sections[0]._sectPr)
    document.add_paragraph("1 绪论", style="Heading 1")
    document.add_paragraph("正文。")
    document.save(str(path))

    removed = trim_redundant_toc_gap_pages(path)

    assert removed == []
    cleaned = Document(str(path))
    assert any(True for p in cleaned.paragraphs for _ in p._p.iter(qn("w:sectPr")))


def test_v141_fixed_unnumbered_special_headings_never_get_chapter_numbers(
    tmp_path: Path,
) -> None:
    for title in (
        "摘要",
        "中文摘要",
        "英文摘要",
        "ABSTRACT",
        "A B S T R A C T",
        "abstract",
        "目 录",
        "目次",
        "结 论",
        "总结",
        "结语",
        "参 考 文 献",
        "致 谢",
        "谢辞",
        "附　录",
        "附录A",
        "附录 1",
    ):
        assert is_fixed_unnumbered_heading(title), title
    assert not is_fixed_unnumbered_heading("6 结论")

    path = tmp_path / "special-headings.docx"
    document = Document()
    document.add_paragraph("1  绪论", style="Heading 1")
    document.add_paragraph("3  系统设计", style="Heading 1")
    special_titles = [
        "结 论",
        "参 考 文 献",
        "致 谢",
        "结论",
        "摘 要",
        "A B S T R A C T",
        "附录A",
    ]
    for title in special_titles:
        document.add_paragraph(title, style="Heading 1")
    document.save(str(path))
    ir = _parse(path)
    paragraphs = list(ir.of_kind(NodeKind.paragraph))
    headings = [
        HeadingDiagnosis(
            locator=paragraphs[0].locator.uri,
            level=1,
            current_text="1  绪论",
            suggested_text="1 绪论",
            action="keep",
            reason="章标题",
        ),
        HeadingDiagnosis(
            locator=paragraphs[1].locator.uri,
            level=1,
            current_text="3  系统设计",
            suggested_text="3 系统设计",
            action="keep",
            reason="章标题",
        ),
    ]
    for offset, title in enumerate(special_titles, start=2):
        headings.append(
            HeadingDiagnosis(
                locator=paragraphs[offset].locator.uri,
                level=1,
                current_text=title,
                suggested_text=f"{offset + 1} {title}",
                action="rename",
                reason="模型误加章号",
            )
        )
    diagnosis = StructureDiagnosis(
        sections=[SectionRoleItem(section_index=0, role="body", reason="正文")],
        headings=headings,
        non_body_locators=[],
    )

    warnings = validate_structure_diagnosis(ir, diagnosis)
    assert any(
        "固定不编号特殊章节" in item and paragraphs[2].locator.uri in item for item in warnings
    )
    assert not any(paragraphs[2].locator.uri in item and "一级编号" in item for item in warnings)

    normalized = normalize_diagnosis_actions(ir, normalize_heading_numbering(ir, diagnosis))
    suggestions = [item.suggested_text for item in normalized.headings]
    assert suggestions == [
        "1 绪论",
        "2 系统设计",
        *special_titles,
    ]
    assert validate_structure_diagnosis(ir, normalized) == []
    actions = {item.locator: item.action for item in normalized.headings}
    for offset in range(2, 2 + len(special_titles)):
        assert actions[paragraphs[offset].locator.uri] == "keep"


def test_v141_fixed_unnumbered_heading_write_layer_rejects_number_prefix(
    tmp_path: Path,
) -> None:
    source = tmp_path / "fixed-source.docx"
    target = tmp_path / "fixed-target.docx"
    document = Document()
    document.add_paragraph("结 论", style="Heading 1")
    document.add_paragraph("参 考 文 献", style="Heading 1")
    document.add_paragraph("致 谢", style="Heading 1")
    document.save(str(source))

    with pytest.raises(PatchError) as patch_exc:
        apply_patch(
            source=source,
            target=target,
            operations=[
                PatchOperation.from_dict(
                    {
                        "op": "rewrite_heading_text",
                        "target_locator": "docx:body/p[0]",
                        "old_value": "结 论",
                        "new_value": "6 结 论",
                        "rule_id": "structure.heading_text",
                        "confidence": 1.0,
                    }
                )
            ],
        )
    assert patch_exc.value.code == "heading_fixed_unnumbered_numbered"

    with pytest.raises(DomainError) as domain_exc:
        _validate_heading_change("参 考 文 献", "8 参 考 文 献", "docx:body/p[1]")
    assert domain_exc.value.code == "structure_fixed_heading_numbered"
