"""规范抽取质量评测集（Spec Extraction Benchmark）：纯本地、零 LLM 依赖的 CI 门禁。

程序化构造 5 份风格迥异的模拟高校格式规范样本（国标理工条款、人文社科条款、
DOCX 表格化规范、口语化教务处通知、中英文混排规范），逐份执行确定性规范抽取
``extract_rules_from_text / extract_rules_from_file``，并对照标准期望规则集统计：

- 关键条款召回率（命中期望规则数 / 期望规则总数）；
- 精确率（命中期望规则数 / 实际抽取规则数）；
- 非法路径数（抽取结果中不在 ``checker SUPPORTED_RULES`` 内的路径数）。

用法::

    python scripts/eval_spec_benchmark.py            # 输出 5 份样本评测表
    python scripts/eval_spec_benchmark.py --json     # 输出结构化 JSON
    python scripts/eval_spec_benchmark.py --strict   # CI 门禁：召回率≥0.85 且非法路径==0
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "packages") not in sys.path:
    sys.path.insert(0, str(ROOT / "packages"))

from rule_engine.checkers import SUPPORTED_RULES  # noqa: E402
from rule_engine.spec_extractor import (  # noqa: E402
    extract_rules_from_file,
    extract_rules_from_text,
)

STRICT_MIN_RECALL = 0.85

# --------------------------------------------------------------------------- 5 份规范样本文本

GB_ENGINEERING_TEXT = """XX理工大学本科毕业设计（论文）格式规范
1 页面设置
1.1 论文一律采用A4纸打印。
1.2 页边距：上、下2.5cm，左、右3.0cm；页眉距边界1.5cm，页脚距边界1.75cm。
1.3 页码：封面不编页码，摘要和目录采用大写罗马数字，正文从第1页起用阿拉伯数字编号。
1.4 正文另起一页。
1.5 前置部分包括中文摘要、英文摘要和目录。
2 字体与字号
2.1 一级标题：黑体三号，居中，段前12磅，段后6磅。
2.2 二级标题：黑体四号，左对齐，加粗。
2.3 三级标题：黑体小四号，左对齐，加粗。
2.4 正文：宋体小四号，英文和数字使用Times New Roman，1.5倍行距，首行缩进2字符，两端对齐。
2.5 中文摘要：宋体小四号，1.5倍行距，300-500字。
2.6 关键词：宋体小四号，3-5个，以分号分隔。
2.7 英文摘要：Times New Roman 小四号。
2.8 参考文献：宋体五号，悬挂缩进2字符，末尾加句点。
3 图表与公式
3.1 表格一律采用三线表，表格居中，跨页时重复表头。
3.2 表题置于表格上方，表题：宋体五号，加粗，居中。
3.3 图题置于图下方，图题：宋体五号，居中。
3.4 插图居中，插图宽度不超过版心。
3.5 公式按章编号，编号用圆括号。
"""

HUMANITIES_TEXT = (
    "××大学人文社会科学学院毕业论文格式要求\n"
    "一、总体要求\n"
    "（一）学位论文用纸统一为A4幅面，页边距设置上、下各2.54厘米，左、右各3.17厘米。\n"
    "（二）论文前置部分应包含中文摘要、ABSTRACT、目录。\n"
    "（三）各级标题编号采用阿拉伯数字多级编号，标题最多不超过三级。\n"
    "二、文字规范\n"
    "（四）论文正文统一使用宋体小四号字，行距固定值20磅，首行缩进2字符，两端对齐，"
    "英文字符采用Times New Roman。\n"
    "（五）中文摘要用宋体小四号，摘要字数不少于300字；关键词为3至5个，关键词之间用分号隔开。\n"
    "（六）英文摘要使用Times New Roman字体，字号小四号。\n"
    "（七）参考文献著录采用宋体五号字，悬挂缩进2字符，按引用顺序编码，每条末尾使用英文句点。\n"
)

COLLOQUIAL_NOTICE_TEXT = """关于做好2026届本科毕业论文格式规范工作的通知
各位同学：
现将毕业论文格式要求通知如下，请大家务必照做。
一、纸张和页边距：论文一律用A4纸打印，上下边距各2.5厘米，左右边距各3.0厘米。
二、正文：正文请用宋体小四号字，英文用Times New Roman，行距1.5倍，每段首行缩进2字符。
三、标题：一级标题用黑体三号，居中，加粗；二级标题用黑体四号，左对齐，加粗；三级标题用黑体小四号，左对齐，加粗。
四、摘要和关键词：中文摘要用宋体小四号，字数300-500字；关键词3-5个，用分号隔开。
五、参考文献：参考文献用宋体五号字，悬挂缩进2字符。
六、图表：表格用三线表，表格居中；表题放表格上方，宋体五号，居中；图题放图下方，宋体五号，居中；插图居中。
"""

MIXED_LANGUAGE_TEXT = """School of Computer Science — Thesis Formatting Specification (2026)
1. Paper & Margins
论文一律采用A4纸打印，页边距：上、下2.5cm，左、右3.0cm。
2. Body Text
正文：中文使用宋体小四号，英文与数字使用 Times New Roman，1.5倍行距，首行缩进2字符，两端对齐。
3. Abstract & Keywords
中文摘要：宋体小四号，300字左右。
英文摘要：Times New Roman 小四号。
Keywords: Times New Roman 小四号，3-5 keywords, separated by semicolon.
4. Headings
一级标题：黑体三号，居中，段前12磅，段后6磅。
二级标题：黑体四号，左对齐，加粗。
5. References
参考文献：Times New Roman 五号，悬挂缩进2字符，按引用顺序编码。
6. Tables & Figures
表格：三线表，表格居中；表题置于表格上方；图题置于图下方；插图居中。
"""

TABLE_DOCX_ROWS: tuple[tuple[str, str], ...] = (
    ("序号", "格式项目与要求"),
    ("1", "论文一律采用A4纸打印，页边距：上下边距各2.5cm，左右边距各3.0cm。"),
    ("2", "页眉距边界15mm，页脚距边界17.5mm。"),
    ("3", "正文使用宋体小四号，英文和数字使用Times New Roman，1.5倍行距，首行缩进2字符。"),
    ("4", "一级标题使用黑体三号，居中，加粗，段前12磅，段后6磅。"),
    ("5", "二级标题使用黑体四号，左对齐，加粗。"),
    ("6", "中文摘要使用宋体小四号，字数300-500字。"),
    ("7", "关键词3-5个，以分号分隔。"),
    ("8", "参考文献使用宋体五号，悬挂缩进2字符。"),
    ("9", "表格采用三线表，表格居中，跨页时重复表头。"),
    ("10", "表题置于表格上方，宋体五号，居中。"),
    ("11", "图题置于图下方，宋体五号，居中。"),
    ("12", "插图居中，宽度不超过版心。"),
)


def _build_table_docx(path: Path) -> Path:
    from docx import Document

    document = Document()
    document.add_heading("研究生学位论文格式规范（表格版）", level=1)
    table = document.add_table(rows=len(TABLE_DOCX_ROWS), cols=2)
    for row_index, (label, requirement) in enumerate(TABLE_DOCX_ROWS):
        table.cell(row_index, 0).text = label
        table.cell(row_index, 1).text = requirement
    document.save(str(path))
    return path


# --------------------------------------------------------------------------- 标准期望规则集

GB_ENGINEERING_EXPECTED: dict[str, Any] = {
    "abstract.en.font_en": "Times New Roman",
    "abstract.en.size_pt": 12.0,
    "abstract.zh.font_cn": "宋体",
    "abstract.zh.max_chars": 500,
    "abstract.zh.min_chars": 300,
    "abstract.zh.size_pt": 12.0,
    "equations.caption.prefix": "式",
    "figures.alignment": "center",
    "figures.caption.alignment": "center",
    "figures.caption.font_cn": "宋体",
    "figures.caption.position": "below",
    "figures.caption.prefix": "图",
    "figures.caption.size_pt": 10.5,
    "figures.fit_content_width": True,
    "keywords.zh.count_max": 5,
    "keywords.zh.count_min": 3,
    "keywords.zh.font_cn": "宋体",
    "keywords.zh.separator": "；",
    "keywords.zh.size_pt": 12.0,
    "page.footer.distance_mm": 17.5,
    "page.footer.number_format": {"front_matter": "upperroman", "body": "decimal"},
    "page.footer.page_number": {"cover": False, "front_matter": True, "body": True},
    "page.header.distance_mm": 15.0,
    "page.margins.bottom_mm": 25.0,
    "page.margins.left_mm": 30.0,
    "page.margins.right_mm": 30.0,
    "page.margins.top_mm": 25.0,
    "page.sections.body_page_number_start": 1,
    "page.sections.different_first_page": True,
    "page.sections.start_new_page": True,
    "page.size": "A4",
    "references.entry.end_punctuation": ".",
    "references.entry.first_line_indent_pt": 0.0,
    "references.entry.font_cn": "宋体",
    "references.entry.hanging_indent_pt": 21.0,
    "references.entry.size_pt": 10.5,
    "structure.required_front_matter": ["摘要", "ABSTRACT", "目录"],
    "styles.body.alignment": "justify",
    "styles.body.first_line_indent_pt": 24.0,
    "styles.body.font_cn": "宋体",
    "styles.body.font_en": "Times New Roman",
    "styles.body.line_spacing": 1.5,
    "styles.body.size_pt": 12.0,
    "styles.heading_1.alignment": "center",
    "styles.heading_1.font_cn": "黑体",
    "styles.heading_1.size_pt": 16.0,
    "styles.heading_1.space_after_pt": 6.0,
    "styles.heading_1.space_before_pt": 12.0,
    "styles.heading_2.alignment": "left",
    "styles.heading_2.bold": True,
    "styles.heading_2.font_cn": "黑体",
    "styles.heading_2.size_pt": 14.0,
    "styles.heading_3.alignment": "left",
    "styles.heading_3.bold": True,
    "styles.heading_3.font_cn": "黑体",
    "styles.heading_3.size_pt": 12.0,
    "tables.alignment": "center",
    "tables.caption.alignment": "center",
    "tables.caption.bold": True,
    "tables.caption.font_cn": "宋体",
    "tables.caption.position": "above",
    "tables.caption.prefix": "表",
    "tables.caption.size_pt": 10.5,
    "tables.header_repeat": True,
    "tables.style.three_line": True,
}

HUMANITIES_EXPECTED: dict[str, Any] = {
    "abstract.en.font_en": "Times New Roman",
    "abstract.en.size_pt": 12.0,
    "abstract.zh.font_cn": "宋体",
    "abstract.zh.min_chars": 300,
    "abstract.zh.size_pt": 12.0,
    "headings.max_level": 3,
    "headings.numbering": "arabic-multilevel",
    "keywords.zh.count_max": 5,
    "keywords.zh.count_min": 3,
    "keywords.zh.separator": "；",
    "page.margins.bottom_mm": 25.4,
    "page.margins.left_mm": 31.7,
    "page.margins.right_mm": 31.7,
    "page.margins.top_mm": 25.4,
    "page.size": "A4",
    "references.entry.end_punctuation": ".",
    "references.entry.first_line_indent_pt": 0.0,
    "references.entry.font_cn": "宋体",
    "references.entry.hanging_indent_pt": 21.0,
    "references.entry.sequence": "numeric",
    "references.entry.size_pt": 10.5,
    "structure.required_front_matter": ["摘要", "ABSTRACT", "目录"],
    "styles.body.alignment": "justify",
    "styles.body.first_line_indent_pt": 24.0,
    "styles.body.font_cn": "宋体",
    "styles.body.font_en": "Times New Roman",
    "styles.body.line_spacing_pt": 20.0,
    "styles.body.size_pt": 12.0,
}

COLLOQUIAL_NOTICE_EXPECTED: dict[str, Any] = {
    "figures.alignment": "center",
    "figures.caption.alignment": "center",
    "figures.caption.font_cn": "宋体",
    "figures.caption.position": "below",
    "figures.caption.prefix": "图",
    "figures.caption.size_pt": 10.5,
    "keywords.zh.count_max": 5,
    "keywords.zh.count_min": 3,
    "keywords.zh.font_cn": "宋体",
    "keywords.zh.separator": "；",
    "keywords.zh.size_pt": 12.0,
    "page.margins.bottom_mm": 25.0,
    "page.margins.left_mm": 30.0,
    "page.margins.right_mm": 30.0,
    "page.margins.top_mm": 25.0,
    "page.size": "A4",
    "references.entry.first_line_indent_pt": 0.0,
    "references.entry.font_cn": "宋体",
    "references.entry.hanging_indent_pt": 21.0,
    "references.entry.size_pt": 10.5,
    "styles.body.first_line_indent_pt": 24.0,
    "styles.body.font_cn": "宋体",
    "styles.body.font_en": "Times New Roman",
    "styles.body.line_spacing": 1.5,
    "styles.body.size_pt": 12.0,
    "styles.heading_1.alignment": "center",
    "styles.heading_1.bold": True,
    "styles.heading_1.font_cn": "黑体",
    "styles.heading_1.size_pt": 16.0,
    "styles.heading_2.alignment": "left",
    "styles.heading_2.bold": True,
    "styles.heading_2.font_cn": "黑体",
    "styles.heading_2.size_pt": 14.0,
    "styles.heading_3.alignment": "left",
    "styles.heading_3.bold": True,
    "styles.heading_3.font_cn": "黑体",
    "styles.heading_3.size_pt": 12.0,
    "tables.alignment": "center",
    "tables.caption.alignment": "center",
    "tables.caption.font_cn": "宋体",
    "tables.caption.position": "above",
    "tables.caption.prefix": "表",
    "tables.caption.size_pt": 10.5,
    "tables.style.three_line": True,
}

MIXED_LANGUAGE_EXPECTED: dict[str, Any] = {
    "abstract.en.font_en": "Times New Roman",
    "abstract.en.size_pt": 12.0,
    "abstract.zh.font_cn": "宋体",
    "abstract.zh.max_chars": 330,
    "abstract.zh.min_chars": 270,
    "abstract.zh.size_pt": 12.0,
    "figures.alignment": "center",
    "figures.caption.position": "below",
    "figures.caption.prefix": "图",
    "keywords.en.count_max": 5,
    "keywords.en.count_min": 3,
    "keywords.en.font_en": "Times New Roman",
    "keywords.en.separator": "; ",
    "keywords.en.size_pt": 12.0,
    "page.margins.bottom_mm": 25.0,
    "page.margins.left_mm": 30.0,
    "page.margins.right_mm": 30.0,
    "page.margins.top_mm": 25.0,
    "page.size": "A4",
    "references.entry.first_line_indent_pt": 0.0,
    "references.entry.font_en": "Times New Roman",
    "references.entry.hanging_indent_pt": 21.0,
    "references.entry.sequence": "numeric",
    "references.entry.size_pt": 10.5,
    "styles.body.alignment": "justify",
    "styles.body.first_line_indent_pt": 24.0,
    "styles.body.font_cn": "宋体",
    "styles.body.font_en": "Times New Roman",
    "styles.body.line_spacing": 1.5,
    "styles.body.size_pt": 12.0,
    "styles.heading_1.alignment": "center",
    "styles.heading_1.font_cn": "黑体",
    "styles.heading_1.size_pt": 16.0,
    "styles.heading_1.space_after_pt": 6.0,
    "styles.heading_1.space_before_pt": 12.0,
    "styles.heading_2.alignment": "left",
    "styles.heading_2.bold": True,
    "styles.heading_2.font_cn": "黑体",
    "styles.heading_2.size_pt": 14.0,
    "tables.alignment": "center",
    "tables.caption.position": "above",
    "tables.caption.prefix": "表",
    "tables.style.three_line": True,
}

TABLE_DOCX_EXPECTED: dict[str, Any] = {
    "abstract.zh.font_cn": "宋体",
    "abstract.zh.max_chars": 500,
    "abstract.zh.min_chars": 300,
    "abstract.zh.size_pt": 12.0,
    "figures.alignment": "center",
    "figures.caption.alignment": "center",
    "figures.caption.font_cn": "宋体",
    "figures.caption.position": "below",
    "figures.caption.prefix": "图",
    "figures.caption.size_pt": 10.5,
    "figures.fit_content_width": True,
    "keywords.zh.count_max": 5,
    "keywords.zh.count_min": 3,
    "keywords.zh.separator": "；",
    "page.footer.distance_mm": 17.5,
    "page.header.distance_mm": 15.0,
    "page.margins.bottom_mm": 25.0,
    "page.margins.left_mm": 30.0,
    "page.margins.right_mm": 30.0,
    "page.margins.top_mm": 25.0,
    "page.size": "A4",
    "references.entry.first_line_indent_pt": 0.0,
    "references.entry.font_cn": "宋体",
    "references.entry.hanging_indent_pt": 21.0,
    "references.entry.size_pt": 10.5,
    "styles.body.first_line_indent_pt": 24.0,
    "styles.body.font_cn": "宋体",
    "styles.body.font_en": "Times New Roman",
    "styles.body.line_spacing": 1.5,
    "styles.body.size_pt": 12.0,
    "styles.heading_1.alignment": "center",
    "styles.heading_1.bold": True,
    "styles.heading_1.font_cn": "黑体",
    "styles.heading_1.size_pt": 16.0,
    "styles.heading_1.space_after_pt": 6.0,
    "styles.heading_1.space_before_pt": 12.0,
    "styles.heading_2.alignment": "left",
    "styles.heading_2.bold": True,
    "styles.heading_2.font_cn": "黑体",
    "styles.heading_2.size_pt": 14.0,
    "tables.alignment": "center",
    "tables.caption.alignment": "center",
    "tables.caption.font_cn": "宋体",
    "tables.caption.position": "above",
    "tables.caption.prefix": "表",
    "tables.caption.size_pt": 10.5,
    "tables.header_repeat": True,
    "tables.style.three_line": True,
}


# --------------------------------------------------------------------------- 评测执行


def _values_match(actual: Any, expected: Any) -> bool:
    if isinstance(expected, bool) or isinstance(actual, bool):
        return actual is expected
    if isinstance(expected, (int, float)) and isinstance(actual, (int, float)):
        return abs(float(actual) - float(expected)) < 1e-6
    if isinstance(expected, list) and isinstance(actual, list):
        return len(expected) == len(actual) and all(
            _values_match(a, e) for a, e in zip(actual, expected, strict=True)
        )
    if isinstance(expected, dict) and isinstance(actual, dict):
        return set(expected) == set(actual) and all(
            _values_match(actual[key], value) for key, value in expected.items()
        )
    return bool(actual == expected)


def _evaluate(
    name: str,
    style: str,
    expected: dict[str, Any],
    extractor: Callable[[], Any],
) -> dict[str, Any]:
    errors: list[str] = []
    hits = 0
    missed: list[str] = []
    invalid_paths: list[str] = []
    unexpected: list[str] = []
    extracted_count = 0
    unresolved_count = 0
    try:
        result = extractor()
        rules = {path: rule.value for path, rule in result.pack.rules.items()}
        extracted_count = len(rules)
        unresolved_count = len(result.unresolved_clauses)
        for path, want in expected.items():
            if path in rules and _values_match(rules[path], want):
                hits += 1
            else:
                missed.append(path)
        unexpected = sorted(path for path in rules if path not in expected)
        invalid_paths = sorted(path for path in rules if path not in SUPPORTED_RULES)
    except Exception as exc:  # 任意异常都必须记为失败而不是崩溃退出
        errors.append(f"{type(exc).__name__}: {exc}")

    expected_count = len(expected)
    recall = round(hits / expected_count, 4) if expected_count else 0.0
    precision = round(hits / extracted_count, 4) if extracted_count else 0.0
    ok = (
        not errors
        and expected_count > 0
        and recall >= STRICT_MIN_RECALL
        and len(invalid_paths) == 0
    )
    return {
        "name": name,
        "style": style,
        "expected_count": expected_count,
        "hit_count": hits,
        "recall": recall,
        "extracted_count": extracted_count,
        "precision": precision,
        "invalid_paths": invalid_paths,
        "invalid_path_count": len(invalid_paths),
        "missed_paths": missed,
        "unexpected_paths": unexpected,
        "unresolved_count": unresolved_count,
        "status": "pass" if ok else "fail",
        "errors": errors,
    }


def _text_extractor(text: str, filename: str) -> Callable[[], Any]:
    def _run() -> Any:
        return extract_rules_from_text(
            text, filename=filename, school="评测大学", pack_id="spec-eval"
        )

    return _run


def _docx_extractor(path: Path) -> Callable[[], Any]:
    def _run() -> Any:
        return extract_rules_from_file(path, school="评测大学", pack_id="spec-eval")

    return _run


def run_benchmark() -> dict[str, Any]:
    started = time.perf_counter()
    text_samples: tuple[tuple[str, str, str, dict[str, Any]], ...] = (
        ("gb_engineering", "国标理工条款", GB_ENGINEERING_TEXT, GB_ENGINEERING_EXPECTED),
        ("humanities", "人文社科条款", HUMANITIES_TEXT, HUMANITIES_EXPECTED),
        (
            "colloquial_notice",
            "口语化教务处通知",
            COLLOQUIAL_NOTICE_TEXT,
            COLLOQUIAL_NOTICE_EXPECTED,
        ),
        ("mixed_language", "中英文混排规范", MIXED_LANGUAGE_TEXT, MIXED_LANGUAGE_EXPECTED),
    )
    results: list[dict[str, Any]] = []
    for name, style, text, expected in text_samples:
        results.append(
            _evaluate(
                name,
                style,
                expected,
                _text_extractor(text, f"{name}.txt"),
            )
        )
    with tempfile.TemporaryDirectory(prefix="tsw-spec-bench-") as tmp:
        docx_path = _build_table_docx(Path(tmp) / "table_spec.docx")
        results.append(
            _evaluate(
                "table_docx",
                "DOCX 表格化规范",
                TABLE_DOCX_EXPECTED,
                _docx_extractor(docx_path),
            )
        )
    elapsed_ms = int((time.perf_counter() - started) * 1000)
    strict_passed = len(results) == 5 and all(item["status"] == "pass" for item in results)
    return {
        "benchmark": "spec-extraction-eval",
        "version": 1,
        "pure_local": True,
        "zero_llm": True,
        "strict_min_recall": STRICT_MIN_RECALL,
        "elapsed_ms": elapsed_ms,
        "strict_passed": strict_passed,
        "samples": results,
    }


def _print_table(summary: dict[str, Any]) -> None:
    print(
        f"规范抽取质量评测集（{len(summary['samples'])} 份样本，耗时 {summary['elapsed_ms']} ms，"
        "纯本地零 LLM）"
    )
    header = (
        f"{'样本':<20} {'风格':<16} {'期望条款数':>10} {'命中数':>6} {'召回率':>8} "
        f"{'提取数':>6} {'精确率':>8} {'非法路径数':>10} {'状态':>6}"
    )
    print(header)
    print("-" * 96)
    for item in summary["samples"]:
        state = "PASS" if item["status"] == "pass" else "FAIL"
        print(
            f"{item['name']:<20} {item['style']:<16} {item['expected_count']:>10} "
            f"{item['hit_count']:>6} {item['recall'] * 100:>7.1f}% "
            f"{item['extracted_count']:>6} {item['precision'] * 100:>7.1f}% "
            f"{item['invalid_path_count']:>10} {state:>6}"
        )
        for path in item["missed_paths"]:
            print(f"    未命中：{path}")
        for path in item["invalid_paths"]:
            print(f"    非法路径：{path}")
        for error in item["errors"]:
            print(f"    - {error}")
    print(f"strict_passed={summary['strict_passed']}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="规范抽取质量评测集与 CI 质量门禁")
    parser.add_argument("--json", action="store_true", help="输出结构化 JSON")
    parser.add_argument(
        "--strict",
        action="store_true",
        help="严格模式：全样本召回率≥0.85、非法路径==0、无异常崩溃，否则退出码非 0",
    )
    args = parser.parse_args(argv)

    summary = run_benchmark()
    if args.json:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    else:
        _print_table(summary)
    if args.strict and not summary["strict_passed"]:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
