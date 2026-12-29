"""确定性 mock provider：不联网、不花钱、可注入故障。

它是 0.1 阶段唯一默认启用的 provider，也是外部模型失败后的降级目标。
结构化输出由调用方给的 JSON Schema 反推一个合法样例——这样契约测试
校验的仍是真的 schema，而不是绕过校验的假数据。
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Sequence
from typing import Any

from model_gateway.errors import ModelGatewayError
from model_gateway.prompt_guard import THESIS_DATA_BEGIN, THESIS_DATA_END
from model_gateway.types import ModelRequest, ModelResponse, ToolCall, Usage

MOCK_MODEL = "mock-echo-1"


def _rewrite_payload(request: ModelRequest) -> dict[str, Any] | None:
    """离线演示用：从 rewrite prompt 里读出段落，逐段追加一个占位润色。

    只在 ``purpose=rewrite`` 时生效；语义上等价于"模型返回了合法建议"，但仍要经过
    调用方的保护项校验，不能被当成真实模型能力。
    """
    if request.purpose != "rewrite":
        return None
    for message in reversed(request.messages):
        if message.role != "user":
            continue
        start = message.content.find("[")
        if start < 0:
            continue
        try:
            # prompt_guard 会用 <THESIS_DATA_BEGIN>/<THESIS_DATA_END> 包裹正文，
            # raw_decode 只取首个 JSON 值，忽略其后的边界标签等尾随文本。
            parsed, _ = json.JSONDecoder().raw_decode(message.content[start:])
        except json.JSONDecodeError:
            continue
        if not isinstance(parsed, list):
            continue
        suggestions: list[dict[str, Any]] = []
        for item in parsed[:5]:
            if not isinstance(item, dict):
                continue
            paragraph_id = item.get("id")
            text = item.get("text")
            if not isinstance(paragraph_id, str) or not isinstance(text, str):
                continue
            if not paragraph_id.strip() or not text.strip():
                continue
            suggestions.append(
                {
                    "paragraph_id": paragraph_id,
                    "suggested": text.strip() + "（模拟润色）",
                    "reason": "离线 mock 只追加占位文本，用来演示完整流程",
                    "risk": "low",
                }
            )
        if suggestions:
            return {"suggestions": suggestions}
    return None


def _draft_assist_payload(request: ModelRequest) -> dict[str, Any] | None:
    """离线演示用：按模式在原段落末尾追加占位改写，供 M6-B 红绿色差确认流程跑通。"""
    if request.purpose != "draft_assist":
        return None
    labels = {
        "polish": "模拟润色",
        "expand": "模拟扩写",
        "condense": "模拟压缩",
        "academic": "模拟学术化",
    }
    for message in reversed(request.messages):
        if message.role != "user":
            continue
        content = message.content
        start = content.find(THESIS_DATA_BEGIN)
        end = content.rfind(THESIS_DATA_END)
        if start < 0 or end <= start:
            continue
        original = content[start + len(THESIS_DATA_BEGIN) : end].strip("\n")
        if not original.strip():
            continue
        mode = "polish"
        for candidate in labels:
            if f"改写模式：{candidate}" in content:
                mode = candidate
                break
        revised = (
            f"{original[:-1]}（{labels[mode]}）"
            if original.endswith("。")
            else f"{original}（{labels[mode]}）"
        )
        return {
            "revised_text": revised,
            "note": "离线 mock 占位改写，请确认后采纳",
        }
    return None


_STRUCT_LINE_RE = re.compile(
    r"^\[sec=(\d+)\] p\[(\d+)\] \| style=(.*?) \| sz=.*? \| b=.*? \| ?(.*)$"
)
_STRUCT_SECTION_RE = re.compile(r"^sec=(\d+) \| .*?first_text=(.*)$")
_STRUCT_NUMBER_RE = re.compile(r"^(\d+(?:\.\d+)*)(\.?)([\s\u3000]*)(.*)$")
_STRUCT_TOC_RE = re.compile(r"^(?:toc|目录)", re.IGNORECASE)
_STRUCT_BULLET_PREFIXES = (
    "·",
    "•",
    "●",
    "▪",
    "◦",
    "#",
    "//",
    "/*",
    "*/",
    "{",
    "}",
    "def ",
    "class ",
    "public ",
    "private ",
    "protected ",
    "SELECT ",
    "INSERT ",
    "UPDATE ",
    "<?xml",
)


def _struct_style_level(style: str) -> int | None:
    match = re.match(r"^(?:heading|标题)\s*([1-9])$", style.strip(), flags=re.IGNORECASE)
    if not match:
        return None
    value = int(match.group(1))
    return value if value <= 3 else None


def _struct_norm(text: str) -> str:
    return re.sub(r"\s+", "", text or "").strip().lower()


def _is_non_body_text(style: str, text: str) -> bool:
    lower_style = style.lower()
    if "code" in lower_style or "代码" in style or "preformat" in lower_style:
        return True
    stripped = text.lstrip()
    if stripped.startswith(_STRUCT_BULLET_PREFIXES):
        return True
    return bool(re.match(r"^[①-⑳㈠-㈩]", stripped))


def _structure_diagnosis_payload(request: ModelRequest) -> dict[str, Any] | None:
    """v1.4.0-alpha 确定性结构诊断 mock：只解析已序列化的段落行，不联网。"""
    if request.purpose != "structure_diagnose":
        return None
    content = ""
    for message in request.messages:
        if message.role == "user" and "[sec=" in message.content and " | style=" in message.content:
            content = message.content
            break
    if not content:
        return None

    section_first_text: dict[int, str] = {}
    paragraphs: list[tuple[int, int, str, str]] = []
    for raw_line in content.splitlines():
        line = raw_line.strip("\r")
        section_match = _STRUCT_SECTION_RE.match(line)
        if section_match:
            section_first_text[int(section_match.group(1))] = section_match.group(2).strip()
            continue
        match = _STRUCT_LINE_RE.match(line)
        if not match:
            continue
        sec = int(match.group(1))
        ordinal = int(match.group(2))
        style = match.group(3).strip()
        text = match.group(4).strip()
        if "..." in text and len(text) > 120:
            # 长正文截断行不参与标题候选。
            continue
        paragraphs.append((sec, ordinal, style, text))

    # ---------------- sections：按节首段/节内标记判定，而不是按序号猜
    section_ids = sorted({sec for sec, _, _, _ in paragraphs} | set(section_first_text))
    sections: list[dict[str, Any]] = []
    body_started = False
    for sec in section_ids:
        first = section_first_text.get(sec, "")
        if not first:
            for p_sec, _, _, text in paragraphs:
                if p_sec == sec and text:
                    first = text
                    break
        norm = _struct_norm(first)
        back_markers = ("参考文献", "致谢", "acknowledg", "附录", "appendix", "references")
        front_markers = ("摘要", "abstract", "目录", "contents")
        if any(norm.startswith(marker) for marker in back_markers):
            role = "back_matter"
        elif any(norm.startswith(marker) for marker in front_markers):
            role = "front_matter"
        elif re.match(
            r"^(?:\d+(?:\.\d+)*\s*\S|第[一二三四五六七八九十百零〇\d]+章)", first.strip()
        ):
            role = "body"
            body_started = True
        elif body_started:
            role = "body"
        elif sec == 0:
            role = "cover"
        else:
            role = "front_matter"
        sections.append(
            {
                "section_index": sec,
                "role": role,
                "reason": f"离线确定性 mock：根据节首文本「{first[:30]}」判定为 {role}",
            }
        )

    # ---------------- headings：识别标题样式 + Normal 伪装编号标题，修正漏点/跳号/缺空格
    headings: list[dict[str, Any]] = []
    non_body_locators: list[str] = []
    heading_locators: set[str] = set()
    seen_numbers: set[tuple[int, ...]] = set()
    sibling_last: dict[tuple[int, ...], int] = {}
    top_last: int | None = None

    for _sec, ordinal, style, text in paragraphs:
        locator = f"docx:body/p[{ordinal}]"
        style_level = _struct_style_level(style)
        lower_style = style.lower()
        if _STRUCT_TOC_RE.match(lower_style):
            continue
        if not text:
            continue
        if _is_non_body_text(style, text) and style_level is None:
            non_body_locators.append(locator)
            continue

        number_match = _STRUCT_NUMBER_RE.match(text)
        is_numbered_title = False
        if number_match:
            rest = number_match.group(4).strip()
            is_numbered_title = (
                bool(rest)
                and len(text) <= 40
                and not text.endswith(("。", "；", ";", "，", ",", "！", "!", "？", "?"))
                and (style_level is None or style_level >= 1)
            )
        is_known_heading = style_level is not None or _struct_norm(text) in {
            "摘要",
            "中文摘要",
            "abstract",
            "目录",
            "参考文献",
            "references",
            "致谢",
            "acknowledgements",
            "acknowledgments",
            "附录",
            "appendix",
            "结论",
            "总结",
        }
        if not (is_numbered_title or is_known_heading):
            continue

        target_level = style_level or 1
        suggested = text
        if number_match and is_numbered_title:
            raw_number = number_match.group(1)
            sep = number_match.group(3)
            rest = number_match.group(4).strip()
            parts = raw_number.split(".")
            # 漏点笔误：Normal 样式里的 2.31 Eclipse（且 2.3 已出现）→ 2.3.1 Eclipse
            if (
                style_level is None
                and len(parts) == 2
                and len(parts[1]) == 2
                and parts[1][0] != "0"
                and (int(parts[0]), int(parts[1][0])) in seen_numbers
            ):
                parts = [parts[0], parts[1][0], parts[1][1]]
            numbers = [int(part) for part in parts]
            target_level = min(3, len(numbers))
            if len(numbers) == 1:
                chapter = numbers[0]
                if top_last is not None and chapter != top_last + 1:
                    numbers = [top_last + 1]
                top_last = numbers[0]
            elif len(numbers) >= 2:
                parent = tuple(numbers[:-1])
                last = numbers[-1]
                prev = sibling_last.get(parent)
                if prev is not None and last != prev + 1:
                    numbers[-1] = prev + 1
                elif last < 1:
                    numbers[-1] = 1
                sibling_last[parent] = numbers[-1]
            number_text = ".".join(str(part) for part in numbers)
            if number_text != raw_number or not sep:
                suggested = f"{number_text} {rest}"
            seen_numbers.add(tuple(numbers))

        restyle = target_level != (style_level or 0)
        rename = suggested != text
        if restyle and rename:
            action = "restyle_and_rename"
        elif restyle:
            action = "restyle"
        elif rename:
            action = "rename"
        else:
            action = "keep"
        if action == "keep" and style_level is None and not is_known_heading:
            continue
        headings.append(
            {
                "locator": locator,
                "level": target_level,
                "current_text": text,
                "suggested_text": suggested,
                "action": action,
                "reason": "离线确定性 mock：按编号上下文修正层级/编号/空格，核心标题文字保持不变",
            }
        )
        heading_locators.add(locator)

    # 标题与非正文区块互斥
    non_body_locators = [
        item for item in dict.fromkeys(non_body_locators) if item not in heading_locators
    ]
    return {
        "sections": sections,
        "headings": headings,
        "non_body_locators": non_body_locators,
    }


def build_placeholder(schema: dict[str, Any]) -> Any:
    """按 JSON Schema 递归造一个满足 required 的占位值。"""
    enum = schema.get("enum")
    if enum:
        return enum[0]

    declared = schema.get("type")
    if isinstance(declared, list):
        declared = next((item for item in declared if item != "null"), "string")

    if declared == "object" or "properties" in schema:
        properties = schema.get("properties") or {}
        required = schema.get("required") or list(properties)
        return {
            name: build_placeholder(properties[name]) for name in required if name in properties
        }
    if declared == "array":
        items = schema.get("items")
        return [build_placeholder(items)] if isinstance(items, dict) else []
    if declared == "integer":
        return 0
    if declared == "number":
        return 0.0
    if declared == "boolean":
        return False
    if declared == "null":
        return None
    return "mock"


class MockProvider:
    name = "mock"
    destination = "local://mock"
    external = False
    requires_credentials = False

    def __init__(
        self,
        *,
        payload: dict[str, Any] | None = None,
        latency_s: float = 0.0,
        failures: Sequence[ModelGatewayError] = (),
        invalid_json: int = 0,
        model: str = MOCK_MODEL,
        tool_call_script: Sequence[Sequence[ToolCall]] = (),
    ) -> None:
        self.model = model
        self._payload = payload
        self._latency_s = latency_s
        self._failures = list(failures)
        self._invalid_json = invalid_json
        # 每轮调用依次弹出一组工具调用；脚本用完后恢复正常文本响应。
        self._tool_script: list[list[ToolCall]] = [list(item) for item in tool_call_script]
        self.calls = 0

    def has_credentials(self) -> bool:
        return True

    def complete(self, request: ModelRequest) -> ModelResponse:
        self.calls += 1
        if self._latency_s:
            time.sleep(self._latency_s)
        if self._failures:
            raise self._failures.pop(0)

        prompt_chars = sum(len(message.content) for message in request.messages)
        data: dict[str, Any] | None = None

        # 脚本化的工具调用：只在调用方提供了 tools 时生效，用完自动回落到文本。
        if request.tools and self._tool_script:
            plan = self._tool_script.pop(0)
            if plan:
                return ModelResponse(
                    text="",
                    provider=self.name,
                    model=request.model or self.model,
                    model_version=self.model,
                    usage=Usage(prompt_tokens=max(1, prompt_chars // 4), completion_tokens=1),
                    cost_usd=0.0,
                    destination=self.destination,
                    tool_calls=tuple(plan),
                    finish_reason="tool_calls",
                )

        if request.response_schema is not None:
            if self._invalid_json > 0:
                self._invalid_json -= 1
                text = '{"unterminated": '
            else:
                data = (
                    self._payload
                    if self._payload is not None
                    else (
                        _draft_assist_payload(request)
                        or _rewrite_payload(request)
                        or _structure_diagnosis_payload(request)
                        or build_placeholder(request.response_schema)
                    )
                )
                text = json.dumps(data, ensure_ascii=False)
        else:
            text = f"[mock:{request.purpose}] 已收到 {prompt_chars} 个字符；本适配器不联网。"

        return ModelResponse(
            text=text,
            provider=self.name,
            model=request.model or self.model,
            model_version=self.model,
            usage=Usage(
                prompt_tokens=max(1, prompt_chars // 4),
                completion_tokens=max(1, len(text) // 4),
            ),
            cost_usd=0.0,
            destination=self.destination,
        )


__all__ = ["MOCK_MODEL", "MockProvider", "build_placeholder"]
