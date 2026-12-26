"""把用户在预览里逐条接受的修改应用到论文副本。

边界（与"原稿不可变"一致）：

- 只应用 ``status=accepted`` 的提案；pending / rejected / applied 一律跳过并说明原因；
- 应用前重新核对 IR 原文，原文变了就不写（防止提案基于旧稿）；
- 只读上传原稿、写临时文件，成功后落成 ``origin=derived`` 的新 Artifact；
- 派生文件名由"原稿 sha256 + 操作快照哈希"决定：同一组操作重复应用返回同一份副本。
"""

from __future__ import annotations

import hashlib
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.domain.errors import ConflictError, DomainError
from app.domain.events import Actor, EventType, PendingEvent
from app.models.agent import ArtifactRow, EditRow
from app.persistence.store import TaskStore, canonical_json, new_id, sha256_text, utcnow
from app.storage.local import LocalArtifactStore
from document_ir import DocumentIR
from docx_engine.patches import PatchError, PatchOperation, apply_patch, parse_locator

ACCEPTED = "accepted"
APPLIED = "applied"


@dataclass(frozen=True, slots=True)
class ApplyEditsResult:
    artifact: ArtifactRow
    changes: tuple[dict[str, Any], ...]
    applied_edit_ids: tuple[str, ...]
    skipped: tuple[dict[str, Any], ...]
    reused: bool


def prepare_edit_operations(
    ir: DocumentIR,
    rows: list[EditRow],
    *,
    contained_edit_ids: frozenset[str] | set[str] = frozenset(),
) -> tuple[list[PatchOperation], list[dict[str, Any]], list[str]]:
    """把"已接受/之前已应用"的提案转成补丁操作。

    补丁基稿可能是原稿，也可能是已含部分修改的 active 派生稿：
    ``contained_edit_ids`` 给出基稿已包含的提案 id，这些提案不再重复应用，
    否则会出现"原文已变"跳过或把修改写两遍。只有 rejected / pending 不参与。

    删除操作按段落序号**倒序**执行：删掉 p[3] 之后，后面的 p[i] 全部前移一位，
    顺序执行会删错段，所以替换先做、样式次之、删除最后从后往前做。
    """
    rewrites: list[PatchOperation] = []
    styles: list[PatchOperation] = []
    deletes: list[PatchOperation] = []
    skipped: list[dict[str, Any]] = []
    applied_ids: list[str] = []
    accepted_replace_text: dict[str, set[str]] = {}
    for candidate in rows:
        if candidate.operation in {"replace", "rewrite_textbox"} and candidate.status in {
            ACCEPTED,
            APPLIED,
        }:
            accepted_replace_text.setdefault(candidate.paragraph_node_id, set()).add(
                candidate.suggested
            )

    for row in rows:
        if row.status == APPLIED and row.id in contained_edit_ids:
            skipped.append({"id": row.id, "reason": "already_in_base"})
            continue
        if row.status not in {ACCEPTED, APPLIED}:
            skipped.append({"id": row.id, "reason": f"status={row.status}"})
            continue
        node = ir.by_id(row.paragraph_node_id)
        if node is None:
            skipped.append({"id": row.id, "reason": "paragraph_not_found"})
            continue
        if row.operation == "rewrite_textbox":
            # 文本框题注不在段落文字里，原文核对要用解析时登记的 meta，而不是 node.text。
            captions = [str(item).strip() for item in (node.meta.get("textbox_captions") or [])]
            if row.original.strip() not in captions:
                skipped.append({"id": row.id, "reason": "textbox_caption_changed"})
                continue
            rewrites.append(
                PatchOperation(
                    op="rewrite_textbox",
                    target_locator=node.locator.uri,
                    old_value=row.original,
                    new_value=row.suggested,
                    rule_id=f"edit:{row.id}",
                    confidence=1.0,
                    reversible=True,
                )
            )
            applied_ids.append(row.id)
            continue
        current_text = node.text or ""
        expected_texts = {row.original}
        if row.operation == "set_style":
            expected_texts |= accepted_replace_text.get(row.paragraph_node_id, set())
        if current_text not in expected_texts:
            skipped.append({"id": row.id, "reason": "original_changed"})
            continue
        if row.operation == "delete":
            deletes.append(
                PatchOperation(
                    op="delete_paragraph",
                    target_locator=node.locator.uri,
                    old_value=node.text,
                    new_value=None,
                    rule_id=f"edit:{row.id}",
                    confidence=1.0,
                    reversible=False,
                )
            )
        elif row.operation == "set_style":
            styles.append(
                PatchOperation(
                    op="set_paragraph_style",
                    target_locator=node.locator.uri,
                    old_value=node.style,
                    new_value=row.suggested,
                    rule_id=f"edit:{row.id}",
                    confidence=1.0,
                    reversible=True,
                )
            )
        else:
            rewrites.append(
                PatchOperation(
                    op="rewrite_paragraph",
                    target_locator=node.locator.uri,
                    old_value=node.text,
                    new_value=row.suggested,
                    rule_id=f"edit:{row.id}",
                    confidence=1.0,
                    reversible=True,
                )
            )
        applied_ids.append(row.id)

    deletes.sort(key=lambda item: parse_locator(item.target_locator)[1], reverse=True)
    return rewrites + styles + deletes, skipped, applied_ids


def _operations_key(thesis: ArtifactRow, operations: list[PatchOperation]) -> str:
    payload = {
        "base_sha256": thesis.sha256,
        "operations": [operation.to_dict() for operation in operations],
    }
    return sha256_text(canonical_json(payload))[:12]


def apply_accepted_edits(
    *,
    store: TaskStore,
    storage: LocalArtifactStore,
    task_id: str,
    ir: DocumentIR,
    max_bytes: int,
) -> ApplyEditsResult:
    artifacts = store.artifacts(task_id)
    thesis = next((item for item in artifacts if item.role == "thesis" and item.storage_path), None)
    if thesis is None:
        raise ConflictError("没有可应用的论文原稿", code="no_thesis_artifact")
    # 有 active 版本时在 active 上叠加修改，避免把用户回退/保留的排版副本丢掉。
    base = store.active_artifact(task_id) or thesis
    contained = {
        str(edit_id)
        for row in store.artifact_lineage(task_id, base.id)
        for edit_id in (row.content or {}).get("edit_ids") or []
    }

    rows = store.edits(task_id)
    if not any(row.status == ACCEPTED for row in rows):
        # 已经应用过、又没有新的已接受修改：重复点击应返回同一份副本，而不是报错。
        if base.id != thesis.id:
            content = dict(base.content or {})
            return ApplyEditsResult(
                artifact=base,
                changes=tuple(content.get("changes") or []),
                applied_edit_ids=tuple(content.get("edit_ids") or []),
                skipped=(),
                reused=True,
            )
        last = next(
            (row for row in reversed(rows) if row.status == APPLIED and row.applied_artifact_id),
            None,
        )
        if last is not None:
            artifact = store.session.get(ArtifactRow, last.applied_artifact_id)
            if artifact is not None:
                content = dict(artifact.content or {})
                return ApplyEditsResult(
                    artifact=artifact,
                    changes=tuple(content.get("changes") or []),
                    applied_edit_ids=tuple(content.get("edit_ids") or []),
                    skipped=(),
                    reused=True,
                )
        raise ConflictError("没有已接受的修改提案", code="no_accepted_edits")

    operations, skipped, applied_ids = prepare_edit_operations(
        ir, rows, contained_edit_ids=contained
    )
    if not operations:
        raise ConflictError(
            "没有可应用的已接受修改",
            code="no_applicable_edits",
            details={"skipped": skipped},
        )

    name = f"edited-{_operations_key(base, operations)}.docx"
    existing = next((item for item in artifacts if item.name == name), None)
    if existing is not None:
        content = dict(existing.content or {})
        store.set_active_artifact(task_id, existing.id)
        return ApplyEditsResult(
            artifact=existing,
            changes=tuple(content.get("changes") or []),
            applied_edit_ids=tuple(content.get("edit_ids") or []),
            skipped=tuple(skipped),
            reused=True,
        )

    source = storage.resolve(base.storage_path or "")
    if hashlib.sha256(source.read_bytes()).hexdigest() != base.sha256:
        raise ConflictError("原稿哈希与上传时不一致", code="artifact_integrity_error")

    try:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "edited.docx"
            outcome = apply_patch(source=source, target=target, operations=operations)
            with target.open("rb") as handle:
                stored = storage.save(task_id, name, handle, max_bytes=max_bytes)
    except PatchError as exc:
        raise DomainError(exc.message, code=exc.code, status_code=422, details=exc.details) from exc

    artifact = ArtifactRow(
        id=new_id("art"),
        task_id=task_id,
        step_id=None,
        kind="edited_docx",
        name=name,
        sha256=stored.sha256,
        size_bytes=stored.size_bytes,
        content={
            "base_artifact_id": base.id,
            "base_sha256": base.sha256,
            "edit_ids": list(applied_ids),
            "changes": list(outcome.changes),
        },
        confirmed=False,
        role=None,
        filename=name,
        media_type=stored.media_type,
        storage_path=stored.relative_path,
        origin="derived",
        parent_artifact_id=base.id,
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
                "base_sha256": base.sha256,
                "edit_ids": list(applied_ids),
            },
            actor=Actor.agent,
        ),
    )
    return ApplyEditsResult(
        artifact=artifact,
        changes=tuple(outcome.changes),
        applied_edit_ids=tuple(applied_ids),
        skipped=tuple(skipped),
        reused=False,
    )


__all__ = ["ApplyEditsResult", "apply_accepted_edits", "prepare_edit_operations"]
