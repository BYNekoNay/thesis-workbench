"""格式规则提取步骤。"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from app.agent.step_handlers.common import (
    ConfirmationDraft,
    StepContext,
    StepOutcome,
    get_ir_artifact,
    skipped_outcome,
)
from app.domain.confirmation import ConfirmationKind
from app.models.agent import StepRow, TaskRow
from app.tools.analyze_template import ANALYZE_TOOL
from app.tools.contracts import ToolStatus
from rule_engine.models import PackStatus, RulePack, RuleStatus


def rules_step(task: TaskRow, step: StepRow, ctx: StepContext) -> StepOutcome:
    templates = [a for a in ctx.store.artifacts(task.id) if a.role == "template"]
    if not templates:
        return skipped_outcome("rules.json", "rule_pack", "未上传学校模板，跳过规则提取")

    template = templates[0]
    ir_row = get_ir_artifact(ctx, task.id, template.filename, template.sha256)
    if ir_row is None:
        return skipped_outcome(
            "rules.json", "rule_pack", f"模板 {template.filename} 尚未解析，无法提取规则"
        )

    result = ctx.tools.invoke(ANALYZE_TOOL, {"ir": ir_row.content})
    if result.error is not None:
        raise RuntimeError(f"{result.error.code}: {result.error.message}")
    if result.status is ToolStatus.failed:
        raise RuntimeError("规则提取失败，但工具没有返回错误详情")

    pack = RulePack.from_dict(result.data["pack"])
    # 规则包的模板指纹绑定源模板 DOCX 的哈希，而不是 IR 产物自身的哈希。
    template_sha256 = str(template.sha256 or "")
    artifacts = ctx.store.artifacts(task.id)
    existing_artifact = next(
        (item for item in artifacts if item.kind == "rule_pack" and item.name == "rules.json"),
        None,
    )
    existing_sha = (
        str((existing_artifact.content or {}).get("template_sha256") or "")
        if existing_artifact is not None
        else ""
    )
    same_template = bool(template_sha256 and existing_sha == template_sha256)
    current = ctx.store.current_rule_pack(task.id)
    if current is not None and current.status == PackStatus.confirmed.value:
        return skipped_outcome("rules.json", "rule_pack", "规则包已确认，跳过重复提取")
    if current is not None and (
        same_template or (existing_artifact is None and task.rule_pack_version == current.version)
    ):
        pack = RulePack.from_dict(current.content)
        version = current.version
    else:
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
        "template_sha256": template_sha256,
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
