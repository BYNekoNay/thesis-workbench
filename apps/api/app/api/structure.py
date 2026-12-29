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


class CaptionDiagnosisOut(BaseModel):
    id: str
    locator: str
    kind: Literal["figure", "table"]
    textbox: bool = False
    textbox_index: int | None = None
    old_number: str
    new_number: str
    chapter: int | None = None
    seq: int
    current_text: str
    suggested_text: str
    action: Literal["keep", "renumber"]
    reason: str


class CaptionReferenceOut(BaseModel):
    id: str
    locator: str
    kind: Literal["figure", "table"]
    old_number: str
    new_number: str
    caption_id: str
    caption_locator: str
    occurrence_index: int = 0
    start: int
    end: int
    current_token: str
    suggested_token: str
    replacement_text: str
    current_text: str
    suggested_text: str
    reason: str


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
    captions: list[CaptionDiagnosisOut] = Field(default_factory=list)
    caption_references: list[CaptionReferenceOut] = Field(default_factory=list)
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


class CaptionApplyItemIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str | None = Field(default=None, description="诊断 captions/caption_references 中的条目 id")
    locator: str | None = Field(default=None, description="段落 locator（未传 id 时使用）")
    accepted: bool = Field(default=True, description="是否勾选应用该条")
    textbox: bool | None = Field(default=None, description="是否图形文本框题注（可选过滤）")
    textbox_index: int | None = Field(default=None, description="图形文本框序号（可选过滤）")
    occurrence_index: int | None = Field(default=None, description="引用出现序号（可选过滤）")


class StructureApplyIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    diagnosis_id: str | None = Field(default=None, description="诊断快照 id；为空取最近一次")
    items: list[StructureApplyItemIn] | None = Field(
        default=None, description="用户确认后的标题条目；为空则应用全部须改动标题"
    )
    captions: list[CaptionApplyItemIn] | None = Field(
        default=None, description="用户确认后的图表题注条目；为空默认应用全部题注重编号"
    )
    caption_references: list[CaptionApplyItemIn] | None = Field(
        default=None, description="用户确认后的正文图表引用联动条目；为空默认应用全部"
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


class RelationsSummaryOut(BaseModel):
    duplicate_number: int = 0
    caption_chapter_mismatch: int = 0
    numbering_gap: int = 0
    out_of_order: int = 0
    dangling_citation: int = 0
    caption_without_object: int = 0
    total_issues: int = 0
    issue_counts: dict[str, int] = Field(default_factory=dict)
    figures: int = 0
    tables: int = 0
    captions: int = 0
    citations: int = 0
    issues: list[dict[str, Any]] = Field(default_factory=list)


class StructureApplyOut(BaseModel):
    task_id: str
    diagnosis_id: str
    base_artifact_id: str
    artifact: ApplyArtifactOut
    redline: RedlineBriefOut
    applied_headings: list[AppliedHeadingOut] = Field(default_factory=list)
    skipped_headings: list[SkippedHeadingOut] = Field(default_factory=list)
    applied_captions: list[dict[str, Any]] = Field(default_factory=list)
    skipped_captions: list[dict[str, Any]] = Field(default_factory=list)
    applied_caption_references: list[dict[str, Any]] = Field(default_factory=list)
    skipped_caption_references: list[dict[str, Any]] = Field(default_factory=list)
    relations_summary: RelationsSummaryOut | None = None
    toc_refreshed: bool = False
    toc_refresh_method: Literal["word_com", "libreoffice", "dirty_flag_only"] = "dirty_flag_only"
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
        max_tokens=request.app.state.settings.structure_diagnose_max_tokens,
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
        captions=(
            [item.model_dump(exclude_none=True) for item in payload.captions]
            if payload.captions is not None
            else None
        ),
        caption_references=(
            [item.model_dump(exclude_none=True) for item in payload.caption_references]
            if payload.caption_references is not None
            else None
        ),
    )
    session.commit()
    return StructureApplyOut.model_validate(result)


__all__ = [
    "CaptionApplyItemIn",
    "CaptionDiagnosisOut",
    "CaptionReferenceOut",
    "RelationsSummaryOut",
    "StructureApplyIn",
    "StructureApplyItemIn",
    "StructureApplyOut",
    "StructureDiagnoseOut",
    "router",
]
