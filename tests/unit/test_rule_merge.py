"""规则包与审计的纯逻辑：提取确定性、层级合并、版本比较、审计确定性。"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from app.tools.audit_document import AUDIT_TOOL
from app.tools.builtin import build_tool_registry
from docx_engine import parse_docx
from rule_engine import (
    PackStatus,
    Rule,
    RulePack,
    RuleSource,
    RuleStatus,
    Severity,
    SourceKind,
    analyze_template,
    audit_document,
    diff_packs,
    merge_layers,
)
from tests.fixtures.docx_files import (
    build_bad_thesis,
    build_good_thesis,
    build_template_docx,
    build_thesis_docx,
)


def _ir(path: Path):
    return parse_docx(
        path,
        filename=path.name,
        sha256="a" * 64,
        size_bytes=path.stat().st_size,
    )


def _confirmed_pack(ir) -> RulePack:
    pack = analyze_template(ir, source_file=ir.source.filename)
    rules = {
        path: replace(rule, status=RuleStatus.confirmed)
        for path, rule in pack.rules.items()
        if rule.value is not None
    }
    return replace(pack, pack_id="rp_demo", version=1, status=PackStatus.confirmed, rules=rules)


# ------------------------------------------------------------------ 模板提取


def test_template_yields_many_confident_candidates(tmp_path: Path) -> None:
    ir = _ir(build_template_docx(tmp_path / "template.docx"))
    pack = analyze_template(ir, source_file="template.docx")

    assert len(pack.rules) >= 10
    for rule in pack.rules.values():
        assert rule.source.file == "template.docx"
        assert rule.status in {RuleStatus.inferred, RuleStatus.needs_review}
        assert 0.0 <= rule.source.confidence <= 1.0
    assert pack.rules["page.margins.top_mm"].value == 25.0
    assert pack.rules["styles.body.size_pt"].value == 12.0
    assert pack.rules["figures.caption.position"].value == "below"
    assert pack.rules["tables.caption.position"].value == "above"


def test_template_extraction_is_deterministic(tmp_path: Path) -> None:
    ir = _ir(build_template_docx(tmp_path / "template.docx"))
    first = analyze_template(ir, source_file="template.docx")
    second = analyze_template(ir, source_file="template.docx")

    assert first.checksum == second.checksum
    assert [(rule.path, rule.value, rule.status) for rule in first.rules.values()] == [
        (rule.path, rule.value, rule.status) for rule in second.rules.values()
    ]


def test_ambiguous_caption_position_is_needs_review(tmp_path: Path) -> None:
    # 这个样例只有图表题注、没有表题注 → 表题注位置无法判定
    ir = _ir(build_thesis_docx(tmp_path / "thesis.docx"))
    pack = analyze_template(ir, source_file="thesis.docx")

    table_position = pack.rules["tables.caption.position"]
    assert table_position.status is RuleStatus.needs_review
    assert table_position.value is None


# -------------------------------------------------------------------- 合并


def _pack(name: str, rules: dict[str, object], version: int = 1) -> RulePack:
    return RulePack(
        pack_id=name,
        version=version,
        status=PackStatus.confirmed,
        rules={
            path: Rule(
                path=path,
                value=value,
                source=RuleSource(kind=SourceKind.template, file=name, confidence=0.9),
                status=RuleStatus.confirmed,
            )
            for path, value in rules.items()
        },
    )


def test_later_layer_wins_and_keeps_conflict_evidence() -> None:
    school = _pack("school", {"page.margins.top_mm": 25.0, "styles.body.size_pt": 12.0})
    college = _pack("college", {"page.margins.top_mm": 30.0})

    merged, conflicts = merge_layers([school, college])

    assert merged["page.margins.top_mm"].value == 30.0
    assert merged["styles.body.size_pt"].value == 12.0
    assert "page.margins.top_mm" in conflicts
    assert {rule.value for rule in conflicts["page.margins.top_mm"]} == {25.0, 30.0}
    assert "styles.body.size_pt" not in conflicts


def test_disabled_rule_is_not_enforced() -> None:
    pack = _pack("p", {"styles.body.size_pt": 12.0})
    disabled = replace(
        pack,
        rules={
            "styles.body.size_pt": replace(
                pack.rules["styles.body.size_pt"], status=RuleStatus.disabled
            )
        },
    )
    assert disabled.confirmed_rules() == {}


# ------------------------------------------------------------------ 版本比较


def test_diff_reports_added_removed_and_modified() -> None:
    old = _pack("p", {"page.size": "A4", "styles.body.size_pt": 12.0, "old.rule": 1}, version=1)
    new = _pack("p", {"page.size": "A4", "styles.body.size_pt": 10.5, "new.rule": 2}, version=2)

    diff = diff_packs(old, new)

    assert diff.added == ("new.rule",)
    assert diff.removed == ("old.rule",)
    assert [change.path for change in diff.modified] == ["styles.body.size_pt"]
    assert diff.modified[0].old_value == 12.0
    assert diff.modified[0].new_value == 10.5
    assert diff.is_empty is False


def test_diff_of_identical_packs_is_empty() -> None:
    pack = _pack("p", {"page.size": "A4"})
    assert diff_packs(pack, _pack("p", {"page.size": "A4"})).is_empty


# ------------------------------------------------------------------ 审计


def test_good_thesis_has_no_findings(tmp_path: Path) -> None:
    pack = _confirmed_pack(_ir(build_template_docx(tmp_path / "template.docx")))
    report = audit_document(_ir(build_good_thesis(tmp_path / "good.docx")), pack)

    assert report.findings == ()
    assert report.counts == {"P0": 0, "P1": 0, "P2": 0, "P3": 0}


def test_bad_thesis_fails_each_rule_category(tmp_path: Path) -> None:
    pack = _confirmed_pack(_ir(build_template_docx(tmp_path / "template.docx")))
    ir = _ir(build_bad_thesis(tmp_path / "bad.docx"))
    report = audit_document(ir, pack)

    categories = {finding.category for finding in report.findings}
    assert categories >= {"page", "font", "heading", "caption"}

    page_findings = [f for f in report.findings if f.category == "page"]
    assert {f.severity for f in page_findings} == {Severity.P1}
    assert any(f.rule_path == "page.margins.left_mm" and f.current == 20.0 for f in page_findings)

    font_findings = [f for f in report.findings if f.category == "font"]
    assert all(f.severity is Severity.P2 for f in font_findings)
    assert any(f.rule_path == "styles.body.size_pt" and f.current == 10.5 for f in font_findings)

    heading_findings = [f for f in report.findings if f.category == "heading"]
    assert any("跳级" in f.message for f in heading_findings)

    caption_findings = [f for f in report.findings if f.category == "caption"]
    assert any(f.current == "above" and f.expected == "below" for f in caption_findings)


def test_every_finding_points_back_to_a_node_or_section(tmp_path: Path) -> None:
    pack = _confirmed_pack(_ir(build_template_docx(tmp_path / "template.docx")))
    ir = _ir(build_bad_thesis(tmp_path / "bad.docx"))
    report = audit_document(ir, pack)

    for finding in report.findings:
        assert finding.locator.startswith(("docx:", "pdf:"))
        if finding.node_id is not None:
            assert ir.by_id(finding.node_id) is not None
        assert finding.evidence and finding.evidence[0]


def test_audit_is_deterministic(tmp_path: Path) -> None:
    pack = _confirmed_pack(_ir(build_template_docx(tmp_path / "template.docx")))
    ir = _ir(build_bad_thesis(tmp_path / "bad.docx"))

    first = audit_document(ir, pack)
    second = audit_document(ir, pack)

    assert first.checksum == second.checksum
    assert [finding.id for finding in first.findings] == [finding.id for finding in second.findings]
    assert first.to_dict() == second.to_dict()


def test_only_confirmed_rules_are_enforced(tmp_path: Path) -> None:
    ir = _ir(build_template_docx(tmp_path / "template.docx"))
    draft = analyze_template(ir, source_file="template.docx")  # 全部 inferred

    assert audit_document(_ir(build_bad_thesis(tmp_path / "bad.docx")), draft).findings == ()


def test_audit_tool_refuses_draft_pack(tmp_path: Path) -> None:
    template_ir = _ir(build_template_docx(tmp_path / "template.docx"))
    thesis_ir = _ir(build_good_thesis(tmp_path / "good.docx"))
    draft = analyze_template(template_ir, source_file="template.docx")

    registry = build_tool_registry()
    result = registry.invoke(
        AUDIT_TOOL,
        {"ir": thesis_ir.to_dict(), "rule_pack": draft.to_dict()},
    )

    assert result.status.value == "failed"
    assert result.error is not None
    assert result.error.code == "rule_pack_not_confirmed"


@pytest.mark.parametrize("field", ["schema_version"])
def test_ir_version_is_part_of_the_contract(tmp_path: Path, field: str) -> None:
    ir = _ir(build_template_docx(tmp_path / "template.docx"))
    payload = ir.to_dict()
    assert payload[field] == "document-ir/v2"
    assert payload["styles_detail"], "v2 必须带样式排版信息"
