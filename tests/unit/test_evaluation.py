"""评测器自身的行为：FP/FN、未编号对象、无样本时的 null。"""

from __future__ import annotations

from pathlib import Path

from document_ir.evaluation import ExpectedCandidate, ExpectedCitation, evaluate_case
from document_ir.relations import RelationsReport, SourceObject, build_relations
from docx_engine import parse_docx
from tests.fixtures.docx_files import build_complex_thesis


def _complex_report(tmp_path: Path) -> RelationsReport:
    path = build_complex_thesis(tmp_path / "complex.docx")
    ir = parse_docx(path, filename=path.name, sha256="a" * 64, size_bytes=path.stat().st_size)
    return build_relations(ir)


def test_missing_and_unexpected_candidates_are_counted_separately(tmp_path: Path) -> None:
    case = evaluate_case(
        _complex_report(tmp_path),
        document="complex",
        expected_objects=(
            ExpectedCandidate("figure", "1-1"),
            ExpectedCandidate("figure", "1-2"),  # 文档里不存在 → 召回缺口
        ),
    )
    figures = case.categories["figures"]

    assert figures.detected == 2
    assert figures.true_positives == 1
    assert figures.false_positives == 1  # 第二张重复的 1-1
    assert figures.false_negatives == 1
    assert figures.precision == 0.5
    assert figures.recall == 0.5
    assert figures.missing == ("figure:1-2",)
    assert figures.unexpected == ("figure:1-1",)


def test_citation_matching_is_per_kind(tmp_path: Path) -> None:
    case = evaluate_case(
        _complex_report(tmp_path),
        document="complex",
        expected_citations=(ExpectedCitation("table", "2-3"),),
    )
    citations = case.categories["citations"]

    assert citations.detected == 3
    assert citations.true_positives == 1
    assert citations.precision == 0.3333
    assert citations.recall == 1.0
    assert citations.unexpected == ("equation:1-4", "figure:1-1")


def test_unnumbered_objects_are_reported_but_not_scored_as_detections(tmp_path: Path) -> None:
    report = RelationsReport(
        objects=(SourceObject("equation", "eq-1", "docx:body/p[1]/equation[0]"),),
        captions=(),
        citations=(),
        reference_markers=(),
        reference_entries=(),
        issues=(),
        counts={},
        checksum="",
    )
    case = evaluate_case(
        report,
        document="synthetic",
        expected_objects=(ExpectedCandidate("equation", "1-1"),),
    )
    equations = case.categories["equations"]

    assert equations.detected == 0
    assert equations.unnumbered == 1
    assert equations.false_negatives == 1
    assert equations.precision is None
    assert equations.recall == 0.0


def test_no_samples_means_no_fabricated_score(tmp_path: Path) -> None:
    case = evaluate_case(_complex_report(tmp_path), document="complex")
    # 有检测、没有标注：precision 是 0（全是未命中），recall 无样本 → null。
    assert case.categories["tables"].precision == 0.0
    assert case.categories["tables"].recall is None
    assert case.categories["figures"].detected == 2

    empty = evaluate_case(
        RelationsReport(
            objects=(),
            captions=(),
            citations=(),
            reference_markers=(),
            reference_entries=(),
            issues=(),
            counts={},
            checksum="",
        ),
        document="empty",
    )
    for metrics in empty.categories.values():
        assert metrics.precision is None
        assert metrics.recall is None
