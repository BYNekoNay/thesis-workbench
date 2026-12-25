"""文件型 Artifact 的查询与登记。"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.domain.artifacts import ArtifactFile, ArtifactLookup
from app.domain.errors import ConflictError, NotFoundError
from app.models.agent import ArtifactRow
from app.persistence.store import TaskStore
from app.storage.local import LocalArtifactStore
from document_ir import DocumentIR
from docx_engine import parse_docx


def make_artifact_lookup(session: Session, storage: LocalArtifactStore) -> ArtifactLookup:
    """把 ``artifact_id`` 解析成工具可用的文件引用。

    只有 ``origin=upload`` 且带 storage_path 的 Artifact 才能被解析；
    其余（内联 JSON 产物）会得到明确的 not_found，而不是拿空内容糊弄过去。
    """

    def lookup(artifact_id: str) -> ArtifactFile:
        row = session.get(ArtifactRow, artifact_id)
        if row is None or row.storage_path is None:
            raise NotFoundError("文件 Artifact", artifact_id)
        path = storage.resolve(row.storage_path)
        return ArtifactFile(
            artifact_id=row.id,
            path=path,
            filename=row.filename or row.name,
            media_type=row.media_type or "application/octet-stream",
            sha256=row.sha256,
            size_bytes=row.size_bytes,
        )

    return lookup


def load_task_ir(session: Session, task_id: str) -> DocumentIR:
    """读取当前任务论文原稿的 DocumentIR。

    关系分析、润色切片都只认"已解析的论文原稿"；缺原稿或没解析时给出稳定 code，
    而不是拿空 IR 继续跑出错误结论。
    """
    artifacts = TaskStore(session).artifacts(task_id)
    thesis = next((item for item in artifacts if item.role == "thesis" and item.filename), None)
    if thesis is None:
        raise ConflictError("没有论文原稿，无法分析文档内容", code="no_thesis_artifact")
    ir_row = next(
        (
            item
            for item in artifacts
            if item.kind == "document_ir" and item.name == f"{thesis.filename}.ir.json"
        ),
        None,
    )
    if ir_row is None:
        raise ConflictError("论文尚未解析，无法分析文档内容", code="document_not_parsed")
    return DocumentIR.from_dict(ir_row.content)


def load_active_ir(
    session: Session, task_id: str, storage: LocalArtifactStore | None
) -> DocumentIR:
    """当前补丁基线的 DocumentIR：有 active 派生稿就现场解析，否则退回原稿缓存。

    应用修改前要用基稿自己的段落文本核对 ``original``；拿原稿 IR 去核对
    active 副本会把已经改过的段落判成“原文已变”。
    """
    if storage is None:
        return load_task_ir(session, task_id)
    active = TaskStore(session).active_artifact(task_id)
    if (
        active is None
        or active.role == "thesis"
        or active.kind == "source_file"
        or not active.storage_path
    ):
        return load_task_ir(session, task_id)
    path = storage.resolve(active.storage_path)
    return parse_docx(
        path,
        filename=active.filename or active.name,
        sha256=active.sha256,
        size_bytes=active.size_bytes,
    )


def find_artifact(session: Session, task_id: str, artifact_id: str) -> ArtifactRow:
    row = session.get(ArtifactRow, artifact_id)
    if row is None or row.task_id != task_id:
        raise NotFoundError("Artifact", artifact_id)
    return row


def find_by_checksum(session: Session, task_id: str, sha256: str) -> ArtifactRow | None:
    statement = select(ArtifactRow).where(
        ArtifactRow.task_id == task_id, ArtifactRow.sha256 == sha256
    )
    return session.execute(statement).scalars().first()


__all__ = [
    "find_artifact",
    "find_by_checksum",
    "load_active_ir",
    "load_task_ir",
    "make_artifact_lookup",
]
