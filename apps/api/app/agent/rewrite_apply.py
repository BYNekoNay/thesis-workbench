"""把已接受的润色建议应用到论文副本。

边界（与 0.5 验收对应）：

- 只应用 ``status=accepted`` 且在当前 IR 上仍能通过保护项校验的建议；
- 只写派生 Artifact，原稿 sha256 必须与上传时一致；
- 派生文件名由"原稿哈希 + 建议 id + 建议文本"决定：同一批建议重复 apply
  返回同一个 Artifact，不会产生递增副本；
- 任一步失败删除临时文件，原稿一个字节都不动。
"""

from __future__ import annotations

import hashlib
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.domain.errors import ConflictError, DomainError
from app.domain.events import Actor, EventType, PendingEvent
from app.models.agent import ArtifactRow, SuggestionRow
from app.persistence.store import TaskStore, canonical_json, new_id, sha256_text, utcnow
from app.storage.local import LocalArtifactStore
from document_ir import DocumentIR
from docx_engine import parse_docx
from docx_engine.patches import PatchError, PatchOperation, apply_patch
from rule_engine.rewrite import check_protected

ACCEPTED = "accepted"


@dataclass(frozen=True, slots=True)
class ApplyResult:
    artifact: ArtifactRow
    changes: tuple[dict[str, Any], ...]
    applied_suggestion_ids: tuple[str, ...]
    skipped: tuple[dict[str, Any], ...]
    reused: bool


def prepare_rewrite_operations(
    ir: DocumentIR,
    rows: list[SuggestionRow],
    *,
    contained_suggestion_ids: frozenset[str] | set[str] = frozenset(),
) -> tuple[list[PatchOperation], list[dict[str, Any]], list[str]]:
    """把已接受建议转成补丁操作；不可应用的条目进 skipped，不静默跳过。

    基稿可能已经包含某些建议（重复点击应用），这些建议不再重复写入。
    """
    operations: list[PatchOperation] = []
    skipped: list[dict[str, Any]] = []
    applied_ids: list[str] = []
    seen_paragraphs: set[str] = set()

    for row in rows:
        if row.id in contained_suggestion_ids:
            skipped.append({"id": row.id, "reason": "already_in_base"})
            continue
        if row.status != ACCEPTED:
            skipped.append({"id": row.id, "reason": f"status={row.status}"})
            continue
        if row.paragraph_node_id in seen_paragraphs:
            skipped.append({"id": row.id, "reason": "duplicate_paragraph"})
            continue
        node = ir.by_id(row.paragraph_node_id)
        if node is None:
            skipped.append({"id": row.id, "reason": "paragraph_not_found"})
            continue
        if (node.text or "") != row.original:
            skipped.append({"id": row.id, "reason": "original_changed"})
            continue
        violations = check_protected(row.original, row.suggested)
        if violations:
            skipped.append(
                {
                    "id": row.id,
                    "reason": "protected_token_violation",
                    "violations": violations,
                }
            )
            continue
        operations.append(
            PatchOperation(
                op="rewrite_paragraph",
                target_locator=node.locator.uri,
                old_value=node.text,
                new_value=row.suggested,
                rule_id=f"suggestion:{row.id}",
                confidence=1.0,
                reversible=True,
            )
        )
        applied_ids.append(row.id)
        seen_paragraphs.add(row.paragraph_node_id)

    return operations, skipped, applied_ids


def _operations_key(thesis: ArtifactRow, operations: list[PatchOperation]) -> str:
    payload = {
        "base_sha256": thesis.sha256,
        "operations": [operation.to_dict() for operation in operations],
    }
    return sha256_text(canonical_json(payload))[:12]


def apply_rewrite_operations(
    *,
    store: TaskStore,
    storage: LocalArtifactStore,
    task_id: str,
    thesis: ArtifactRow,
    operations: list[PatchOperation],
    suggestion_ids: list[str],
    skipped: list[dict[str, Any]],
    max_bytes: int,
) -> ApplyResult:
    """把一组重写操作落成派生 DOCX；同一组操作重复调用返回同一个 Artifact。"""
    name = f"rewrite-{_operations_key(thesis, operations)}.docx"
    existing = next((item for item in store.artifacts(task_id) if item.name == name), None)
    if existing is not None:
        content = dict(existing.content or {})
        store.set_active_artifact(task_id, existing.id)
        return ApplyResult(
            artifact=existing,
            changes=tuple(content.get("changes") or []),
            applied_suggestion_ids=tuple(content.get("suggestion_ids") or []),
            skipped=tuple(skipped),
            reused=True,
        )

    source = storage.resolve(thesis.storage_path or "")
    if hashlib.sha256(source.read_bytes()).hexdigest() != thesis.sha256:
        raise ConflictError("原稿哈希与上传时不一致", code="artifact_integrity_error")

    try:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "rewritten.docx"
            outcome = apply_patch(source=source, target=target, operations=operations)
            with target.open("rb") as handle:
                stored = storage.save(task_id, name, handle, max_bytes=max_bytes)
    except PatchError as exc:
        raise DomainError(exc.message, code=exc.code, status_code=422, details=exc.details) from exc

    artifact = ArtifactRow(
        id=new_id("art"),
        task_id=task_id,
        step_id=None,
        kind="rewritten_docx",
        name=name,
        sha256=stored.sha256,
        size_bytes=stored.size_bytes,
        content={
            "base_artifact_id": thesis.id,
            "base_sha256": thesis.sha256,
            "suggestion_ids": list(suggestion_ids),
            "changes": list(outcome.changes),
        },
        confirmed=False,
        role=None,
        filename=name,
        media_type=stored.media_type,
        storage_path=stored.relative_path,
        origin="derived",
        parent_artifact_id=thesis.id,
        created_at=utcnow(),
    )
    store.session.add(artifact)
    store.session.flush()
    store.set_active_artifact(task_id, artifact.id)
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
                "origin": "derived",
                "base_sha256": thesis.sha256,
                "suggestion_ids": list(suggestion_ids),
            },
            actor=Actor.agent,
        ),
    )
    return ApplyResult(
        artifact=artifact,
        changes=tuple(outcome.changes),
        applied_suggestion_ids=tuple(suggestion_ids),
        skipped=tuple(skipped),
        reused=False,
    )


def apply_accepted_suggestions(
    *,
    store: TaskStore,
    storage: LocalArtifactStore,
    task_id: str,
    ir: DocumentIR,
    max_bytes: int,
) -> ApplyResult:
    artifacts = store.artifacts(task_id)
    thesis = next(
        (item for item in artifacts if item.role == "thesis" and item.storage_path),
        None,
    )
    if thesis is None:
        raise ConflictError("没有可应用的论文原稿", code="no_thesis_artifact")

    # 有 active 版本时在 active 上叠加润色，避免把已保留的排版/编辑副本丢掉。
    base = store.active_artifact(task_id) or thesis
    if base.id != thesis.id and base.storage_path:
        source = storage.resolve(base.storage_path)
        if hashlib.sha256(source.read_bytes()).hexdigest() != base.sha256:
            raise ConflictError("原稿哈希与上传时不一致", code="artifact_integrity_error")
        ir = parse_docx(
            source,
            filename=base.filename or base.name,
            sha256=base.sha256,
            size_bytes=base.size_bytes,
        )

    contained = {
        str(suggestion_id)
        for row in store.artifact_lineage(task_id, base.id)
        for suggestion_id in (row.content or {}).get("suggestion_ids") or []
    }
    rows = store.suggestions(task_id)
    accepted = [row for row in rows if row.status == ACCEPTED]
    if not accepted:
        raise ConflictError("没有已接受的润色建议", code="no_accepted_suggestions")

    operations, skipped, applied_ids = prepare_rewrite_operations(
        ir, rows, contained_suggestion_ids=contained
    )
    if not operations:
        # 重复点击：基稿已包含全部已接受建议时返回同一份副本，不再报错。
        if {row.id for row in accepted} <= contained:
            content = dict(base.content or {})
            return ApplyResult(
                artifact=base,
                changes=tuple(content.get("changes") or []),
                applied_suggestion_ids=tuple(content.get("suggestion_ids") or []),
                skipped=tuple(skipped),
                reused=True,
            )
        raise ConflictError(
            "没有可应用的已接受建议",
            code="no_applicable_suggestions",
            details={"skipped": skipped},
        )
    return apply_rewrite_operations(
        store=store,
        storage=storage,
        task_id=task_id,
        thesis=base,
        operations=operations,
        suggestion_ids=applied_ids,
        skipped=skipped,
        max_bytes=max_bytes,
    )


__all__ = [
    "ApplyResult",
    "apply_accepted_suggestions",
    "apply_rewrite_operations",
    "prepare_rewrite_operations",
]
