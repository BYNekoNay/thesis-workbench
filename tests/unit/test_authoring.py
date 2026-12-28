"""M5-B 在线结构化写论文编译引擎单测。

硬不变量：对内置 5 套规则包执行
``build_scaffold_draft -> compile_draft_to_docx -> parse_docx -> audit_document``，
可自动修复的排版违规数必须严格为 0。
"""

from __future__ import annotations

import hashlib
import tempfile
from pathlib import Path

import pytest

from document_ir import DocumentIR, NodeKind
from docx_engine import parse_docx
from docx_engine.authoring import (
    DraftBlock,
    DraftMeta,
    DraftSection,
    ThesisDraftDocument,
    build_scaffold_draft,
    compile_draft_to_docx,
)
from rule_engine import audit_document
from rule_engine.school_packs import load_school_pack

BUILTIN_PACKS = [
    "panzhihua_thesis",
    "gb_t_7713_1_undergrad",
    "gb_t_7713_1_master",
    "engineering_thesis_general",
    "humanities_thesis_general",
]


def _parse_bytes(data: bytes) -> DocumentIR:
    with tempfile.TemporaryDirectory(prefix="tsw-authoring-test-") as tmp:
        path = Path(tmp) / "thesis.docx"
        path.write_bytes(data)
        return parse_docx(
            path,
            filename="thesis.docx",
            sha256=hashlib.sha256(data).hexdigest(),
            size_bytes=len(data),
        )


@pytest.mark.parametrize("pack_name", BUILTIN_PACKS)
def test_scaffold_compile_audit_has_zero_fixable_violations(pack_name: str) -> None:
    pack = load_school_pack(pack_name)
    draft = build_scaffold_draft(pack, title=f"{pack_name} 测试论文")
    data = compile_draft_to_docx(draft, pack)
    assert data.startswith(b"PK")
    ir = _parse_bytes(data)
    report = audit_document(ir, pack).to_dict()
    findings = list(report["findings"])
    fixable = [item for item in findings if item.get("fixable")]
    assert fixable == [], f"{pack_name} 存在可自动修复排版违规: {fixable}"
    assert len(findings) == 0, f"{pack_name} 仍有排版问题: {findings}"

    # 分节、页码格式与论文骨架完整回读。
    assert len(ir.sections) == 3
    assert ir.sections[0].has_page_number is False
    assert ir.sections[1].has_page_number is True
    assert ir.sections[2].has_page_number is True
    assert str(ir.sections[1].page_number_format).lower() == "upperroman"
    assert str(ir.sections[2].page_number_format).lower() == "decimal"
    assert ir.sections[2].page_number_start == 1
    headings = [node for node in ir.nodes if node.kind == NodeKind.paragraph and node.level]
    assert {node.level for node in headings} == {1, 2, 3}
    assert any("摘" in (node.text or "") for node in ir.nodes if node.kind == NodeKind.paragraph)
    assert any(
        "ABSTRACT" in (node.text or "") for node in ir.nodes if node.kind == NodeKind.paragraph
    )
    assert any(
        "参考文献" in (node.text or "") for node in ir.nodes if node.kind == NodeKind.paragraph
    )
    assert any(node.kind == NodeKind.table for node in ir.nodes)
    assert any(node.kind == NodeKind.figure for node in ir.nodes)


@pytest.mark.parametrize("pack_name", BUILTIN_PACKS)
def test_scaffold_compile_is_byte_deterministic(pack_name: str) -> None:
    pack = load_school_pack(pack_name)
    draft = build_scaffold_draft(pack)
    first = compile_draft_to_docx(draft, pack)
    second = compile_draft_to_docx(draft, pack)
    assert hashlib.sha256(first).hexdigest() == hashlib.sha256(second).hexdigest()


def test_manual_draft_with_table_figure_equation_and_nested_headings_readback() -> None:
    pack = load_school_pack("engineering_thesis_general")
    draft = ThesisDraftDocument(
        meta=DraftMeta(title_zh="多级标题与三线表编译测试"),
        sections=[
            DraftSection(
                id="s1",
                title="绪论",
                level=1,
                blocks=[DraftBlock(kind="paragraph", text="本章给出手工草稿的测试说明。")],
                children=[
                    DraftSection(
                        id="s1-1",
                        title="研究背景",
                        level=2,
                        blocks=[
                            DraftBlock(
                                kind="equation",
                                formula="E = mc^2",
                            ),
                            DraftBlock(
                                kind="table",
                                caption="实验数据汇总表",
                                headers=["编号", "指标", "结果"],
                                rows=[["1", "准确率", "98.5%"], ["2", "耗时", "120ms"]],
                            ),
                            DraftBlock(kind="figure", caption="测试示意图"),
                        ],
                        children=[
                            DraftSection(
                                id="s1-1-1",
                                title="问题分析",
                                level=3,
                                blocks=[
                                    DraftBlock(
                                        kind="paragraph",
                                        text="问题分析从排版规范、图表题注与公式对象三个方面展开。",
                                    )
                                ],
                            )
                        ],
                    )
                ],
            )
        ],
    )
    data = compile_draft_to_docx(draft, pack)
    ir = _parse_bytes(data)
    texts = [node.text or "" for node in ir.nodes if node.kind == NodeKind.paragraph]
    assert "1 绪论" in texts
    assert "1.1 研究背景" in texts
    assert "1.1.1 问题分析" in texts
    assert "表 1-1 实验数据汇总表" in texts
    assert "图 1-1 测试示意图" in texts
    assert "E = mc^2" in texts
    tables = [node for node in ir.nodes if node.kind == NodeKind.table]
    assert len(tables) == 1
    assert tables[0].meta.get("three_line") is True
    assert tables[0].meta.get("rows") == 3
    figures = [node for node in ir.nodes if node.kind == NodeKind.figure]
    assert len(figures) == 1
    # 手工草稿同样必须通过全部可自动修复规则。
    findings = audit_document(ir, pack).to_dict()["findings"]
    assert [item for item in findings if item.get("fixable")] == []


def test_compiled_references_keep_all_entries() -> None:
    pack = load_school_pack("gb_t_7713_1_master")
    draft = build_scaffold_draft(pack)
    ir = _parse_bytes(compile_draft_to_docx(draft, pack))
    texts = [node.text or "" for node in ir.nodes if node.kind == NodeKind.paragraph]
    assert texts.count("参考文献") == 1
    for entry in draft.references:
        assert entry in texts
    assert any(text.startswith("致") and "谢" in text for text in texts)
