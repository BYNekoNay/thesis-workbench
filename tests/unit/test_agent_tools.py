"""面向对话的工具面：返回结构正确，且不会把"未确认规则"当依据。"""

from __future__ import annotations

from pathlib import Path
from typing import Any, cast

from app.agent.agent_tools import (
    AgentToolContext,
    build_agent_tool_map,
    build_agent_tools,
)
from docx_engine import parse_docx
from rule_engine import PackStatus, Rule, RulePack, RuleSource, RuleStatus, SourceKind
from tests.fixtures.docx_files import build_bad_thesis


class _Ctx:
    """只提供 handler 真正用到的两个读方法，不碰数据库。"""

    def __init__(self, ir: Any, pack: RulePack | None = None) -> None:
        self._ir = ir
        self._pack = pack

    def ir(self):
        return self._ir

    def rule_pack(self) -> RulePack | None:
        return self._pack


def _ir(tmp_path: Path):
    path = build_bad_thesis(tmp_path / "bad.docx")
    return parse_docx(path, filename=path.name, sha256="d" * 64, size_bytes=path.stat().st_size)


def _pack(
    *, status: PackStatus = PackStatus.confirmed, rule_status: RuleStatus = RuleStatus.confirmed
) -> RulePack:
    rule = Rule(
        path="page.margins.top_mm",
        value=25.0,
        source=RuleSource(kind=SourceKind.user, quote="用户确认", confidence=1.0),
        status=rule_status,
    )
    return RulePack(
        pack_id="test-pack",
        version=1,
        status=status,
        rules={rule.path: rule},
        school="测试大学",
    )


def _call(name: str, ctx: _Ctx, args: dict[str, Any] | None = None) -> dict[str, Any]:
    spec = build_agent_tool_map()[name]
    return spec.handler(cast(AgentToolContext, ctx), args or {})


def test_tool_names_are_valid_function_names() -> None:
    """OpenAI 函数名只允许字母数字下划线连字符：带点号会被服务端拒绝。"""
    for spec in build_agent_tools():
        assert spec.name.replace("_", "").replace("-", "").isalnum(), spec.name


def test_typography_tool_is_write_scoped() -> None:
    """排版修复会写派生副本，必须走授权卡，不能被当成只读工具直执行。"""
    spec = build_agent_tool_map()["fix_typography_issues"]
    assert spec.access == "write"
    assert "fix_typography_issues" in {item.name for item in build_agent_tools()}


def test_edit_producing_tools_are_write_scoped() -> None:
    """生成修改提案也会写任务记录，且自动应用时会写派生副本，必须经授权。"""
    tools = build_agent_tool_map()
    for name in ("propose_edits", "fix_structure_issues", "fix_numbering_issues"):
        assert tools[name].access == "write", name


def test_read_only_tools_never_require_authorization() -> None:
    tools = build_agent_tool_map()
    read_tools = {
        "get_document_overview",
        "list_format_findings",
        "list_relation_issues",
        "list_rules",
        "list_paragraphs",
    }
    assert {name for name, spec in tools.items() if spec.access == "read"} == read_tools
    assert tools["propose_rewrites"].access == "external"


def test_overview_reports_structure_without_inventing_fields(tmp_path: Path) -> None:
    payload = _call("get_document_overview", _Ctx(_ir(tmp_path)))

    assert "error" not in payload
    assert payload["filename"] == "bad.docx"
    assert payload["parser"]
    assert payload["node_counts"]["table"] >= 1
    assert payload["headings"], "应给出标题层级"
    assert "format" not in payload, "SourceInfo 没有 format 字段，不要凭空造一个"


def test_findings_refuse_when_rule_pack_is_missing(tmp_path: Path) -> None:
    payload = _call("list_format_findings", _Ctx(_ir(tmp_path)))

    assert payload["error"] == "no_rule_pack"


def test_findings_refuse_when_rule_pack_is_unconfirmed(tmp_path: Path) -> None:
    """承重：未确认的规则包不能当学校规定执行。"""
    ctx = _Ctx(_ir(tmp_path), _pack(status=PackStatus.draft, rule_status=RuleStatus.inferred))

    payload = _call("list_format_findings", ctx)

    assert payload["error"] == "rule_pack_not_confirmed"


def test_findings_are_filtered_by_severity_floor(tmp_path: Path) -> None:
    ctx = _Ctx(_ir(tmp_path), _pack())

    all_items = _call("list_format_findings", ctx, {"severity_floor": "P3"})
    only_blockers = _call("list_format_findings", ctx, {"severity_floor": "P0"})

    assert all_items["total_matched"] >= 1
    assert "findings" in all_items
    assert all(item["severity"] == "P0" for item in only_blockers["findings"])


def test_rules_list_exposes_source_but_not_document_text(tmp_path: Path) -> None:
    payload = _call("list_rules", _Ctx(_ir(tmp_path), _pack()))

    assert payload["pack_status"] == "confirmed"
    entry = payload["rules"][0]
    assert entry["path"] == "page.margins.top_mm"
    assert "用户确认" in entry["source"]


def test_paragraphs_carry_locator_for_citation(tmp_path: Path) -> None:
    payload = _call("list_paragraphs", _Ctx(_ir(tmp_path)), {"limit": 3})

    assert payload["returned"] >= 1
    first = payload["paragraphs"][0]
    assert first["locator"].startswith("docx:")
    assert first["node_id"]


def test_paragraphs_can_start_from_an_empty_heading_locator(tmp_path: Path) -> None:
    """空标题也要能用 from_locator 定位：它是 AI 提修改提案的入口。"""
    from docx import Document

    path = tmp_path / "empty-heading.docx"
    document = Document()
    document.add_paragraph("正文第一段")
    document.add_paragraph("", style="Heading 1")
    document.save(str(path))
    ir = parse_docx(path, filename=path.name, sha256="e" * 64, size_bytes=path.stat().st_size)

    payload = _call(
        "list_paragraphs",
        _Ctx(ir),
        {"from_locator": "docx:body/p[1]", "limit": 2},
    )

    assert "error" not in payload
    assert payload["paragraphs"][0]["locator"] == "docx:body/p[1]"
    assert payload["paragraphs"][0]["text"] == ""
    assert payload["paragraphs"][0]["kind"] == "heading"
