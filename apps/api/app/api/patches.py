"""修复计划 API：draft → confirm → apply → verify → render。

门禁（0.4 验收）：
- 未确认的计划不能 apply，也不能产出任何派生 Artifact；
- apply 前校验原稿哈希，apply 后原稿哈希不变；
- 重复 apply 返回同一份派生 Artifact（幂等）；
- 渲染能力缺失时返回 409 `render_unavailable`，不伪造页面。
"""

from __future__ import annotations

import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field

from app.api.tasks import ArtifactOut, SessionDep, artifact_out
from app.core.errors import ApiError
from app.domain.errors import ConflictError, NotFoundError
from app.domain.events import Actor, EventType, PendingEvent
from app.models.agent import ArtifactRow, PatchPlanRow
from app.persistence.store import TaskStore, new_id, utcnow
from docx_engine import parse_docx
from docx_engine.patches import PatchError, PatchOperation, apply_patch
from render_engine import RenderUnavailable, render_docx
from rule_engine import AuditReport, RulePack, audit_document

router = APIRouter(prefix="/api/v1", tags=["patches"])

FIXABLE_PREFIXES = (
    "page.margins.",
    "styles.body.size_pt",
    "styles.body.font_cn",
    "styles.heading_1.size_pt",
)


class PatchPlanOut(BaseModel):
    id: str
    task_id: str
    status: str
    base_artifact_id: str
    base_sha256: str
    operations: list[dict[str, Any]]
    skipped: list[dict[str, Any]]
    applied_artifact_id: str | None = None
    created_at: str
    confirmed_at: str | None = None


class CreatePatchPlanIn(BaseModel):
    rule_paths: list[str] = Field(default_factory=list)


class ApplyOut(BaseModel):
    plan: PatchPlanOut
    artifact: ArtifactOut
    changes: list[dict[str, Any]]
    artifact_sha256: str


class VerifyOut(BaseModel):
    plan_id: str
    resolved: list[dict[str, Any]]
    remaining: list[dict[str, Any]]
    needs_review: list[dict[str, Any]]
    counts: dict[str, int]
    checksum: str


class RenderOut(BaseModel):
    artifact: ArtifactOut
    page_count: int


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    aware = value if value.tzinfo else value.replace(tzinfo=UTC)
    return aware.astimezone(UTC).isoformat().replace("+00:00", ":00Z".replace(":00", ""))


def _plan_out(row: PatchPlanRow) -> PatchPlanOut:
    return PatchPlanOut(
        id=row.id,
        task_id=row.task_id,
        status=row.status,
        base_artifact_id=row.base_artifact_id,
        base_sha256=row.base_sha256,
        operations=list(row.operations),
        skipped=list(row.skipped),
        applied_artifact_id=row.applied_artifact_id,
        created_at=row.created_at.isoformat(),
        confirmed_at=row.confirmed_at.isoformat() if row.confirmed_at else None,
    )


def _artifact_by_name(store: TaskStore, task_id: str, name: str) -> ArtifactRow | None:
    return next((row for row in store.artifacts(task_id) if row.name == name), None)


def _context(session, task_id: str) -> tuple[Any, ArtifactRow, dict[str, Any], RulePack]:
    store = TaskStore(session)
    task = store.require_task(task_id)
    thesis = next(
        (row for row in store.artifacts(task_id) if row.role == "thesis" and row.storage_path),
        None,
    )
    if thesis is None:
        raise ConflictError("没有可修复的论文原稿", code="no_thesis_artifact")
    audit_row = _artifact_by_name(store, task_id, "audit.json")
    if audit_row is None or audit_row.content.get("skipped"):
        raise ConflictError("还没有可用的审计报告", code="audit_missing")
    pack_row = store.current_rule_pack(task_id)
    if pack_row is None or pack_row.status != "confirmed":
        raise ConflictError("规则包尚未确认", code="rule_pack_not_confirmed")
    return task, thesis, audit_row.content, RulePack.from_dict(pack_row.content)


def _build_operations(
    findings: list[dict[str, Any]], selected: set[str]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    ops: dict[tuple[str, str], dict[str, Any]] = {}
    skipped: list[dict[str, Any]] = []
    for finding in findings:
        path = finding["rule_path"]
        if not finding.get("fixable") or not path.startswith(FIXABLE_PREFIXES):
            skipped.append(
                {
                    "rule_path": path,
                    "locator": finding.get("locator"),
                    "message": finding.get("message"),
                    "reason": "该问题不支持自动修复，需要人工处理",
                }
            )
            continue
        if selected and path not in selected:
            skipped.append(
                {
                    "rule_path": path,
                    "locator": finding.get("locator"),
                    "message": finding.get("message"),
                    "reason": "未在本计划中选择",
                }
            )
            continue

        locator = str(finding["locator"])
        if path.startswith("page.margins."):
            side = path.removeprefix("page.margins.").removesuffix("_mm")
            key = ("set_margins", locator)
            existing = ops.get(key)
            value = dict(existing["new_value"]) if existing else {}
            value[side] = finding["expected"]
            ops[key] = {
                "op": "set_margins",
                "target_locator": locator,
                "old_value": existing["old_value"] if existing else {},
                "new_value": value,
                "rule_id": path,
                "confidence": 1.0,
            }
            continue

        spec = (
            {"size_pt": finding["expected"]}
            if path.endswith("size_pt")
            else {"font_cn": finding["expected"]}
        )
        key = ("set_run_font", locator)
        existing = ops.get(key)
        merged = {**(existing["new_value"] if existing else {}), **spec}
        ops[key] = {
            "op": "set_run_font",
            "target_locator": locator,
            "old_value": existing["old_value"] if existing else finding.get("current"),
            "new_value": merged,
            "rule_id": existing["rule_id"] if existing else path,
            "confidence": 1.0,
        }
    return list(ops.values()), skipped


@router.post(
    "/tasks/{task_id}/patch-plans",
    response_model=PatchPlanOut,
    status_code=201,
    summary="根据审计结果生成修复计划（draft）",
)
def create_patch_plan(
    task_id: str, payload: CreatePatchPlanIn, session: SessionDep
) -> PatchPlanOut:
    task, thesis, audit, _pack = _context(session, task_id)
    operations, skipped = _build_operations(
        list(audit.get("findings") or []), set(payload.rule_paths)
    )
    if not operations:
        raise ConflictError(
            "没有可自动修复的问题", code="nothing_to_fix", details={"skipped": len(skipped)}
        )
    store = TaskStore(session)
    row = store.create_patch_plan(
        task_id=task.id,
        base_artifact_id=thesis.id,
        base_sha256=thesis.sha256,
        operations=operations,
        skipped=skipped,
    )
    session.commit()
    return _plan_out(row)


@router.get("/patch-plans/{plan_id}", response_model=PatchPlanOut, summary="查看修复计划")
def get_patch_plan(plan_id: str, session: SessionDep) -> PatchPlanOut:
    return _plan_out(TaskStore(session).get_patch_plan(plan_id))


@router.post("/patch-plans/{plan_id}/confirm", response_model=PatchPlanOut, summary="确认修复计划")
def confirm_patch_plan(plan_id: str, session: SessionDep) -> PatchPlanOut:
    store = TaskStore(session)
    store.get_patch_plan(plan_id)
    row = store.confirm_patch_plan(plan_id)
    session.commit()
    return _plan_out(row)


@router.post("/patch-plans/{plan_id}/apply", response_model=ApplyOut, summary="应用到副本（幂等）")
def apply_patch_plan(plan_id: str, request: Request, session: SessionDep) -> ApplyOut:
    store = TaskStore(session)
    row = store.get_patch_plan(plan_id)
    storage = request.app.state.artifact_store
    max_bytes = int(request.app.state.settings.max_upload_mb) * 1024 * 1024

    if row.status == "draft":
        raise ConflictError("修复计划尚未确认，不能应用", code="plan_not_confirmed")
    if row.applied_artifact_id:
        artifact = session.get(ArtifactRow, row.applied_artifact_id)
        if artifact is None:
            raise NotFoundError("派生 Artifact", row.applied_artifact_id)
        result = row.result or {}
        return ApplyOut(
            plan=_plan_out(row),
            artifact=artifact_out(artifact),
            changes=list(result.get("changes") or []),
            artifact_sha256=artifact.sha256,
        )

    base = session.get(ArtifactRow, row.base_artifact_id)
    if base is None or base.storage_path is None:
        raise NotFoundError("原稿 Artifact", row.base_artifact_id)
    source = storage.resolve(base.storage_path)
    import hashlib

    if hashlib.sha256(source.read_bytes()).hexdigest() != row.base_sha256:
        raise ConflictError("原稿哈希与计划基线不一致", code="artifact_integrity_error")

    operations = [PatchOperation.from_dict(item) for item in row.operations]
    try:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "patched.docx"
            outcome = apply_patch(source=source, target=target, operations=operations)
            with target.open("rb") as handle:
                stored = storage.save(
                    row.task_id, f"{row.id}.patched.docx", handle, max_bytes=max_bytes
                )
    except PatchError as exc:
        raise ApiError(exc.code, exc.message, status_code=422, details=exc.details) from exc

    artifact = ArtifactRow(
        id=new_id("art"),
        task_id=row.task_id,
        step_id=None,
        kind="patched_docx",
        name=f"{row.id}:patched.docx",
        sha256=stored.sha256,
        size_bytes=stored.size_bytes,
        content={"base_artifact_id": base.id, "base_sha256": row.base_sha256},
        confirmed=False,
        role=None,
        filename=f"{row.id}.patched.docx",
        media_type=stored.media_type,
        storage_path=stored.relative_path,
        origin="derived",
        created_at=utcnow(),
    )
    session.add(artifact)
    session.flush()
    store.mark_patch_plan_applied(
        row.id,
        artifact_id=artifact.id,
        result={"changes": list(outcome.changes), "sha256": outcome.sha256},
    )
    store.append_event(
        row.task_id,
        PendingEvent(
            type=EventType.artifact_created,
            payload={
                "artifact_id": artifact.id,
                "name": artifact.name,
                "kind": artifact.kind,
                "sha256": artifact.sha256,
                "origin": "derived",
                "base_sha256": row.base_sha256,
            },
            actor=Actor.agent,
        ),
    )
    session.commit()
    return ApplyOut(
        plan=_plan_out(row),
        artifact=artifact_out(artifact),
        changes=list(outcome.changes),
        artifact_sha256=artifact.sha256,
    )


@router.post("/patch-plans/{plan_id}/verify", response_model=VerifyOut, summary="重新解析并复核")
def verify_patch_plan(plan_id: str, request: Request, session: SessionDep) -> VerifyOut:
    store = TaskStore(session)
    row = store.get_patch_plan(plan_id)
    if not row.applied_artifact_id:
        raise ConflictError("计划尚未应用，无可复核的派生文件", code="plan_not_applied")
    artifact = session.get(ArtifactRow, row.applied_artifact_id)
    if artifact is None or artifact.storage_path is None:
        raise NotFoundError("派生 Artifact", row.applied_artifact_id)

    storage = request.app.state.artifact_store
    derived = storage.resolve(artifact.storage_path)
    ir = parse_docx(
        derived,
        filename=artifact.filename or artifact.name,
        sha256=artifact.sha256,
        size_bytes=artifact.size_bytes,
    )

    _task, _thesis, audit, pack = _context(session, row.task_id)
    report: AuditReport = audit_document(ir, pack)

    base_findings = list(audit.get("findings") or [])
    remaining = [finding.to_dict() for finding in report.findings]
    remaining_keys = {(item["rule_path"], item["locator"]) for item in remaining}
    resolved = [
        item for item in base_findings if (item["rule_path"], item["locator"]) not in remaining_keys
    ]
    counts: dict[str, int] = {"resolved": len(resolved), "remaining": len(remaining)}
    for severity in ("P0", "P1", "P2", "P3"):
        counts[severity] = report.counts.get(severity, 0)

    return VerifyOut(
        plan_id=row.id,
        resolved=resolved,
        remaining=remaining,
        needs_review=list(row.skipped),
        counts=counts,
        checksum=report.checksum,
    )


@router.post(
    "/patch-plans/{plan_id}/render",
    response_model=RenderOut,
    summary="渲染页面（缺失时明确不可用）",
)
def render_patch_plan(plan_id: str, request: Request, session: SessionDep) -> RenderOut:
    store = TaskStore(session)
    row = store.get_patch_plan(plan_id)
    if not row.applied_artifact_id:
        raise ConflictError("计划尚未应用，没有可渲染的文件", code="plan_not_applied")
    artifact = session.get(ArtifactRow, row.applied_artifact_id)
    if artifact is None or artifact.storage_path is None:
        raise NotFoundError("派生 Artifact", row.applied_artifact_id)

    storage = request.app.state.artifact_store
    max_bytes = int(request.app.state.settings.max_upload_mb) * 1024 * 1024
    try:
        with tempfile.TemporaryDirectory() as tmp:
            result = render_docx(storage.resolve(artifact.storage_path), Path(tmp))
            with result.pdf_path.open("rb") as handle:
                stored = storage.save(row.task_id, f"{row.id}.pdf", handle, max_bytes=max_bytes)
    except RenderUnavailable as exc:
        raise ConflictError(str(exc), code="render_unavailable") from exc

    pdf_artifact = ArtifactRow(
        id=new_id("art"),
        task_id=row.task_id,
        step_id=None,
        kind="rendered_pdf",
        name=f"{row.id}:rendered.pdf",
        sha256=stored.sha256,
        size_bytes=stored.size_bytes,
        content={"base_artifact_id": artifact.id, "pages": result.page_count},
        confirmed=False,
        role=None,
        filename=f"{row.id}.pdf",
        media_type=stored.media_type,
        storage_path=stored.relative_path,
        origin="rendered",
        created_at=utcnow(),
    )
    session.add(pdf_artifact)
    session.commit()
    return RenderOut(artifact=artifact_out(pdf_artifact), page_count=result.page_count)


__all__ = ["router"]
