"""v1.4.0-alpha：AI 全文结构诊断与批量安全落盘 API。"""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.api.tasks import SessionDep
from app.persistence.model_calls import SessionModelCallRecorder, SqlModelCallRecorder
from app.services.structure import apply_task_structure, diagnose_task_structure
from docx_engine.text_diff import DiffSummary, MediaIntegrity

router = APIRouter(prefix="/api/v1/tasks", tags=["structure"])

SectionRole = Literal["cover", "front_matter", "body", "back_matter"]
HeadingLevel = Literal[1, 2, 3]
HeadingAction = Literal["keep", "restyle", "rename", "restyle_and_rename"]


class SectionRoleOut(BaseModel):
    section_index: int
    role: SectionRole
    reason: str


class HeadingDiagnosisOut(BaseModel):
    locator: str
    level: HeadingLevel
    current_text: str
    suggested_text: str
    action: HeadingAction
    reason: str


class OutlineNodeOut(BaseModel):
    locator: str
    level: HeadingLevel
    current_text: str
    suggested_text: str
    action: HeadingAction
    reason: str
    children: list[OutlineNodeOut] = Field(default_factory=list)


OutlineNodeOut.model_rebuild()


class StructureDiagnosisOut(BaseModel):
    sections: list[SectionRoleOut]
    headings: list[HeadingDiagnosisOut]
    non_body_locators: list[str]


class TokenUsageOut(BaseModel):
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    cost_usd: float = 0.0


class ArtifactBriefOut(BaseModel):
    id: str
    kind: str
    name: str
    sha256: str
    size_bytes: int
    filename: str | None = None
    media_type: str | None = None
    origin: str = "derived"
    parent_artifact_id: str | None = None
    download_path: str | None = None


class DiagnoseArtifactOut(ArtifactBriefOut):
    confirmed: bool = False
    created_at: str | None = None


class StructureDiagnoseOut(BaseModel):
    task_id: str
    diagnosis_id: str
    diagnosis_artifact: ArtifactBriefOut
    base_artifact_id: str
    base_sha256: str
    document_sha256: str
    provider: str
    model: str
    model_version: str | None = None
    degraded: bool = False
    attempts: int = 1
    token_usage: TokenUsageOut
    total_tokens: int = 0
    latency_ms: float = 0.0
    elapsed_ms: float = 0.0
    sections: list[SectionRoleOut] = Field(default_factory=list)
    headings: list[HeadingDiagnosisOut] = Field(default_factory=list)
    non_body_locators: list[str] = Field(default_factory=list)
    outline: list[OutlineNodeOut] = Field(default_factory=list)
    diagnosis: StructureDiagnosisOut
    validation_warnings: list[str] = Field(default_factory=list)


class StructureApplyItemIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    locator: str = Field(min_length=1, description="诊断 headings 中的段落 locator")
    accepted: bool = Field(default=True, description="是否勾选应用该条")
    level: HeadingLevel | None = Field(default=None, description="可选微调后的标题层级 1/2/3")
    suggested_text: str | None = Field(
        default=None, description="可选微调后的标题文本（核心文字必须与原标题一致）"
    )


class StructureApplyIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    diagnosis_id: str | None = Field(default=None, description="诊断快照 id；为空取最近一次")
    items: list[StructureApplyItemIn] | None = Field(
        default=None, description="用户确认后的标题条目；为空则应用全部须改动标题"
    )


class ApplyArtifactOut(ArtifactBriefOut):
    reused: bool = False


class RedlineBriefOut(ArtifactBriefOut):
    changed: bool = False
    text_changes: int = 0
    format_changes: int = 0
    skipped_complex: int = 0


class AppliedHeadingOut(BaseModel):
    locator: str
    old_text: str
    new_text: str
    old_level: int | None = None
    new_level: HeadingLevel
    style_name: str | None = None
    rewritten: bool = False
    restyled: bool = False


class SkippedHeadingOut(BaseModel):
    locator: str
    reason: str


class ApplyDiffOut(BaseModel):
    summary: DiffSummary


class ApplyAuditOut(BaseModel):
    artifact_id: str
    rule_pack: dict[str, Any] | None = None
    counts: dict[str, int] = Field(default_factory=dict)
    checksum: str | None = None
    findings: list[dict[str, Any]] = Field(default_factory=list)
    total: int = 0
    fixable_count: int = 0


class ApplySafetyOut(BaseModel):
    media_intact: bool = True
    lost_objects_count: int = 0
    media_integrity: MediaIntegrity
    body_deleted_chars: int = 0
    object_loss_detected: bool = False
    paragraph_count_before: int = 0
    paragraph_count_after: int = 0


class StructureApplyOut(BaseModel):
    task_id: str
    diagnosis_id: str
    base_artifact_id: str
    artifact: ApplyArtifactOut
    redline: RedlineBriefOut
    applied_headings: list[AppliedHeadingOut] = Field(default_factory=list)
    skipped_headings: list[SkippedHeadingOut] = Field(default_factory=list)
    skipped: list[dict[str, Any]] = Field(default_factory=list)
    changes: list[dict[str, Any]] = Field(default_factory=list)
    structure_changes: list[dict[str, Any]] = Field(default_factory=list)
    op_counts: dict[str, int] = Field(default_factory=dict)
    diff: ApplyDiffOut
    diff_summary: DiffSummary
    audit: ApplyAuditOut
    safety: ApplySafetyOut
    elapsed_ms: float = 0.0


def _gateway_for_request(request: Request, session: Session) -> Any:
    gateway = request.app.state.model_gateway
    base_recorder = getattr(gateway, "recorder", None)
    if isinstance(base_recorder, SqlModelCallRecorder):
        return gateway.with_recorder(
            SessionModelCallRecorder(
                session, billing_config=getattr(request.app.state, "billing_config", None)
            )
        )
    return gateway


@router.post(
    "/{task_id}/structure/diagnose",
    response_model=StructureDiagnoseOut,
    summary="AI 全文结构诊断（节角色/标题层级与编号笔误/非正文区块，带逻辑自检与自纠）",
)
def structure_diagnose(
    task_id: str,
    request: Request,
    session: SessionDep,
) -> StructureDiagnoseOut:
    result = diagnose_task_structure(
        session,
        task_id,
        request.app.state.artifact_store,
        _gateway_for_request(request, session),
    )
    session.commit()
    return StructureDiagnoseOut.model_validate(result)


@router.post(
    "/{task_id}/structure/apply",
    response_model=StructureApplyOut,
    summary="确认大纲后批量安全落盘（标题样式/编号文本 → 排版规则 → 修订对比稿 → 复审）",
)
def structure_apply(
    task_id: str,
    payload: StructureApplyIn,
    request: Request,
    session: SessionDep,
) -> StructureApplyOut:
    max_bytes = int(request.app.state.settings.max_upload_mb) * 1024 * 1024
    result = apply_task_structure(
        session,
        task_id,
        request.app.state.artifact_store,
        max_bytes,
        diagnosis_id=payload.diagnosis_id,
        items=[item.model_dump() for item in payload.items] if payload.items is not None else None,
    )
    session.commit()
    return StructureApplyOut.model_validate(result)


__all__ = [
    "StructureApplyIn",
    "StructureApplyItemIn",
    "StructureApplyOut",
    "StructureDiagnoseOut",
    "router",
]
