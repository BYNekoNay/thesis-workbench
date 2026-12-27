"""学校规则包：每条规则必须带原文引文，否则拒绝加载。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from rule_engine.coverage import SUPPORTED_RULE_PATHS, coverage_report
from rule_engine.models import PackStatus, RuleStatus, SourceKind
from rule_engine.school_packs import (
    SchoolPackError,
    load_school_pack,
    school_pack_catalog,
    school_pack_metadata,
    school_pack_names,
)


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


def test_builtin_seed_packs_cover_five_sources() -> None:
    """内置种子库：国标本科/硕士、工科/人文通用、校级规范共 5 套。"""
    names = set(school_pack_names())
    assert {
        "gb_t_7713_1_undergrad",
        "gb_t_7713_1_master",
        "engineering_thesis_general",
        "humanities_thesis_general",
        "panzhihua_thesis",
    } <= names

    catalog = school_pack_catalog()
    by_id = {item["id"]: item for item in catalog}
    assert {
        "gb_t_7713_1_undergrad",
        "gb_t_7713_1_master",
        "engineering_thesis_general",
        "humanities_thesis_general",
        "panzhihua_thesis",
    } <= set(by_id)
    assert by_id["gb_t_7713_1_undergrad"]["category"] == "national"
    assert by_id["gb_t_7713_1_master"]["category"] == "national"
    assert by_id["engineering_thesis_general"]["category"] == "discipline"
    assert by_id["humanities_thesis_general"]["category"] == "discipline"
    assert by_id["panzhihua_thesis"]["category"] == "school"

    # 排序：国标 → 学科通用 → 校级规范
    categories = [str(item["category"]) for item in catalog]
    order: dict[str, int] = {"national": 0, "discipline": 1, "school": 2}
    assert categories == sorted(categories, key=lambda category: order.get(category, 9))

    for pack_id in by_id:
        meta = school_pack_metadata(pack_id)
        assert set(meta) >= {"id", "name", "description", "category", "rule_count"}
        assert meta["id"] == pack_id
        assert meta["rule_count"] > 0
        assert meta["description"]


def test_all_builtin_seed_packs_only_use_supported_rule_paths() -> None:
    """红线：任何内置规则包不得出现审计引擎未实现的空壳规则路径。"""
    for name in school_pack_names():
        pack = load_school_pack(name)
        assert pack.status is PackStatus.confirmed
        unsupported = sorted(
            rule.path for rule in pack.rules.values() if rule.path not in SUPPORTED_RULE_PATHS
        )
        assert unsupported == [], f"{name} 含未被检查器覆盖的规则路径：{unsupported}"
        confirmed_count = 0
        for rule in pack.rules.values():
            assert rule.status in {RuleStatus.confirmed, RuleStatus.needs_review}
            assert rule.source.quote
            assert rule.source.file
            if rule.status is RuleStatus.confirmed:
                confirmed_count += 1
        report = coverage_report(pack)
        assert report["confirmed_count"] == confirmed_count > 0
        assert report["unchecked_confirmed_rules"] == []
        assert report["unchecked_count"] == 0
        assert report["coverage_ratio"] == 1.0


def test_builtin_seed_packs_have_distinct_content() -> None:
    paths_by_pack = {name: set(load_school_pack(name).rules) for name in school_pack_names()}
    assert paths_by_pack["gb_t_7713_1_undergrad"] != paths_by_pack["gb_t_7713_1_master"]
    assert "tables.style.three_line" in paths_by_pack["engineering_thesis_general"]
    assert "equations.caption.prefix" in paths_by_pack["engineering_thesis_general"]
    assert "headings.numbering" in paths_by_pack["humanities_thesis_general"]
    assert "references.entry.hanging_indent_pt" in paths_by_pack["humanities_thesis_general"]
