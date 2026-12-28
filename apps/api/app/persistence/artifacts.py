"""文件型 Artifact 的查询与登记。"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC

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

    凡带 ``storage_path`` 的文件型 Artifact 都可被解析（上传 ``upload`` 与
    在线写作编译 ``authored`` 平权）；其余（内联 JSON 产物）会得到明确的
    not_found，而不是拿空内容糊弄过去。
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


def ir_artifact_name(filename: str, sha256: str) -> str:
    """把 IR 产物绑定到源文件哈希，同名不同内容重传不会复用旧 IR。"""
    return f"{sha256[:8]}:{filename}.ir.json"


def _created_at_key(row: ArtifactRow) -> tuple[float, str]:
    value = row.created_at
    if value is None:
        return (0.0, row.id)
    aware = value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    return (aware.timestamp(), row.id)


def latest_thesis_artifact(
    artifacts: Iterable[ArtifactRow], *, require_storage: bool = False
) -> ArtifactRow | None:
    """统一的基准稿选择：最新上传或在线编译生成的论文原稿（``upload``/``authored`` 平权）。"""
    candidates = [
        item
        for item in artifacts
        if item.role == "thesis"
        and item.filename
        and (not require_storage or bool(item.storage_path))
    ]
    if not candidates:
        return None
    return max(candidates, key=_created_at_key)


def load_task_ir(session: Session, task_id: str) -> DocumentIR:
    """读取当前任务最新论文原稿的 DocumentIR。

    关系分析、润色切片都只认"已解析的论文原稿"；缺原稿或没解析时给出稳定 code，
    而不是拿空 IR 继续跑出错误结论。
    """
    artifacts = TaskStore(session).artifacts(task_id)
    thesis = latest_thesis_artifact(artifacts)
    if thesis is None:
        raise ConflictError("没有论文原稿，无法分析文档内容", code="no_thesis_artifact")
    expected_name = ir_artifact_name(thesis.filename or "", thesis.sha256)
    ir_row = next(
        (
            item
            for item in reversed(artifacts)
            if item.kind == "document_ir" and item.name == expected_name
        ),
        None,
    )
    if ir_row is None:
        # 仅兼容旧数据：无带哈希 IR 时，回退到不早于当前原稿创建的旧裸名 IR，
        # 防止同名不同内容重传后误用上一次上传留下的陈旧 IR。
        legacy_name = f"{thesis.filename}.ir.json"
        thesis_key = _created_at_key(thesis)[0]
        legacy_candidates = [
            item
            for item in artifacts
            if item.kind == "document_ir"
            and item.name == legacy_name
            and _created_at_key(item)[0] >= thesis_key
        ]
        if legacy_candidates:
            ir_row = max(legacy_candidates, key=_created_at_key)
    if ir_row is None:
        raise ConflictError("论文尚未解析，无法分析文档内容", code="document_not_parsed")
    return DocumentIR.from_dict(ir_row.content)


def _cached_ir_for(store: TaskStore, row: ArtifactRow) -> DocumentIR | None:
    expected_name = ir_artifact_name(row.filename or row.name, row.sha256)
    ir_row = next(
        (
            item
            for item in reversed(store.artifacts(row.task_id))
            if item.kind == "document_ir" and item.name == expected_name
        ),
        None,
    )
    return DocumentIR.from_dict(ir_row.content) if ir_row is not None else None


def load_active_ir(
    session: Session,
    task_id: str,
    storage: LocalArtifactStore | None,
    *,
    artifact_id: str | None = None,
) -> DocumentIR:
    """当前补丁基线的 DocumentIR：有 active 派生稿就现场解析，否则退回原稿缓存。

    应用修改前要用基稿自己的段落文本核对 ``original``；拿原稿 IR 去核对
    active 副本会把已经改过的段落判成“原文已变”。指定 ``artifact_id`` 时解析该版本，
    并强制校验它属于当前任务，防止跨任务越权解析。在线写作编译出的
    ``origin="authored"`` 论文原稿与上传原稿同样可作为合法基线。
    """
    store = TaskStore(session)
    explicit: ArtifactRow | None = None
    if artifact_id is not None:
        explicit = store.session.get(ArtifactRow, artifact_id)
        if explicit is not None and explicit.task_id != task_id:
            raise NotFoundError("Artifact", artifact_id)
        # 指定了论文原稿（upload/authored）时优先取该 Artifact 精确绑定的 IR，
        # 避免任务后续又上传/编译了更新原稿时误拿最新那份。
        if explicit is not None and explicit.role == "thesis" and explicit.storage_path:
            cached = _cached_ir_for(store, explicit)
            if cached is not None:
                return cached
    if storage is None:
        return load_task_ir(session, task_id)
    active = explicit if artifact_id is not None else store.active_artifact(task_id)
    if (
        active is None
        or active.task_id != task_id
        or active.role == "thesis"
        or active.kind == "source_file"
        or not active.storage_path
    ):
        if explicit is not None and explicit.role == "thesis" and explicit.storage_path:
            return parse_docx(
                storage.resolve(explicit.storage_path),
                filename=explicit.filename or explicit.name,
                sha256=explicit.sha256,
                size_bytes=explicit.size_bytes,
            )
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
    "ir_artifact_name",
    "latest_thesis_artifact",
    "load_active_ir",
    "load_task_ir",
    "make_artifact_lookup",
]
