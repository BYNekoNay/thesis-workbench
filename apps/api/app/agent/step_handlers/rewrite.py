"""润色范围确认与建议生成步骤。"""

from __future__ import annotations

from app.agent.step_handlers.common import (
    ConfirmationDraft,
    StepContext,
    StepOutcome,
    get_thesis_ir,
    skipped_outcome,
)
from app.agent.suggestion_flow import (
    build_rewrite_request,
    generate_suggestions,
    select_rewrite_slices,
)
from app.domain.confirmation import ConfirmationKind, ConfirmationStatus
from app.domain.errors import ConflictError
from app.models.agent import StepRow, TaskRow
from app.tools.contracts import ToolError, ToolResult, ToolStatus
from app.tools.propose_rewrite import PROPOSE_TOOL
from model_gateway import ModelGatewayError


def rewrite_scope_step(task: TaskRow, step: StepRow, ctx: StepContext) -> StepOutcome:
    ir, reason = get_thesis_ir(task, ctx)
    if ir is None:
        return skipped_outcome("rewrite_scope.json", "rewrite_scope", f"{reason}，跳过润色")

    try:
        slices = select_rewrite_slices(ir)
    except ConflictError:
        return skipped_outcome("rewrite_scope.json", "rewrite_scope", "没有可润色的正文段落")

    request = build_rewrite_request(slices)
    scope = ctx.gateway.scope(request) if ctx.gateway is not None else None
    destination = scope.destination if scope is not None else "unknown"
    external = scope.external if scope is not None else False
    items = [
        {
            "id": item.id,
            "label": item.locator,
            "detail": f"{item.section_title or '未分节'}｜{item.text[:100]}",
            "risk": "medium" if external else "low",
        }
        for item in slices
    ]
    return StepOutcome(
        artifact_kind="rewrite_scope",
        artifact_name="rewrite_scope.json",
        content={
            "paragraphs": [item.to_dict() for item in slices],
            "destination": destination,
            "external": external,
            "purpose": request.purpose,
            "provider": ctx.gateway.provider.name if ctx.gateway is not None else None,
            "model": getattr(ctx.gateway.provider, "model", None)
            if ctx.gateway is not None
            else None,
            "message_count": scope.message_count if scope is not None else 0,
            "prompt_chars": scope.prompt_chars if scope is not None else 0,
        },
        confirmation=ConfirmationDraft(
            kind=ConfirmationKind.rewrite_scope,
            title="确认润色发送范围",
            summary=(
                f"确认后才会把以上 {len(slices)} 个段落发送到 {destination}；"
                "拒绝则跳过润色，不调用模型。"
            ),
            items=items,
        ),
    )


def suggestions_step(task: TaskRow, step: StepRow, ctx: StepContext) -> StepOutcome:
    scope_confirmation = next(
        (
            item
            for item in reversed(ctx.store.confirmations(task.id))
            if item.kind == ConfirmationKind.rewrite_scope.value
        ),
        None,
    )
    if scope_confirmation is None:
        return skipped_outcome("suggestions.json", "suggestions", "没有发送范围确认，跳过润色")
    if scope_confirmation.status == ConfirmationStatus.rejected.value:
        return skipped_outcome("suggestions.json", "suggestions", "用户拒绝了发送范围，未调用模型")

    ir, reason = get_thesis_ir(task, ctx)
    if ir is None:
        return skipped_outcome("suggestions.json", "suggestions", f"{reason}，跳过润色")
    if ctx.gateway is None:
        return skipped_outcome("suggestions.json", "suggestions", "未配置模型网关，跳过润色")

    paragraph_ids = [str(item["id"]) for item in scope_confirmation.items if item.get("id")]
    ctx.store.session.commit()
    try:
        batch = generate_suggestions(
            gateway=ctx.gateway,
            registry=ctx.tools,
            store=ctx.store,
            task_id=task.id,
            ir=ir,
            paragraph_ids=paragraph_ids,
            step_id=step.id,
        )
    except ConflictError:
        return skipped_outcome(
            "suggestions.json", "suggestions", "选中的段落已不可用或没有可润色内容"
        )
    except ModelGatewayError as exc:
        failed = ToolResult(
            status=ToolStatus.failed,
            error=ToolError(code=exc.code, message=exc.message, retryable=False),
            warnings=[f"模型调用失败（{exc.code}），未产生任何建议"],
        )
        return StepOutcome(
            artifact_kind="suggestions",
            artifact_name="suggestions.json",
            content={
                "status": "model_failed",
                "error_code": exc.code,
                "message": exc.message,
                "suggestions": [],
            },
            tool_name=PROPOSE_TOOL,
            tool_payload={"error": exc.code},
            tool_result=failed,
            confirmation=ConfirmationDraft(
                kind=ConfirmationKind.suggestion_review,
                title="润色建议未生成",
                summary=(
                    f"模型调用失败（{exc.code}），没有写入任何建议，原稿未改动；"
                    "可稍后通过建议接口重试。"
                ),
                items=[
                    {
                        "id": "model_failed",
                        "label": "模型调用失败",
                        "detail": exc.message,
                        "risk": "high",
                    }
                ],
            ),
        )

    items = [
        {
            "id": row.id,
            "label": row.locator,
            "detail": f"{row.status} / risk {row.risk}",
            "risk": row.risk,
        }
        for row in batch.saved
    ] or [
        {
            "id": "none",
            "label": "没有生成建议",
            "detail": "模型没有返回可用的建议",
            "risk": "low",
        }
    ]
    return StepOutcome(
        artifact_kind="suggestions",
        artifact_name="suggestions.json",
        content={
            "status": "generated",
            "provider": batch.response.provider,
            "model": batch.response.model,
            "degraded": batch.response.degraded,
            "sending_scope": {
                "destination": batch.scope.destination,
                "purpose": batch.scope.purpose,
                "external": batch.scope.external,
                "message_count": batch.scope.message_count,
                "prompt_chars": batch.scope.prompt_chars,
                "paragraphs": [item.locator for item in batch.slices],
            },
            "suggestion_ids": [row.id for row in batch.saved],
            "pending": batch.pending,
            "needs_review": batch.needs_review,
            "skipped": batch.skipped,
        },
        tool_name=PROPOSE_TOOL,
        tool_payload={
            "suggestions": len(batch.saved),
            "needs_review": batch.needs_review,
        },
        tool_result=batch.tool_result,
        confirmation=ConfirmationDraft(
            kind=ConfirmationKind.suggestion_review,
            title="确认润色建议",
            summary=(
                f"生成 {len(batch.saved)} 条建议，其中 {batch.needs_review} 条改动了受保护内容。"
                "逐条接受/拒绝请调用 /api/v1/suggestions/{id}/decision。"
            ),
            items=items,
        ),
    )
