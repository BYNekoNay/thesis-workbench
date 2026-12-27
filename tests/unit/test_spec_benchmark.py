"""规范抽取评测集的 CI 核心断言：5 份风格样本全覆盖、召回达标、非法路径为零。"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType
from typing import Any

from rule_engine.spec_extractor import _extract_space_pt

_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "eval_spec_benchmark.py"


def _load_evaluator() -> ModuleType:
    spec = importlib.util.spec_from_file_location("eval_spec_benchmark", _SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_spec_benchmark_core_assertions() -> None:
    module = _load_evaluator()
    summary: dict[str, Any] = module.run_benchmark()

    assert summary["benchmark"] == "spec-extraction-eval"
    assert summary["pure_local"] is True
    assert summary["zero_llm"] is True
    assert summary["strict_min_recall"] == 0.85
    assert summary["strict_passed"] is True
    assert [item["name"] for item in summary["samples"]] == [
        "gb_engineering",
        "humanities",
        "colloquial_notice",
        "mixed_language",
        "table_docx",
    ]
    for sample in summary["samples"]:
        assert sample["expected_count"] > 0, sample
        assert sample["recall"] >= 0.85, sample
        assert sample["invalid_path_count"] == 0, sample
        assert sample["invalid_paths"] == [], sample
        assert sample["errors"] == [], sample
        assert sample["status"] == "pass", sample
    # 各类风格样本的期望条款数规模符合设计（防止样本被意外清空）
    by_name = {item["name"]: item for item in summary["samples"]}
    assert by_name["gb_engineering"]["expected_count"] == 65
    assert by_name["humanities"]["expected_count"] == 28
    assert by_name["table_docx"]["expected_count"] == 48


def test_extract_space_pt_parses_before_after_separately() -> None:
    clause = "一级标题：黑体三号，居中，段前12磅，段后6磅。"
    assert _extract_space_pt(clause, which="before") == 12.0
    assert _extract_space_pt(clause, which="after") == 6.0
    assert _extract_space_pt("段前、段后各6磅", which="before") == 6.0
    assert _extract_space_pt("段前、段后各6磅", which="after") == 6.0
    assert _extract_space_pt("正文首行缩进2字符", which="before") is None
