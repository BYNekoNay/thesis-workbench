"""参考文献条目抽取与论文结构清单：三种编号、类型标识、缺失与顺序。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from document_ir import (
    DocumentIR,
    DocumentNode,
    NodeKind,
    SourceInfo,
    SourceLocator,
    extract_reference_entries,
    inspect_structure,
)
from rule_engine import (
    PackStatus,
    Rule,
    RulePack,
    RuleSource,
    RuleStatus,
    SourceKind,
    audit_document,
)


def _node(
    text: str,
    index: int,
    *,
    level: int | None = None,
    style: str = "Normal",
    numbered_list: bool = False,
) -> DocumentNode:
    meta = {"numbered_list": True} if numbered_list else None
    return DocumentNode.create(
        kind=NodeKind.paragraph,
        locator=SourceLocator("docx", f"body/p[{index}]"),
        text=text,
        level=level,
        style=style,
        meta=meta,
    )


def _ir(nodes: list[DocumentNode]) -> DocumentIR:
    return DocumentIR(
        source=SourceInfo(
            filename="r.docx",
            sha256="e" * 64,
            size_bytes=1,
            media_type="docx",
            parser="test",
            parser_version="1",
        ),
        nodes=nodes,
    )


def _pack(values: dict[str, Any]) -> RulePack:
    rules = {
        path: Rule(
            path=path,
            value=value,
            source=RuleSource(kind=SourceKind.user, quote="测试", confidence=1.0),
            status=RuleStatus.confirmed,
        )
        for path, value in values.items()
    }
    return RulePack(pack_id="r", version=1, status=PackStatus.confirmed, rules=rules)


def _thesis_nodes() -> list[DocumentNode]:
    return [
        _node("本科毕业论文（设计）", 0),
        _node("摘 要", 1),
        _node("本文研究论文格式规范。", 2),
        _node("关键词：格式规范，论文", 3),
        _node("ABSTRACT", 4),
        _node("This thesis studies formatting.", 5),
        _node("目 录", 6),
        _node("第一章 绪论", 7, level=1, style="Heading 1"),
        _node("正文内容。", 8),
        _node("参考文献", 9),
        _node("[1] 张三．论文格式研究［Ｊ］．学报，2020．", 10),
        _node("[2] 李四．排版规范［Ｍ］．出版社，2019．", 11),
        _node("王五. 排版工具设计[C]. 2018.", 12),
        _node("赵六. 论文写作指南. 2020.", 13),
        _node("下面列出参考文献。", 14),
        _node("致 谢", 15),
    ]


def test_extract_reference_entries_supports_three_numbering_styles() -> None:
    entries = extract_reference_entries(_ir(_thesis_nodes()))
    assert [entry.marker_type for entry in entries] == ["bracket", "bracket", "none", "none"]
    assert [entry.number for entry in entries] == [1, 2, None, None]
    assert entries[2].text.startswith("王五")
    assert all("下面列出" not in entry.text for entry in entries)


def test_extract_reference_entries_from_docx(tmp_path: Path) -> None:
    import docx

    from docx_engine import parse_docx

    document = docx.Document()
    document.add_heading("第一章 绪论", level=1)
    document.add_paragraph("正文引用[1]。")
    document.add_paragraph("参考文献")
    document.add_paragraph("[1] 张三. 论文格式研究[J]. 学报, 2020.")
    document.add_paragraph("[2] 李四. 排版规范[M]. 出版社, 2019.")
    document.add_paragraph("王五. 排版工具设计[C]. 2018.", style="List Number")
    path = tmp_path / "refs.docx"
    document.save(str(path))

    ir = parse_docx(path, filename=path.name, sha256="a" * 64, size_bytes=path.stat().st_size)
    entries = extract_reference_entries(ir)
    assert [entry.marker_type for entry in entries] == ["bracket", "bracket", "auto"]
    assert entries[2].number is None
    assert all(entry.text.startswith(("[1]", "[2]", "王五")) for entry in entries)


def test_structure_inventory_reports_present_sections() -> None:
    keys = [item.key for item in inspect_structure(_ir(_thesis_nodes()))]
    assert keys == [
        "cover",
        "abstract_zh",
        "keywords_zh",
        "abstract_en",
        "toc",
        "body",
        "references",
        "acknowledgements",
    ]


def test_toc_field_counts_as_toc_section() -> None:
    source = SourceInfo(
        filename="toc.docx",
        sha256="e" * 64,
        size_bytes=1,
        media_type="docx",
        parser="test",
        parser_version="1",
        has_toc=True,
    )
    ir = DocumentIR(
        source=source,
        nodes=[
            _node("摘 要", 0),
            _node("第一章 绪论", 1, level=1, style="Heading 1"),
        ],
    )
    keys = [item.key for item in inspect_structure(ir)]
    assert "toc" in keys


def test_reference_type_and_sequence_rules() -> None:
    report = audit_document(
        _ir(_thesis_nodes()),
        _pack(
            {
                "references.entry.type_markers": ["[J]", "[M]", "[C]"],
                "references.entry.sequence": True,
            }
        ),
    )
    paths = [finding.rule_path for finding in report.findings]
    # 赵六那条没有任何类型标识；第一条 [1]、第二条 [2] 编号连续。
    assert paths.count("references.entry.type_markers") == 1
    assert "references.entry.sequence" not in paths


def test_reference_required_fields_and_end_punctuation() -> None:
    nodes = [
        _node("第一章 绪论", 0, level=1, style="Heading 1"),
        _node("参考文献", 1),
        _node("[1] 张三. 论文格式研究[J]. 学报", 2),
        _node("[2] 李四. 排版规范[M]. 出版社, 2020: 51-53.", 3),
    ]
    report = audit_document(
        _ir(nodes),
        _pack(
            {
                "references.entry.required_fields": ["year", "pages"],
                "references.entry.end_punctuation": True,
            }
        ),
    )
    paths = [finding.rule_path for finding in report.findings]
    assert paths.count("references.entry.required_fields") == 1
    assert paths.count("references.entry.end_punctuation") == 1
    field_finding = next(
        item for item in report.findings if item.rule_path == "references.entry.required_fields"
    )
    assert "年份" in field_finding.message and "页码" in field_finding.message


def test_reference_sequence_gap_is_reported() -> None:
    nodes = _thesis_nodes()
    nodes[11] = _node("[3] 李四．排版规范［Ｍ］．出版社，2019．", 11)
    report = audit_document(_ir(nodes), _pack({"references.entry.sequence": True}))
    finding = next(
        item for item in report.findings if item.rule_path == "references.entry.sequence"
    )
    assert finding.current == 3 and finding.expected == 2


def test_required_sections_reports_missing_only() -> None:
    report = audit_document(
        _ir(_thesis_nodes()),
        _pack(
            {
                "structure.required_sections": [
                    "封面",
                    "摘要",
                    "关键词",
                    "ABSTRACT",
                    "目录",
                    "正文",
                    "参考文献",
                    "致谢",
                ]
            }
        ),
    )
    assert not [item for item in report.findings if item.rule_path == "structure.required_sections"]

    missing = audit_document(
        _ir(_thesis_nodes()),
        _pack({"structure.required_sections": ["附录"]}),
    )
    finding = next(
        item for item in missing.findings if item.rule_path == "structure.required_sections"
    )
    assert "附录" in finding.message


def test_section_order_violation_is_reported() -> None:
    nodes = [
        _node("ABSTRACT", 0),
        _node("摘 要", 1),
        _node("第一章 绪论", 2, level=1, style="Heading 1"),
    ]
    report = audit_document(
        _ir(nodes),
        _pack({"structure.section_order": ["摘要", "ABSTRACT", "正文"]}),
    )
    finding = next(item for item in report.findings if item.rule_path == "structure.section_order")
    assert "ABSTRACT" in finding.message
