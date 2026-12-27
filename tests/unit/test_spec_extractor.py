"""学校格式规范文档抽取器：本地确定性解析、证据/置信度与可选 LLM 门禁。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from docx import Document

from model_gateway import Message, ModelRequest, ModelResponse, PrivacyBlocked
from rule_engine.coverage import SUPPORTED_RULE_PATHS
from rule_engine.models import PackStatus, RuleStatus, SourceKind
from rule_engine.spec_extractor import (
    SpecExtractionError,
    extract_rules_from_file,
    extract_rules_from_text,
    load_spec_document,
    merge_llm_enhancement,
)

SAMPLE_SPEC = """XX大学本科毕业论文格式规范
1. 纸张与页边距：A4纸；上下页边距2.5cm，左右页边距3.0cm；页眉1.5cm，页脚1.75cm。
2. 正文：小四号宋体，西文Times New Roman，固定行距20磅，首行缩进2字符，两端对齐。
3. 一级标题：三号黑体，居中，不加粗；二级标题：四号黑体，左对齐；三级标题：小四号黑体，左对齐。
4. 中文摘要：小四号宋体，行距20磅，300字左右；关键词3-5个，分号分隔。
5. 英文摘要：Times New Roman 12pt；Keywords 3-5, semicolon separated.
6. 各级标题采用1、1.1、1.1.1编号，最多三级。
7. 表格采用三线表，表题置于表格上方，五号黑体居中；表格内容五号宋体；跨页重复表头。
8. 插图居中，图题置于图下方，五号宋体。
9. 公式按章编号，编号右对齐，使用“式（2-1）”。
10. 参考文献：五号宋体，Times New Roman，行距18磅，悬挂缩进0.74cm。
11. 页眉为“XX大学本科毕业论文”。
封面不编页码，摘要目录采用罗马数字，正文从第1页起用阿拉伯数字。正文另起一页。
12. 论文前置部分应包括中英文摘要和目录。
"""


def test_deterministic_text_extraction_covers_common_clauses() -> None:
    result = extract_rules_from_text(SAMPLE_SPEC, filename="XX大学格式规范.txt")

    assert result.used_llm is False
    assert result.pack.status is PackStatus.draft
    assert result.pack.school == "XX大学"
    assert result.extracted_count == len(result.pack.rules) > 20
    # 所有规则路径必须真实有检查器，且按 path 排序确定输出
    assert list(result.pack.rules) == sorted(result.pack.rules)
    assert [item.path for item in result.evidence] == list(result.pack.rules)
    assert all(path in SUPPORTED_RULE_PATHS for path in result.pack.rules)

    rules = result.pack.rules
    assert rules["page.size"].value == "A4"
    assert rules["page.margins.top_mm"].value == 25.0
    assert rules["page.margins.bottom_mm"].value == 25.0
    assert rules["page.margins.left_mm"].value == 30.0
    assert rules["page.margins.right_mm"].value == 30.0
    assert rules["page.header.distance_mm"].value == 15.0
    assert rules["page.footer.distance_mm"].value == 17.5

    assert rules["styles.body.font_cn"].value == "宋体"
    assert rules["styles.body.font_en"].value == "Times New Roman"
    assert rules["styles.body.size_pt"].value == 12.0
    assert rules["styles.body.line_spacing_pt"].value == 20.0
    assert rules["styles.body.first_line_indent_pt"].value == 24.0
    assert rules["styles.body.alignment"].value == "justify"

    assert rules["styles.heading_1.font_cn"].value == "黑体"
    assert rules["styles.heading_1.size_pt"].value == 16.0
    assert rules["styles.heading_1.alignment"].value == "center"
    assert rules["styles.heading_1.bold"].value is False
    assert rules["styles.heading_2.size_pt"].value == 14.0
    assert rules["styles.heading_3.size_pt"].value == 12.0

    assert rules["keywords.zh.count_min"].value == 3
    assert rules["keywords.zh.count_max"].value == 5
    assert rules["keywords.zh.separator"].value == "；"
    assert rules["headings.max_level"].value == 3
    assert rules["headings.numbering"].value == "arabic-multilevel"

    assert rules["tables.style.three_line"].value is True
    assert rules["tables.caption.position"].value == "above"
    assert rules["tables.header_repeat"].value is True
    assert rules["tables.cell.font_cn"].value == "宋体"
    assert rules["figures.alignment"].value == "center"
    assert rules["figures.caption.position"].value == "below"
    assert rules["equations.caption.prefix"].value == "式"
    assert rules["references.entry.font_cn"].value == "宋体"
    assert rules["references.entry.hanging_indent_pt"].value == pytest.approx(21.0, abs=0.1)
    assert rules["references.entry.first_line_indent_pt"].value == 0.0

    assert rules["page.footer.page_number"].value == {
        "cover": False,
        "front_matter": True,
        "body": True,
    }
    assert rules["page.footer.number_format"].value == {
        "front_matter": "upperroman",
        "body": "decimal",
    }
    assert rules["page.sections.body_page_number_start"].value == 1
    assert rules["page.sections.start_new_page"].value is True
    assert rules["page.header.text"].value == "XX大学本科毕业论文"
    assert rules["structure.required_front_matter"].value == ["摘要", "ABSTRACT", "目录"]

    # 每条规则都有来源、原文证据与置信度
    for path, rule in rules.items():
        assert rule.status is RuleStatus.inferred
        assert rule.source.kind is SourceKind.guideline_doc
        assert rule.source.quote
        assert 0.0 < rule.source.confidence <= 1.0
        evidence = next(item for item in result.evidence if item.path == path)
        assert evidence.evidence == rule.source.quote
        assert evidence.value == rule.value
        assert 0.0 < evidence.confidence <= 1.0
        assert evidence.line is not None and evidence.line >= 1

    # 摘要字数条款已升级为真实规则（300 字左右 → 270–330 字）
    assert rules["abstract.zh.min_chars"].value == 270
    assert rules["abstract.zh.max_chars"].value == 330
    assert (rules["abstract.zh.min_chars"].source.quote or "").endswith("300字左右")
    assert "styles.body.size_pt" not in result.unresolved_clauses
    assert not any("摘要字数" in item for item in result.unresolved_clauses)


def test_abstract_char_limits_cover_range_min_max_and_fallback() -> None:
    ranged = extract_rules_from_text("中文摘要：小四号宋体，300-500字。")
    assert ranged.pack.rules["abstract.zh.min_chars"].value == 300
    assert ranged.pack.rules["abstract.zh.max_chars"].value == 500
    assert not any("摘要字数" in item for item in ranged.unresolved_clauses)

    minimum = extract_rules_from_text("中文摘要不少于300字。")
    assert minimum.pack.rules["abstract.zh.min_chars"].value == 300
    assert "abstract.zh.max_chars" not in minimum.pack.rules

    maximum = extract_rules_from_text("中文摘要不超过500字。")
    assert maximum.pack.rules["abstract.zh.max_chars"].value == 500
    assert "abstract.zh.min_chars" not in maximum.pack.rules

    # 无法识别的摘要字数写法不能造空壳规则，必须进入人工核对提示
    fallback = extract_rules_from_text("中文摘要字数须与正文字数匹配，约三百字为宜。")
    assert "abstract.zh.min_chars" not in fallback.pack.rules
    assert any("摘要字数" in item for item in fallback.unresolved_clauses)


def test_extraction_is_deterministic_for_same_input() -> None:
    first = extract_rules_from_text(SAMPLE_SPEC)
    second = extract_rules_from_text(SAMPLE_SPEC)
    assert first.pack.checksum == second.pack.checksum
    assert [item.to_dict() for item in first.evidence] == [
        item.to_dict() for item in second.evidence
    ]


def test_empty_or_unreadable_spec_raises() -> None:
    with pytest.raises(SpecExtractionError) as excinfo:
        extract_rules_from_text("   \n\t ")
    assert excinfo.value.code == "empty_spec_text"

    with pytest.raises(SpecExtractionError) as excinfo:
        extract_rules_from_file(Path("spec.doc"))  # type: ignore[arg-type]
    assert excinfo.value.code == "spec_extraction_failed"


def test_load_text_and_docx_spec_documents(tmp_path: Path) -> None:
    text_path = tmp_path / "spec.txt"
    text_path.write_text(SAMPLE_SPEC, encoding="utf-8")
    segments, full_text = load_spec_document(text_path)
    assert segments and segments[0].line == 1
    assert "XX大学本科毕业论文格式规范" in full_text
    text_result = extract_rules_from_file(text_path)
    assert text_result.pack.rules["page.size"].value == "A4"
    assert text_result.pack.rules["page.size"].source.file == "spec.txt"

    docx_path = tmp_path / "XX大学格式规范.docx"
    document = Document()
    document.add_paragraph("XX大学本科毕业论文格式规范")
    document.add_paragraph("正文：小四号宋体，固定行距20磅，首行缩进2字符，两端对齐。")
    document.add_paragraph("表题置于表格上方，五号黑体居中；表格采用三线表。")
    document.save(str(docx_path))

    docx_result = extract_rules_from_file(docx_path)
    assert docx_result.pack.school == "XX大学"
    assert docx_result.pack.rules["styles.body.size_pt"].value == 12.0
    assert docx_result.pack.rules["tables.caption.position"].value == "above"
    assert docx_result.pack.rules["tables.style.three_line"].value is True
    assert docx_result.pack.rules["styles.body.size_pt"].source.file == docx_path.name
    assert all(item.line is not None for item in docx_result.evidence)


def test_pdf_spec_document_extracts_with_page_evidence(tmp_path: Path) -> None:
    pymupdf = pytest.importorskip("pymupdf")
    pdf_path = tmp_path / "spec.pdf"
    document = pymupdf.open()
    page = document.new_page()
    page.insert_text(
        (72, 72),
        "XX大学本科毕业论文格式规范\n正文：小四号宋体，固定行距20磅。\n表格采用三线表。",
        fontname="china-s",
        fontsize=10,
    )
    document.save(str(pdf_path))
    document.close()

    result = extract_rules_from_file(pdf_path)
    assert result.pack.rules["styles.body.size_pt"].value == 12.0
    assert result.pack.rules["tables.style.three_line"].value is True
    evidence = next(item for item in result.evidence if item.path == "styles.body.size_pt")
    assert evidence.page == 1
    assert evidence.evidence


def _result_for_llm():
    return extract_rules_from_text(SAMPLE_SPEC, pack_id="spec-llm-test")


class _FakeGateway:
    def __init__(self, response: ModelResponse | None = None, error: Exception | None = None):
        self.calls: list[dict[str, Any]] = []
        self._response = response
        self._error = error

    def complete(self, request: ModelRequest, *, task_id: str | None = None) -> ModelResponse:
        self.calls.append({"request": request, "task_id": task_id})
        if self._error is not None:
            raise self._error
        assert self._response is not None
        return self._response


def test_llm_enhancement_degrades_when_external_blocked() -> None:
    base = _result_for_llm()
    gateway = _FakeGateway(error=PrivacyBlocked("外部模型调用需要 allow_external 授权"))

    enhanced = merge_llm_enhancement(base, SAMPLE_SPEC, gateway, task_id="task-123")

    assert enhanced.used_llm is False
    assert enhanced.pack.rules.keys() == base.pack.rules.keys()
    assert any("allow_external=false" in warning for warning in enhanced.warnings)
    assert gateway.calls and gateway.calls[0]["task_id"] == "task-123"
    request = gateway.calls[0]["request"]
    assert request.purpose == "rules_from_spec"
    assert request.prompt_template == "spec-extraction-v1"
    assert request.response_schema is not None


def test_llm_enhancement_only_accepts_supported_paths_and_grounded_evidence() -> None:
    base = _result_for_llm()
    response = ModelResponse(
        text="",
        provider="fake",
        model="fake-model",
        data={
            "rules": [
                {
                    "path": "styles.heading_2.bold",
                    "value": True,
                    "evidence": "二级标题：四号黑体",
                    "confidence": 0.95,
                },
                {
                    "path": "styles.unknown.future_rule",
                    "value": "x",
                    "evidence": "二级标题：四号黑体",
                    "confidence": 0.9,
                },
                {
                    "path": "headings.non_empty",
                    "value": True,
                    "evidence": "这句话并不在规范原文里",
                    "confidence": 0.9,
                },
                {
                    # 确定性解析已抽到的路径不允许被 LLM 覆盖
                    "path": "styles.body.size_pt",
                    "value": 10.5,
                    "evidence": "小四号宋体",
                    "confidence": 0.9,
                },
            ]
        },
    )
    gateway = _FakeGateway(response=response)

    enhanced = merge_llm_enhancement(base, SAMPLE_SPEC, gateway, task_id="task-llm")

    assert enhanced.used_llm is True
    assert enhanced.pack.rules["styles.heading_2.bold"].value is True
    assert enhanced.pack.rules["styles.heading_2.bold"].status is RuleStatus.inferred
    assert enhanced.pack.rules["styles.heading_2.bold"].source.confidence == 0.8  # 封顶 0.8
    # 非法路径 / 未落地证据 / 覆盖已有确定性规则全部被拒绝
    assert "styles.unknown.future_rule" not in enhanced.pack.rules
    assert "headings.non_empty" not in enhanced.pack.rules
    assert enhanced.pack.rules["styles.body.size_pt"].value == 12.0
    assert any("3 条" in warning for warning in enhanced.warnings)
    assert any(item.path == "styles.heading_2.bold" for item in enhanced.evidence)


def test_llm_enhancement_skips_degraded_or_bad_json() -> None:
    base = _result_for_llm()
    degraded = ModelResponse(
        text="{}",
        provider="mock",
        model="mock",
        degraded=True,
        destination="local://mock",
    )
    result = merge_llm_enhancement(base, SAMPLE_SPEC, _FakeGateway(response=degraded))
    assert result.used_llm is False
    assert result.pack.rules.keys() == base.pack.rules.keys()
    assert any("降级" in warning for warning in result.warnings)

    bad_json = ModelResponse(
        text="{not-json",
        provider="fake",
        model="fake",
        data=None,
    )
    result = merge_llm_enhancement(base, SAMPLE_SPEC, _FakeGateway(response=bad_json))
    assert result.used_llm is False
    assert any("合法 JSON" in warning for warning in result.warnings)


def test_llm_request_uses_system_message_with_supported_paths() -> None:
    base = _result_for_llm()
    gateway = _FakeGateway(error=PrivacyBlocked("blocked"))
    merge_llm_enhancement(base, SAMPLE_SPEC, gateway)
    request = gateway.calls[0]["request"]
    assert isinstance(request.messages[0], Message)
    assert "只允许使用以下规则路径" in request.messages[0].content
    assert "styles.body.size_pt" in request.messages[0].content
