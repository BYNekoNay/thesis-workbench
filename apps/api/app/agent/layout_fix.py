"""按已确认规则包自动修排版：页边距、字号/字体、固定行距、各级标题。

共享实现：HTTP 确定性接口（`/fixes/typography`）与 Agent 工具 `fix_typography_issues`
都调用这里，避免两套逻辑。只读原稿/上一份派生稿，写新的 `patched_docx` 副本。
"""

from __future__ import annotations

import hashlib
import tempfile
from datetime import UTC
from pathlib import Path
from typing import Any

from app.agent.layout_plan import build_layout_operations
from app.domain.errors import ConflictError
from app.domain.events import Actor, EventType, PendingEvent
from app.models.agent import ArtifactRow
from app.persistence.store import TaskStore, canonical_json, new_id, utcnow
from docx_engine import parse_docx
from docx_engine.patches import PatchError, PatchOperation, apply_patch
from rule_engine import PackStatus, RulePack, audit_document


def _op_counts(changes: list[dict[str, Any]]) -> dict[str, int]:
    """按操作类型计数：让调用方（模型/界面）只描述真正改过的类别。"""
    counts: dict[str, int] = {}
    for change in changes:
        key = str(change.get("op") or "unknown")
        counts[key] = counts.get(key, 0) + 1
    return counts


def _created_at_key(row: ArtifactRow) -> float:
    """SQLite 里旧行可能是 naive datetime，新行是 aware；直接比较会 TypeError。"""
    value = row.created_at
    if value is None:
        return 0.0
    aware = value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    return aware.timestamp()


def latest_base_artifact(store: TaskStore, task_id: str) -> ArtifactRow | None:
    """优先使用用户选中的 active 版本；没有 active 时退回最新派生稿。"""
    active = store.active_artifact(task_id)
    if active is not None:
        return active
    rows = [
        row
        for row in store.artifacts(task_id)
        if row.kind in {"edited_docx", "patched_docx", "rewritten_docx"} and row.storage_path
    ]
    if rows:
        return sorted(rows, key=_created_at_key)[-1]
    return next(
        (row for row in store.artifacts(task_id) if row.role == "thesis" and row.storage_path),
        None,
    )


def fix_typography(
    store: TaskStore,
    session: Any,
    task_id: str,
    storage: Any,
    max_bytes: int,
    *,
    apply: bool = True,
) -> dict[str, Any]:
    """返回 created/applied/reused/artifact/changes/skipped/audit_before/error。"""
    pack_row = store.current_rule_pack(task_id)
    if pack_row is None:
        raise ConflictError("该任务还没有规则包", code="no_rule_pack")
    pack = RulePack.from_dict(pack_row.content)
    if pack.status is not PackStatus.confirmed:
        raise ConflictError("规则包尚未确认，不能修排版", code="rule_pack_not_confirmed")

    base = latest_base_artifact(store, task_id)
    if base is None:
        raise ConflictError("没有可修复的论文原稿", code="no_thesis_artifact")

    source = storage.resolve(base.storage_path or "")
    if hashlib.sha256(source.read_bytes()).hexdigest() != base.sha256:
        raise ConflictError("原稿哈希与上传时不一致", code="artifact_integrity_error")

    ir = parse_docx(
        source,
        filename=base.filename or base.name,
        sha256=base.sha256,
        size_bytes=base.size_bytes,
    )
    report = audit_document(ir, pack)
    operations, skipped = build_layout_operations(
        list(report.to_dict()["findings"]), set(), rules=pack.rules
    )
    out: dict[str, Any] = {
        "created": len(operations),
        "applied": 0,
        "reused": False,
        "artifact": None,
        "changes": [],
        "op_counts": {},
        "skipped": skipped[:200],
        "audit_before": dict(report.counts),
        "error": None,
    }
    if not operations or not apply:
        return out

    key = hashlib.sha256(
        canonical_json({"base": base.sha256, "operations": operations}).encode()
    ).hexdigest()[:12]
    name = f"layout-{key}.docx"
    existing = next((row for row in store.artifacts(task_id) if row.name == name), None)
    if existing is not None:
        out["applied"] = len(operations)
        out["artifact"] = existing
        out["reused"] = True
        out["op_counts"] = dict(
            existing.content.get("op_counts")
            or _op_counts(list(existing.content.get("changes") or []))
        )
        store.set_active_artifact(task_id, existing.id)
        return out

    try:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "layout.docx"
            outcome = apply_patch(
                source=source,
                target=target,
                operations=[PatchOperation.from_dict(item) for item in operations],
                rules=pack.rules,
            )
            with target.open("rb") as handle:
                stored = storage.save(task_id, name, handle, max_bytes=max_bytes)
    except PatchError as exc:
        out["error"] = exc.code
        return out

    changes = list(outcome.changes)
    op_counts = _op_counts(changes)
    artifact = ArtifactRow(
        id=new_id("art"),
        task_id=task_id,
        step_id=None,
        kind="patched_docx",
        name=name,
        sha256=stored.sha256,
        size_bytes=stored.size_bytes,
        content={
            "base_artifact_id": base.id,
            "base_sha256": base.sha256,
            "operation_count": len(operations),
            "op_counts": op_counts,
            "changes": changes[:200],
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
    session.add(artifact)
    session.flush()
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
                "origin": "derived",
                "base_sha256": base.sha256,
                "operation_count": len(operations),
            },
            actor=Actor.agent,
        ),
    )
    out["applied"] = len(operations)
    out["artifact"] = artifact
    out["changes"] = changes[:200]
    out["op_counts"] = op_counts
    return out


__all__ = ["fix_typography", "latest_base_artifact"]
