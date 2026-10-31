"""0.5 分类评测：图 / 表 / 公式 / 引用分别统计 precision 与 recall。"""

from __future__ import annotations

from pathlib import Path

from document_ir.evaluation import CATEGORIES, EvaluationReport, evaluate_corpus
from document_ir.relations import build_relations
from docx_engine import parse_docx
from tests.fixtures.relations_corpus import CASES


def _evaluate(tmp_path: Path) -> EvaluationReport:
    cases = []
    for case in CASES:
        path = case.build(tmp_path / f"{case.name}.docx")
        ir = parse_docx(
            path,
            filename=path.name,
            sha256="a" * 64,
            size_bytes=path.stat().st_size,
        )
        cases.append(
            (
                case.name,
                build_relations(ir),
                case.expected_objects,
                case.expected_captions,
                case.expected_citations,
            )
        )
    return evaluate_corpus(cases)


def test_each_category_has_its_own_precision_and_recall(tmp_path: Path) -> None:
    body = _evaluate(tmp_path).to_dict()

    assert tuple(body["totals"]) == CATEGORIES
    assert "precision" not in body, "不允许用单一总分替代分类结果"
    assert "recall" not in body

    expected_totals = {
        "figures": 5,
        "tables": 3,
        "equations": 3,
        "captions": 11,
        "citations": 4,
    }
    for category, expected in expected_totals.items():
        metrics = body["totals"][category]
        assert metrics["expected"] == expected
        assert metrics["true_positives"] == expected
        assert metrics["false_positives"] == 0
        assert metrics["false_negatives"] == 0
        assert metrics["precision"] == 1.0
        assert metrics["recall"] == 1.0
        assert metrics["missing"] == []
        assert metrics["unexpected"] == []


def test_floating_figure_is_detected(tmp_path: Path) -> None:
    body = _evaluate(tmp_path).to_dict()
    floating = next(item for item in body["cases"] if item["document"] == "floating_figure")

    assert floating["categories"]["figures"]["true_positives"] == 1
    assert floating["categories"]["citations"]["true_positives"] == 1


def test_image_formula_is_a_reviewable_equation_not_a_figure(tmp_path: Path) -> None:
    report = _evaluate(tmp_path)
    image_case = next(item for item in report.cases if item.document == "image_equation")

    equations = image_case.categories["equations"]
    figures = image_case.categories["figures"]
    assert equations.true_positives == 1
    assert equations.precision == 1.0 and equations.recall == 1.0
    assert figures.expected == 0 and figures.detected == 0
    # 没有可判定样本时指标为 null，而不是伪造 0 或 1。
    assert figures.precision is None and figures.recall is None


def test_report_is_reproducible(tmp_path: Path) -> None:
    first = _evaluate(tmp_path)
    second = _evaluate(tmp_path)

    assert first.checksum == second.checksum
    assert first.to_dict() == second.to_dict()
