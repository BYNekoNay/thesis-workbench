"""中英文摘要一致性核对与学术表达体检（只读分析，绝不改写正文）。

产出两类结论：

1. 关键词对齐：中文「摘要 / 关键词」与英文「Abstract / Keywords」是否成对出现、
   关键词数量是否一致；逐条语义对应关系**不做猜测**，只报数量与缺位。
2. 口语化 / 第一人称主观表述扫描：返回带精准 ``locator`` 的告警，供用户按条勾选后
   主动生成修改提案。

红线：本模块只报告不改字，不产生任何 Artifact，也不写回文档。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from document_ir.models import DocumentIR, NodeKind
from document_ir.references import extract_reference_entries

_ZH_ABSTRACT = re.compile(r"^摘\s*要$")
_EN_ABSTRACT = re.compile(r"^abstract$", re.IGNORECASE)
_ZH_KEYWORDS = re.compile(r"^关\s*键\s*词\s*[:：]?\s*(.*)$")
_EN_KEYWORDS = re.compile(r"^key\s*words?\s*[:：]?\s*(.*)$", re.IGNORECASE)
_ZH_SPLIT = re.compile(r"[；;，,、]+")
_EN_SPLIT = re.compile(r"[;；,]+")
_WHITESPACE = re.compile(r"\s+")

FIRST_PERSON_MARKERS: tuple[str, ...] = (
    "我觉得",
    "我认为",
    "我想",
    "我个人",
    "我们觉得",
    "我们认为",
)
COLLOQUIAL_MARKERS: tuple[str, ...] = (
    "非常好用",
    "很好用",
    "特别好",
    "挺好的",
    "很棒",
    "超级",
    "众所周知",
    "大概",
    "差不多",
)

CATEGORY_FIRST_PERSON = "first_person"
CATEGORY_COLLOQUIAL = "colloquial"
CATEGORY_LABEL = {
    CATEGORY_FIRST_PERSON: "第一人称主观表述",
    CATEGORY_COLLOQUIAL: "口语化表达",
}

_MAX_PARAGRAPH_TEXT = 240


def _compact(text: str | None) -> str:
    return _WHITESPACE.sub("", text or "")


def _split_keywords(raw: str, pattern: re.Pattern[str]) -> list[str]:
    return [item.strip() for item in pattern.split(raw) if item.strip()]


@dataclass(frozen=True, slots=True)
class KeywordAlignment:
    zh_found: bool
    en_found: bool
    zh_locator: str | None
    en_locator: str | None
    zh_keywords: list[str]
    en_keywords: list[str]
    differences: list[str]

    @property
    def count_match(self) -> bool:
        return self.zh_found and self.en_found and len(self.zh_keywords) == len(self.en_keywords)

    def to_dict(self) -> dict[str, Any]:
        return {
            "zh_found": self.zh_found,
            "en_found": self.en_found,
            "zh_locator": self.zh_locator,
            "en_locator": self.en_locator,
            "zh_keywords": list(self.zh_keywords),
            "en_keywords": list(self.en_keywords),
            "zh_count": len(self.zh_keywords),
            "en_count": len(self.en_keywords),
            "count_match": self.count_match,
            "differences": list(self.differences),
        }


@dataclass(frozen=True, slots=True)
class AcademicIssue:
    code: str
    category: str
    category_label: str
    locator: str
    node_id: str
    matched_text: str
    paragraph_text: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "category": self.category,
            "category_label": self.category_label,
            "locator": self.locator,
            "node_id": self.node_id,
            "matched_text": self.matched_text,
            "paragraph_text": self.paragraph_text,
        }


@dataclass(frozen=True, slots=True)
class AcademicCheckReport:
    keyword_alignment: KeywordAlignment
    issues: list[AcademicIssue] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "keyword_alignment": self.keyword_alignment.to_dict(),
            "issues": [issue.to_dict() for issue in self.issues],
            "counts": {
                "issues": len(self.issues),
                "first_person": sum(
                    1 for issue in self.issues if issue.category == CATEGORY_FIRST_PERSON
                ),
                "colloquial": sum(
                    1 for issue in self.issues if issue.category == CATEGORY_COLLOQUIAL
                ),
            },
            "warnings": list(self.warnings),
        }


def _keyword_alignment(ir: DocumentIR, warnings: list[str]) -> KeywordAlignment:
    zh_locator: str | None = None
    en_locator: str | None = None
    zh_keywords: list[str] = []
    en_keywords: list[str] = []
    zh_abstract = False
    en_abstract = False

    for node in ir.of_kind(NodeKind.paragraph):
        text = (node.text or "").strip()
        if not text:
            continue
        compact = _compact(text)
        if _ZH_ABSTRACT.match(compact):
            zh_abstract = True
            continue
        if _EN_ABSTRACT.match(compact):
            en_abstract = True
            continue
        if not zh_keywords:
            match = _ZH_KEYWORDS.match(text)
            if match is not None:
                zh_keywords = _split_keywords(match.group(1), _ZH_SPLIT)
                zh_locator = node.locator.uri
                continue
        if not en_keywords:
            match = _EN_KEYWORDS.match(text)
            if match is not None:
                en_keywords = _split_keywords(match.group(1), _EN_SPLIT)
                en_locator = node.locator.uri
                continue

    differences: list[str] = []
    if not zh_abstract:
        differences.append("未找到中文「摘要」标题。")
        warnings.append("未找到中文「摘要」标题，摘要一致性核对仅覆盖关键词。")
    if not en_abstract:
        differences.append("未找到英文「Abstract」标题。")
        warnings.append("未找到英文「Abstract」标题，摘要一致性核对仅覆盖关键词。")
    if zh_locator is None:
        differences.append("未找到中文「关键词」行。")
    if en_locator is None:
        differences.append("未找到英文「Keywords」行。")
    if zh_keywords and en_keywords and len(zh_keywords) != len(en_keywords):
        differences.append(
            f"中英文关键词数量不一致：中文 {len(zh_keywords)} 个，英文 {len(en_keywords)} 个。"
        )
    if zh_keywords and en_keywords and len(zh_keywords) == len(en_keywords):
        warnings.append("中英文关键词数量一致；逐条语义对应关系需人工确认，本检查不做猜测。")
    for index in range(len(en_keywords), len(zh_keywords)):
        differences.append(
            f"中文关键词第 {index + 1} 个「{zh_keywords[index]}」缺少对应英文关键词。"
        )
    for index in range(len(zh_keywords), len(en_keywords)):
        differences.append(
            f"英文关键词第 {index + 1} 个「{en_keywords[index]}」缺少对应中文关键词。"
        )

    return KeywordAlignment(
        zh_found=zh_abstract,
        en_found=en_abstract,
        zh_locator=zh_locator,
        en_locator=en_locator,
        zh_keywords=zh_keywords,
        en_keywords=en_keywords,
        differences=differences,
    )


def _scan_issues(ir: DocumentIR) -> list[AcademicIssue]:
    reference_locators = {entry.locator for entry in extract_reference_entries(ir)}
    issues: list[AcademicIssue] = []
    for node in ir.of_kind(NodeKind.paragraph):
        text = (node.text or "").strip()
        if not text:
            continue
        if node.meta.get("is_toc"):
            continue
        if node.locator.uri in reference_locators:
            continue
        for marker in FIRST_PERSON_MARKERS:
            if marker in text:
                issues.append(
                    AcademicIssue(
                        code="first_person_subject",
                        category=CATEGORY_FIRST_PERSON,
                        category_label=CATEGORY_LABEL[CATEGORY_FIRST_PERSON],
                        locator=node.locator.uri,
                        node_id=node.id,
                        matched_text=marker,
                        paragraph_text=text[:_MAX_PARAGRAPH_TEXT],
                    )
                )
        for marker in COLLOQUIAL_MARKERS:
            if marker in text:
                issues.append(
                    AcademicIssue(
                        code="colloquial_expression",
                        category=CATEGORY_COLLOQUIAL,
                        category_label=CATEGORY_LABEL[CATEGORY_COLLOQUIAL],
                        locator=node.locator.uri,
                        node_id=node.id,
                        matched_text=marker,
                        paragraph_text=text[:_MAX_PARAGRAPH_TEXT],
                    )
                )
    return issues


def check_academic_writing(ir: DocumentIR) -> AcademicCheckReport:
    """只读体检：关键词对齐 + 口语化/第一人称扫描。"""

    warnings: list[str] = []
    alignment = _keyword_alignment(ir, warnings)
    issues = _scan_issues(ir)
    return AcademicCheckReport(keyword_alignment=alignment, issues=issues, warnings=warnings)


__all__ = [
    "CATEGORY_COLLOQUIAL",
    "CATEGORY_FIRST_PERSON",
    "COLLOQUIAL_MARKERS",
    "FIRST_PERSON_MARKERS",
    "AcademicCheckReport",
    "AcademicIssue",
    "KeywordAlignment",
    "check_academic_writing",
]
