"""论文阅读视图：把原稿渲染成可读的块结构，供界面完整展示。

只读接口：不修改原稿，也不写入任何 Artifact。

图片走独立端点按需取，不在预览 JSON 里内嵌二进制——一篇论文几十张图会把响应撑到
几十 MB，而实际首屏只需要文本结构。
"""

from __future__ import annotations

from pathlib import PurePosixPath
from zipfile import BadZipFile, ZipFile

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse

from app.api.tasks import SessionDep
from app.core.errors import ApiError
from app.core.tickets import TicketOut, issue_for_settings
from app.models.agent import ArtifactRow
from app.persistence.artifacts import find_artifact
from docx_engine.preview import build_preview

router = APIRouter(prefix="/api/v1", tags=["preview"])

_IMAGE_MEDIA_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".bmp": "image/bmp",
    ".tif": "image/tiff",
    ".tiff": "image/tiff",
    ".emf": "image/emf",
    ".wmf": "image/wmf",
}


def _source_path(row: ArtifactRow, request: Request):
    if row.storage_path is None:
        raise ApiError(
            "not_previewable",
            f"Artifact {row.id} 没有关联的原始文件",
            status_code=422,
        )
    try:
        return request.app.state.artifact_store.resolve(row.storage_path)
    except (ValueError, FileNotFoundError) as exc:
        raise ApiError("artifact_file_missing", "原稿文件已不在磁盘上", status_code=410) from exc


@router.get(
    "/tasks/{task_id}/artifacts/{artifact_id}/preview",
    summary="论文阅读视图：段落全文、表格全量单元格、图片引用（只读）",
)
def artifact_preview(
    task_id: str, artifact_id: str, request: Request, session: SessionDep
) -> JSONResponse:
    row = find_artifact(session, task_id, artifact_id)
    filename = row.filename or row.name
    if not filename.lower().endswith(".docx"):
        raise ApiError(
            "preview_unsupported",
            "阅读视图目前只支持 DOCX；该文件请用下载链接查看原文",
            status_code=415,
            details={"filename": filename},
        )

    path = _source_path(row, request)
    try:
        preview = build_preview(path, filename=filename)
    except ValueError as exc:
        raise ApiError("preview_failed", str(exc), status_code=422) from exc

    payload = preview.to_dict()
    payload["artifact_id"] = row.id
    payload["role"] = row.role
    return JSONResponse(payload)


@router.post(
    "/tasks/{task_id}/artifacts/{artifact_id}/images-ticket",
    response_model=TicketOut,
    summary="签发预览图片短期票据（供 <img> 使用）",
)
def create_artifact_images_ticket(
    task_id: str,
    artifact_id: str,
    request: Request,
    session: SessionDep,
) -> TicketOut:
    row = find_artifact(session, task_id, artifact_id)
    ticket, ttl = issue_for_settings(
        request.app.state.settings,
        scope="artifact_image",
        task_id=task_id,
        artifact_id=row.id,
    )
    return TicketOut(
        ticket=ticket,
        expires_in=ttl,
        url=(
            f"/api/v1/tasks/{task_id}/artifacts/{row.id}/images/{{image_id}}"
            f"?ticket={ticket}"
        ),
    )


@router.get(
    "/tasks/{task_id}/artifacts/{artifact_id}/images/{image_path:path}",
    summary="取原稿内嵌图片（只读，按需）",
)
def artifact_image(
    task_id: str,
    artifact_id: str,
    image_path: str,
    request: Request,
    session: SessionDep,
) -> Response:
    row = find_artifact(session, task_id, artifact_id)
    candidate = PurePosixPath(image_path)
    # 只放行包内 media/ 下的图片，挡掉 ``..`` 与绝对路径。
    if candidate.is_absolute() or ".." in candidate.parts or candidate.parts[:1] != ("media",):
        raise ApiError("invalid_image_path", f"不支持的图片路径：{image_path}", status_code=400)

    media_type = _IMAGE_MEDIA_TYPES.get(candidate.suffix.lower())
    if media_type is None:
        raise ApiError(
            "unsupported_image_type",
            f"不支持的图片格式：{candidate.suffix or '(无扩展名)'}",
            status_code=415,
        )

    path = _source_path(row, request)
    try:
        with ZipFile(path) as package:
            data = package.read(str(PurePosixPath("word") / candidate))
    except KeyError as exc:
        raise ApiError(
            "image_not_found",
            f"原稿内没有这张图片：{image_path}",
            status_code=404,
        ) from exc
    except (BadZipFile, OSError) as exc:
        raise ApiError("preview_failed", "DOCX 读取失败", status_code=422) from exc

    return Response(content=data, media_type=media_type, headers={"Cache-Control": "no-store"})
