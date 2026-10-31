"""候选识别的分类评测：按类别统计 precision / recall。

0.5 验收要求"图、表、公式候选识别分别统计 precision/recall，不能用一个总分替代分类结果"。
这里把 :func:`document_ir.relations.build_relations` 的输出与**人工标注**的期望候选集比对，
每一类各自给出 TP/FP/FN、precision、recall 与缺失/多余清单；题注与正文引用也各占一类。

匹配键是 ``类别 + 编号``（如 ``figure:1-1``），不是单个总分：

- 编号是多值匹配（同一编号出现两次就要求两对），所以重复编号不会被吞掉；
- 没有编号的对象单列在 ``unnumbered``，不混进 precision/recall 的分子分母；
- 图片公式这类"识别到了对象但置信度不足"的情况由关系报告单独标记 ``needs_review``。

期望集必须来自人工标注（fixture 作者的构造意图），不能从检测结果反推，否则指标没有意义。
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal

from document_ir.relations import RelationsReport

CandidateKind = Literal["figure", "table", "equation"]
CATEGORIES = ("figures", "tables", "equations", "captions", "citations")
_KIND_OF_CATEGORY: dict[str, CandidateKind] = {
    "figures": "figure",
    "tables": "table",
    "equations": "equation",
}


@dataclass(frozen=True, slots=True)
class ExpectedCandidate:
    """期望被识别出的图/表/公式对象，``number`` 形如 ``1-2``。"""

    kind: CandidateKind
    number: str


@dataclass(frozen=True, slots=True)
class ExpectedCaption:
    """期望被识别出的题注（只记类别与编号）。"""

    kind: CandidateKind
    number: str


@dataclass(frozen=True, slots=True)
class ExpectedCitation:
    """期望被识别出的正文引用（只记类别与编号）。"""

    kind: CandidateKind
    number: str


@dataclass(frozen=True, slots=True)
class CategoryMetrics:
    category: str
    expected: int
    detected: int
    true_positives: int
    false_positives: int
    false_negatives: int
    unnumbered: int
    precision: float | None
    recall: float | None
    missing: tuple[str, ...]
    unexpected: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "category": self.category,
            "expected": self.expected,
            "detected": self.detected,
            "true_positives": self.true_positives,
            "false_positives": self.false_positives,
            "false_negatives": self.false_negatives,
            "unnumbered": self.unnumbered,
            "precision": self.precision,
            "recall": self.recall,
            "missing": list(self.missing),
            "unexpected": list(self.unexpected),
        }


@dataclass(frozen=True, slots=True)
class CaseEvaluation:
    document: str
    categories: dict[str, CategoryMetrics]

    def to_dict(self) -> dict[str, Any]:
        return {
            "document": self.document,
            "categories": {name: metrics.to_dict() for name, metrics in self.categories.items()},
        }


@dataclass(frozen=True, slots=True)
class EvaluationReport:
    """按类别分开的评测报告；刻意不提供单一 precision/recall 总分。"""

    cases: tuple[CaseEvaluation, ...]
    totals: dict[str, CategoryMetrics]
    checksum: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "cases": [item.to_dict() for item in self.cases],
            "totals": {name: metrics.to_dict() for name, metrics in self.totals.items()},
            "checksum": self.checksum,
        }


def _score(
    *,
    category: str,
    expected: Sequence[str],
    detected: Sequence[str],
    unnumbered: int = 0,
) -> CategoryMetrics:
    expected_counts = Counter(expected)
    detected_counts = Counter(detected)
    true_positives = sum((expected_counts & detected_counts).values())
    false_positives = len(detected) - true_positives
    false_negatives = len(expected) - true_positives
    precision = (
        round(true_positives / (true_positives + false_positives), 4)
        if true_positives + false_positives
        else None
    )
    recall = (
        round(true_positives / (true_positives + false_negatives), 4)
        if true_positives + false_negatives
        else None
    )
    return CategoryMetrics(
        category=category,
        expected=len(expected),
        detected=len(detected),
        true_positives=true_positives,
        false_positives=false_positives,
        false_negatives=false_negatives,
        unnumbered=unnumbered,
        precision=precision,
        recall=recall,
        missing=tuple(sorted((expected_counts - detected_counts).elements())),
        unexpected=tuple(sorted((detected_counts - expected_counts).elements())),
    )


def evaluate_case(
    report: RelationsReport,
    *,
    document: str,
    expected_objects: Sequence[ExpectedCandidate] = (),
    expected_captions: Sequence[ExpectedCaption] = (),
    expected_citations: Sequence[ExpectedCitation] = (),
) -> CaseEvaluation:
    categories: dict[str, CategoryMetrics] = {}
    for category in CATEGORIES:
        if category == "captions":
            detected = [f"{item.kind}:{item.number}" for item in report.captions]
            expected = [f"{item.kind}:{item.number}" for item in expected_captions]
            categories[category] = _score(category=category, expected=expected, detected=detected)
            continue
        if category == "citations":
            detected = [f"{item.kind}:{item.number}" for item in report.citations]
            expected = [f"{item.kind}:{item.number}" for item in expected_citations]
            categories[category] = _score(category=category, expected=expected, detected=detected)
            continue

        kind = _KIND_OF_CATEGORY[category]
        objects = [item for item in report.objects if item.kind == kind]
        detected = [f"{kind}:{item.number}" for item in objects if item.number]
        expected = [f"{item.kind}:{item.number}" for item in expected_objects if item.kind == kind]
        categories[category] = _score(
            category=category,
            expected=expected,
            detected=detected,
            unnumbered=sum(1 for item in objects if item.number is None),
        )
    return CaseEvaluation(document=document, categories=categories)


def evaluate_corpus(
    cases: Sequence[
        tuple[
            str,
            RelationsReport,
            Sequence[ExpectedCandidate],
            Sequence[ExpectedCaption],
            Sequence[ExpectedCitation],
        ]
    ],
) -> EvaluationReport:
    """对多份文档分别评测，再按类别做 micro 汇总（仍不产生单一总分）。"""
    evaluated = [
        evaluate_case(
            report,
            document=document,
            expected_objects=expected_objects,
            expected_captions=expected_captions,
            expected_citations=expected_citations,
        )
        for document, report, expected_objects, expected_captions, expected_citations in cases
    ]

    totals: dict[str, CategoryMetrics] = {}
    for category in CATEGORIES:
        expected = sum(item.categories[category].expected for item in evaluated)
        detected = sum(item.categories[category].detected for item in evaluated)
        true_positives = sum(item.categories[category].true_positives for item in evaluated)
        false_positives = sum(item.categories[category].false_positives for item in evaluated)
        false_negatives = sum(item.categories[category].false_negatives for item in evaluated)
        unnumbered = sum(item.categories[category].unnumbered for item in evaluated)
        precision = (
            round(true_positives / (true_positives + false_positives), 4)
            if true_positives + false_positives
            else None
        )
        recall = (
            round(true_positives / (true_positives + false_negatives), 4)
            if true_positives + false_negatives
            else None
        )
        totals[category] = CategoryMetrics(
            category=category,
            expected=expected,
            detected=detected,
            true_positives=true_positives,
            false_positives=false_positives,
            false_negatives=false_negatives,
            unnumbered=unnumbered,
            precision=precision,
            recall=recall,
            missing=tuple(
                sorted(key for item in evaluated for key in item.categories[category].missing)
            ),
            unexpected=tuple(
                sorted(key for item in evaluated for key in item.categories[category].unexpected)
            ),
        )

    payload = {
        "cases": [item.to_dict() for item in evaluated],
        "totals": {name: metrics.to_dict() for name, metrics in totals.items()},
    }
    checksum = hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, sort_keys=True).encode()
    ).hexdigest()
    return EvaluationReport(cases=tuple(evaluated), totals=totals, checksum=checksum)


__all__ = [
    "CATEGORIES",
    "CaseEvaluation",
    "CategoryMetrics",
    "EvaluationReport",
    "ExpectedCandidate",
    "ExpectedCaption",
    "ExpectedCitation",
    "evaluate_case",
    "evaluate_corpus",
]
