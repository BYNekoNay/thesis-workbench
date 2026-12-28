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
from app.core.tickets import TicketOut, issue_for_settings
from app.domain.artifacts import parse_role
from app.domain.errors import NotFoundError
from app.domain.events import Actor, EventType, PendingEvent
from app.models.agent import ArtifactRow
from app.persistence.artifacts import (
    find_artifact,
    find_by_checksum,
    ir_artifact_name,
    make_artifact_lookup,
)
from app.persistence.store import TaskStore, new_id, utcnow
from app.storage.local import UploadRejected
from app.tools.builtin import build_tool_registry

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
    # 新上传的论文原稿就是当前版本；之后的派生稿再把它替换掉。
    if parsed_role.value == "thesis":
        store.set_active_artifact(task_id, artifact.id)

    # 论文原稿上传后立刻解析一次：对话式 Agent 的所有只读工具都依赖 DocumentIR，
    # 没有它，用户上传完问什么都只会得到 document_not_ready。
    # 模板同样要解析，否则规则提取无从下手。
    # 解析是幂等的、只读原稿、只产出派生 Artifact；失败不阻塞上传。
    parse_warning: str | None = None
    if parsed_role.value in {"thesis", "template"}:
        try:
            # 文件工具必须绑定到当前会话与存储；app.state 上那份是无 lookup 的目录版。
            lookup = make_artifact_lookup(session, request.app.state.artifact_store)
            result = build_tool_registry(lookup).invoke(
                "inspect_document", {"artifact_id": artifact.id}, store=store
            )
            ir = (result.data or {}).get("ir") if result.data else None
            if result.status.value == "failed":
                parse_warning = result.error.message if result.error else "解析失败"
            elif not ir:
                parse_warning = "解析没有返回结构数据"
            else:
                # 工具只负责解析；把 IR 落成 Artifact 是调用方的活（步骤流也这么分工）。
                # 名字必须与 load_task_ir 的查找口径一致。
                store.record_artifact(
                    task_id=task_id,
                    step_id="upload",
                    kind="document_ir",
                    name=ir_artifact_name(artifact.filename or artifact.name, artifact.sha256),
                    content=ir,
                )
        except Exception as exc:  # 解析失败不能让上传也失败
            parse_warning = f"解析未完成：{type(exc).__name__}"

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
                "parsed": (
                    parse_warning is None if parsed_role.value in {"thesis", "template"} else None
                ),
                **({"parse_warning": parse_warning} if parse_warning else {}),
            },
            actor=Actor.user,
        ),
    )
    session.commit()
    return artifact_out(artifact)


def _ensure_document_ir(
    request: Request, session: SessionDep, store: TaskStore, task_id: str, artifact: ArtifactRow
) -> str | None:
    """幂等补跑解析；角色改为 thesis/template 后必须存在绑定哈希的 document_ir。"""
    name = ir_artifact_name(artifact.filename or artifact.name, artifact.sha256)
    if any(item.kind == "document_ir" and item.name == name for item in store.artifacts(task_id)):
        return None
    try:
        lookup = make_artifact_lookup(session, request.app.state.artifact_store)
        result = build_tool_registry(lookup).invoke(
            "inspect_document", {"artifact_id": artifact.id}, store=store
        )
        ir = (result.data or {}).get("ir") if result.data else None
        if result.status.value == "failed":
            return result.error.message if result.error else "解析失败"
        if not ir:
            return "解析没有返回结构数据"
        store.record_artifact(
            task_id=task_id,
            step_id="artifact_role",
            kind="document_ir",
            name=name,
            content=ir,
        )
        return None
    except Exception as exc:
        return f"解析未完成：{type(exc).__name__}"


@router.patch(
    "/tasks/{task_id}/artifacts/{artifact_id}",
    response_model=ArtifactOut,
    summary="修正文件角色（模板 / 规范 / 论文 / 其他）",
)
def update_artifact_role(
    task_id: str,
    artifact_id: str,
    payload: UpdateArtifactIn,
    request: Request,
    session: SessionDep,
) -> ArtifactOut:
    store = TaskStore(session)
    task = store.require_task(task_id)
    row = find_artifact(session, task_id, artifact_id)
    try:
        role = parse_role(payload.role)
    except ValueError as exc:
        raise ApiError("invalid_role", str(exc), status_code=422) from exc
    old_role = row.role
    row.role = role.value

    # 论文被改走时，不能留下悬空的 active_artifact_id。
    if old_role == "thesis" and role.value != "thesis" and task.active_artifact_id == row.id:
        fallback = next(
            (
                item
                for item in reversed(store.artifacts(task_id))
                if item.id != row.id and item.role == "thesis" and item.storage_path is not None
            ),
            None,
        )
        task.active_artifact_id = fallback.id if fallback is not None else None
        store.touch(task)

    parse_warning: str | None = None
    if role.value in {"thesis", "template"}:
        parse_warning = _ensure_document_ir(request, session, store, task_id, row)
        if role.value == "thesis" and task.active_artifact_id is None:
            store.set_active_artifact(task_id, row.id)

    store.append_event(
        task_id,
        PendingEvent(
            type=EventType.artifact_role_updated,
            payload={
                "artifact_id": row.id,
                "old_role": old_role,
                "new_role": row.role,
                "active_artifact_id": task.active_artifact_id,
                **({"parse_warning": parse_warning} if parse_warning else {}),
            },
            actor=Actor.user,
        ),
    )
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
    TaskStore(session).require_task(row.task_id)

    path = request.app.state.artifact_store.resolve(row.storage_path)
    return FileResponse(
        path,
        media_type=row.media_type or "application/octet-stream",
        filename=row.filename or row.name,
    )


@router.post(
    "/artifacts/{artifact_id}/download-ticket",
    response_model=TicketOut,
    summary="签发文件下载短期票据（供 <a download> 使用）",
)
def create_artifact_download_ticket(
    artifact_id: str, request: Request, session: SessionDep
) -> TicketOut:
    row = session.get(ArtifactRow, artifact_id)
    if row is None or row.storage_path is None:
        raise NotFoundError("文件 Artifact", artifact_id)
    TaskStore(session).require_task(row.task_id)
    ticket, ttl = issue_for_settings(
        request.app.state.settings, scope="artifact_download", artifact_id=row.id
    )
    return TicketOut(
        ticket=ticket,
        expires_in=ttl,
        url=f"/api/v1/artifacts/{row.id}/download?ticket={ticket}",
    )
