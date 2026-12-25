"""学校规则包：每条规则必须带原文引文，否则拒绝加载。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from rule_engine.models import PackStatus, RuleStatus, SourceKind
from rule_engine.school_packs import SchoolPackError, load_school_pack, school_pack_names


def _write(tmp_path: Path, name: str, rules: list[dict[str, object]], **extra: object) -> Path:
    root = tmp_path / "packs"
    root.mkdir(exist_ok=True)
    payload = {
        "school": "测试大学",
        "source_file": "测试大学论文规范.doc",
        "rules": rules,
        **extra,
    }
    path = root / f"{name}.json"
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return root


def test_school_pack_is_confirmed_and_quoted(tmp_path: Path) -> None:
    root = _write(
        tmp_path,
        "stub",
        [
            {
                "path": "page.margins.top_mm",
                "value": 25.0,
                "page": 4,
                "quote": "上边距为 2.5 厘米",
            }
        ],
    )
    pack = load_school_pack("stub", data_dir=root)

    assert pack.status is PackStatus.confirmed
    assert pack.school == "测试大学"
    rule = pack.rules["page.margins.top_mm"]
    assert rule.status is RuleStatus.confirmed
    assert rule.source.kind is SourceKind.guideline_doc
    assert rule.source.quote == "上边距为 2.5 厘米"
    assert rule.source.file == "测试大学论文规范.doc"


def test_panzhihua_pack_has_quote_for_every_rule() -> None:
    """真实学校规则包：每条都必须带原文引文；软要求可以是 needs_review。"""
    pack = load_school_pack("panzhihua_thesis")

    assert pack.status is PackStatus.confirmed
    assert pack.school == "攀枝花学院"
    assert "styles.body.size_pt" in pack.rules
    for rule in pack.rules.values():
        assert rule.status in {RuleStatus.confirmed, RuleStatus.needs_review}
        assert rule.source.quote
        assert rule.source.file
        if rule.status is RuleStatus.needs_review:
            assert rule.value is None or rule.path in {
                "tables.style.three_line",
                "references.entry.type_markers",
                "structure.required_front_matter",
            }


def test_rule_without_quote_is_rejected(tmp_path: Path) -> None:
    root = _write(tmp_path, "bad", [{"path": "styles.body.size_pt", "value": 12}])

    with pytest.raises(SchoolPackError) as excinfo:
        load_school_pack("bad", data_dir=root)
    assert "原文引文" in str(excinfo.value)


def test_unknown_pack_and_empty_pack(tmp_path: Path) -> None:
    root = _write(tmp_path, "empty", [])

    with pytest.raises(SchoolPackError):
        load_school_pack("missing", data_dir=root)
    with pytest.raises(SchoolPackError):
        load_school_pack("empty", data_dir=root)

    assert school_pack_names(root) == ["empty"]
