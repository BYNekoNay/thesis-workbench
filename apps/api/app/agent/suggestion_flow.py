"""段落润色建议的共享编排。

API（``POST /tasks/{id}/suggestions``）与任务步骤（``suggestions``）走同一条路径：

    切片 → 计算发送范围 → 模型（purpose=rewrite）→ propose_rewrite 校验 → 落库

两个入口只在"谁提交事务、如何呈现结果"上不同，这样保护项校验不会出现两套实现。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from app.domain.errors import ConflictError
from app.models.agent import SuggestionRow
from app.persistence.store import TaskStore
from app.tools.contracts import ToolResult, ToolStatus
from app.tools.propose_rewrite import PROPOSE_TOOL
from app.tools.registry import ToolRegistry
from document_ir import DocumentIR
from model_gateway import (
    Message,
    ModelGateway,
    ModelInvalidOutput,
    ModelRequest,
    ModelResponse,
    SendScope,
)
from rule_engine.rewrite import (
    REWRITE_RESPONSE_SCHEMA,
    ParagraphSlice,
    build_rewrite_messages,
    select_paragraphs,
)

REWRITE_PURPOSE = "rewrite"
REWRITE_PROMPT_TEMPLATE = "rewrite/paragraphs/v1"
DEFAULT_MAX_PARAGRAPHS = 5
DEFAULT_MIN_CHARS = 20


@dataclass(frozen=True, slots=True)
class SuggestionBatch:
    slices: tuple[ParagraphSlice, ...]
    request: ModelRequest
    scope: SendScope
    response: ModelResponse
    tool_result: ToolResult
    saved: tuple[SuggestionRow, ...]

    @property
    def pending(self) -> int:
        return int(self.tool_result.data.get("pending", 0))

    @property
    def needs_review(self) -> int:
        return int(self.tool_result.data.get("blocked", 0))

    @property
    def skipped(self) -> list[dict[str, object]]:
        return list(self.tool_result.data.get("skipped") or [])


def build_rewrite_request(slices: Sequence[ParagraphSlice]) -> ModelRequest:
    messages = [
        Message(role="system" if item["role"] == "system" else "user", content=item["content"])
        for item in build_rewrite_messages(list(slices))
    ]
    return ModelRequest(
        messages=messages,
        response_schema=REWRITE_RESPONSE_SCHEMA,
        purpose=REWRITE_PURPOSE,
        prompt_template=REWRITE_PROMPT_TEMPLATE,
    )


def select_rewrite_slices(
    ir: DocumentIR,
    *,
    max_paragraphs: int = DEFAULT_MAX_PARAGRAPHS,
    min_chars: int = DEFAULT_MIN_CHARS,
    paragraph_ids: Sequence[str] | None = None,
    section_ids: Sequence[str] | None = None,
    page_from: int | None = None,
    page_to: int | None = None,
) -> list[ParagraphSlice]:
    # 指定了范围时先扫描更大的候选池，过滤完再按 max_paragraphs 截断；
    # 否则"先取前 5 段再过滤"会让第 6 段之后的候选永远选不到。
    has_filter = (
        paragraph_ids is not None
        or section_ids is not None
        or page_from is not None
        or page_to is not None
    )
    scan_limit = max(max_paragraphs, 100) if has_filter else max_paragraphs
    slices = select_paragraphs(ir, max_paragraphs=scan_limit, min_chars=min_chars)
    if section_ids is not None:
        wanted_sections = set(section_ids)
        slices = [item for item in slices if item.section_id in wanted_sections]
    if paragraph_ids is not None:
        wanted = set(paragraph_ids)
        slices = [item for item in slices if item.id in wanted]
    if page_from is not None or page_to is not None:

        def page_of(item: ParagraphSlice) -> int:
            return item.estimated_page or item.page or 1

        slices = [
            item
            for item in slices
            if (page_from is None or page_of(item) >= page_from)
            and (page_to is None or page_of(item) <= page_to)
        ]
    slices = slices[:max_paragraphs]
    if not slices:
        raise ConflictError("没有满足条件的正文段落可润色", code="no_rewritable_paragraph")
    return slices


def generate_suggestions(
    *,
    gateway: ModelGateway,
    registry: ToolRegistry,
    store: TaskStore,
    task_id: str,
    ir: DocumentIR,
    max_paragraphs: int = DEFAULT_MAX_PARAGRAPHS,
    min_chars: int = DEFAULT_MIN_CHARS,
    paragraph_ids: Sequence[str] | None = None,
    section_ids: Sequence[str] | None = None,
    page_from: int | None = None,
    page_to: int | None = None,
    step_id: str | None = None,
) -> SuggestionBatch:
    """生成并落库一批建议；失败时抛 ``ModelGatewayError`` 且不写任何建议。"""
    slices = select_rewrite_slices(
        ir,
        max_paragraphs=max_paragraphs,
        min_chars=min_chars,
        paragraph_ids=paragraph_ids,
        section_ids=section_ids,
        page_from=page_from,
        page_to=page_to,
    )
    request = build_rewrite_request(slices)
    scope = gateway.scope(request)
    response = gateway.complete(request, task_id=task_id, step_id=step_id)

    raw_suggestions = (response.data or {}).get("suggestions") or []
    result = registry.invoke(
        PROPOSE_TOOL,
        {
            "paragraphs": [{"id": item.id, "text": item.text} for item in slices],
            "suggestions": raw_suggestions,
        },
    )
    if result.status is ToolStatus.failed:
        raise ModelInvalidOutput(
            "模型返回的建议无法对应到任何被发送的段落",
            details={"reason": result.error.code if result.error is not None else "unknown"},
        )

    locators = {item.id: item.locator for item in slices}
    saved = [
        store.save_suggestion(
            task_id=task_id,
            paragraph_node_id=item["paragraph_id"],
            locator=locators[item["paragraph_id"]],
            original=item["original"],
            suggested=item["suggested"],
            reason=item["reason"],
            risk=item["risk"],
            violations=list(item["violations"]),
            diff=list(item["diff"]),
            model_provider=response.provider,
            model_name=response.model,
        )
        for item in result.data.get("suggestions") or []
    ]
    return SuggestionBatch(
        slices=tuple(slices),
        request=request,
        scope=scope,
        response=response,
        tool_result=result,
        saved=tuple(saved),
    )


__all__ = [
    "DEFAULT_MAX_PARAGRAPHS",
    "DEFAULT_MIN_CHARS",
    "REWRITE_PROMPT_TEMPLATE",
    "REWRITE_PURPOSE",
    "SuggestionBatch",
    "build_rewrite_request",
    "generate_suggestions",
    "select_rewrite_slices",
]
