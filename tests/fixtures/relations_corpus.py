"""U-007 关系评测语料与人工标注。

标注只依据 fixture 的构造意图：每份文档里有几个图/表/公式、编号是什么、
正文引用了哪些对象。**不要**从 ``build_relations()`` 的输出反推标注，
否则 precision/recall 会永远等于 1，指标也就失去意义。

新增 fixture 时同步补标注；编号格式必须与题注一致（如 ``1-2``）。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from document_ir.evaluation import ExpectedCandidate, ExpectedCaption, ExpectedCitation
from tests.fixtures.docx_files import (
    build_complex_thesis,
    build_floating_figure_thesis,
    build_good_thesis,
    build_image_equation_thesis,
    build_template_docx,
)


@dataclass(frozen=True, slots=True)
class BenchmarkCase:
    name: str
    build: Callable[[Path], Path]
    expected_objects: tuple[ExpectedCandidate, ...] = ()
    expected_captions: tuple[ExpectedCaption, ...] = ()
    expected_citations: tuple[ExpectedCitation, ...] = ()


CASES = (
    BenchmarkCase(
        name="complex",
        build=build_complex_thesis,
        expected_objects=(
            ExpectedCandidate("figure", "1-1"),
            ExpectedCandidate("figure", "1-1"),  # 重复编号的两张图都要被识别
            ExpectedCandidate("table", "2-1"),
            ExpectedCandidate("equation", "1-1"),
            ExpectedCandidate("equation", "1-3"),
        ),
        expected_captions=(
            ExpectedCaption("figure", "1-1"),
            ExpectedCaption("figure", "1-1"),
            ExpectedCaption("table", "2-1"),
            ExpectedCaption("equation", "1-1"),
            ExpectedCaption("equation", "1-3"),
        ),
        expected_citations=(
            ExpectedCitation("figure", "1-1"),
            ExpectedCitation("table", "2-3"),  # 悬空引用，但"识别"本身应命中
            ExpectedCitation("equation", "1-4"),
        ),
    ),
    BenchmarkCase(
        name="good",
        build=build_good_thesis,
        expected_objects=(
            ExpectedCandidate("figure", "1-1"),
            ExpectedCandidate("table", "2-1"),
        ),
        expected_captions=(
            ExpectedCaption("figure", "1-1"),
            ExpectedCaption("table", "2-1"),
        ),
    ),
    BenchmarkCase(
        name="template",
        build=build_template_docx,
        expected_objects=(
            ExpectedCandidate("figure", "1-1"),
            ExpectedCandidate("table", "2-1"),
        ),
        expected_captions=(
            ExpectedCaption("figure", "1-1"),
            ExpectedCaption("table", "2-1"),
        ),
    ),
    BenchmarkCase(
        name="floating_figure",
        build=build_floating_figure_thesis,
        expected_objects=(ExpectedCandidate("figure", "3-1"),),
        expected_captions=(ExpectedCaption("figure", "3-1"),),
        expected_citations=(ExpectedCitation("figure", "3-1"),),
    ),
    BenchmarkCase(
        name="image_equation",
        build=build_image_equation_thesis,
        # 图片公式没有 OMML，只能靠"式"题注识别为公式候选并标记人工复核。
        expected_objects=(ExpectedCandidate("equation", "2-1"),),
        expected_captions=(ExpectedCaption("equation", "2-1"),),
    ),
)

__all__ = ["CASES", "BenchmarkCase"]
