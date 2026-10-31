"""Artifact 上传 / 角色修正 / 下载。

原稿只读：上传后不提供任何修改或覆盖接口，只允许改"角色"这种元数据。
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, File, Form, Request, Response, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel

from app.api.tasks import ArtifactOut, SessionDep, artifact_out
from app.core.errors import ApiError
from app.domain.artifacts import parse_role
from app.domain.errors import NotFoundError
from app.domain.events import Actor, EventType, PendingEvent
from app.models.agent import ArtifactRow
from app.persistence.artifacts import find_artifact, find_by_checksum
from app.persistence.store import TaskStore, new_id, utcnow
from app.storage.local import UploadRejected

router = APIRouter(prefix="/api/v1", tags=["artifacts"])


class UpdateArtifactIn(BaseModel):
    role: str


@router.post(
    "/tasks/{task_id}/artifacts",
    response_model=ArtifactOut,
    status_code=201,
    summary="上传 DOCX/PDF 原稿（按 sha256 去重，原稿只读）",
)
def upload_artifact(
    task_id: str,
    request: Request,
    session: SessionDep,
    response: Response,
    file: Annotated[UploadFile, File(description="DOCX 或 PDF")],
    role: Annotated[str, Form()] = "other",
) -> ArtifactOut:
    store = TaskStore(session)
    task = store.require_task(task_id)

    try:
        parsed_role = parse_role(role)
    except ValueError as exc:
        raise ApiError("invalid_role", str(exc), status_code=422) from exc

    storage = request.app.state.artifact_store
    max_bytes = int(request.app.state.settings.max_upload_mb) * 1024 * 1024
    try:
        stored = storage.save(
            task_id,
            file.filename or "upload",
            file.file,
            max_bytes=max_bytes,
        )
    except UploadRejected as exc:
        raise ApiError(
            exc.code, exc.message, status_code=exc.status_code, details=exc.details
        ) from exc

    existing = find_by_checksum(session, task_id, stored.sha256)
    if existing is not None:
        # 同一任务重复上传同一份内容：幂等返回已有 Artifact，不写第二份。
        response.status_code = 200
        return artifact_out(existing)

    artifact = ArtifactRow(
        id=new_id("art"),
        task_id=task_id,
        step_id=None,
        kind="source_file",
        name=f"{stored.sha256[:8]}:{stored.filename}",
        sha256=stored.sha256,
        size_bytes=stored.size_bytes,
        content={},
        confirmed=False,
        role=parsed_role.value,
        filename=stored.filename,
        media_type=stored.media_type,
        storage_path=stored.relative_path,
        origin="upload",
        created_at=utcnow(),
    )
    session.add(artifact)
    session.flush()
    task.source_artifact_ids = [*(task.source_artifact_ids or []), artifact.id]
    store.touch(task)
    store.append_event(
        task_id,
        PendingEvent(
            type=EventType.artifact_created,
            payload={
                "artifact_id": artifact.id,
                "name": artifact.name,
                "kind": artifact.kind,
                "sha256": artifact.sha256,
                "size_bytes": artifact.size_bytes,
                "role": artifact.role,
                "origin": artifact.origin,
            },
            actor=Actor.user,
        ),
    )
    session.commit()
    return artifact_out(artifact)


@router.patch(
    "/tasks/{task_id}/artifacts/{artifact_id}",
    response_model=ArtifactOut,
    summary="修正文件角色（模板 / 规范 / 论文 / 其他）",
)
def update_artifact_role(
    task_id: str,
    artifact_id: str,
    payload: UpdateArtifactIn,
    session: SessionDep,
) -> ArtifactOut:
    row = find_artifact(session, task_id, artifact_id)
    try:
        role = parse_role(payload.role)
    except ValueError as exc:
        raise ApiError("invalid_role", str(exc), status_code=422) from exc
    row.role = role.value
    session.commit()
    return artifact_out(row)


@router.get(
    "/artifacts/{artifact_id}/download",
    response_class=FileResponse,
    summary="下载原稿（只读）",
)
def download_artifact(artifact_id: str, request: Request, session: SessionDep) -> FileResponse:
    row = session.get(ArtifactRow, artifact_id)
    if row is None or row.storage_path is None:
        raise NotFoundError("文件 Artifact", artifact_id)

    path = request.app.state.artifact_store.resolve(row.storage_path)
    return FileResponse(
        path,
        media_type=row.media_type or "application/octet-stream",
        filename=row.filename or row.name,
    )
