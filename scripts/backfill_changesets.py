"""把存量 patch_plans / suggestion_plans / edits 幂等回填为 ChangeSet。

确定性约束：
- patch_plans    -> ``cs_patch_<plan_id>``
- suggestion_plans -> ``cs_splan_<plan_id>``
- edits 按 applied_artifact_id 聚合（未应用按 task 聚合）-> ``cs_edit_<sha256 前 16 位>``

重复执行时按确定性主键跳过，不产生重复行、不报错。迁移 0021 已删除两张历史废表后，
脚本通过 ``inspect(...).has_table(...)`` 安全跳过旧表回填（返回 0），仅继续处理 edits。
模块函数 ``backfill_changesets`` 同时供单测直接调用。
"""

from __future__ import annotations

import argparse
import hashlib
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import (
    JSON,
    Column,
    DateTime,
    Engine,
    MetaData,
    String,
    Table,
    inspect,
    select,
    text,
)
from sqlalchemy.orm import Session

ROOT = Path(__file__).resolve().parents[1]
for entry in (ROOT / "apps" / "api", ROOT / "packages"):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))

from app.models.agent import (  # noqa: E402
    ArtifactRow,
    ChangeSetItemRow,
    ChangeSetRow,
    EditRow,
)
from app.persistence.store import new_id  # noqa: E402

# 0021 之前的旧表已不在 ORM 中：用轻量只读 Table 反射列类型，缺失时安全跳过。
_LEGACY_META = MetaData()
_LEGACY_PATCH_PLANS = Table(
    "patch_plans",
    _LEGACY_META,
    Column("id", String(40), primary_key=True),
    Column("task_id", String(40)),
    Column("status", String(16)),
    Column("base_artifact_id", String(40)),
    Column("base_sha256", String(64)),
    Column("operations", JSON),
    Column("skipped", JSON),
    Column("applied_artifact_id", String(40)),
    Column("result", JSON),
    Column("created_at", DateTime(timezone=True)),
    Column("confirmed_at", DateTime(timezone=True)),
    Column("applied_at", DateTime(timezone=True)),
)
_LEGACY_SUGGESTION_PLANS = Table(
    "suggestion_plans",
    _LEGACY_META,
    Column("id", String(40), primary_key=True),
    Column("task_id", String(40)),
    Column("status", String(16)),
    Column("base_artifact_id", String(40)),
    Column("base_sha256", String(64)),
    Column("suggestion_ids", JSON),
    Column("operations", JSON),
    Column("skipped", JSON),
    Column("applied_artifact_id", String(40)),
    Column("result", JSON),
    Column("created_at", DateTime(timezone=True)),
    Column("confirmed_at", DateTime(timezone=True)),
    Column("applied_at", DateTime(timezone=True)),
)

_STATUS_MAP = {
    "draft": "draft",
    "confirmed": "approved",
    "approved": "approved",
    "applied": "applied",
    "rejected": "rejected",
    "stale": "stale",
    "superseded": "superseded",
}
_EDIT_STATUS_MAP = {
    "pending": "proposed",
    "accepted": "accepted",
    "rejected": "rejected",
    "applied": "applied",
}
_EDIT_OP_MAP = {
    "replace": "rewrite_paragraph",
    "rewrite_textbox": "rewrite_textbox",
    "delete": "delete_paragraph",
    "set_style": "set_paragraph_style",
}


def _hash_id(prefix: str, value: str) -> str:
    return f"{prefix}_{hashlib.sha256(value.encode()).hexdigest()[:16]}"


def _item_from_legacy_op(
    op: dict[str, Any],
    *,
    source: str,
    source_ref: str,
    status: str,
    order_no: int,
) -> dict[str, Any]:
    target = {
        key: value
        for key, value in op.items()
        if key not in {"op", "target_locator", "old_value", "new_value"}
    }
    return {
        "id": new_id("ci"),
        "locator": str(op.get("target_locator") or ""),
        "node_id": None,
        "operation": str(op.get("op") or "rewrite_paragraph"),
        "target": target,
        "before": op.get("old_value"),
        "after": op.get("new_value"),
        "reason": str(op.get("rule_id") or ""),
        "source": source,
        "source_ref": source_ref,
        "severity": None,
        "risk": "low" if source == "layout_fix" else "medium",
        "status": status,
        "diff": None,
        "order_no": order_no,
    }


def _edit_item(row: EditRow, *, order_no: int) -> dict[str, Any]:
    operation = _EDIT_OP_MAP.get(row.operation, "rewrite_paragraph")
    after: Any = None if operation == "delete_paragraph" else row.suggested
    return {
        "id": new_id("ci"),
        "locator": row.locator,
        "node_id": row.paragraph_node_id,
        "operation": operation,
        "target": {
            "rule_id": f"edit:{row.id}",
            "confidence": 1.0,
            "reversible": operation != "delete_paragraph",
        },
        "before": row.original,
        "after": after,
        "reason": row.reason,
        "source": "edit",
        "source_ref": row.id,
        "severity": None,
        "risk": "medium",
        "status": _EDIT_STATUS_MAP.get(row.status, "proposed"),
        "diff": None,
        "order_no": order_no,
    }


def _insert_changeset(
    session: Session,
    *,
    changeset_id: str,
    task_id: str,
    kind: str,
    title: str,
    summary: str,
    base_artifact_id: str,
    base_sha256: str,
    status: str,
    source_refs: dict[str, Any],
    items: list[dict[str, Any]],
    result: dict[str, Any] | None = None,
    applied_artifact_id: str | None = None,
    created_at: datetime | None = None,
    approved_at: datetime | None = None,
    applied_at: datetime | None = None,
) -> bool:
    if session.get(ChangeSetRow, changeset_id) is not None:
        return False
    now = created_at or datetime.now(UTC)
    row = ChangeSetRow(
        id=changeset_id,
        task_id=task_id,
        kind=kind,
        title=title,
        summary=summary,
        base_artifact_id=base_artifact_id,
        base_sha256=base_sha256,
        status=status,
        approval_id=None,
        applied_artifact_id=applied_artifact_id,
        result=result,
        source_refs=source_refs,
        created_at=now,
        updated_at=applied_at or approved_at or now,
        approved_at=approved_at,
        applied_at=applied_at,
    )
    session.add(row)
    session.flush()
    for payload in items:
        session.add(
            ChangeSetItemRow(
                id=payload["id"],
                changeset_id=changeset_id,
                task_id=task_id,
                locator=payload["locator"],
                node_id=payload.get("node_id"),
                operation=payload["operation"],
                target=payload["target"],
                before=payload.get("before"),
                after=payload.get("after"),
                reason=payload["reason"],
                source=payload["source"],
                source_ref=payload["source_ref"],
                severity=payload.get("severity"),
                risk=payload["risk"],
                status=payload["status"],
                diff=payload.get("diff"),
                order_no=payload["order_no"],
                created_at=now,
                decided_at=now
                if payload["status"] in {"accepted", "rejected", "applied"}
                else None,
            )
        )
    session.flush()
    return True


def _backfill_patch_plans(session: Session) -> tuple[int, int]:
    created = skipped = 0
    if not inspect(session.get_bind()).has_table("patch_plans"):
        return 0, 0
    rows = list(
        session.execute(
            select(_LEGACY_PATCH_PLANS).order_by(
                _LEGACY_PATCH_PLANS.c.created_at, _LEGACY_PATCH_PLANS.c.id
            )
        ).all()
    )
    for plan in rows:
        status = _STATUS_MAP.get(plan.status, "draft")
        item_status = "applied" if status == "applied" else "accepted"
        items = [
            _item_from_legacy_op(
                op,
                source="layout_fix",
                source_ref=str(op.get("rule_id") or f"{plan.id}:{index}"),
                status=item_status,
                order_no=index,
            )
            for index, op in enumerate(plan.operations or [])
        ]
        approved_at = plan.confirmed_at or (
            plan.created_at if status in {"approved", "applied"} else None
        )
        ok = _insert_changeset(
            session,
            changeset_id=f"cs_patch_{plan.id}",
            task_id=plan.task_id,
            kind="layout",
            title="迁移：排版修复计划",
            summary=f"由 patch_plans/{plan.id} 回填",
            base_artifact_id=plan.base_artifact_id,
            base_sha256=plan.base_sha256,
            status=status,
            source_refs={
                "legacy_kind": "patch_plan",
                "legacy_id": plan.id,
                "plan_id": plan.id,
                "skipped": list(plan.skipped or []),
                "backfilled": True,
            },
            items=items,
            result=plan.result,
            applied_artifact_id=plan.applied_artifact_id,
            created_at=plan.created_at,
            approved_at=approved_at,
            applied_at=plan.applied_at,
        )
        if ok:
            created += 1
        else:
            skipped += 1
    return created, skipped


def _backfill_suggestion_plans(session: Session) -> tuple[int, int]:
    created = skipped = 0
    if not inspect(session.get_bind()).has_table("suggestion_plans"):
        return 0, 0
    rows = list(
        session.execute(
            select(_LEGACY_SUGGESTION_PLANS).order_by(
                _LEGACY_SUGGESTION_PLANS.c.created_at, _LEGACY_SUGGESTION_PLANS.c.id
            )
        ).all()
    )
    for plan in rows:
        status = _STATUS_MAP.get(plan.status, "draft")
        item_status = "applied" if status == "applied" else "accepted"
        ids = list(plan.suggestion_ids or [])
        items: list[dict[str, Any]] = []
        for index, op in enumerate(plan.operations or []):
            rule_id = str(op.get("rule_id") or "")
            suggestion_id = (
                rule_id.removeprefix("suggestion:")
                if rule_id.startswith("suggestion:")
                else (ids[index] if index < len(ids) else "")
            )
            items.append(
                _item_from_legacy_op(
                    op,
                    source="suggestion",
                    source_ref=suggestion_id or f"{plan.id}:{index}",
                    status=item_status,
                    order_no=index,
                )
            )
        approved_at = plan.confirmed_at or (
            plan.created_at if status in {"approved", "applied"} else None
        )
        ok = _insert_changeset(
            session,
            changeset_id=f"cs_splan_{plan.id}",
            task_id=plan.task_id,
            kind="rewrite",
            title="迁移：润色应用计划",
            summary=f"由 suggestion_plans/{plan.id} 回填",
            base_artifact_id=plan.base_artifact_id,
            base_sha256=plan.base_sha256,
            status=status,
            source_refs={
                "legacy_kind": "suggestion_plan",
                "legacy_id": plan.id,
                "suggestion_plan_id": plan.id,
                "suggestion_ids": ids,
                "skipped": list(plan.skipped or []),
                "backfilled": True,
            },
            items=items,
            result=plan.result,
            applied_artifact_id=plan.applied_artifact_id,
            created_at=plan.created_at,
            approved_at=approved_at,
            applied_at=plan.applied_at,
        )
        if ok:
            created += 1
        else:
            skipped += 1
    return created, skipped


def _latest_task_artifact(session: Session, task_id: str) -> ArtifactRow | None:
    # 用原生 SQL 只取 active_artifact_id：脚本需兼容 0021 之前尚无 owner_id 列的 tasks 表。
    task_row = session.execute(
        text("SELECT active_artifact_id FROM tasks WHERE id = :task_id"),
        {"task_id": task_id},
    ).first()
    active_id = task_row[0] if task_row is not None else None
    if active_id:
        active = session.get(ArtifactRow, active_id)
        if active is not None:
            return active
    rows = list(
        session.execute(select(ArtifactRow).where(ArtifactRow.task_id == task_id)).scalars()
    )
    if not rows:
        return None
    rows.sort(key=lambda row: (row.created_at or datetime.min.replace(tzinfo=UTC), row.id))
    return rows[-1]


def _backfill_edits(session: Session) -> tuple[int, int]:
    created = skipped = 0
    rows = list(session.execute(select(EditRow).order_by(EditRow.created_at, EditRow.id)).scalars())
    groups: dict[tuple[str, str], list[EditRow]] = {}
    for row in rows:
        key = (
            ("artifact", row.applied_artifact_id)
            if row.applied_artifact_id
            else ("task", row.task_id)
        )
        groups.setdefault(key, []).append(row)
    for (group_kind, group_value), edits in groups.items():
        task_id = edits[0].task_id
        if group_kind == "artifact":
            changeset_id = _hash_id("cs_edit", f"artifact:{group_value}")
        else:
            changeset_id = _hash_id("cs_edit", f"task:{group_value}")
        artifact: ArtifactRow | None = None
        if group_kind == "artifact":
            artifact = session.get(ArtifactRow, group_value)
        if artifact is not None:
            parent = (
                session.get(ArtifactRow, artifact.parent_artifact_id)
                if artifact.parent_artifact_id
                else None
            )
            base_artifact_id = parent.id if parent is not None else artifact.id
            base_sha256 = parent.sha256 if parent is not None else artifact.sha256
            status = "applied"
            title = "迁移：已应用修改批次"
            result = dict(artifact.content or {})
            applied_artifact_id = artifact.id
            applied_at = artifact.created_at
            approved_at = artifact.created_at
            created_at = min((edit.created_at for edit in edits), default=artifact.created_at)
        else:
            base = _latest_task_artifact(session, task_id)
            base_artifact_id = base.id if base is not None else ""
            base_sha256 = base.sha256 if base is not None else ""
            status = "draft"
            title = "迁移：待处理修改提案"
            result = None
            applied_artifact_id = None
            applied_at = None
            approved_at = None
            created_at = min((edit.created_at for edit in edits), default=datetime.now(UTC))
        items = [_edit_item(edit, order_no=index) for index, edit in enumerate(edits)]
        ok = _insert_changeset(
            session,
            changeset_id=changeset_id,
            task_id=task_id,
            kind="edit",
            title=title,
            summary=f"由 edits 回填（{len(edits)} 条，分组 {group_value}）",
            base_artifact_id=base_artifact_id,
            base_sha256=base_sha256,
            status=status,
            source_refs={
                "legacy_kind": "edit_batch",
                "legacy_id": group_value,
                "edit_ids": [edit.id for edit in edits],
                "backfilled": True,
            },
            items=items,
            result=result,
            applied_artifact_id=applied_artifact_id,
            created_at=created_at,
            approved_at=approved_at,
            applied_at=applied_at,
        )
        if ok:
            created += 1
        else:
            skipped += 1
    return created, skipped


def backfill_changesets(target: Engine | Session | str) -> dict[str, int]:
    """幂等回填入口；``target`` 支持 Engine / Session / SQLite URL。"""
    owns_session = False
    owns_engine = False
    engine: Engine | None = None
    if isinstance(target, str):
        from sqlalchemy import create_engine

        engine = create_engine(target)
        owns_engine = True
        session = Session(engine)
        owns_session = True
    elif isinstance(target, Engine):
        engine = target
        session = Session(engine)
        owns_session = True
    else:
        session = target
    try:
        patch_created, patch_skipped = _backfill_patch_plans(session)
        sugg_created, sugg_skipped = _backfill_suggestion_plans(session)
        edit_created, edit_skipped = _backfill_edits(session)
        if owns_session:
            session.commit()
        return {
            "changesets_created": patch_created + sugg_created + edit_created,
            "changesets_skipped": patch_skipped + sugg_skipped + edit_skipped,
            "patch_plans_created": patch_created,
            "suggestion_plans_created": sugg_created,
            "edit_groups_created": edit_created,
        }
    finally:
        if owns_session:
            session.close()
        if owns_engine and engine is not None:
            engine.dispose()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="幂等回填存量计划/提案为统一 ChangeSet")
    parser.add_argument("--database-url", default=None, help="默认读取 TSW_DATABASE_URL/配置")
    args = parser.parse_args(argv)
    if args.database_url:
        stats = backfill_changesets(args.database_url)
    else:
        from app.core.config import get_settings
        from app.persistence.db import create_engine_from_settings

        engine = create_engine_from_settings(get_settings())
        try:
            stats = backfill_changesets(engine)
        finally:
            engine.dispose()
    print(
        "ChangeSet 回填完成："
        f"新建 {stats['changesets_created']}，跳过已存在 {stats['changesets_skipped']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
