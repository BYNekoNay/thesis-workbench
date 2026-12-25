"""规则覆盖率：已确认规则必须有检查器，软要求只登记不审计。"""

from __future__ import annotations

from rule_engine import coverage_report, rule_has_checker
from rule_engine.school_packs import load_school_pack


def test_panzhihua_pack_has_no_confirmed_rule_without_checker() -> None:
    pack = load_school_pack("panzhihua_thesis")
    report = coverage_report(pack)

    assert report["confirmed_count"] > 0
    assert report["unchecked_confirmed_rules"] == []
    assert report["unchecked_count"] == 0
    assert report["coverage_ratio"] == 1.0


def test_soft_rules_are_listed_but_not_counted_as_confirmed() -> None:
    pack = load_school_pack("panzhihua_thesis")
    report = coverage_report(pack)
    needs_review = {item["path"] for item in report["needs_review_rules"]}

    assert "tables.style.three_line" in needs_review
    assert "structure.required_front_matter" in needs_review
    assert "references.entry.type_markers" in needs_review
    assert all(item["path"] not in needs_review for item in report["confirmed_rules"])


def test_unknown_rule_is_reported_as_unchecked() -> None:
    assert rule_has_checker("page.margins.top_mm") is True
    assert rule_has_checker("styles.body.unknown_property") is False
