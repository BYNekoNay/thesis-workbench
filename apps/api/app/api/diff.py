"""全稿结构化 Diff API（M5-B）：``GET /api/v1/tasks/{task_id}/diff``。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Query, Request
from sqlalchemy.orm import Session

from app.api.tasks import SessionDep
from app.domain.errors import ConflictError, NotFoundError
from app.models.agent import ArtifactRow
from app.persistence.artifacts import ir_artifact_name, latest_thesis_artifact
from app.persistence.store import TaskStore
from app.storage.local import LocalArtifactStore
from document_ir import DocumentIR
from docx_engine import parse_docx
from docx_engine.text_diff import DocumentTextDiff, ParagraphDiffItem, diff_document_ir

router = APIRouter(prefix="/api/v1", tags=["diff"])

_DERIVED_KINDS = {"edited_docx", "patched_docx", "rewritten_docx"}


class TaskTextDiffOut(DocumentTextDiff):
    task_id: str
    base_artifact_id: str | None = None
    revised_artifact_id: str | None = None
    has_revisions: bool = False
    only_changes: bool = False


def _created_at_key(row: ArtifactRow) -> tuple[float, str]:
    value = row.created_at
    timestamp = 0.0
    if value is not None:
        aware = value
        if aware.tzinfo is None:
            from datetime import UTC

            aware = aware.replace(tzinfo=UTC)
        timestamp = aware.timestamp()
    return timestamp, row.id


def _docx_artifact_or_none(session: Session, task_id: str, artifact_id: str) -> ArtifactRow:
    row = session.get(ArtifactRow, artifact_id)
    if row is None or row.task_id != task_id:
        raise NotFoundError("Artifact", artifact_id)
    if row.storage_path is None or not (row.filename or row.name or "").lower().endswith(".docx"):
        raise ConflictError(
            "指定的 Artifact 不是可对比的 DOCX 文件",
            code="unsupported_artifact",
            details={"artifact_id": artifact_id},
        )
    return row


def _load_ir_for(
    session: Session,
    store: TaskStore,
    storage: LocalArtifactStore,
    row: ArtifactRow,
    *,
    allow_cached: bool = True,
) -> DocumentIR:
    if allow_cached:
        ir_name = ir_artifact_name(row.filename or row.name, row.sha256)
        cached = next(
            (
                item
                for item in reversed(store.artifacts(row.task_id))
                if item.kind == "document_ir" and item.name == ir_name
            ),
            None,
        )
        if cached is not None:
            return DocumentIR.from_dict(cached.content)
    try:
        path = storage.resolve(row.storage_path or "")
    except (FileNotFoundError, ValueError) as exc:
        raise ConflictError(
            f"Artifact {row.id} 的文件缺失，无法对比",
            code="artifact_file_missing",
            details={"artifact_id": row.id},
        ) from exc
    return parse_docx(
        path,
        filename=row.filename or row.name,
        sha256=row.sha256,
        size_bytes=row.size_bytes,
    )


def _latest_derived(store: TaskStore, task_id: str, base_id: str) -> ArtifactRow | None:
    candidates = [
        row
        for row in store.artifacts(task_id)
        if row.id != base_id
        and row.origin == "derived"
        and row.kind in _DERIVED_KINDS
        and row.storage_path
        and (row.filename or row.name or "").lower().endswith(".docx")
    ]
    if not candidates:
        return None
    return max(candidates, key=_created_at_key)


@router.get(
    "/tasks/{task_id}/diff",
    response_model=TaskTextDiffOut,
    summary="全稿结构化色差 Diff（段落对齐 + 字符级 span + 格式变化 + 高危告警）",
)
def task_text_diff(
    task_id: str,
    request: Request,
    session: SessionDep,
    base_artifact_id: str | None = Query(default=None),
    revised_artifact_id: str | None = Query(default=None),
    only_changes: bool = Query(default=False),
) -> TaskTextDiffOut:
    store = TaskStore(session)
    store.require_task(task_id)
    artifacts = store.artifacts(task_id)

    if base_artifact_id is not None:
        base = _docx_artifact_or_none(session, task_id, base_artifact_id)
    else:
        base = latest_thesis_artifact(artifacts, require_storage=True)
        if base is None:
            raise ConflictError("没有论文原稿，无法生成全稿差异对比", code="no_thesis_artifact")
        if base.storage_path is None or not (base.filename or base.name or "").lower().endswith(
            ".docx"
        ):
            raise ConflictError(
                "当前论文原稿不是可对比的 DOCX 文件",
                code="unsupported_artifact",
                details={"artifact_id": base.id},
            )

    if revised_artifact_id is not None:
        revised: ArtifactRow | None = _docx_artifact_or_none(session, task_id, revised_artifact_id)
    else:
        revised = _latest_derived(store, task_id, base.id)

    storage: LocalArtifactStore = request.app.state.artifact_store
    base_ir = _load_ir_for(session, store, storage, base, allow_cached=True)
    if revised is not None and revised.id != base.id:
        revised_ir = _load_ir_for(session, store, storage, revised, allow_cached=True)
        has_revisions = True
    else:
        revised_ir = base_ir
        has_revisions = False

    diff = diff_document_ir(
        base_ir,
        revised_ir,
        base_sha256=base.sha256,
        revised_sha256=revised.sha256 if revised is not None else None,
    )
    paragraphs: list[ParagraphDiffItem] = list(diff.paragraphs)
    if only_changes:
        paragraphs = [
            item
            for item in paragraphs
            if item.status != "unchanged" or item.format_changes or item.danger_flags
        ]
    payload: dict[str, Any] = {
        **diff.model_dump(mode="json"),
        "paragraphs": [item.model_dump(mode="json") for item in paragraphs],
        "task_id": task_id,
        "base_artifact_id": base.id,
        "revised_artifact_id": revised.id if revised is not None else None,
        "has_revisions": has_revisions,
        "only_changes": only_changes,
    }
    return TaskTextDiffOut.model_validate(payload)


__all__ = ["TaskTextDiffOut", "router"]
