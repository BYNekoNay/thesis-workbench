"""学校格式规范文档 → 草稿规则包（确定性解析保底 + 可选 LLM 增强）。

设计边界：

- **纯本地零模型依赖可用**：常见高校规范条款由确定性正则解析，每条规则都带原文证据
  ``evidence`` 与置信度 ``confidence``；
- **绝不产出空壳规则**：只有 ``rule_engine.coverage`` 已支持规则路径才会进入草稿包；
- **可选 LLM 增强必须经 ``ModelGateway``**：外部 provider 受 ``allow_external`` 授权门禁
  约束，被拦截或失败时自动降级回确定性结果，不影响主流程。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from rule_engine.checkers import SUPPORTED_RULES
from rule_engine.models import (
    PackStatus,
    Rule,
    RulePack,
    RuleSource,
    RuleStatus,
    SourceKind,
)

# 中文字号 → 磅值
_CN_SIZES: dict[str, float] = {
    "初号": 42.0,
    "小初": 36.0,
    "一号": 26.0,
    "小一": 24.0,
    "二号": 22.0,
    "小二": 18.0,
    "三号": 16.0,
    "小三": 15.0,
    "四号": 14.0,
    "小四": 12.0,
    "五号": 10.5,
    "小五": 9.0,
    "六号": 7.5,
    "小六": 6.5,
}
_CN_SIZE_RE = re.compile("|".join(sorted(_CN_SIZES, key=len, reverse=True)))

_CN_FONTS = (
    "方正小标宋简体",
    "仿宋_GB2312",
    "楷体_GB2312",
    "华文中宋",
    "微软雅黑",
    "仿宋",
    "宋体",
    "黑体",
    "楷体",
    "幼圆",
)
_EN_FONT_RE = re.compile(
    r"(Times\s+New\s+Roman|新罗马体|Arial|Calibri|Cambria|Georgia)", re.IGNORECASE
)
_CLAUSE_SPLIT_RE = re.compile(r"[；;。\n]+")
_LABEL_SPLIT_RE = re.compile(
    r"[，,]\s*(?=(?:一级标题|二级标题|三级标题|1级标题|2级标题|3级标题|章标题|节标题|条标题|"
    r"正文|中文摘要|英文摘要|摘要|关键词|Keywords|参考文献|表题|图题|表格内容|表内文字|表格|插图))",
    re.IGNORECASE,
)
_FORMAT_HINT_RE = re.compile(
    r"字体|字号|行距|页边距|页眉|页脚|页码|摘要|关键词|标题|表格|表题|插图|图题|图注|"
    r"参考文献|对齐|缩进|三线表|编号|悬挂|纸张|A4|公式|字数|字符"
)

# 标题主要识别关键词：按级别
_HEADING_PATTERNS: tuple[tuple[int, re.Pattern[str]], ...] = (
    (1, re.compile(r"一级标题|1级标题|章标题|第一章标题|一级题序")),
    (2, re.compile(r"二级标题|2级标题|节标题")),
    (3, re.compile(r"三级标题|3级标题|条标题")),
)


class SpecExtractionError(ValueError):
    """规范文档无法读取或没有可抽取的格式条款。"""

    def __init__(self, message: str, *, code: str = "spec_extraction_failed") -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True, slots=True)
class SourceSegment:
    line: int
    page: int | None
    text: str


@dataclass(frozen=True, slots=True)
class ExtractionEvidence:
    path: str
    value: Any
    evidence: str
    confidence: float
    line: int | None = None
    page: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "value": self.value,
            "evidence": self.evidence,
            "confidence": self.confidence,
            "line": self.line,
            "page": self.page,
        }


@dataclass(frozen=True, slots=True)
class SpecExtractionResult:
    pack: RulePack
    evidence: tuple[ExtractionEvidence, ...]
    unresolved_clauses: tuple[str, ...]
    warnings: tuple[str, ...] = ()
    used_llm: bool = False

    @property
    def extracted_count(self) -> int:
        return len(self.pack.rules)

    def evidence_dicts(self) -> list[dict[str, Any]]:
        return [item.to_dict() for item in self.evidence]


# --------------------------------------------------------------------- 文件读取


def _iter_docx_paragraphs(document: Any) -> list[str]:
    from docx.oxml.ns import qn

    texts: list[str] = []
    for paragraph in document.element.body.iter(qn("w:p")):
        chunks: list[str] = []
        for node in paragraph.iter(qn("w:t")):
            if node.text:
                chunks.append(node.text)
        text = "".join(chunks).strip()
        if text:
            texts.append(text)
    return texts


def load_spec_document(
    path: Path, *, filename: str | None = None
) -> tuple[list[SourceSegment], str]:
    """读取规范文档（.txt / .docx / .pdf）为带行号/页码的文本片段。"""
    path = Path(path)
    suffix = (Path(filename).suffix if filename else path.suffix).lower()
    segments: list[SourceSegment] = []
    line_no = 0
    if suffix == ".docx":
        try:
            from docx import Document
        except ImportError as exc:  # pragma: no cover - 运行环境已安装 python-docx
            raise SpecExtractionError("缺少 python-docx，无法读取 .docx 规范文档") from exc
        try:
            document = Document(str(path))
        except Exception as exc:
            raise SpecExtractionError(f"无法打开 Word 规范文档：{exc}") from exc
        for text in _iter_docx_paragraphs(document):
            line_no += 1
            segments.append(SourceSegment(line=line_no, page=None, text=text))
    elif suffix == ".pdf":
        try:
            import pymupdf as fitz  # type: ignore[import-not-found]
        except ImportError:  # pragma: no cover - 兼容旧版 PyMuPDF
            try:
                import fitz  # type: ignore[import-not-found,no-redef]
            except ImportError as exc:
                raise SpecExtractionError(
                    "当前环境未安装 PDF 解析库，无法读取 PDF 规范文档"
                ) from exc
        try:
            pdf: Any = fitz.open(str(path))
        except Exception as exc:
            raise SpecExtractionError(f"无法打开 PDF 规范文档：{exc}") from exc
        try:
            for page_index, page in enumerate(pdf, start=1):
                text = page.get_text("text") or ""
                for raw_line in text.splitlines():
                    cleaned = raw_line.strip()
                    if not cleaned:
                        continue
                    line_no += 1
                    segments.append(SourceSegment(line=line_no, page=page_index, text=cleaned))
        finally:
            pdf.close()
    elif suffix in {".txt", ".md", ""}:
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            text = path.read_text(encoding="gb18030", errors="ignore")
        except OSError as exc:
            raise SpecExtractionError(f"无法读取规范文本：{exc}") from exc
        for raw_line in text.splitlines():
            cleaned = raw_line.strip()
            if not cleaned:
                continue
            line_no += 1
            segments.append(SourceSegment(line=line_no, page=None, text=cleaned))
    else:
        raise SpecExtractionError(f"不支持的规范文档格式 {suffix!r}，请上传 .docx / .pdf / .txt")
    full_text = "\n".join(segment.text for segment in segments)
    return segments, full_text


# --------------------------------------------------------------------- 文本解析工具


def _normalize_text(text: str) -> str:
    text = text.replace("\u3000", " ").replace("\xa0", " ")
    return re.sub(r"[ \t]+", " ", text).strip()


def _split_clauses(segments: list[SourceSegment]) -> list[tuple[str, SourceSegment]]:
    clauses: list[tuple[str, SourceSegment]] = []
    pending: tuple[str, SourceSegment] | None = None
    for segment in segments:
        text = _normalize_text(segment.text)
        if not text:
            continue
        for piece in _CLAUSE_SPLIT_RE.split(text):
            piece = _normalize_text(piece)
            if not piece:
                continue
            if pending is not None:
                prev_text, prev_segment = pending
                piece = f"{prev_text} {piece}"
                segment_ref = prev_segment
                pending = None
            elif piece.endswith(("：", ":")) and len(piece) <= 24:
                # 标题行与下一行格式描述合并：「一级标题：」+「三号黑体，居中」
                pending = (piece, segment)
                continue
            else:
                segment_ref = segment
            for sub in _LABEL_SPLIT_RE.split(piece):
                sub = _normalize_text(sub)
                if sub:
                    clauses.append((sub, segment_ref))
    if pending is not None:
        clauses.append(pending)
    return clauses


def _extract_size_pt(clause: str) -> float | None:
    named = _CN_SIZE_RE.search(clause)
    if named is not None:
        return _CN_SIZES[named.group(0)]
    for match in re.finditer(r"(\d+(?:\.\d+)?)\s*(?:号|pt|磅)", clause, re.IGNORECASE):
        start = max(0, match.start() - 6)
        prefix = clause[start : match.start()]
        suffix = clause[match.end() : match.end() + 4]
        if any(word in prefix for word in ("行距", "固定值", "固定", "段前", "段后", "页边距")):
            continue
        if "行距" in suffix and not clause[max(0, match.start() - 4) : match.start()].endswith(
            "字号"
        ):
            # “20磅行距”是行距不是字号；但“小四号宋体，20磅行距”已先命中中文字号
            continue
        value = float(match.group(1))
        if 5.0 <= value <= 72.0:
            return value
    return None


def _extract_font_cn(clause: str) -> str | None:
    for font in _CN_FONTS:
        if font in clause:
            return font
    return None


def _extract_font_en(clause: str) -> str | None:
    match = _EN_FONT_RE.search(clause)
    if match is None:
        return None
    raw = re.sub(r"\s+", " ", match.group(1)).strip()
    if raw == "新罗马体" or raw.lower() == "times new roman":
        return "Times New Roman"
    return raw


def _extract_bold(clause: str) -> bool | None:
    if re.search(r"(?:不|无需|不用|不加)\s*加粗", clause):
        return False
    if "加粗" in clause:
        return True
    return None


def _extract_alignment(clause: str) -> str | None:
    if "两端对齐" in clause:
        return "justify"
    if "居中" in clause:
        return "center"
    if "右对齐" in clause:
        return "right"
    if "左对齐" in clause:
        return "left"
    return None


def _extract_line_spacing_pt(clause: str) -> float | None:
    patterns = (
        r"(?:行距|固定值|固定行距|行距固定值|固定为)\s*(?:为|：|:)?\s*(\d+(?:\.\d+)?)\s*(?:磅|pt)",
        r"(\d+(?:\.\d+)?)\s*(?:磅|pt)\s*(?:固定)?行距",
        r"固定值\s*(\d+(?:\.\d+)?)\s*(?:磅|pt)",
        r"行距[^，,；;]{0,8}?(\d+(?:\.\d+)?)\s*(?:磅|pt)",
    )
    for pattern in patterns:
        match = re.search(pattern, clause, re.IGNORECASE)
        if match is not None:
            value = float(match.group(1))
            if 8.0 <= value <= 60.0:
                return value
    return None


def _extract_line_spacing_multiple(clause: str) -> float | None:
    match = re.search(r"(\d+(?:\.\d+)?)\s*倍(?:行距)?", clause)
    if match is None:
        return None
    value = float(match.group(1))
    if 1.0 <= value <= 3.5:
        return value
    return None


def _unit_to_pt(number: float, unit: str) -> float:
    unit = unit.lower()
    if unit in {"cm", "厘米"}:
        return round(number * 28.3465, 1)
    if unit in {"mm", "毫米"}:
        return round(number * 2.83465, 1)
    return round(number, 1)


def _extract_indent_pt(clause: str, *, kind: str) -> float | None:
    if kind == "first":
        if re.search(r"(?:取消|不设|无|不留)\s*首行缩进", clause):
            return 0.0
        patterns = (
            r"首行缩进\s*(?:为|：|:)?\s*(\d+(?:\.\d+)?)\s*(字符|字|cm|厘米|mm|毫米|pt|磅)",
            r"首行缩进\s*(\d+(?:\.\d+)?)\s*(?:个)?字符",
        )
    else:
        patterns = (
            r"悬挂缩进\s*(?:为|：|:)?\s*(\d+(?:\.\d+)?)\s*(字符|字|cm|厘米|mm|毫米|pt|磅)",
            r"悬挂\s*(\d+(?:\.\d+)?)\s*(?:个)?字符",
        )
    for pattern in patterns:
        match = re.search(pattern, clause, re.IGNORECASE)
        if match is None:
            continue
        value = float(match.group(1))
        unit = match.group(2) if match.lastindex and match.lastindex >= 2 else "字符"
        if unit in {"字符", "字"}:
            # 中文 1 字符按当前字号（未给出字号时按小四 12pt）折算
            size = _extract_size_pt(clause) or 12.0
            return round(value * size, 1)
        return _unit_to_pt(value, unit)
    return None


def _extract_space_pt(clause: str, *, which: str) -> float | None:
    # 仅在显式同时出现「段前…段后…」时才复用同一个值；
    # 像「段前12磅，段后6磅」这类分别给出的写法必须分别解析，避免段后被误读为段前值。
    both = re.search(
        r"段前\s*(?:[、,，]?\s*)?(?:和|与|及)?\s*段后(?:各|均|都|为)?\s*(\d+(?:\.\d+)?)\s*(?:磅|pt)",
        clause,
    )
    if both is not None and which in {"before", "after"}:
        return float(both.group(1))
    label = "段前" if which == "before" else "段后"
    match = re.search(
        rf"{label}\s*(?:为|：|:)?\s*(\d+(?:\.\d+)?)\s*(?:磅|pt)", clause, re.IGNORECASE
    )
    if match is not None:
        return float(match.group(1))
    return None


def _extract_margins(clause: str) -> dict[str, float]:
    """解析页边距，单位统一为 mm。"""
    margins: dict[str, float] = {}

    def _mm(raw: str, unit: str) -> float:
        value = float(raw)
        if unit in {"cm", "厘米"}:
            return round(value * 10.0, 1)
        return round(value, 1)

    unit_re = r"(cm|mm|厘米|毫米)"
    # 上下/左右 成对写法
    for match in re.finditer(
        rf"(上\s*[、,，和与]?\s*下|上下)\s*(?:页边距|边距|距)?\s*(?:各|均|为|：|:)?\s*"
        rf"(\d+(?:\.\d+)?)\s*{unit_re}",
        clause,
    ):
        value = _mm(match.group(2), match.group(3))
        margins.setdefault("top", value)
        margins.setdefault("bottom", value)
    for match in re.finditer(
        rf"(左\s*[、,，和与]?\s*右|左右)\s*(?:页边距|边距|距)?\s*(?:各|均|为|：|:)?\s*"
        rf"(\d+(?:\.\d+)?)\s*{unit_re}",
        clause,
    ):
        value = _mm(match.group(2), match.group(3))
        margins.setdefault("left", value)
        margins.setdefault("right", value)
    # 单边写法
    for side, label in (("top", "上"), ("bottom", "下"), ("left", "左"), ("right", "右")):
        match = re.search(
            rf"{label}(?:页)?(?:边距|距)?\s*(?:为|：|:)?\s*(\d+(?:\.\d+)?)\s*{unit_re}", clause
        )
        if match is not None:
            margins.setdefault(side, _mm(match.group(1), match.group(2)))
    # 统一写法：页边距（均）为 2.5cm
    uniform = re.search(
        rf"(?:页边距|边距)\s*(?:均|都|一般|统一)?\s*(?:为|设为|设置|：|:)?\s*"
        rf"(\d+(?:\.\d+)?)\s*{unit_re}",
        clause,
    )
    if uniform is not None and not margins:
        value = _mm(uniform.group(1), uniform.group(2))
        margins = {"top": value, "bottom": value, "left": value, "right": value}
    return margins


def _extract_distance_mm(clause: str, label: str) -> float | None:
    match = re.search(
        rf"{label}(?:距(?:离|边界)?|距离)?\s*(?:为|：|:)?\s*(\d+(?:\.\d+)?)\s*(cm|mm|厘米|毫米)",
        clause,
    )
    if match is None:
        return None
    value = float(match.group(1))
    return round(value * 10.0, 1) if match.group(2) in {"cm", "厘米"} else round(value, 1)


def _extract_keyword_count(clause: str) -> tuple[int, int] | None:
    match = re.search(r"(\d+)\s*[-~—–至到]\s*(\d+)\s*个?", clause)
    if match is None:
        match_single = re.search(r"(?:关键词|keywords)[^0-9]{0,8}(\d+)\s*个", clause, re.I)
        if match_single is None:
            return None
        count = int(match_single.group(1))
        return count, count
    low, high = int(match.group(1)), int(match.group(2))
    if 1 <= low <= high <= 20:
        return low, high
    return None


def _extract_keyword_separator(clause: str, *, english: bool) -> str | None:
    if re.search(r"分号|semicolon", clause, re.IGNORECASE):
        return "; " if english else "；"
    if re.search(r"逗号|comma", clause, re.IGNORECASE):
        return ", " if english else "，"
    if re.search(r"顿号|空格|space", clause, re.IGNORECASE):
        return " " if english else "、"
    return None


def _extract_abstract_zh_char_limits(clause: str) -> list[tuple[str, int, float]]:
    """抽取中文摘要字数要求；返回 (rule_path, limit, confidence) 列表。

    支持「300-500 字」「300 字左右」「不少于/至少 300 字」「不超过/最多 500 字」
    等常见写法；「左右」按 ±10% 折算上下限，保证取值确定、可复核。
    """
    if "英文摘要" in clause and "中文摘要" not in clause:
        return []
    if not re.search(r"\d{2,4}\s*字", clause):
        return []
    range_match = re.search(r"(\d{2,4})\s*[-~～—–至到]\s*(\d{2,4})\s*字", clause)
    if range_match is not None:
        low, high = int(range_match.group(1)), int(range_match.group(2))
        if 30 <= low <= high <= 5000:
            return [
                ("abstract.zh.min_chars", low, 0.92),
                ("abstract.zh.max_chars", high, 0.92),
            ]
    min_match = re.search(
        r"(?:不少于|不低于|至少|最低)\s*(\d{2,4})\s*字|(\d{2,4})\s*字\s*(?:及以上|以上)",
        clause,
    )
    if min_match is not None:
        raw = min_match.group(1) or min_match.group(2)
        value = int(raw)
        if 30 <= value <= 5000:
            return [("abstract.zh.min_chars", value, 0.9)]
    max_match = re.search(
        r"(?:不超过|不多于|最多|至多|最高)\s*(\d{2,4})\s*字|(\d{2,4})\s*字\s*(?:及以内|以内|以下)",
        clause,
    )
    if max_match is not None:
        raw = max_match.group(1) or max_match.group(2)
        value = int(raw)
        if 30 <= value <= 5000:
            return [("abstract.zh.max_chars", value, 0.9)]
    around_match = re.search(
        r"(?:约|大约|大概)?\s*(\d{2,4})\s*字\s*(?:左右|上下)|(?:约|大约|大概)\s*(\d{2,4})\s*字",
        clause,
    )
    if around_match is not None:
        raw = around_match.group(1) or around_match.group(2)
        center = int(raw)
        if 30 <= center <= 5000:
            tolerance = max(1, round(center * 0.1))
            return [
                ("abstract.zh.min_chars", center - tolerance, 0.82),
                ("abstract.zh.max_chars", center + tolerance, 0.82),
            ]
    return []


def _extract_caption_position(clause: str) -> str | None:
    if re.search(r"上方|上面|表上|图上|置于[^，,。；;]{0,4}上", clause):
        return "above"
    if re.search(r"下方|下面|表下|图下|置于[^，,。；;]{0,4}下", clause):
        return "below"
    return None


def _extract_heading_levels(clause: str) -> list[int]:
    return [level for level, pattern in _HEADING_PATTERNS if pattern.search(clause)]


def _infer_school(text: str, filename: str | None) -> str:
    match = re.search(r"([\u4e00-\u9fa5]{2,16}(?:大学|学院))", text)
    if match is not None:
        return match.group(1)
    if filename:
        stem = Path(filename).stem
        cleaned = re.sub(r"(格式|规范|要求|模板|论文).*$", "", stem).strip("_- ")
        if cleaned:
            return cleaned
    return "从规范文档抽取"


# --------------------------------------------------------------------- 确定性抽取


class _Builder:
    def __init__(self) -> None:
        self.rules: dict[str, Rule] = {}
        self.evidence: dict[str, ExtractionEvidence] = {}

    def add(
        self,
        path: str,
        value: Any,
        clause: str,
        segment: SourceSegment,
        *,
        filename: str | None,
        confidence: float = 0.9,
    ) -> bool:
        if path not in SUPPORTED_RULES:
            return False
        if path in {"page.footer.page_number", "page.footer.number_format"}:
            existing = self.rules.get(path)
            if (
                existing is not None
                and isinstance(existing.value, dict)
                and isinstance(value, dict)
            ):
                merged = {**existing.value, **value}
                if merged == existing.value:
                    return False
                quote = clause.strip()[:300]
                merged_evidence = self.evidence.get(path)
                previous_quote = (
                    merged_evidence.evidence
                    if merged_evidence is not None
                    else (existing.source.quote or "")
                )
                combined_quote = (
                    previous_quote
                    if not quote or quote in previous_quote
                    else f"{previous_quote}；{quote}"[:300]
                )
                self.rules[path] = Rule(
                    path=path,
                    value=merged,
                    source=RuleSource(
                        kind=SourceKind.guideline_doc,
                        file=filename,
                        page=merged_evidence.page if merged_evidence else segment.page,
                        quote=combined_quote,
                        confidence=round(max(confidence, existing.source.confidence), 2),
                    ),
                    status=RuleStatus.inferred,
                )
                if merged_evidence is not None:
                    self.evidence[path] = replace(
                        merged_evidence,
                        value=merged,
                        evidence=combined_quote,
                        confidence=round(max(confidence, merged_evidence.confidence), 2),
                    )
                return True
        if path in self.rules:
            existing = self.evidence.get(path)
            if existing is None or confidence <= existing.confidence:
                return False
        quote = clause.strip()[:300]
        if not quote:
            return False
        self.rules[path] = Rule(
            path=path,
            value=value,
            source=RuleSource(
                kind=SourceKind.guideline_doc,
                file=filename,
                page=segment.page,
                quote=quote,
                confidence=round(confidence, 2),
            ),
            status=RuleStatus.inferred,
        )
        self.evidence[path] = ExtractionEvidence(
            path=path,
            value=value,
            evidence=quote,
            confidence=round(confidence, 2),
            line=segment.line,
            page=segment.page,
        )
        return True


def _add_common_format(
    builder: _Builder,
    prefix: str,
    clause: str,
    segment: SourceSegment,
    *,
    filename: str | None,
    allow_en: bool = True,
    allow_bold: bool = True,
) -> int:
    """把一条规范片段中的通用字体/字号/行距/对齐等写入指定前缀。"""
    added = 0
    size = _extract_size_pt(clause)
    font_cn = _extract_font_cn(clause)
    font_en = _extract_font_en(clause)
    if font_cn:
        added += builder.add(f"{prefix}.font_cn", font_cn, clause, segment, filename=filename)
    if allow_en and font_en:
        added += builder.add(f"{prefix}.font_en", font_en, clause, segment, filename=filename)
    if size is not None:
        added += builder.add(f"{prefix}.size_pt", size, clause, segment, filename=filename)
    spacing_pt = _extract_line_spacing_pt(clause)
    if spacing_pt is not None:
        added += builder.add(
            f"{prefix}.line_spacing_pt", spacing_pt, clause, segment, filename=filename
        )
    if allow_bold:
        bold = _extract_bold(clause)
        if bold is not None:
            added += builder.add(f"{prefix}.bold", bold, clause, segment, filename=filename)
    alignment = _extract_alignment(clause)
    if alignment is not None:
        added += builder.add(f"{prefix}.alignment", alignment, clause, segment, filename=filename)
    before = _extract_space_pt(clause, which="before")
    after = _extract_space_pt(clause, which="after")
    if before is not None:
        added += builder.add(
            f"{prefix}.space_before_pt", before, clause, segment, filename=filename
        )
    if after is not None:
        added += builder.add(f"{prefix}.space_after_pt", after, clause, segment, filename=filename)
    if "与下段同页" in clause or "下段同页" in clause:
        added += builder.add(f"{prefix}.keep_with_next", True, clause, segment, filename=filename)
    return added


def _extract_global_clauses(
    builder: _Builder,
    clause: str,
    segment: SourceSegment,
    *,
    filename: str | None,
) -> int:
    added = 0
    upper = clause.upper()
    if re.search(r"(?<![A-Za-z0-9])A4(?![A-Za-z0-9])", upper) and re.search(
        r"纸|幅面|规格|大小|尺寸|打印", clause
    ):
        added += builder.add("page.size", "A4", clause, segment, filename=filename)
    margins = _extract_margins(clause)
    for side, value in margins.items():
        added += builder.add(f"page.margins.{side}_mm", value, clause, segment, filename=filename)
    header_distance = _extract_distance_mm(clause, "页眉")
    # “页眉距边界 15mm”/“页眉 1.5cm” 只在包含距离语义或独立数值时解析
    if (
        header_distance is not None
        and "页眉" in clause
        and re.search(r"页眉(?:距|距离|边界|为|：|:|[0-9])", clause)
    ):
        added += builder.add(
            "page.header.distance_mm", header_distance, clause, segment, filename=filename
        )
    footer_distance = _extract_distance_mm(clause, "页脚")
    if (
        footer_distance is not None
        and "页脚" in clause
        and re.search(r"页脚(?:距|距离|边界|为|：|:|[0-9])", clause)
    ):
        added += builder.add(
            "page.footer.distance_mm", footer_distance, clause, segment, filename=filename
        )
    header_text = re.search(
        r"页眉(?:统一)?(?:为|内容为|文字为|标注|：|:)\s*[“\"「『]([^”\"」』]{1,60})[”\"」』]",
        clause,
    )
    if header_text is not None:
        added += builder.add(
            "page.header.text", header_text.group(1).strip(), clause, segment, filename=filename
        )

    # 页码与分节：按片段分别判断角色/格式，再交给 _Builder 合并（逗号拆分后
    # “摘要目录采用罗马数字”“正文从第1页起用阿拉伯数字”未必再次出现“页码”二字）
    mentions_page_context = (
        "页码" in clause
        or "罗马数字" in clause
        or ("阿拉伯数字" in clause and ("正文" in clause or "页码" in clause))
        or ("正文" in clause and re.search(r"从\s*第?\s*\d+\s*页", clause) is not None)
    )
    if mentions_page_context:
        roles: dict[str, bool] = {}
        if "封面" in clause:
            if re.search(r"封面[^，,；;。]{0,10}(?:不编|不设|无|不排|不加)", clause):
                roles["cover"] = False
            elif re.search(r"封面[^，,；;。]{0,10}(?:编|有|排)", clause):
                roles["cover"] = True
        if ("摘要" in clause or "目录" in clause or "前置" in clause) and (
            "页码" in clause or "罗马" in clause
        ):
            roles["front_matter"] = True
        if "正文" in clause and ("页码" in clause or "阿拉伯" in clause or "从第" in clause):
            roles["body"] = True
        if roles:
            added += builder.add(
                "page.footer.page_number", roles, clause, segment, filename=filename
            )
    if ("页码" in clause or "罗马" in clause or "阿拉伯数字" in clause) and (
        "罗马" in clause or "阿拉伯" in clause
    ):
        fmt: dict[str, str] = {}
        if "罗马" in clause and (
            "摘要" in clause or "目录" in clause or "前置" in clause or "页码" in clause
        ):
            fmt["front_matter"] = "lowerroman" if "小写罗马" in clause else "upperroman"
        if "阿拉伯" in clause and ("正文" in clause or "页码" in clause):
            fmt["body"] = "decimal"
        if fmt:
            added += builder.add(
                "page.footer.number_format", fmt, clause, segment, filename=filename
            )
    start_match = re.search(r"正文[^。；;]{0,12}?从\s*第?\s*(\d+)\s*页\s*(?:起|开始)", clause)
    if start_match is not None:
        added += builder.add(
            "page.sections.body_page_number_start",
            int(start_match.group(1)),
            clause,
            segment,
            filename=filename,
        )
    if "正文" in clause and re.search(r"另起一页|新起一页|另页开始|重新起页", clause):
        added += builder.add(
            "page.sections.start_new_page", True, clause, segment, filename=filename
        )
    if "页码" in clause and re.search(r"封面[^，,；;。]{0,10}(?:不编|不设|无|不排|不加)", clause):
        added += builder.add(
            "page.sections.different_first_page", True, clause, segment, filename=filename
        )
    if "奇偶页" in clause and ("不同" in clause or "页眉" in clause):
        added += builder.add(
            "page.sections.even_odd_headers", True, clause, segment, filename=filename
        )
    first_start = re.search(r"页码[^。；;]{0,12}从\s*第?\s*(\d+)\s*页\s*(?:起|开始)", clause)
    if first_start is not None and "正文" not in clause:
        added += builder.add(
            "page.sections.page_number_start",
            int(first_start.group(1)),
            clause,
            segment,
            filename=filename,
        )
    return added


def _extract_structure_clause(
    builder: _Builder,
    clause: str,
    segment: SourceSegment,
    *,
    filename: str | None,
) -> int:
    added = 0
    lower = clause.lower()
    if ("前置" in clause or "论文" in clause or "毕业论文" in clause) and (
        "包括" in clause or "包含" in clause or "应有" in clause or "应由" in clause
    ):
        front: list[str] = []
        if (
            "中文摘要" in clause
            or "中英文摘要" in clause
            or ("摘要" in clause and "英文" not in clause and "abstract" not in lower)
        ):
            front.append("摘要")
        if "中英文摘要" in clause or "英文摘要" in clause or "abstract" in lower:
            front.append("ABSTRACT")
        if "目录" in clause:
            front.append("目录")
        if len(front) >= 2:
            added += builder.add(
                "structure.required_front_matter",
                list(dict.fromkeys(front)),
                clause,
                segment,
                filename=filename,
                confidence=0.82,
            )
    if "标题" in clause and (
        "最多" in clause or "不超过" in clause or "一般设" in clause or "一般不超过" in clause
    ):
        level_match = re.search(r"([一二三四五1-5])\s*级", clause)
        if level_match is not None:
            raw = level_match.group(1)
            cn_map = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5}
            level = int(raw) if raw.isdigit() else cn_map.get(raw)
            if level is not None and 1 <= level <= 5:
                added += builder.add(
                    "headings.max_level", level, clause, segment, filename=filename
                )
    if "标题" in clause and "编号" in clause:
        if re.search(r"阿拉伯数字|1\.1|1\.1\.1|分级编号|多级编号|按章编号", clause):
            added += builder.add(
                "headings.numbering",
                "arabic-multilevel",
                clause,
                segment,
                filename=filename,
            )
        elif re.search(r"中文层级|一、\s*（一）|一、.*1\.", clause):
            added += builder.add(
                "headings.numbering",
                "chinese-multilevel",
                clause,
                segment,
                filename=filename,
            )
    if "空白标题" in clause or ("标题" in clause and "不得为空" in clause):
        added += builder.add("headings.non_empty", True, clause, segment, filename=filename)
    return added


def _extract_table_figure_clause(
    builder: _Builder,
    clause: str,
    segment: SourceSegment,
    *,
    filename: str | None,
) -> int:
    added = 0
    if "三线表" in clause:
        added += builder.add("tables.style.three_line", True, clause, segment, filename=filename)
    if "跨页" in clause and ("重复表头" in clause or "表头重复" in clause):
        added += builder.add("tables.header_repeat", True, clause, segment, filename=filename)
    if (
        re.search(r"表格[^，,；;。]{0,8}(?:居中|左对齐|右对齐)", clause)
        and "表内" not in clause
        and "表题" not in clause
    ):
        align = _extract_alignment(clause)
        if align is not None:
            added += builder.add("tables.alignment", align, clause, segment, filename=filename)

    if (
        "表格内容" in clause
        or "表内文字" in clause
        or "表格内文字" in clause
        or "表内文字" in clause
    ):
        _add_common_format(
            builder, "tables.cell", clause, segment, filename=filename, allow_bold=True
        )
    if "表题" in clause or "表注" in clause or "表格标题" in clause:
        added += _add_common_format(
            builder, "tables.caption", clause, segment, filename=filename, allow_bold=True
        )
        position = _extract_caption_position(clause)
        if position is not None:
            added += builder.add(
                "tables.caption.position", position, clause, segment, filename=filename
            )
        if re.search(r"表\s*\d|表题|表\s*章号|按章编号", clause):
            added += builder.add("tables.caption.prefix", "表", clause, segment, filename=filename)
    if "图题" in clause or "图注" in clause or "插图标题" in clause:
        added += _add_common_format(
            builder, "figures.caption", clause, segment, filename=filename, allow_bold=True
        )
        position = _extract_caption_position(clause)
        if position is not None:
            added += builder.add(
                "figures.caption.position", position, clause, segment, filename=filename
            )
        if re.search(r"图\s*\d|图题|图\s*章号|按章编号", clause):
            added += builder.add("figures.caption.prefix", "图", clause, segment, filename=filename)
    if (
        ("插图" in clause or re.search(r"(?<!图)图(?:片)?", clause))
        and re.search(r"居中|左对齐|右对齐", clause)
        and "图题" not in clause
        and "图注" not in clause
    ):
        align = _extract_alignment(clause)
        if align is not None:
            added += builder.add("figures.alignment", align, clause, segment, filename=filename)
    if ("插图" in clause or "图片" in clause or "图" in clause) and re.search(
        r"不超过版心|不得超出版心|适应版心|不超过页面|宽度不超过", clause
    ):
        added += builder.add("figures.fit_content_width", True, clause, segment, filename=filename)
    if "公式" in clause and ("编号" in clause or "式（" in clause or "式(" in clause):
        added += builder.add(
            "equations.caption.prefix", "式", clause, segment, filename=filename, confidence=0.85
        )
    return added


def _extract_style_clauses(
    builder: _Builder,
    clause: str,
    segment: SourceSegment,
    *,
    filename: str | None,
) -> int:
    added = 0
    lower = clause.lower()
    is_keywords_en = "keywords" in lower or "英文关键词" in clause
    is_keywords_zh = ("关键词" in clause or "关键字" in clause) and not is_keywords_en
    is_abstract_en = ("英文摘要" in clause or "abstract" in lower) and not is_keywords_en
    is_abstract_zh = (
        "中文摘要" in clause or ("摘要" in clause and not is_abstract_en and not is_keywords_zh)
    ) and not is_keywords_en
    is_references = "参考文献" in clause
    is_body = "正文" in clause and not any(
        (is_keywords_en, is_keywords_zh, is_abstract_en, is_abstract_zh, is_references)
    )
    heading_levels = _extract_heading_levels(clause)

    if is_keywords_zh:
        added += _add_common_format(
            builder, "keywords.zh", clause, segment, filename=filename, allow_bold=False
        )
        counts = _extract_keyword_count(clause)
        if counts is not None:
            low, high = counts
            added += builder.add("keywords.zh.count_min", low, clause, segment, filename=filename)
            added += builder.add("keywords.zh.count_max", high, clause, segment, filename=filename)
        separator = _extract_keyword_separator(clause, english=False)
        if separator is not None:
            added += builder.add(
                "keywords.zh.separator", separator, clause, segment, filename=filename
            )
    if is_keywords_en:
        added += _add_common_format(
            builder,
            "keywords.en",
            clause,
            segment,
            filename=filename,
            allow_en=True,
            allow_bold=False,
        )
        counts = _extract_keyword_count(clause)
        if counts is not None:
            low, high = counts
            added += builder.add("keywords.en.count_min", low, clause, segment, filename=filename)
            added += builder.add("keywords.en.count_max", high, clause, segment, filename=filename)
        separator = _extract_keyword_separator(clause, english=True)
        if separator is not None:
            added += builder.add(
                "keywords.en.separator", separator, clause, segment, filename=filename
            )
    if is_abstract_zh and not is_keywords_zh:
        added += _add_common_format(
            builder,
            "abstract.zh",
            clause,
            segment,
            filename=filename,
            allow_en=False,
            allow_bold=False,
        )
        for path, limit, confidence in _extract_abstract_zh_char_limits(clause):
            added += builder.add(
                path, limit, clause, segment, filename=filename, confidence=confidence
            )
    if is_abstract_en and not is_keywords_en:
        added += _add_common_format(
            builder,
            "abstract.en",
            clause,
            segment,
            filename=filename,
            allow_en=True,
            allow_bold=False,
        )
    if is_references:
        added += _add_common_format(
            builder,
            "references.entry",
            clause,
            segment,
            filename=filename,
            allow_en=True,
            allow_bold=False,
        )
        hanging = _extract_indent_pt(clause, kind="hanging")
        if hanging is not None and hanging > 0:
            added += builder.add(
                "references.entry.hanging_indent_pt",
                hanging,
                clause,
                segment,
                filename=filename,
                confidence=0.88,
            )
            # 悬挂缩进意味着首行不缩进
            added += builder.add(
                "references.entry.first_line_indent_pt",
                0.0,
                clause,
                segment,
                filename=filename,
                confidence=0.85,
            )
        first_indent = _extract_indent_pt(clause, kind="first")
        if first_indent is not None:
            added += builder.add(
                "references.entry.first_line_indent_pt",
                first_indent,
                clause,
                segment,
                filename=filename,
            )
        if re.search(r"顺序编码|引用顺序|按正文.*顺序|\[1\]", clause):
            added += builder.add(
                "references.entry.sequence",
                "numeric",
                clause,
                segment,
                filename=filename,
                confidence=0.82,
            )
        if re.search(r"(?:末尾|结尾).{0,8}(?:英文)?(?:句点|句号|圆点)", clause):
            added += builder.add(
                "references.entry.end_punctuation", ".", clause, segment, filename=filename
            )
    if is_body:
        size = _extract_size_pt(clause)
        multiple = _extract_line_spacing_multiple(clause)
        added += _add_common_format(
            builder,
            "styles.body",
            clause,
            segment,
            filename=filename,
            allow_en=True,
            allow_bold=False,
        )
        if multiple is not None:
            added += builder.add(
                "styles.body.line_spacing", multiple, clause, segment, filename=filename
            )
        first_indent = _extract_indent_pt(clause, kind="first")
        if first_indent is not None and first_indent > 0:
            added += builder.add(
                "styles.body.first_line_indent_pt",
                first_indent,
                clause,
                segment,
                filename=filename,
                confidence=0.9 if size is not None else 0.85,
            )
        # abstract/正文等若出现“首行缩进”，同上
    for level in heading_levels:
        prefix = f"styles.heading_{level}"
        added += _add_common_format(
            builder, prefix, clause, segment, filename=filename, allow_en=True, allow_bold=True
        )
    return added


def extract_rules_from_text(
    text: str,
    *,
    filename: str | None = None,
    school: str | None = None,
    pack_id: str = "spec-extracted",
    version: int = 1,
    parent_version: int | None = None,
    created_at: str | None = None,
) -> SpecExtractionResult:
    """从规范纯文本确定性抽取草稿规则包（零模型依赖）。"""
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    if not normalized.strip():
        raise SpecExtractionError("规范文本为空，无法抽取规则", code="empty_spec_text")
    lines = [line.strip() for line in normalized.splitlines() if line.strip()]
    segments = [
        SourceSegment(line=index, page=None, text=line) for index, line in enumerate(lines, start=1)
    ]
    return _extract_from_segments(
        segments,
        normalized,
        filename=filename or "规范文本",
        school=school,
        pack_id=pack_id,
        version=version,
        parent_version=parent_version,
        created_at=created_at,
    )


def _extract_from_segments(
    segments: list[SourceSegment],
    full_text: str,
    *,
    filename: str | None,
    school: str | None,
    pack_id: str,
    version: int,
    parent_version: int | None,
    created_at: str | None,
) -> SpecExtractionResult:
    builder = _Builder()
    clauses = _split_clauses(segments)
    unresolved: list[str] = []

    for clause, segment in clauses:
        before = len(builder.rules)
        added = 0
        added += _extract_global_clauses(builder, clause, segment, filename=filename)
        added += _extract_structure_clause(builder, clause, segment, filename=filename)
        added += _extract_table_figure_clause(builder, clause, segment, filename=filename)
        added += _extract_style_clauses(builder, clause, segment, filename=filename)
        # 摘要字数条款写法超出确定性解析覆盖范围时，明确进入人工核对提示；
        # 常见写法已在 _extract_style_clauses 中抽成真实规则。
        if (
            ("摘要" in clause or "abstract" in clause.lower())
            and re.search(r"\d{2,4}\s*字", clause)
            and not _extract_abstract_zh_char_limits(clause)
        ):
            unresolved.append(f"摘要字数要求无法自动识别（请人工核对）：{clause[:160]}")
        # 明显是格式条款但当前确定性解析器未覆盖，明确提示
        if (
            added == 0
            and len(builder.rules) == before
            and _FORMAT_HINT_RE.search(clause)
            and len(clause) > 4
            and not re.search(
                r"^(?:第[一二三四五六七八九十]+章|[一二三四五六七八九十]+、|\d+\.\d+)", clause
            )
        ):
            unresolved.append(clause[:160])

    # 限制未识别条款提示数量，避免把整份长文档正文都倒给用户
    dedup_unresolved = tuple(dict.fromkeys(unresolved))[:20]
    rules_sorted = {path: builder.rules[path] for path in sorted(builder.rules)}
    evidence_sorted = tuple(
        builder.evidence[path] for path in sorted(builder.evidence) if path in rules_sorted
    )
    resolved_school = (school or "").strip() or _infer_school(full_text, filename)
    pack_kwargs: dict[str, Any] = {
        "pack_id": pack_id,
        "version": version,
        "status": PackStatus.draft,
        "rules": rules_sorted,
        "school": resolved_school,
        "document_type": "thesis",
        "parent_version": parent_version,
    }
    if created_at:
        pack_kwargs["created_at"] = created_at
    pack = RulePack(**pack_kwargs)
    warnings: list[str] = []
    if not rules_sorted:
        warnings.append(
            "未识别到可自动建规则的格式条款，请检查规范文本或尝试粘贴更完整的格式要求。"
        )
    return SpecExtractionResult(
        pack=pack,
        evidence=evidence_sorted,
        unresolved_clauses=dedup_unresolved,
        warnings=tuple(warnings),
    )


def extract_rules_from_file(
    path: Path,
    *,
    filename: str | None = None,
    school: str | None = None,
    pack_id: str = "spec-extracted",
    version: int = 1,
    parent_version: int | None = None,
    created_at: str | None = None,
) -> SpecExtractionResult:
    """从 .docx / .pdf / .txt 规范文档确定性抽取草稿规则包。"""
    segments, full_text = load_spec_document(path, filename=filename)
    if not segments:
        raise SpecExtractionError("规范文档中没有可读取的文本", code="empty_spec_document")
    return _extract_from_segments(
        segments,
        full_text,
        filename=filename or Path(path).name,
        school=school,
        pack_id=pack_id,
        version=version,
        parent_version=parent_version,
        created_at=created_at,
    )


# --------------------------------------------------------------------- 可选 LLM 增强


_LLM_RESPONSE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "rules": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "value": {},
                    "evidence": {"type": "string"},
                    "confidence": {"type": "number"},
                },
                "required": ["path", "value", "evidence"],
            },
        }
    },
    "required": ["rules"],
}

_BOOL_PATHS = {
    "styles.heading_1.bold",
    "styles.heading_2.bold",
    "styles.heading_3.bold",
    "styles.heading_1.keep_with_next",
    "styles.heading_2.keep_with_next",
    "styles.heading_3.keep_with_next",
    "tables.style.three_line",
    "tables.header_repeat",
    "figures.fit_content_width",
    "headings.non_empty",
    "page.sections.start_new_page",
    "page.sections.different_first_page",
    "page.sections.even_odd_headers",
}
_NUMERIC_SUFFIXES = (
    "_pt",
    "_mm",
    "_min",
    "_max",
    "line_spacing",
    "max_level",
    "page_number_start",
    "body_page_number_start",
    "page_number_start",
    "size_pt",
)
_DICT_PATHS = {"page.footer.page_number", "page.footer.number_format"}
_LIST_PATHS = {
    "structure.required_front_matter",
    "structure.required_sections",
    "structure.section_order",
    "references.entry.type_markers",
    "references.entry.required_fields",
}


def _sanitize_llm_value(path: str, value: Any) -> tuple[bool, Any]:
    if path in _BOOL_PATHS:
        return (isinstance(value, bool), value)
    if path in _DICT_PATHS:
        if not isinstance(value, dict):
            return False, None
        if path == "page.footer.page_number":
            clean = {
                k: v
                for k, v in value.items()
                if k in {"cover", "front_matter", "body"} and isinstance(v, bool)
            }
            return (bool(clean), clean)
        clean_fmt = {
            k: v
            for k, v in value.items()
            if k in {"cover", "front_matter", "body"}
            and v in {"decimal", "upperroman", "lowerroman"}
        }
        return (bool(clean_fmt), clean_fmt)
    if path in _LIST_PATHS:
        if isinstance(value, list) and all(
            isinstance(item, str) and item.strip() for item in value
        ):
            return True, [item.strip() for item in value]
        return False, None
    if path.endswith(_NUMERIC_SUFFIXES):
        if isinstance(value, bool):
            return False, None
        try:
            number = float(value)
        except (TypeError, ValueError):
            return False, None
        if path in {
            "keywords.zh.count_min",
            "keywords.zh.count_max",
            "keywords.en.count_min",
            "keywords.en.count_max",
            "abstract.zh.min_chars",
            "abstract.zh.max_chars",
            "headings.max_level",
            "page.sections.page_number_start",
            "page.sections.body_page_number_start",
        }:
            return (number >= 0 and number == int(number), int(number))
        return True, round(number, 2)
    if path.endswith(".alignment"):
        return (value in {"left", "center", "right", "justify"}, value)
    if path == "page.size":
        return (
            isinstance(value, str) and value.upper() in {"A4", "A3", "B5", "LETTER"},
            str(value).upper(),
        )
    if path in {"tables.caption.position", "figures.caption.position"}:
        return (value in {"above", "below"}, value)
    if path in {"tables.caption.prefix", "figures.caption.prefix", "equations.caption.prefix"}:
        allowed = {"表", "图", "式"}
        return (isinstance(value, str) and value in allowed, value)
    if isinstance(value, (str, int, float)) and not isinstance(value, bool):
        return True, value
    return False, None


def merge_llm_enhancement(
    result: SpecExtractionResult,
    source_text: str,
    gateway: Any,
    *,
    task_id: str | None = None,
) -> SpecExtractionResult:
    """可选 LLM 增强：必须经 ModelGateway，受 allow_external 门禁控制；失败自动降级。"""
    from model_gateway import Message, ModelGatewayError, ModelRequest, PrivacyBlocked
    from model_gateway.errors import BudgetExceeded
    from model_gateway.prompt_guard import (
        UNTRUSTED_DATA_SYSTEM_NOTICE,
        wrap_untrusted_thesis_text,
    )

    warnings = list(result.warnings)
    allowed_paths = ", ".join(sorted(SUPPORTED_RULES))
    request = ModelRequest(
        messages=(
            Message(
                role="system",
                content=(
                    '你是高校论文格式规范抽取助手。只输出 JSON 对象 {"rules": [...]}。'
                    "每条规则包含 path、value、evidence（必须逐字出现在原文）与 confidence(0-1)。"
                    "只允许使用以下规则路径，不得编造路径或原文中不存在的条款：\n"
                    + allowed_paths
                    + "\n"
                    + UNTRUSTED_DATA_SYSTEM_NOTICE
                ),
            ),
            Message(role="user", content=wrap_untrusted_thesis_text(source_text[:24000])),
        ),
        response_schema=_LLM_RESPONSE_SCHEMA,
        purpose="rules_from_spec",
        prompt_template="spec-extraction-v1",
        temperature=0.0,
        max_tokens=2000,
    )
    try:
        response = gateway.complete(request, task_id=task_id)
    except BudgetExceeded:
        # 预算熔断必须如实上抛 409，不能静默降级掩盖超限（M4-B）。
        raise
    except PrivacyBlocked as exc:
        warnings.append(
            f"外部模型增强未授权（allow_external=false），已使用本地确定性解析：{exc.message}"
        )
        return replace(result, warnings=tuple(dict.fromkeys(warnings)), used_llm=False)
    except ModelGatewayError as exc:
        warnings.append(f"模型增强不可用，已降级为本地确定性解析：{exc.message}")
        return replace(result, warnings=tuple(dict.fromkeys(warnings)), used_llm=False)
    except Exception as exc:  # pragma: no cover - 防御性降级
        warnings.append(f"模型增强异常，已降级为本地确定性解析：{exc}")
        return replace(result, warnings=tuple(dict.fromkeys(warnings)), used_llm=False)

    if getattr(response, "degraded", False):
        warnings.append("模型返回降级结果，未采信其规则建议；已保留本地确定性解析。")
        return replace(result, warnings=tuple(dict.fromkeys(warnings)), used_llm=False)

    payload: Any = getattr(response, "data", None)
    if payload is None:
        try:
            payload = json.loads(getattr(response, "text", "") or "{}")
        except json.JSONDecodeError:
            warnings.append("模型输出不是合法 JSON，未采信其规则建议。")
            return replace(result, warnings=tuple(dict.fromkeys(warnings)), used_llm=False)
    if not isinstance(payload, dict):
        warnings.append("模型输出结构不符合预期，未采信其规则建议。")
        return replace(result, warnings=tuple(dict.fromkeys(warnings)), used_llm=False)

    compact_source = re.sub(r"\s+", "", source_text)
    rules = dict(result.pack.rules)
    evidence = list(result.evidence)
    accepted = 0
    rejected = 0
    raw_rules = payload.get("rules")
    if not isinstance(raw_rules, list):
        raw_rules = []
    for item in raw_rules:
        if not isinstance(item, dict):
            rejected += 1
            continue
        path = str(item.get("path") or "").strip()
        evidence_text = str(item.get("evidence") or "").strip()
        if path not in SUPPORTED_RULES or path in rules:
            rejected += 1
            continue
        if not evidence_text or not evidence_text[:200]:
            rejected += 1
            continue
        # 证据必须能在原文（忽略空白）中找到，防止模型编造引文
        if re.sub(r"\s+", "", evidence_text) not in compact_source:
            rejected += 1
            continue
        ok, clean_value = _sanitize_llm_value(path, item.get("value"))
        if not ok:
            rejected += 1
            continue
        try:
            raw_conf = float(item.get("confidence", 0.6))
        except (TypeError, ValueError):
            raw_conf = 0.6
        confidence = round(min(0.8, max(0.3, raw_conf)), 2)
        rules[path] = Rule(
            path=path,
            value=clean_value,
            source=RuleSource(
                kind=SourceKind.guideline_doc,
                file=None,
                quote=evidence_text[:300],
                confidence=confidence,
            ),
            status=RuleStatus.inferred,
        )
        evidence.append(
            ExtractionEvidence(
                path=path,
                value=clean_value,
                evidence=evidence_text[:300],
                confidence=confidence,
            )
        )
        accepted += 1

    if rejected:
        warnings.append(f"模型建议中有 {rejected} 条因路径未支持/证据不在原文/取值非法被忽略。")
    if accepted == 0:
        warnings.append("模型未补充新的可用规则，已保留本地确定性解析结果。")
    rules_sorted = {path: rules[path] for path in sorted(rules)}
    evidence_sorted = tuple(sorted(evidence, key=lambda item: item.path))
    pack = replace(result.pack, rules=rules_sorted)
    return SpecExtractionResult(
        pack=pack,
        evidence=evidence_sorted,
        unresolved_clauses=result.unresolved_clauses,
        warnings=tuple(dict.fromkeys(warnings)),
        used_llm=accepted > 0,
    )


__all__ = [
    "ExtractionEvidence",
    "SourceSegment",
    "SpecExtractionError",
    "SpecExtractionResult",
    "extract_rules_from_file",
    "extract_rules_from_text",
    "load_spec_document",
    "merge_llm_enhancement",
]
