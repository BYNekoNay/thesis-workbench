"""确定性审计接口。

M4-A 起所有文档修改/确认/应用/校验/渲染统一走 ``/api/v1/changesets*``；
本模块只保留只读的 ``/audit/run``（用当前已确认规则包跑一次审计，不写 Artifact）。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field

from app.api.tasks import SessionDep
from app.domain.errors import ConflictError
from app.persistence.artifacts import load_active_ir
from app.persistence.store import TaskStore
from rule_engine import PackStatus, RulePack, audit_document

router = APIRouter(prefix="/api/v1", tags=["analysis"])


class AuditRunOut(BaseModel):
    task_id: str
    report: dict[str, Any]
    counts: dict[str, int]
    checksum: str
    warnings: list[str] = Field(default_factory=list)


@router.post(
    "/tasks/{task_id}/audit/run",
    response_model=AuditRunOut,
    summary="用当前已确认规则包跑一次审计（不写 Artifact）",
)
def run_audit(task_id: str, request: Request, session: SessionDep) -> AuditRunOut:
    store = TaskStore(session)
    store.require_task(task_id)
    row = store.current_rule_pack(task_id)
    if row is None:
        raise ConflictError(
            "该任务还没有规则包：先调用 /rules/school 或上传模板生成规则",
            code="no_rule_pack",
        )
    pack = RulePack.from_dict(row.content)
    if pack.status is not PackStatus.confirmed:
        raise ConflictError(
            f"规则包状态为 {pack.status.value}，确认后才能审计",
            code="rule_pack_not_confirmed",
        )
    ir = load_active_ir(session, task_id, request.app.state.artifact_store)
    report = audit_document(ir, pack)
    warnings: list[str] = []
    if ir.source.media_type == "application/pdf" or ir.source.filename.lower().endswith(".pdf"):
        warnings.append(
            "PDF 来源仅支持文本与结构层面的核查，暂不支持样式、页边距、页眉页脚、"
            "图表题注等版式审计；相关规则在 PDF 文档上不会产生问题项，请下载原文件人工核对。"
        )
    payload = report.to_dict()
    payload["warnings"] = warnings
    return AuditRunOut(
        task_id=task_id,
        report=payload,
        counts=report.counts,
        checksum=report.checksum,
        warnings=warnings,
    )


__all__ = ["router"]
