"""黄金论文评测集的 CI 核心断言：纯本地、6 篇全覆盖、严格门禁通过。"""

from __future__ import annotations

import importlib.util
import os
from pathlib import Path
from types import ModuleType
from typing import Any

from app.agent.layout_plan import build_layout_operations

_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "eval_golden_benchmark.py"


def _load_evaluator() -> ModuleType:
    spec = importlib.util.spec_from_file_location("eval_golden_benchmark", _SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_golden_benchmark_core_assertions(monkeypatch: Any) -> None:
    # run_benchmark 会清理 TSW_* 环境变量；先登记再执行，测试结束后自动恢复。
    for key in list(os.environ):
        if key.startswith("TSW_"):
            monkeypatch.setenv(key, os.environ[key])
    module = _load_evaluator()
    summary = module.run_benchmark()

    assert summary["benchmark"] == "golden-thesis-eval"
    assert summary["pure_local"] is True
    assert summary["strict_passed"] is True
    assert [item["name"] for item in summary["samples"]] == [
        "clean_standard",
        "engineering_complex",
        "humanities_refs",
        "toc_and_sections",
        "global_numbering_and_guards",
        "mixed_dirty_thesis",
    ]
    by_name = {item["name"]: item for item in summary["samples"]}
    clean = by_name["clean_standard"]
    assert clean["before_counts"]["P0"] + clean["before_counts"]["P1"] == 0
    assert clean["before_fixable"] == 0
    assert clean["after_findings"] == 0
    for sample in summary["samples"]:
        assert sample["ooxml_valid"] is True, sample
        assert sample["redline_valid"] is True, sample
        assert sample["errors"] == [], sample
        if sample["name"] != "clean_standard":
            assert sample["before_fixable"] > 0, sample
            assert sample["after_fixable"] < sample["before_fixable"], sample
    assert by_name["global_numbering_and_guards"]["guards_ok"] is True


def test_layout_plan_merges_page_number_format_and_start() -> None:
    locator = "docx:section[2]"
    findings = [
        {
            "rule_path": "page.footer.number_format",
            "locator": locator,
            "current": "lowerroman",
            "expected": "decimal",
            "fixable": True,
        },
        {
            "rule_path": "page.sections.body_page_number_start",
            "locator": locator,
            "current": 2,
            "expected": 1,
            "fixable": True,
        },
    ]
    ops, skipped = build_layout_operations(findings, set())
    assert skipped == []
    assert len(ops) == 1
    assert ops[0]["op"] == "set_page_number_format"
    assert ops[0]["new_value"] == {"format": "decimal", "start": 1}
