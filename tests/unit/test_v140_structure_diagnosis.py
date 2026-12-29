"""v1.4.0-alpha：AI 全文结构诊断序列化、Pydantic 强校验、数学自检与自纠单测。"""

from __future__ import annotations

import base64
import copy
import json
from io import BytesIO
from pathlib import Path
from typing import Any

from docx import Document
from docx.enum.section import WD_SECTION
from docx.oxml import OxmlElement
from docx.oxml.ns import qn

from app.agent.structure_diagnose import (
    STRUCTURE_DIAGNOSIS_SCHEMA,
    StructureDiagnosis,
    build_structure_messages,
    diagnose_structure,
    normalize_diagnosis_actions,
    serialize_document,
    validate_structure_diagnosis,
)
from app.core.rate_limit import match_rate_limit_bucket
from document_ir.models import NodeKind
from docx_engine import parse_docx
from docx_engine.patches import PatchOperation, apply_patch
from model_gateway.providers.mock import MockProvider
from model_gateway.types import Message, ModelRequest, ModelResponse, Usage

_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
)


def _make_docx(path: Path) -> Path:
    document = Document()
    document.add_paragraph("攀枝花学院本科毕业论文")
    document.add_section(WD_SECTION.NEW_PAGE)
    document.add_paragraph("摘 要", style="Heading 1")
    document.add_paragraph("本文研究结构诊断。")
    document.add_section(WD_SECTION.NEW_PAGE)
    document.add_paragraph("目 录", style="Heading 1")
    document.add_paragraph("1 绪论 ........ 1")
    document.add_section(WD_SECTION.NEW_PAGE)
    document.add_paragraph("1 绪 论", style="Heading 1")
    document.add_paragraph("1.1研究背景")
    document.add_paragraph("字" * 150)
    document.add_paragraph("· 第一项特殊列表")
    document.add_section(WD_SECTION.NEW_PAGE)
    document.add_paragraph("2 相关技术", style="Heading 1")
    document.add_paragraph("2.1 技术一", style="Heading 2")
    document.add_paragraph("2.2 技术二", style="Heading 2")
    document.add_paragraph("2.3 开发工具", style="Heading 2")
    document.add_paragraph("2.31 Eclipse")
    document.add_paragraph("2.3.2 插件", style="Heading 3")
    image_paragraph = document.add_paragraph()
    image_paragraph.add_run().add_picture(BytesIO(_PNG))
    document.add_section(WD_SECTION.NEW_PAGE)
    document.add_paragraph("参考文献", style="Heading 1")
    document.add_paragraph("[1] 张三. 论文格式研究[J]. 2026.")
    document.save(str(path))
    return path


def _parse(path: Path):
    return parse_docx(path, filename=path.name, sha256="a" * 64, size_bytes=path.stat().st_size)


def _mock_data(ir: Any) -> dict[str, Any]:
    model_messages = build_structure_messages(ir)
    request = ModelRequest(
        messages=model_messages,
        purpose="structure_diagnose",
        response_schema=STRUCTURE_DIAGNOSIS_SCHEMA,
    )
    response = MockProvider().complete(request)
    return dict(json.loads(response.text))


def test_serialize_document_keeps_short_text_and_truncates_long_body(tmp_path: Path) -> None:
    path = _make_docx(tmp_path / "sample.docx")
    ir = _parse(path)
    paragraphs = list(ir.of_kind(NodeKind.paragraph))
    serialized = serialize_document(ir)
    lines = serialized.splitlines()
    paragraph_lines = [line for line in lines if line.startswith("[sec=")]
    assert len(paragraph_lines) == len(paragraphs)
    # 每一段都带节号、段号、样式、字号与加粗。
    for ordinal, line in enumerate(paragraph_lines):
        assert f" p[{ordinal}] | style=" in line
        assert " | sz=" in line and " | b=" in line and " | " in line
    # ≤120 字原样保留。
    assert " | 1.1研究背景" in serialized
    # >120 字：前 100 + ... + 后 30。
    long_line = next(
        line for line in paragraph_lines if " | " in line and "..." in line and "字字" in line
    )
    body = long_line.split(" | ", 4)[4]
    assert body == "字" * 100 + "..." + "字" * 30
    # 图片对象占位。
    assert "[IMG]" in serialized
    # 系统/用户消息通过不可信数据边界封装。
    messages = build_structure_messages(ir)
    assert messages[0].role == "system"
    assert "<THESIS_DATA_BEGIN>" in messages[1].content
    assert "<THESIS_DATA_END>" in messages[1].content
    assert messages[1].content.index("<THESIS_DATA_BEGIN>") < messages[1].content.index("[sec=0]")


def test_mock_structure_diagnosis_is_deterministic_and_fixes_real_patterns(
    tmp_path: Path,
) -> None:
    ir = _parse(_make_docx(tmp_path / "sample.docx"))
    first = diagnose_structure(ir, MockProvider())
    second = diagnose_structure(ir, MockProvider())
    assert first.diagnosis.model_dump() == second.diagnosis.model_dump()
    assert first.validation_warnings == []
    assert first.attempts == 1
    roles = {item.section_index: item.role for item in first.diagnosis.sections}
    assert roles[0] == "cover"
    assert roles[1] == "front_matter"
    assert roles[3] == "body"
    assert roles[4] == "body"
    assert roles[5] == "back_matter"
    by_text = {item.current_text: item for item in first.diagnosis.headings}
    fixed = by_text["2.31 Eclipse"]
    assert fixed.level == 3
    assert fixed.suggested_text == "2.3.1 Eclipse"
    assert fixed.action == "restyle_and_rename"
    spaced = by_text["1.1研究背景"]
    assert spaced.level == 2
    assert spaced.suggested_text == "1.1 研究背景"
    non_body_texts = {
        node.text
        for node in ir.of_kind(NodeKind.paragraph)
        if node.locator.uri in first.diagnosis.non_body_locators
    }
    assert "· 第一项特殊列表" in non_body_texts


def test_validate_structure_diagnosis_rejects_out_of_bounds_and_tampering(
    tmp_path: Path,
) -> None:
    ir = _parse(_make_docx(tmp_path / "sample.docx"))
    raw = _mock_data(ir)
    assert validate_structure_diagnosis(ir, StructureDiagnosis.model_validate(raw)) == []

    def mutated(fn: Any) -> list[str]:
        data = copy.deepcopy(raw)
        fn(data)
        return validate_structure_diagnosis(ir, StructureDiagnosis.model_validate(data))

    def bad_locator(data: dict[str, Any]) -> None:
        data["headings"][0]["locator"] = "docx:body/p[9999]"

    assert any("不存在" in w for w in mutated(bad_locator))

    def duplicate_heading(data: dict[str, Any]) -> None:
        data["headings"].append(copy.deepcopy(data["headings"][0]))

    assert any("重复" in w for w in mutated(duplicate_heading))

    def bad_section_order(data: dict[str, Any]) -> None:
        for item in data["sections"]:
            if item["role"] == "body":
                item["role"] = "cover"

    assert any("顺序" in w for w in mutated(bad_section_order))

    def missing_section(data: dict[str, Any]) -> None:
        data["sections"].pop()

    assert any("缺少 section_index" in w for w in mutated(missing_section))

    def rewrite_core_title(data: dict[str, Any]) -> None:
        for item in data["headings"]:
            if item["current_text"] == "2.31 Eclipse":
                item["suggested_text"] = "2.3.1 完全不同的标题"

    assert any("核心文字" in w for w in mutated(rewrite_core_title))

    def numbering_gap(data: dict[str, Any]) -> None:
        for item in data["headings"]:
            if item["current_text"] == "2.3.2 插件":
                item["suggested_text"] = "2.3.5 插件"

    warnings = mutated(numbering_gap)
    assert any("不连续" in w for w in warnings)

    def cross_level(data: dict[str, Any]) -> None:
        for item in data["headings"]:
            if item["current_text"] == "2.3 开发工具":
                item["level"] = 3

    assert any("层级" in w or "action" in w for w in mutated(cross_level))

    def non_body_unknown(data: dict[str, Any]) -> None:
        data["non_body_locators"] = ["docx:body/p[9999]"]

    assert any("non_body_locators" in w for w in mutated(non_body_unknown))

    def mark_body_as_heading(data: dict[str, Any]) -> None:
        body_locator = next(
            node.locator.uri
            for node in ir.of_kind(NodeKind.paragraph)
            if (node.text or "").startswith("本文研究结构诊断")
        )
        data["headings"].append(
            {
                "locator": body_locator,
                "level": 2,
                "current_text": "本文研究结构诊断。",
                "suggested_text": "本文研究结构诊断。",
                "action": "restyle",
                "reason": "越界",
            }
        )

    assert any("正文段落" in w for w in mutated(mark_body_as_heading))


class _RepairGateway:
    """首轮故意返回篡改标题语义的结果，第二轮才返回合法 JSON；模拟真实模型自纠。"""

    def __init__(self) -> None:
        self.requests: list[ModelRequest] = []

    def complete(self, request: ModelRequest, task_id: str | None = None) -> ModelResponse:
        self.requests.append(request)
        base_request = request
        if len(self.requests) > 1:
            # 自纠请求消息末尾是反馈，mock 会从历史 user 消息中找原始全文序列化数据。
            mock_resp = MockProvider().complete(request)
            return ModelResponse(
                text=mock_resp.text,
                provider="openai_compatible",
                model="fake-real-model",
                usage=Usage(prompt_tokens=10, completion_tokens=5),
                latency_ms=20.0,
                cost_usd=0.002,
            )
        mock_resp = MockProvider().complete(base_request)
        bad = json.loads(mock_resp.text)
        for item in bad["headings"]:
            if item["current_text"] == "2.31 Eclipse":
                item["suggested_text"] = "2.3.1 被篡改的标题"
        return ModelResponse(
            text=json.dumps(bad, ensure_ascii=False),
            provider="openai_compatible",
            model="fake-real-model",
            usage=Usage(prompt_tokens=100, completion_tokens=50),
            latency_ms=100.0,
            cost_usd=0.01,
        )


def test_real_model_self_corrects_once_when_validation_fails(tmp_path: Path) -> None:
    ir = _parse(_make_docx(tmp_path / "sample.docx"))
    gateway = _RepairGateway()
    outcome = diagnose_structure(ir, gateway)
    assert outcome.attempts == 2
    assert outcome.validation_warnings == []
    assert len(gateway.requests) == 2
    repair_messages: list[Message] = list(gateway.requests[1].messages)
    assert repair_messages[-2].role == "assistant"
    assert repair_messages[-1].role == "user"
    assert "上一轮输出未通过确定性结构自检" in repair_messages[-1].content
    assert "核心文字" in repair_messages[-1].content
    # 两轮 Token/耗时/费用累计。
    assert outcome.prompt_tokens == 110
    assert outcome.completion_tokens == 55
    assert outcome.total_tokens == 165
    assert outcome.latency_ms == 120.0
    assert outcome.cost_usd == 0.012
    fixed = next(h for h in outcome.diagnosis.headings if h.current_text == "2.31 Eclipse")
    assert fixed.suggested_text == "2.3.1 Eclipse"


def test_mock_mode_does_not_self_correct_even_if_warnings(tmp_path: Path) -> None:
    ir = _parse(_make_docx(tmp_path / "sample.docx"))
    outcome = diagnose_structure(ir, MockProvider())
    assert outcome.provider == "mock"
    assert outcome.attempts == 1
    assert outcome.validation_warnings == []


def test_rewrite_heading_text_preserves_bookmarks_and_title_runs(tmp_path: Path) -> None:
    document = Document()
    paragraph = document.add_paragraph()
    begin = OxmlElement("w:bookmarkStart")
    begin.set(qn("w:id"), "1")
    begin.set(qn("w:name"), "_Toc123")
    paragraph._p.append(begin)
    paragraph.add_run("2.31")
    paragraph.add_run(" Eclipse")
    end = OxmlElement("w:bookmarkEnd")
    end.set(qn("w:id"), "1")
    paragraph._p.append(end)
    source = tmp_path / "bookmark.docx"
    document.save(str(source))
    target = tmp_path / "bookmark_out.docx"
    apply_patch(
        source=source,
        target=target,
        operations=[
            PatchOperation.from_dict(
                {
                    "op": "rewrite_heading_text",
                    "target_locator": "docx:body/p[0]",
                    "old_value": "2.31 Eclipse",
                    "new_value": "2.3.1 Eclipse",
                    "rule_id": "structure.heading_text",
                    "confidence": 1.0,
                }
            )
        ],
        rules=None,
    )
    patched = Document(str(target))
    assert patched.paragraphs[0].text == "2.3.1 Eclipse"
    xml = patched.paragraphs[0]._p.xml
    assert "w:bookmarkStart" in xml and "_Toc123" in xml
    assert "w:bookmarkEnd" in xml
    # 保留第二个 run 的标题文字格式（空格可并入前缀 run）。
    assert len(patched.paragraphs[0].runs) == 2
    assert patched.paragraphs[0].runs[1].text == "Eclipse"


def test_validate_warns_missing_candidates_and_unfixed_spaces_and_normalizes_actions(
    tmp_path: Path,
) -> None:
    ir = _parse(_make_docx(tmp_path / "sample.docx"))
    raw = _mock_data(ir)

    # 模型偷懒漏掉一个标题候选：必须报完整性告警，供真实模型自纠。
    missing = copy.deepcopy(raw)
    missing["headings"] = [
        item for item in missing["headings"] if item["current_text"] != "2.31 Eclipse"
    ]
    missing_warnings = validate_structure_diagnosis(ir, StructureDiagnosis.model_validate(missing))
    assert any("缺少标题候选" in w and "2.31 Eclipse" in w for w in missing_warnings)

    # 模型把缺空格标题标成 keep/不改文本：必须报空格告警。
    unfixed = copy.deepcopy(raw)
    for item in unfixed["headings"]:
        if item["current_text"] == "1.1研究背景":
            item["suggested_text"] = "1.1研究背景"
            item["action"] = "keep"
    space_warnings = validate_structure_diagnosis(ir, StructureDiagnosis.model_validate(unfixed))
    assert any("缺少空格" in w and "1.1 研究背景" in w for w in space_warnings)

    # 模型把需要切标题样式的段标成 keep，但 level/suggested 已给出：动作归一化后自检归零。
    inconsistent = copy.deepcopy(raw)
    for item in inconsistent["headings"]:
        if item["current_text"] == "2.31 Eclipse":
            item["action"] = "keep"
    normalized = normalize_diagnosis_actions(ir, StructureDiagnosis.model_validate(inconsistent))
    fixed = next(item for item in normalized.headings if item.current_text == "2.31 Eclipse")
    assert fixed.action == "restyle_and_rename"
    assert validate_structure_diagnosis(ir, normalized) == []


def test_structure_diagnose_maps_to_llm_rate_limit_bucket() -> None:
    assert match_rate_limit_bucket("POST", "/api/v1/tasks/t1/structure/diagnose") == "llm"
    assert match_rate_limit_bucket("GET", "/api/v1/tasks/t1/structure/diagnose") is None
