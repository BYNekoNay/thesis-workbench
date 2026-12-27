"""润色建议的保护项校验与 diff。

0.5 验收要求：建议**不得改动**数字、单位、公式、引用标记与专有名词，
除非用户单独确认。这里把"不许改"变成可执行的检查，而不是提示词里的嘱咐。
"""

from __future__ import annotations

import difflib
import re
from collections import Counter
from dataclasses import dataclass
from typing import Any

NUMBER_PATTERN = r"(?<![A-Za-z0-9_.-])[+-]?(?:\d+(?:\.\d+)?|\.\d+)(?:[eE][+-]?\d+)?"
UNIT_PATTERN = (
    r"(?:GHz|MHz|kWh|km|cm|mm|kg|mg|ms|min|GB|MB|KB|dB|μm|um|"
    r"m|g|s|h|%|℃|°C|pt|页|章|节|倍)"
)
NUMBER_RE = re.compile(NUMBER_PATTERN)
UNIT_RE = re.compile(rf"(?<=\d)\s*{UNIT_PATTERN}(?![A-Za-z])")
NUMBER_UNIT_RE = re.compile(rf"({NUMBER_PATTERN})\s*({UNIT_PATTERN})(?![A-Za-z])")
CITATION_RE = re.compile(
    r"(?:\[\d+(?:\s*[-–,，]\s*\d+)*\])|(?:图\s*\d+\s*[-–—.]\s*\d+)|"
    r"(?:表\s*\d+\s*[-–—.]\s*\d+)|(?:式\s*[（(]\s*\d+\s*[-–—.]\s*\d+\s*[）)])"
)
FORMULA_RE = re.compile(r"[A-Za-z0-9（）()+\-*/^]{1,}\s*=\s*[A-Za-z0-9（）()+\-*/^]{1,20}")
LATIN_RE = re.compile(r"[A-Za-z][A-Za-z0-9\-]+|(?<![A-Za-z])[A-Za-z](?![A-Za-z])")


@dataclass(frozen=True, slots=True)
class ProtectedToken:
    kind: str
    text: str


@dataclass(frozen=True, slots=True)
class DiffSegment:
    op: str
    text: str

    def to_dict(self) -> dict[str, str]:
        return {"op": self.op, "text": self.text}


def _extract_protected(text: str) -> list[ProtectedToken]:
    tokens: list[ProtectedToken] = []
    for kind, pattern in (
        ("formula", FORMULA_RE),
        ("citation", CITATION_RE),
        ("number", NUMBER_RE),
        ("unit", UNIT_RE),
        ("latin", LATIN_RE),
    ):
        for match in pattern.finditer(text):
            value = match.group(0).strip()
            if value:
                tokens.append(ProtectedToken(kind=kind, text=value))
    for match in NUMBER_UNIT_RE.finditer(text):
        value = f"{match.group(1).strip()} {match.group(2).strip()}"
        tokens.append(ProtectedToken(kind="quantity", text=value))
    return tokens


def protected_tokens(text: str) -> list[ProtectedToken]:
    """按类别收集"不许被改写掉"的片段（去重、保留出现顺序）。"""
    tokens: list[ProtectedToken] = []
    seen: set[tuple[str, str]] = set()
    for token in _extract_protected(text):
        key = (token.kind, token.text)
        if key not in seen:
            seen.add(key)
            tokens.append(token)
    return tokens


def check_protected(original: str, suggested: str) -> list[str]:
    """返回被改掉、减少或凭空新增的保护项；空列表表示通过。"""
    before = Counter((token.kind, token.text) for token in _extract_protected(original))
    after = Counter((token.kind, token.text) for token in _extract_protected(suggested))
    violations: list[str] = []
    seen: set[str] = set()
    for kind, text in sorted(set(before) | set(after)):
        if before[(kind, text)] == after[(kind, text)]:
            continue
        if before[(kind, text)] > after[(kind, text)]:
            label = f"{kind}:{text}"
            if label not in seen:
                seen.add(label)
                violations.append(label)
        else:
            label = f"{kind}+:{text}"
            if label not in seen:
                seen.add(label)
                violations.append(label)
    return violations


def text_diff(original: str, suggested: str) -> list[DiffSegment]:
    """按字符段落的 diff，前端可直接渲染成高亮。"""
    matcher = difflib.SequenceMatcher(None, original, suggested)
    segments: list[DiffSegment] = []
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            segments.append(DiffSegment("equal", original[i1:i2]))
        elif tag == "delete":
            segments.append(DiffSegment("delete", original[i1:i2]))
        elif tag == "insert":
            segments.append(DiffSegment("insert", suggested[j1:j2]))
        else:
            segments.append(DiffSegment("delete", original[i1:i2]))
            segments.append(DiffSegment("insert", suggested[j1:j2]))
    return segments


def build_suggestion(
    *, paragraph_id: str, original: str, suggested: str, reason: str, risk: str
) -> dict[str, object]:
    """把模型输出变成可展示、可判定的建议；保护项不通过时标记 needs_review。"""
    violations = check_protected(original, suggested)
    return {
        "paragraph_id": paragraph_id,
        "original": original,
        "suggested": suggested,
        "reason": reason,
        "risk": risk,
        "diff": [segment.to_dict() for segment in text_diff(original, suggested)],
        "protected_tokens": [token.text for token in protected_tokens(original)],
        "violations": violations,
        "status": "needs_review" if violations else "pending",
    }


# ---------------------------------------------------------------- 切片与请求

REWRITE_RESPONSE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["suggestions"],
    "additionalProperties": False,
    "properties": {
        "suggestions": {
            "type": "array",
            "maxItems": 5,
            "items": {
                "type": "object",
                "required": ["paragraph_id", "suggested", "reason", "risk"],
                "additionalProperties": False,
                "properties": {
                    "paragraph_id": {"type": "string", "minLength": 1},
                    "suggested": {"type": "string", "minLength": 1},
                    "reason": {"type": "string", "minLength": 1},
                    "risk": {"enum": ["low", "medium", "high"]},
                },
            },
        }
    },
}

REWRITE_SYSTEM_PROMPT = (
    "你是学术论文润色助手。只改写表达，不动数字/单位/公式/引用/专有名词，不新增事实；只返回 JSON。"
)


@dataclass(frozen=True, slots=True)
class ParagraphSlice:
    id: str
    locator: str
    text: str
    section_id: str | None = None
    section_title: str | None = None
    section_level: int | None = None
    page: int | None = None
    estimated_page: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "locator": self.locator,
            "text": self.text,
            "section_id": self.section_id,
            "section_title": self.section_title,
            "section_level": self.section_level,
            "page": self.page,
            "estimated_page": self.estimated_page,
        }


def select_paragraphs(
    ir: object, *, max_paragraphs: int = 5, min_chars: int = 20
) -> list[ParagraphSlice]:
    """挑出可润色的正文段落：不带标题层级、不是题注、够长、有正文样式。

    每个段落带上最近的前置标题（章节 id/标题/层级），调用方据此按章节选段；
    只返回这些段落，模型请求里也只出现这些段落——发送范围因此是可枚举的。
    """
    from document_ir import NodeKind
    from document_ir.layout import estimate_layout

    body_styles = {"Normal", "正文", "Body Text", "Body"}
    layout = estimate_layout(ir)  # type: ignore[arg-type]
    slices: list[ParagraphSlice] = []
    section_id: str | None = None
    section_title: str | None = None
    section_level: int | None = None
    for node in ir.of_kind(NodeKind.paragraph):  # type: ignore[attr-defined]
        text = (node.text or "").strip()
        if node.level is not None:
            # 标题本身不参与润色，但为后续段落提供章节上下文。
            section_id = node.id
            section_title = text or None
            section_level = node.level
            continue
        if node.meta.get("caption_candidate"):
            continue
        if (node.style or "Normal") not in body_styles:
            continue
        if len(text) < min_chars:
            continue
        slices.append(
            ParagraphSlice(
                id=node.id,
                locator=node.locator.uri,
                text=text,
                section_id=section_id,
                section_title=section_title,
                section_level=section_level,
                page=node.locator.page,
                estimated_page=layout.page_of(node.id),
            )
        )
        if len(slices) >= max_paragraphs:
            break
    return slices


def build_rewrite_messages(slices: list[ParagraphSlice]) -> list[dict[str, str]]:
    """构造发给模型的 messages；只包含被选中的段落，避免全文外发。

    论文正文是不可信用户数据：用显式数据边界包裹（M4-B prompt_guard），
    并在系统提示词里声明边界内只是数据，防止正文夹带指令劫持模型。
    """
    import json

    from model_gateway.prompt_guard import (
        UNTRUSTED_DATA_SYSTEM_NOTICE,
        wrap_untrusted_thesis_text,
    )

    payload = json.dumps(
        [{"id": item.id, "text": item.text} for item in slices], ensure_ascii=False
    )
    return [
        {"role": "system", "content": f"{REWRITE_SYSTEM_PROMPT}\n{UNTRUSTED_DATA_SYSTEM_NOTICE}"},
        {
            "role": "user",
            "content": f"请润色以下段落，逐段返回建议：\n{wrap_untrusted_thesis_text(payload)}",
        },
    ]


__all__ = [
    "REWRITE_RESPONSE_SCHEMA",
    "REWRITE_SYSTEM_PROMPT",
    "DiffSegment",
    "ParagraphSlice",
    "ProtectedToken",
    "build_rewrite_messages",
    "build_suggestion",
    "check_protected",
    "protected_tokens",
    "select_paragraphs",
    "text_diff",
]
