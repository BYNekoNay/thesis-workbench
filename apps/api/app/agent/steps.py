"""0.1/0.2 演示任务：步骤目录与处理器。

结构检查步骤有两种实现：

- 任务里没有上传文件 → 走 ``mock.inspect_document``，产物标注 mock；
- 任务里上传了 DOCX/PDF → 走真实 ``inspect_document``，逐文件生成 DocumentIR
  并落成 Artifact，产物里 ``"mock": false``。

分支由**任务实际状态**决定，不看配置，也不看模型心情。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field, replace
from typing import Any

from app.agent.suggestion_flow import (
    build_rewrite_request,
    generate_suggestions,
    select_rewrite_slices,
)
from app.domain.confirmation import ConfirmationKind, ConfirmationStatus
from app.domain.errors import ConflictError
from app.models.agent import StepRow, TaskRow
from app.persistence.store import StepSpec, TaskStore
from app.tools.analyze_template import ANALYZE_TOOL
from app.tools.audit_document import AUDIT_TOOL
from app.tools.builtin import MOCK_INSPECT_TOOL
from app.tools.contracts import ToolError, ToolResult, ToolStatus
from app.tools.detect_figures_tables import DETECT_TOOL
from app.tools.inspect_document import INSPECT_TOOL
from app.tools.propose_rewrite import PROPOSE_TOOL
from app.tools.registry import ToolRegistry
from document_ir import DocumentIR, DocumentParseError
from model_gateway import ModelGateway, ModelGatewayError
from rule_engine.models import PackStatus, RulePack, RuleStatus


@dataclass(frozen=True, slots=True)
class StepContext:
    store: TaskStore
    tools: ToolRegistry
    gateway: ModelGateway | None = None


@dataclass(frozen=True, slots=True)
class ConfirmationDraft:
    kind: ConfirmationKind
    title: str
    summary: str
    items: list[dict[str, Any]]


@dataclass(frozen=True, slots=True)
class StepOutcome:
    artifact_kind: str
    artifact_name: str
    content: dict[str, Any]
    confirmation: ConfirmationDraft | None = None
    tool_name: str | None = None
    tool_payload: dict[str, Any] = field(default_factory=dict)
    tool_result: ToolResult | None = None


BASE_STEPS: tuple[StepSpec, ...] = (
    StepSpec(seq=1, name="生成任务计划", kind="plan"),
    StepSpec(seq=2, name="结构检查", kind="inspect"),
    StepSpec(seq=3, name="提取并确认格式规则", kind="rules"),
    StepSpec(seq=4, name="格式审计", kind="audit"),
    StepSpec(seq=5, name="图表/公式/引用关系检查", kind="relations"),
    StepSpec(seq=6, name="汇总交付说明", kind="summarize"),
)

# 只有用户显式选择"内容润色"时才追加：先确认发送范围，再调用模型。
CONTENT_REVIEW_STEPS: tuple[StepSpec, ...] = (
    StepSpec(seq=1, name="生成任务计划", kind="plan"),
    StepSpec(seq=2, name="结构检查", kind="inspect"),
    StepSpec(seq=3, name="提取并确认格式规则", kind="rules"),
    StepSpec(seq=4, name="格式审计", kind="audit"),
    StepSpec(seq=5, name="图表/公式/引用关系检查", kind="relations"),
    StepSpec(seq=6, name="确认润色发送范围", kind="rewrite_scope"),
    StepSpec(seq=7, name="生成润色建议", kind="suggestions"),
    StepSpec(seq=8, name="汇总交付说明", kind="summarize"),
)

DEMO_STEPS = BASE_STEPS


def steps_for(*, content_review: bool) -> tuple[StepSpec, ...]:
    return CONTENT_REVIEW_STEPS if content_review else BASE_STEPS


_STEP_DETAILS = {
    "inspect": "解析上传的文档并给出结构证据",
    "rules": "从模板提取候选规则，等待确认",
    "audit": "按已确认规则审计论文格式",
    "relations": "检查图/表/公式编号与正文引用关系",
    "rewrite_scope": "列出将发送给模型的段落，先确认范围",
    "suggestions": "调用模型生成润色建议（需先确认范围）",
    "summarize": "汇总全部产物与下一步",
}


MOCK_NOTICE = "0.1 演示任务：本版本尚未接入 DOCX/PDF 解析，以下内容不含任何真实格式结论。"


def _plan(task: TaskRow, step: StepRow, ctx: StepContext) -> StepOutcome:
    uploaded = [artifact for artifact in ctx.store.artifacts(task.id) if artifact.storage_path]

    content: dict[str, Any] = {
        "mock": not uploaded,
        "notice": MOCK_NOTICE if not uploaded else "已收到上传文件，结构检查将解析真实文档。",
        "goal": task.goal,
        "source_artifacts": [
            {"artifact_id": item.id, "filename": item.filename, "role": item.role}
            for item in uploaded
        ],
        "planned_steps": [
            {"seq": spec.seq, "name": spec.name, "kind": spec.kind}
            for spec in ctx.store.steps(task.id)
        ],
    }
    items = [
        {
            "id": f"step:{spec.seq}",
            "label": spec.name,
            "detail": _STEP_DETAILS.get(spec.kind, "按计划执行"),
            "risk": "low",
        }
        for spec in ctx.store.steps(task.id)
        if spec.seq > step.seq
    ]
    return StepOutcome(
        artifact_kind="plan",
        artifact_name="plan.json",
        content=content,
        confirmation=ConfirmationDraft(
            kind=ConfirmationKind.task_plan,
            title="确认任务计划",
            summary="确认后 Agent 会按计划继续；拒绝则任务暂停，已有产物全部保留。",
            items=items,
        ),
    )


def _inspect(task: TaskRow, step: StepRow, ctx: StepContext) -> StepOutcome:
    artifact_ids = list(task.source_artifact_ids or [])
    if not artifact_ids:
        return _mock_inspect(task, step, ctx)
    return _inspect_files(task, step, ctx, artifact_ids)


def _mock_inspect(task: TaskRow, step: StepRow, ctx: StepContext) -> StepOutcome:
    result = ctx.tools.invoke(MOCK_INSPECT_TOOL, {"artifact": "thesis.docx"})
    checks = result.data.get("checks") or []

    content: dict[str, Any] = {
        "mock": True,
        "notice": MOCK_NOTICE,
        "tool": MOCK_INSPECT_TOOL,
        "tool_status": result.status.value,
        "confidence": result.confidence,
        "checks": checks,
        "warnings": result.warnings,
        "evidence": [item.model_dump() for item in result.evidence],
    }
    items = [
        {
            "id": check.get("id", "unknown"),
            "label": check.get("id", "unknown"),
            "detail": check.get("detail", ""),
            "risk": "unknown",
        }
        for check in checks
    ]
    return StepOutcome(
        artifact_kind="inspection",
        artifact_name="inspection.json",
        content=content,
        tool_name=MOCK_INSPECT_TOOL,
        tool_payload={"artifact": "thesis.docx", "reads_document": False, "mock": True},
        tool_result=result,
        confirmation=ConfirmationDraft(
            kind=ConfirmationKind.inspection_review,
            title="确认检查结果",
            summary="这些检查项全部处于待人工复核状态，确认后任务进入交付汇总。",
            items=items,
        ),
    )


def _inspect_files(
    task: TaskRow, step: StepRow, ctx: StepContext, artifact_ids: list[str]
) -> StepOutcome:
    files: list[dict[str, Any]] = []
    failures: list[dict[str, Any]] = []
    evidence: list[dict[str, Any]] = []
    warnings: list[str] = []

    for artifact_id in artifact_ids:
        result = ctx.tools.invoke(
            INSPECT_TOOL,
            {"artifact_id": artifact_id},
            idempotency_key=f"{task.id}:{step.id}:{artifact_id}",
            store=ctx.store,
        )
        if result.status is ToolStatus.failed:
            failures.append(
                {
                    "artifact_id": artifact_id,
                    "error": result.error.model_dump() if result.error is not None else None,
                }
            )
            warnings.extend(result.warnings)
            continue

        summary = result.data.get("summary") or {}
        ir = result.data.get("ir") or {}
        filename = str(summary.get("filename") or artifact_id)
        # IR 是本轮的稳定交付物：先落 Artifact，再引用它的哈希。
        ctx.store.record_artifact(
            task_id=task.id,
            step_id=step.id,
            kind="document_ir",
            name=f"{filename}.ir.json",
            content=ir,
        )
        files.append(
            {
                "artifact_id": artifact_id,
                "filename": filename,
                "format": summary.get("format"),
                "page_count": summary.get("page_count"),
                "counts": summary.get("counts"),
                "warnings": list(summary.get("warnings") or []),
                "tool_status": result.status.value,
            }
        )
        evidence.extend(
            {"artifact_id": artifact_id, **item.model_dump()} for item in result.evidence
        )
        warnings.extend(result.warnings)

    if not files:
        first = (failures[0].get("error") or {}) if failures else {}
        raise DocumentParseError(
            str(first.get("code") or "parse_failed"),
            str(first.get("message") or "所有文件解析失败"),
            details={"failures": failures},
        )

    content: dict[str, Any] = {
        "mock": False,
        "files": files,
        "failures": failures,
        "evidence": evidence[:20],
        "totals": {"files": len(files), "failed": len(failures)},
    }
    items = [
        {
            "id": file["artifact_id"],
            "label": file["filename"],
            "detail": (
                f"格式 {file.get('format')}；"
                f"段落 {((file.get('counts') or {}).get('paragraph')) or 0}；"
                f"表格 {((file.get('counts') or {}).get('table')) or 0}"
            ),
            "risk": "unknown" if file.get("warnings") else "low",
        }
        for file in files
    ]
    aggregate = ToolResult(
        status=ToolStatus.needs_review if (warnings or failures) else ToolStatus.succeeded,
        data={"files": len(files), "failed": len(failures)},
        warnings=warnings or ["结构解析完成，但格式结论仍需人工确认"],
    )
    return StepOutcome(
        artifact_kind="inspection",
        artifact_name="inspection.json",
        content=content,
        tool_name=INSPECT_TOOL,
        tool_payload={"files": len(files), "failed": len(failures), "mock": False},
        tool_result=aggregate,
        confirmation=ConfirmationDraft(
            kind=ConfirmationKind.inspection_review,
            title="确认检查结果与文件角色",
            summary="确认文件角色和结构摘要；下一步会生成交付汇总。",
            items=items,
        ),
    )


def _skipped(artifact_name: str, kind: str, reason: str) -> StepOutcome:
    return StepOutcome(
        artifact_kind=kind,
        artifact_name=artifact_name,
        content={"skipped": True, "reason": reason},
    )


def _ir_artifact(ctx: StepContext, task_id: str, filename: str | None):
    if not filename:
        return None
    target = f"{filename}.ir.json"
    for artifact in ctx.store.artifacts(task_id):
        if artifact.kind == "document_ir" and artifact.name == target:
            return artifact
    return None


def _rules(task: TaskRow, step: StepRow, ctx: StepContext) -> StepOutcome:
    templates = [a for a in ctx.store.artifacts(task.id) if a.role == "template"]
    if not templates:
        return _skipped("rules.json", "rule_pack", "未上传学校模板，跳过规则提取")

    template = templates[0]
    ir_row = _ir_artifact(ctx, task.id, template.filename)
    if ir_row is None:
        return _skipped(
            "rules.json", "rule_pack", f"模板 {template.filename} 尚未解析，无法提取规则"
        )

    result = ctx.tools.invoke(ANALYZE_TOOL, {"ir": ir_row.content})
    if result.error is not None:
        raise RuntimeError(f"{result.error.code}: {result.error.message}")
    if result.status is ToolStatus.failed:
        raise RuntimeError("规则提取失败，但工具没有返回错误详情")

    pack = RulePack.from_dict(result.data["pack"])
    current = ctx.store.current_rule_pack(task.id)
    version = (current.version + 1) if current is not None else 1
    pack = replace(
        pack,
        pack_id=f"rp_{task.id}",
        version=version,
        status=PackStatus.draft,
        parent_version=current.version if current is not None else None,
    )
    ctx.store.save_rule_pack(
        task_id=task.id,
        pack=pack,
        status=PackStatus.draft.value,
        version=version,
        parent_version=pack.parent_version,
    )
    task.rule_pack_id = pack.pack_id
    task.rule_pack_version = version
    ctx.store.touch(task)

    content: dict[str, Any] = {
        "mock": False,
        "rule_pack": {
            "id": pack.pack_id,
            "version": pack.version,
            "checksum": pack.checksum,
            "status": pack.status.value,
        },
        "rule_count": len(pack.rules),
        "rules": [rule.to_dict() for rule in pack.rules.values()],
        "conflicts": {
            path: [rule.to_dict() for rule in items] for path, items in pack.conflicts.items()
        },
    }
    items = [
        {
            "id": path,
            "label": path,
            "detail": f"{rule.value}（{rule.status.value}，置信度 {rule.source.confidence}）",
            "risk": "unknown" if rule.status is RuleStatus.needs_review else "low",
        }
        for path, rule in list(pack.rules.items())[:50]
    ]
    return StepOutcome(
        artifact_kind="rule_pack",
        artifact_name="rules.json",
        content=content,
        tool_name=ANALYZE_TOOL,
        tool_payload={"rules": len(pack.rules), "version": version},
        tool_result=result,
        confirmation=ConfirmationDraft(
            kind=ConfirmationKind.rule_batch,
            title="确认格式规则",
            summary="这些规则来自模板观察值，不是学校书面规定；确认后才会用于审计。",
            items=items,
        ),
    )


def _audit(task: TaskRow, step: StepRow, ctx: StepContext) -> StepOutcome:
    pack_row = ctx.store.current_rule_pack(task.id)
    if pack_row is None:
        return _skipped("audit.json", "audit_report", "没有规则包，跳过格式审计")
    if pack_row.status != PackStatus.confirmed.value:
        return _skipped("audit.json", "audit_report", "规则包尚未确认，未确认的规则不能用于审计")

    theses = [a for a in ctx.store.artifacts(task.id) if a.role == "thesis"]
    if not theses:
        return _skipped("audit.json", "audit_report", "未上传论文，跳过格式审计")

    ir_row = _ir_artifact(ctx, task.id, theses[0].filename)
    if ir_row is None:
        return _skipped("audit.json", "audit_report", "论文尚未解析，无法审计")

    result = ctx.tools.invoke(AUDIT_TOOL, {"ir": ir_row.content, "rule_pack": pack_row.content})
    if result.error is not None:
        raise RuntimeError(f"{result.error.code}: {result.error.message}")
    if result.status is ToolStatus.failed:
        raise RuntimeError("审计失败，但工具没有返回错误详情")

    report = result.data["report"]
    counts = report["counts"]
    findings = report["findings"]
    content: dict[str, Any] = {
        "mock": False,
        "rule_pack": report["rule_pack"],
        "counts": counts,
        "checksum": report["checksum"],
        "findings": findings,
    }
    items = [
        {
            "id": finding["id"],
            "label": f"{finding['severity']} {finding['rule_path']}",
            "detail": finding["message"],
            "risk": "high" if finding["severity"] in {"P0", "P1"} else "medium",
        }
        for finding in findings[:20]
    ]
    if not items:
        items = [
            {
                "id": "none",
                "label": "未发现问题",
                "detail": "没有违反已确认规则的地方",
                "risk": "low",
            }
        ]
    return StepOutcome(
        artifact_kind="audit_report",
        artifact_name="audit.json",
        content=content,
        tool_name=AUDIT_TOOL,
        tool_payload={
            "findings": len(findings),
            "p1": counts.get("P1", 0),
            "p2": counts.get("P2", 0),
        },
        tool_result=result,
        confirmation=ConfirmationDraft(
            kind=ConfirmationKind.audit_review,
            title="确认审计结果",
            summary=(
                f"P0 {counts.get('P0', 0)} / P1 {counts.get('P1', 0)} / "
                f"P2 {counts.get('P2', 0)} / P3 {counts.get('P3', 0)}"
            ),
            items=items,
        ),
    )


def _thesis_ir(task: TaskRow, ctx: StepContext) -> tuple[DocumentIR | None, str | None]:
    thesis = next(
        (item for item in ctx.store.artifacts(task.id) if item.role == "thesis" and item.filename),
        None,
    )
    if thesis is None:
        return None, "未上传论文"
    ir_row = _ir_artifact(ctx, task.id, thesis.filename)
    if ir_row is None:
        return None, "论文尚未解析"
    try:
        return DocumentIR.from_dict(ir_row.content), None
    except DocumentParseError as exc:
        return None, str(exc)


def _relations(task: TaskRow, step: StepRow, ctx: StepContext) -> StepOutcome:
    ir, reason = _thesis_ir(task, ctx)
    if ir is None:
        return _skipped("relations.json", "relations", f"{reason}，跳过图表/公式/引用关系检查")

    result = ctx.tools.invoke(DETECT_TOOL, {"ir": ir.to_dict()})
    if result.error is not None:
        raise RuntimeError(f"{result.error.code}: {result.error.message}")
    if result.status is ToolStatus.failed:
        raise RuntimeError("关系检查失败，但工具没有返回错误详情")

    report = result.data["report"]
    counts = report["counts"]
    issues = report["issues"]
    items = [
        {
            "id": f"{index}:{issue['code']}",
            "label": issue["code"],
            "detail": issue["message"],
            "risk": "high" if issue["severity"] in {"P0", "P1"} else "medium",
        }
        for index, issue in enumerate(issues[:20])
    ] or [
        {
            "id": "none",
            "label": "未发现问题",
            "detail": "图/表/公式编号与正文引用一致",
            "risk": "low",
        }
    ]
    return StepOutcome(
        artifact_kind="relations",
        artifact_name="relations.json",
        content={
            "mock": False,
            "counts": counts,
            "issues": issues,
            "checksum": report["checksum"],
        },
        tool_name=DETECT_TOOL,
        tool_payload={
            "issues": len(issues),
            "needs_review": counts.get("needs_review", 0),
        },
        tool_result=result,
        confirmation=ConfirmationDraft(
            kind=ConfirmationKind.relations_review,
            title="确认图表/公式/引用关系",
            summary=(
                f"发现 {len(issues)} 个问题"
                f"（P1 {counts.get('P1', 0)} / P2 {counts.get('P2', 0)} / "
                f"P3 {counts.get('P3', 0)}）。"
            ),
            items=items,
        ),
    )


def _rewrite_scope(task: TaskRow, step: StepRow, ctx: StepContext) -> StepOutcome:
    ir, reason = _thesis_ir(task, ctx)
    if ir is None:
        return _skipped("rewrite_scope.json", "rewrite_scope", f"{reason}，跳过润色")

    try:
        slices = select_rewrite_slices(ir)
    except ConflictError:
        return _skipped("rewrite_scope.json", "rewrite_scope", "没有可润色的正文段落")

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


def _suggestions(task: TaskRow, step: StepRow, ctx: StepContext) -> StepOutcome:
    scope_confirmation = next(
        (
            item
            for item in reversed(ctx.store.confirmations(task.id))
            if item.kind == ConfirmationKind.rewrite_scope.value
        ),
        None,
    )
    if scope_confirmation is None:
        return _skipped("suggestions.json", "suggestions", "没有发送范围确认，跳过润色")
    if scope_confirmation.status == ConfirmationStatus.rejected.value:
        return _skipped("suggestions.json", "suggestions", "用户拒绝了发送范围，未调用模型")

    ir, reason = _thesis_ir(task, ctx)
    if ir is None:
        return _skipped("suggestions.json", "suggestions", f"{reason}，跳过润色")
    if ctx.gateway is None:
        return _skipped("suggestions.json", "suggestions", "未配置模型网关，跳过润色")

    paragraph_ids = [str(item["id"]) for item in scope_confirmation.items if item.get("id")]
    # SQLite 只允许一个写事务；模型审计记录走独立的 Session。先把已完成的事件
    # 落盘并释放写锁，否则审计写入会一直等锁直到超时。步骤若在调用模型时崩溃，
    # 仍会停在 running，由既有的 stale-step 恢复逻辑改回 pending。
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
        return _skipped("suggestions.json", "suggestions", "选中的段落已不可用或没有可润色内容")
    except ModelGatewayError as exc:
        # 模型故障不把任务打成 failed：记录原因、停下等人工决定，稍后可走 API 重试。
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


def _summarize(task: TaskRow, step: StepRow, ctx: StepContext) -> StepOutcome:
    artifacts = ctx.store.artifacts(task.id)
    content: dict[str, Any] = {
        "mock": not any(artifact.storage_path for artifact in artifacts),
        "goal": task.goal,
        "artifacts": [
            {"name": item.name, "kind": item.kind, "sha256": item.sha256, "role": item.role}
            for item in artifacts
        ],
        "next": "修复计划与润色建议仍需逐条确认；原稿不会被自动改写。",
    }
    return StepOutcome(
        artifact_kind="summary",
        artifact_name="delivery.json",
        content=content,
    )


STEP_HANDLERS: dict[str, Callable[[TaskRow, StepRow, StepContext], StepOutcome]] = {
    "plan": _plan,
    "inspect": _inspect,
    "rules": _rules,
    "audit": _audit,
    "relations": _relations,
    "rewrite_scope": _rewrite_scope,
    "suggestions": _suggestions,
    "summarize": _summarize,
}


__all__ = [
    "BASE_STEPS",
    "CONTENT_REVIEW_STEPS",
    "DEMO_STEPS",
    "MOCK_NOTICE",
    "STEP_HANDLERS",
    "ConfirmationDraft",
    "StepContext",
    "StepOutcome",
    "steps_for",
]
