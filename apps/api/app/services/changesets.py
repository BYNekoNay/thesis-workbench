"""统一 ChangeSet 服务。

所有写论文副本的路径共用这一个应用出口：

- 基线绑定：``apply`` 前同时校验数据库记录与磁盘文件 sha256；
- 审批票据：新 ChangeSet 只认 ``changeset_review`` 且必须精确绑定 ``changeset_id``、
  一次性消费；旧 ``suggestion_review`` / ``edit_batch`` 仅对回填的 legacy ChangeSet 生效；
- 幂等：重复 ``apply`` 直接返回同一个 ``applied_artifact_id``，不重复消费授权；
- 投影：过渡期同步旧表 ``patch_plans / suggestion_plans / edits``，旧端点 DTO 不变。
"""

from __future__ import annotations

import hashlib
import tempfile
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agent.edit_apply import prepare_edit_operations
from app.agent.layout_fix import latest_base_artifact
from app.agent.layout_plan import build_layout_operations
from app.agent.rewrite_apply import prepare_rewrite_operations
from app.core.config import AppEnv, Settings
from app.domain.confirmation import ConfirmationKind, ConfirmationStatus
from app.domain.errors import ConflictError, DomainError, NotFoundError
from app.domain.events import Actor, EventType, PendingEvent
from app.models.agent import (
    ArtifactRow,
    ChangeSetItemRow,
    ChangeSetRow,
    ConfirmationRow,
    EditRow,
    PatchPlanRow,
    SuggestionPlanRow,
)
from app.persistence.artifacts import load_active_ir, load_task_ir
from app.persistence.store import TaskStore, canonical_json, new_id, utcnow
from app.storage.local import LocalArtifactStore
from docx_engine import parse_docx
from docx_engine.patches import PatchError, PatchOperation, apply_patch
from render_engine import RenderUnavailable, render_docx
from rule_engine import RulePack, audit_document

LOCAL_ENVS = {AppEnv.local.value, AppEnv.test.value}


@dataclass(slots=True)
class ChangeSetApplyResult:
    changeset: ChangeSetRow
    artifact: ArtifactRow
    changes: list[dict[str, Any]]
    skipped: list[dict[str, Any]]
    applied_item_ids: list[str]
    applied_suggestion_ids: list[str]
    applied_edit_ids: list[str]
    reused: bool
    result: dict[str, Any]


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    aware = value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    return aware.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _op_counts(changes: list[dict[str, Any]]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for change in changes:
        key = str(change.get("op") or "unknown")
        counts[key] = counts.get(key, 0) + 1
    return counts


def _audit_findings_for_base(
    session: Session,
    store: TaskStore,
    storage: LocalArtifactStore,
    task_id: str,
    base: ArtifactRow,
    pack: RulePack,
) -> list[dict[str, Any]]:
    is_original = base.role == "thesis" or base.kind == "source_file"
    if is_original:
        audit_row = next(
            (
                row
                for row in store.artifacts(task_id)
                if row.name == "audit.json" and not (row.content or {}).get("skipped")
            ),
            None,
        )
        if audit_row is not None:
            return list((audit_row.content or {}).get("findings") or [])
        base_ir = load_task_ir(session, task_id)
    else:
        base_ir = load_active_ir(session, task_id, storage, artifact_id=base.id)
    return list(audit_document(base_ir, pack).to_dict().get("findings") or [])


class ChangeSetService:
    def __init__(
        self,
        session: Session,
        *,
        storage: LocalArtifactStore | None = None,
        settings: Settings | None = None,
        store: TaskStore | None = None,
    ) -> None:
        self.session = session
        self.store = store or TaskStore(session)
        self.storage = storage
        self.settings = settings

    # ------------------------------------------------------------------ 查询

    def get(self, changeset_id: str) -> ChangeSetRow:
        row = self.session.get(ChangeSetRow, changeset_id)
        if row is None:
            raise NotFoundError("变更集", changeset_id)
        return row

    def get_optional(self, changeset_id: str) -> ChangeSetRow | None:
        return self.session.get(ChangeSetRow, changeset_id)

    def items(self, changeset_id: str) -> list[ChangeSetItemRow]:
        statement = (
            select(ChangeSetItemRow)
            .where(ChangeSetItemRow.changeset_id == changeset_id)
            .order_by(ChangeSetItemRow.order_no, ChangeSetItemRow.id)
        )
        return list(self.session.execute(statement).scalars())

    def changesets(self, task_id: str) -> list[ChangeSetRow]:
        statement = (
            select(ChangeSetRow)
            .where(ChangeSetRow.task_id == task_id)
            .order_by(ChangeSetRow.created_at, ChangeSetRow.id)
        )
        return list(self.session.execute(statement).scalars())

    def legacy_id(self, kind: str, legacy_id: str) -> str:
        if kind == "patch_plan":
            return f"cs_patch_{legacy_id}"
        if kind == "suggestion_plan":
            return f"cs_splan_{legacy_id}"
        digest = hashlib.sha256(f"{kind}:{legacy_id}".encode()).hexdigest()[:16]
        return f"cs_{kind}_{digest}"

    # ------------------------------------------------------------------ 创建草稿

    def create_draft(
        self,
        task_id: str,
        *,
        kind: str,
        title: str,
        summary: str | None,
        base_artifact_id: str,
        base_sha256: str,
        items: list[dict[str, Any]],
        source_refs: dict[str, Any] | None = None,
        changeset_id: str | None = None,
        status: str = "draft",
        created_at: datetime | None = None,
    ) -> ChangeSetRow:
        self.store.require_task(task_id)
        now = created_at or utcnow()
        row = ChangeSetRow(
            id=changeset_id or new_id("cs"),
            task_id=task_id,
            kind=kind,
            title=title,
            summary=summary,
            base_artifact_id=base_artifact_id,
            base_sha256=base_sha256,
            status=status,
            source_refs=source_refs or {},
            created_at=now,
            updated_at=now,
        )
        self.session.add(row)
        self.session.flush()
        self._insert_items(row, items, created_at=now)
        return row

    def _insert_items(
        self,
        row: ChangeSetRow,
        items: list[dict[str, Any]],
        *,
        created_at: datetime,
    ) -> list[ChangeSetItemRow]:
        existing = {
            (item.source, item.source_ref, item.locator, item.operation)
            for item in self.items(row.id)
        }
        rows: list[ChangeSetItemRow] = []
        for index, payload in enumerate(items):
            source = str(payload.get("source") or "manual")
            source_ref = str(payload.get("source_ref") or "")
            locator = str(payload.get("locator") or "")
            operation = str(payload.get("operation") or "")
            key = (source, source_ref, locator, operation)
            if key in existing:
                continue
            existing.add(key)
            raw_order = payload.get("order_no")
            order_no = int(raw_order) if raw_order is not None else index
            item = ChangeSetItemRow(
                id=str(payload.get("id") or new_id("ci")),
                changeset_id=row.id,
                task_id=row.task_id,
                locator=locator,
                node_id=payload.get("node_id"),
                operation=operation,
                target=dict(payload.get("target") or {}),
                before=payload.get("before"),
                after=payload.get("after"),
                reason=str(payload.get("reason") or ""),
                source=source,
                source_ref=source_ref,
                severity=payload.get("severity"),
                risk=str(payload.get("risk") or "medium"),
                status=str(payload.get("status") or "accepted"),
                diff=payload.get("diff"),
                order_no=order_no,
                created_at=created_at,
                decided_at=created_at if payload.get("status") == "accepted" else None,
            )
            self.session.add(item)
            rows.append(item)
        self.session.flush()
        return rows

    def _op_item(
        self,
        operation: PatchOperation,
        *,
        source: str,
        source_ref: str,
        reason: str = "",
        severity: str | None = None,
        risk: str = "medium",
        status: str = "accepted",
        node_id: str | None = None,
        diff: Any | None = None,
        order_no: int = 0,
    ) -> dict[str, Any]:
        raw = operation.to_dict()
        target = {
            key: value
            for key, value in raw.items()
            if key not in {"op", "target_locator", "old_value", "new_value"}
        }
        return {
            "locator": operation.target_locator,
            "node_id": node_id,
            "operation": operation.op,
            "target": target,
            "before": operation.old_value,
            "after": operation.new_value,
            "reason": reason,
            "source": source,
            "source_ref": source_ref,
            "severity": severity,
            "risk": risk,
            "status": status,
            "diff": diff,
            "order_no": order_no,
        }

    def create_layout_draft(
        self,
        task_id: str,
        *,
        rule_paths: list[str] | None = None,
        source: str = "layout_fix",
        title: str = "排版修复草稿",
        summary: str | None = None,
        legacy_plan_id: str | None = None,
        source_refs: dict[str, Any] | None = None,
    ) -> ChangeSetRow:
        self.store.require_task(task_id)
        base = latest_base_artifact(self.store, task_id)
        if base is None:
            raise ConflictError("没有可修复的论文原稿", code="no_thesis_artifact")
        pack_row = self.store.current_rule_pack(task_id)
        if pack_row is None or pack_row.status != "confirmed":
            raise ConflictError("规则包尚未确认", code="rule_pack_not_confirmed")
        if self.storage is None:
            raise ConflictError("缺少产物存储", code="storage_unavailable")
        pack = RulePack.from_dict(pack_row.content)
        findings = _audit_findings_for_base(
            self.session, self.store, self.storage, task_id, base, pack
        )
        operations, skipped = build_layout_operations(findings, set(rule_paths or []))
        if not operations:
            raise ConflictError(
                "没有可自动修复的问题", code="nothing_to_fix", details={"skipped": len(skipped)}
            )
        items: list[dict[str, Any]] = []
        for index, op_dict in enumerate(operations):
            op = PatchOperation.from_dict(op_dict)
            items.append(
                self._op_item(
                    op,
                    source="layout_fix" if source == "layout_fix" else "audit_rule",
                    source_ref=op.rule_id or f"op-{index}",
                    reason=op.rule_id,
                    risk="low",
                    order_no=index,
                )
            )
        refs = dict(source_refs or {})
        refs.update({"source": source, "skipped": skipped, "rule_paths": list(rule_paths or [])})
        changeset_id = self.legacy_id("patch_plan", legacy_plan_id) if legacy_plan_id else None
        if legacy_plan_id:
            refs.update(
                {
                    "legacy_kind": "patch_plan",
                    "legacy_id": legacy_plan_id,
                    "plan_id": legacy_plan_id,
                }
            )
        row = self.create_draft(
            task_id,
            kind="layout",
            title=title,
            summary=summary,
            base_artifact_id=base.id,
            base_sha256=base.sha256,
            items=items,
            source_refs=refs,
            changeset_id=changeset_id,
        )
        if legacy_plan_id:
            plan = PatchPlanRow(
                id=legacy_plan_id,
                task_id=task_id,
                status="draft",
                base_artifact_id=base.id,
                base_sha256=base.sha256,
                operations=operations,
                skipped=skipped,
                created_at=row.created_at,
            )
            self.session.add(plan)
            self.session.flush()
        return row

    def create_rewrite_draft(
        self,
        task_id: str,
        *,
        suggestion_ids: list[str] | None = None,
        title: str = "润色应用计划",
        summary: str | None = None,
        legacy_plan_id: str | None = None,
        source_refs: dict[str, Any] | None = None,
    ) -> ChangeSetRow:
        self.store.require_task(task_id)
        base = latest_base_artifact(self.store, task_id)
        if base is None or base.storage_path is None:
            raise ConflictError("没有可应用的论文原稿", code="no_thesis_artifact")
        if self.storage is None:
            raise ConflictError("缺少产物存储", code="storage_unavailable")
        ir = load_active_ir(self.session, task_id, self.storage, artifact_id=base.id)
        rows = self.store.suggestions(task_id)
        if suggestion_ids is not None:
            wanted = set(suggestion_ids)
            rows = [row for row in rows if row.id in wanted]
        if not any(row.status == "accepted" for row in rows):
            raise ConflictError("没有已接受的润色建议", code="no_accepted_suggestions")
        operations, skipped, applied_ids = prepare_rewrite_operations(ir, rows)
        if not operations:
            raise ConflictError(
                "没有可应用的已接受建议",
                code="no_applicable_suggestions",
                details={"skipped": skipped},
            )
        by_id = {row.id: row for row in rows}
        items: list[dict[str, Any]] = []
        for index, op in enumerate(operations):
            suggestion_id = op.rule_id.removeprefix("suggestion:")
            source_row = by_id.get(suggestion_id)
            items.append(
                self._op_item(
                    op,
                    source="suggestion",
                    source_ref=suggestion_id or f"suggestion-{index}",
                    reason=source_row.reason if source_row is not None else "",
                    risk=source_row.risk if source_row is not None else "medium",
                    node_id=source_row.paragraph_node_id if source_row is not None else None,
                    diff=source_row.diff if source_row is not None else None,
                    order_no=index,
                )
            )
        refs = dict(source_refs or {})
        refs.update({"source": "suggestion", "suggestion_ids": applied_ids, "skipped": skipped})
        changeset_id = self.legacy_id("suggestion_plan", legacy_plan_id) if legacy_plan_id else None
        if legacy_plan_id:
            refs.update(
                {
                    "legacy_kind": "suggestion_plan",
                    "legacy_id": legacy_plan_id,
                    "suggestion_plan_id": legacy_plan_id,
                }
            )
        row = self.create_draft(
            task_id,
            kind="rewrite",
            title=title,
            summary=summary,
            base_artifact_id=base.id,
            base_sha256=base.sha256,
            items=items,
            source_refs=refs,
            changeset_id=changeset_id,
        )
        if legacy_plan_id:
            plan = SuggestionPlanRow(
                id=legacy_plan_id,
                task_id=task_id,
                status="draft",
                base_artifact_id=base.id,
                base_sha256=base.sha256,
                suggestion_ids=applied_ids,
                operations=[op.to_dict() for op in operations],
                skipped=skipped,
                created_at=row.created_at,
            )
            self.session.add(plan)
            self.session.flush()
        return row

    def create_edit_draft(
        self,
        task_id: str,
        *,
        edit_ids: list[str] | None = None,
        accept_pending: bool = False,
        include_pending: bool = False,
        title: str = "批量应用修改提案",
        summary: str | None = None,
        legacy: bool = False,
        source_refs: dict[str, Any] | None = None,
    ) -> ChangeSetRow:
        self.store.require_task(task_id)
        base = latest_base_artifact(self.store, task_id)
        if base is None or base.storage_path is None:
            raise ConflictError("没有可应用的论文原稿", code="no_thesis_artifact")
        if self.storage is None:
            raise ConflictError("缺少产物存储", code="storage_unavailable")
        if accept_pending:
            for row in self.store.edits(task_id):
                if row.status == "pending":
                    self.store.decide_edit(row.id, decision="accepted")
            self.session.flush()
        rows = self.store.edits(task_id)
        if edit_ids is not None:
            wanted = set(edit_ids)
            rows = [row for row in rows if row.id in wanted]
        effective_rows: list[EditRow] = []
        for row in rows:
            if row.status in {"accepted", "applied"}:
                effective_rows.append(row)
            elif include_pending and row.status == "pending":
                effective_rows.append(
                    EditRow(
                        id=row.id,
                        task_id=row.task_id,
                        paragraph_node_id=row.paragraph_node_id,
                        locator=row.locator,
                        operation=row.operation,
                        original=row.original,
                        suggested=row.suggested,
                        reason=row.reason,
                        status="accepted",
                        applied_artifact_id=None,
                        created_at=row.created_at,
                        decided_at=row.decided_at,
                        applied_at=None,
                    )
                )
        if not effective_rows:
            raise ConflictError("没有已接受的修改提案", code="no_accepted_edits")
        ir = load_active_ir(self.session, task_id, self.storage, artifact_id=base.id)
        contained = {
            str(edit_id)
            for lineage_row in self.store.artifact_lineage(task_id, base.id)
            for edit_id in (lineage_row.content or {}).get("edit_ids") or []
        }
        operations, skipped, applied_ids = prepare_edit_operations(
            ir, effective_rows, contained_edit_ids=contained
        )
        if not operations:
            raise ConflictError(
                "没有可应用的已接受修改",
                code="no_applicable_edits",
                details={"skipped": skipped},
            )
        by_id = {row.id: row for row in effective_rows}
        items: list[dict[str, Any]] = []
        for index, op in enumerate(operations):
            edit_id = op.rule_id.removeprefix("edit:")
            source_row = by_id.get(edit_id)
            items.append(
                self._op_item(
                    op,
                    source="edit",
                    source_ref=edit_id or f"edit-{index}",
                    reason=source_row.reason if source_row is not None else "",
                    risk="medium",
                    node_id=source_row.paragraph_node_id if source_row is not None else None,
                    order_no=index,
                )
            )
        refs = dict(source_refs or {})
        refs.update({"source": "edit", "edit_ids": applied_ids, "skipped": skipped})
        if legacy:
            refs["legacy_kind"] = "edit_batch"
        return self.create_draft(
            task_id,
            kind="edit",
            title=title,
            summary=summary,
            base_artifact_id=base.id,
            base_sha256=base.sha256,
            items=items,
            source_refs=refs,
        )

    # ------------------------------------------------------------------ 勾选/拒绝

    def decide_items(
        self,
        changeset_id: str,
        *,
        decisions: list[dict[str, str]] | None = None,
        selected_item_ids: list[str] | None = None,
    ) -> ChangeSetRow:
        row = self.get(changeset_id)
        if row.status in {"applied", "stale", "superseded", "rejected"}:
            raise ConflictError(
                f"变更集状态为 {row.status}，不能再修改勾选",
                code="changeset_frozen",
            )
        if row.status in {"pending_review", "approved"}:
            raise ConflictError(
                "变更集已提交审批，不能再修改勾选；请先撤回或重建草稿",
                code="changeset_already_submitted",
            )
        items = self.items(changeset_id)
        by_id = {item.id: item for item in items}
        now = utcnow()
        if selected_item_ids is not None:
            unknown = [item_id for item_id in selected_item_ids if item_id not in by_id]
            if unknown:
                raise ConflictError(
                    "包含不存在的变更项", code="changeset_item_not_found", details={"ids": unknown}
                )
            selected = set(selected_item_ids)
            for item in items:
                if item.id in selected:
                    item.status = "accepted"
                    item.decided_at = now
                elif item.status in {"accepted", "proposed"}:
                    item.status = "proposed"
                    item.decided_at = None
        for decision in decisions or []:
            item_id = str(decision.get("item_id") or "")
            status = str(decision.get("decision") or decision.get("status") or "")
            if status not in {"accepted", "rejected", "proposed"}:
                raise ConflictError(
                    "decision 只能是 accepted/rejected/proposed", code="invalid_decision"
                )
            item = by_id.get(item_id)
            if item is None:
                raise ConflictError(
                    "包含不存在的变更项",
                    code="changeset_item_not_found",
                    details={"id": item_id},
                )
            item.status = status
            item.decided_at = now if status != "proposed" else None
        row.updated_at = now
        self.session.flush()
        return row

    # ------------------------------------------------------------------ 确认单

    def confirm(
        self,
        changeset_id: str,
        *,
        step_id: str = "changesets",
        title: str | None = None,
        summary: str | None = None,
        payload_extra: dict[str, Any] | None = None,
    ) -> ConfirmationRow:
        row = self.get(changeset_id)
        if row.status == "applied":
            raise ConflictError("变更集已经应用，无需再次确认", code="changeset_already_applied")
        if row.status in {"rejected", "stale", "superseded"}:
            raise ConflictError(
                f"变更集状态为 {row.status}，不能发起确认", code="changeset_not_applicable"
            )
        if row.status in {"pending_review", "approved"}:
            existing = next(
                (
                    item
                    for item in reversed(self.store.confirmations(row.task_id))
                    if item.kind == ConfirmationKind.changeset_review.value
                    and (item.payload or {}).get("changeset_id") == row.id
                    and item.status
                    in {ConfirmationStatus.pending.value, ConfirmationStatus.approved.value}
                    and item.consumed_at is None
                ),
                None,
            )
            if existing is not None:
                return existing
        items = self.items(row.id)
        confirmation = self.store.create_confirmation(
            task_id=row.task_id,
            step_id=step_id,
            kind=ConfirmationKind.changeset_review,
            title=title or f"确认变更集：{row.title}",
            summary=summary
            or f"将把 {len(items)} 项变更应用到论文副本；原稿保持不变，拒绝则不改动文件。",
            items=[
                {
                    "id": item.id,
                    "label": item.locator,
                    "detail": f"{item.operation}｜{item.reason or item.source_ref}",
                    "risk": item.risk,
                    "status": item.status,
                }
                for item in items[:100]
            ],
            payload={
                "changeset_id": row.id,
                "base_sha256": row.base_sha256,
                "item_count": len(items),
                "accepted_count": sum(1 for item in items if item.status == "accepted"),
                **(payload_extra or {}),
            },
        )
        if row.status == "draft":
            row.status = "pending_review"
            row.updated_at = utcnow()
        self.store.append_event(
            row.task_id,
            PendingEvent(
                type=EventType.confirmation_requested,
                payload={
                    "confirmation_id": confirmation.id,
                    "kind": confirmation.kind,
                    "title": confirmation.title,
                    "changeset_id": row.id,
                },
                actor=Actor.agent,
            ),
        )
        self.session.flush()
        return confirmation

    def approve_for_legacy(self, changeset_id: str, *, local_mode: bool) -> ChangeSetRow:
        """旧 ``suggestion-plans/{id}/confirm`` 适配：只推进到 approved，不消费授权。"""
        row = self.get(changeset_id)
        if row.status == "applied":
            return row
        if row.status in {"rejected", "stale", "superseded"}:
            raise ConflictError(
                f"变更集状态为 {row.status}，不能确认", code="changeset_not_applicable"
            )
        now = utcnow()
        if local_mode:
            if row.status in {"draft", "pending_review"}:
                row.status = "approved"
                row.approved_at = now
                row.updated_at = now
            return row
        confirmation = self._approved_changeset_confirmation(row)
        if confirmation is None:
            raise ConflictError(
                "确认该计划需要已有用户批准的 changeset_review 确认单（绑定当前 changeset_id）",
                code="changeset_review_required",
                details={"changeset_id": row.id},
            )
        row.status = "approved"
        row.approval_id = confirmation.id
        row.approved_at = row.approved_at or now
        row.updated_at = now
        self.session.flush()
        return row

    def authorized_changeset(self, task_id: str, *, kind: str | None = None) -> ChangeSetRow | None:
        """找到当前任务里已有 approved 且未消费 changeset_review 的待应用 ChangeSet。"""
        for row in reversed(self.changesets(task_id)):
            if kind is not None and row.kind != kind:
                continue
            if row.applied_artifact_id or row.status in {
                "applied",
                "stale",
                "rejected",
                "superseded",
            }:
                continue
            if self._approved_changeset_confirmation(row) is not None:
                return row
        return None

    def applied_for_suggestions(
        self, task_id: str, suggestion_ids: set[str]
    ) -> ChangeSetRow | None:
        """已应用的润色 ChangeSet 若覆盖当前 accepted 集合，则用于旧端点幂等重放。"""
        for row in reversed(self.changesets(task_id)):
            if row.kind != "rewrite" or row.status != "applied" or not row.applied_artifact_id:
                continue
            refs = row.source_refs or {}
            result = row.result or {}
            covered = set(refs.get("suggestion_ids") or []) | set(
                result.get("suggestion_ids") or []
            )
            if suggestion_ids and suggestion_ids <= covered:
                return row
        return None

    def consume_authorization(self, changeset_id: str) -> ChangeSetRow:
        """消费已绑定的 changeset_review 授权（用于无变更项的开关类操作审计）。"""
        row = self.get(changeset_id)
        confirmation = self._approved_changeset_confirmation(row)
        if confirmation is None:
            raise ConflictError(
                "需要用户批准的 changeset_review 确认单（绑定当前 changeset_id）",
                code="changeset_review_required",
                details={"changeset_id": row.id},
            )
        self._consume(row, confirmation)
        self.session.flush()
        return row

    def sync_confirmation_resolution(self, confirmation: ConfirmationRow) -> None:
        if confirmation.kind != ConfirmationKind.changeset_review.value:
            return
        changeset_id = str((confirmation.payload or {}).get("changeset_id") or "")
        if not changeset_id:
            return
        row = self.session.get(ChangeSetRow, changeset_id)
        if row is None or row.task_id != confirmation.task_id or row.status == "applied":
            return
        now = utcnow()
        if confirmation.status == ConfirmationStatus.approved.value:
            row.status = "approved"
            row.approval_id = confirmation.id
            row.approved_at = now
        elif confirmation.status == ConfirmationStatus.rejected.value:
            row.status = "rejected"
        row.updated_at = now
        self.session.flush()

    # ------------------------------------------------------------------ 授权消费

    def _approved_changeset_confirmation(self, row: ChangeSetRow) -> ConfirmationRow | None:
        candidates = [
            item
            for item in self.store.confirmations(row.task_id)
            if item.kind == ConfirmationKind.changeset_review.value
            and item.status == ConfirmationStatus.approved.value
            and item.consumed_at is None
            and (item.payload or {}).get("changeset_id") == row.id
        ]
        return candidates[-1] if candidates else None

    def _approved_confirmation_of(
        self, row: ChangeSetRow, kind: ConfirmationKind, predicate: Any
    ) -> ConfirmationRow | None:
        candidates = [
            item
            for item in self.store.confirmations(row.task_id)
            if item.kind == kind.value
            and item.status == ConfirmationStatus.approved.value
            and item.consumed_at is None
            and predicate(item)
        ]
        return candidates[-1] if candidates else None

    def _consume(self, row: ChangeSetRow, confirmation: ConfirmationRow) -> None:
        consumed = self.store.consume_confirmation(
            confirmation.id,
            marker={"consumed_by": "changeset_apply", "changeset_id": row.id},
        )
        if not consumed:
            raise ConflictError("这张确认单已经被用过了", code="confirmation_already_consumed")
        now = utcnow()
        row.status = "approved"
        row.approval_id = confirmation.id
        row.approved_at = row.approved_at or now
        row.updated_at = now

    def _authorise(
        self,
        row: ChangeSetRow,
        *,
        local_mode: bool,
        allow_local_bypass: bool,
        allow_legacy_patch_plan: bool,
        approval_code: str,
    ) -> None:
        # 已批准且已绑定的 changeset_review 优先消费。
        confirmation = self._approved_changeset_confirmation(row)
        if confirmation is not None:
            self._consume(row, confirmation)
            return
        if row.status == "approved" and row.approval_id:
            approval = next(
                (
                    item
                    for item in self.store.confirmations(row.task_id)
                    if item.id == row.approval_id
                ),
                None,
            )
            if approval is not None and approval.consumed_at is not None:
                raise ConflictError(
                    "变更集审批授权已被使用，请重新发起确认",
                    code="confirmation_already_consumed",
                )
        refs = row.source_refs or {}
        legacy_kind = str(refs.get("legacy_kind") or "")
        backfilled = bool(refs.get("backfilled"))
        legacy_id = str(refs.get("legacy_id") or refs.get("plan_id") or "")
        legacy_confirmation: ConfirmationRow | None = None
        if legacy_kind == "patch_plan" and (backfilled or allow_legacy_patch_plan):
            legacy_confirmation = self._approved_confirmation_of(
                row,
                ConfirmationKind.patch_plan,
                lambda item: str((item.payload or {}).get("plan_id") or "") == legacy_id,
            )
        elif backfilled and row.kind == "rewrite":
            legacy_confirmation = self._approved_confirmation_of(
                row, ConfirmationKind.suggestion_review, lambda _item: True
            )
        elif backfilled and row.kind == "edit":
            legacy_confirmation = self._approved_confirmation_of(
                row, ConfirmationKind.edit_batch, lambda _item: True
            )
        if legacy_confirmation is not None:
            self._consume(row, legacy_confirmation)
            return
        if local_mode and allow_local_bypass:
            row.status = "approved"
            row.approved_at = row.approved_at or utcnow()
            row.updated_at = utcnow()
            return
        raise ConflictError(
            "应用变更集需要先有一张用户批准的「changeset_review」确认单（绑定当前 changeset_id）",
            code=approval_code,
            details={"changeset_id": row.id},
        )

    # ------------------------------------------------------------------ 应用

    def _build_operations(self, items: list[ChangeSetItemRow]) -> list[PatchOperation]:
        operations: list[PatchOperation] = []
        for item in items:
            target = item.target or {}
            payload = {
                "op": item.operation,
                "target_locator": str(target.get("target_locator") or item.locator),
                "old_value": item.before,
                "new_value": item.after,
                "rule_id": str(target.get("rule_id") or item.source_ref or item.source),
                "confidence": float(target.get("confidence", 1.0)),
                "reversible": bool(target.get("reversible", True)),
            }
            try:
                operations.append(PatchOperation.from_dict(payload))
            except PatchError as exc:
                raise DomainError(
                    exc.message, code=exc.code, status_code=422, details=exc.details
                ) from exc
        return operations

    def _artifact_identity(
        self, row: ChangeSetRow, base: ArtifactRow, operations: list[PatchOperation]
    ) -> tuple[str, str, str]:
        refs = row.source_refs or {}
        op_dicts = [operation.to_dict() for operation in operations]
        if row.kind == "rewrite":
            key = hashlib.sha256(
                canonical_json({"base_sha256": base.sha256, "operations": op_dicts}).encode()
            ).hexdigest()[:12]
            return "rewritten_docx", f"rewrite-{key}.docx", f"rewrite-{key}.docx"
        if row.kind == "edit":
            key = hashlib.sha256(
                canonical_json({"base_sha256": base.sha256, "operations": op_dicts}).encode()
            ).hexdigest()[:12]
            return "edited_docx", f"edited-{key}.docx", f"edited-{key}.docx"
        legacy_kind = refs.get("legacy_kind")
        legacy_id = str(refs.get("legacy_id") or "")
        if legacy_kind == "patch_plan" and legacy_id:
            return "patched_docx", f"{legacy_id}:patched.docx", f"{legacy_id}.patched.docx"
        if refs.get("source") == "layout_fix":
            key = hashlib.sha256(
                canonical_json({"base": base.sha256, "operations": op_dicts}).encode()
            ).hexdigest()[:12]
            return "patched_docx", f"layout-{key}.docx", f"layout-{key}.docx"
        key = hashlib.sha256(
            canonical_json({"base_sha256": base.sha256, "operations": op_dicts}).encode()
        ).hexdigest()[:12]
        return "patched_docx", f"changeset-{key}.docx", f"changeset-{key}.docx"

    def _projection_sync(
        self, row: ChangeSetRow, artifact: ArtifactRow, result: dict[str, Any]
    ) -> None:
        refs = row.source_refs or {}
        now = utcnow()
        legacy_kind = refs.get("legacy_kind")
        legacy_id = str(refs.get("legacy_id") or "")
        if legacy_kind == "patch_plan" and legacy_id:
            plan = self.session.get(PatchPlanRow, legacy_id)
            if plan is not None:
                if plan.status == "draft":
                    plan.confirmed_at = plan.confirmed_at or now
                plan.status = "applied"
                plan.applied_artifact_id = artifact.id
                plan.result = result
                plan.applied_at = now
        elif legacy_kind == "suggestion_plan" and legacy_id:
            plan = self.session.get(SuggestionPlanRow, legacy_id)
            if plan is not None:
                if plan.status == "draft":
                    plan.confirmed_at = plan.confirmed_at or now
                plan.status = "applied"
                plan.applied_artifact_id = artifact.id
                plan.result = result
                plan.applied_at = now
        if row.kind == "edit" or legacy_kind == "edit_batch":
            edit_ids = list(result.get("edit_ids") or [])
            if edit_ids:
                for edit_id in edit_ids:
                    edit = self.session.get(EditRow, edit_id)
                    if edit is None:
                        continue
                    edit.status = "applied"
                    edit.applied_artifact_id = artifact.id
                    edit.applied_at = now
        self.session.flush()

    def apply(
        self,
        changeset_id: str,
        *,
        local_mode: bool | None = None,
        allow_local_bypass: bool = True,
        allow_legacy_patch_plan: bool = False,
        approval_code: str = "changeset_review_required",
    ) -> ChangeSetApplyResult:
        row = self.get(changeset_id)
        if row.applied_artifact_id or row.status == "applied":
            artifact = self.session.get(ArtifactRow, row.applied_artifact_id or "")
            if artifact is None:
                raise NotFoundError("派生 Artifact", row.applied_artifact_id or "")
            result = dict(row.result or {})
            return ChangeSetApplyResult(
                changeset=row,
                artifact=artifact,
                changes=list(result.get("changes") or []),
                skipped=list(result.get("skipped") or []),
                applied_item_ids=list(result.get("accepted_item_ids") or []),
                applied_suggestion_ids=list(result.get("suggestion_ids") or []),
                applied_edit_ids=list(result.get("edit_ids") or []),
                reused=True,
                result=result,
            )
        if row.status == "stale":
            raise ConflictError(
                "变更集基线已过期，请基于最新版本重建",
                code="changeset_base_stale",
                details={"changeset_id": row.id},
            )
        if row.status in {"rejected", "superseded"}:
            raise ConflictError(
                f"变更集状态为 {row.status}，不能应用",
                code="changeset_not_applicable",
                details={"changeset_id": row.id},
            )
        if local_mode is None:
            local_mode = self.settings is not None and self.settings.app_env.value in LOCAL_ENVS
        self._authorise(
            row,
            local_mode=local_mode,
            allow_local_bypass=allow_local_bypass,
            allow_legacy_patch_plan=allow_legacy_patch_plan,
            approval_code=approval_code,
        )

        if self.storage is None:
            raise ConflictError("缺少产物存储", code="storage_unavailable")
        base = self.session.get(ArtifactRow, row.base_artifact_id)
        if base is None or base.storage_path is None:
            raise NotFoundError("基线 Artifact", row.base_artifact_id)
        source = self.storage.resolve(base.storage_path)
        actual_sha = hashlib.sha256(source.read_bytes()).hexdigest()
        if base.sha256 != row.base_sha256 or actual_sha != row.base_sha256:
            row.status = "stale"
            row.updated_at = utcnow()
            row.result = {
                "error": "changeset_base_stale",
                "expected_sha256": row.base_sha256,
                "actual_sha256": actual_sha,
            }
            # stale 状态是失败后的业务事实，必须独立持久化后再返回 409。
            self.session.commit()
            raise ConflictError(
                "基线文件已变化，变更集已标记为 stale，请基于最新版本重建",
                code="changeset_base_stale",
                details={
                    "changeset_id": row.id,
                    "expected_sha256": row.base_sha256,
                    "actual_sha256": actual_sha,
                },
            )

        items = [item for item in self.items(row.id) if item.status == "accepted"]
        if not items:
            raise ConflictError("变更集中没有已勾选的变更项", code="changeset_no_accepted_items")
        operations = self._build_operations(items)
        artifact_kind, name, filename = self._artifact_identity(row, base, operations)
        skipped = list((row.source_refs or {}).get("skipped") or [])
        applied_item_ids = [item.id for item in items]
        applied_suggestion_ids = [item.source_ref for item in items if item.source == "suggestion"]
        applied_edit_ids = [item.source_ref for item in items if item.source == "edit"]
        max_bytes = (
            int(self.settings.max_upload_mb) * 1024 * 1024
            if self.settings is not None
            else 50 * 1024 * 1024
        )
        existing = next(
            (item for item in self.store.artifacts(row.task_id) if item.name == name), None
        )
        reused = existing is not None
        if existing is not None:
            artifact = existing
            changes = list((artifact.content or {}).get("changes") or [])
        else:
            try:
                with tempfile.TemporaryDirectory() as tmp:
                    target = Path(tmp) / "changeset.docx"
                    outcome = apply_patch(source=source, target=target, operations=operations)
                    with target.open("rb") as handle:
                        stored = self.storage.save(row.task_id, name, handle, max_bytes=max_bytes)
            except PatchError as exc:
                raise DomainError(
                    exc.message, code=exc.code, status_code=422, details=exc.details
                ) from exc
            changes = [dict(change) for change in outcome.changes]
            content: dict[str, Any] = {
                "base_artifact_id": base.id,
                "base_sha256": base.sha256,
                "changeset_id": row.id,
                "operation_count": len(operations),
                "changes": changes[:200],
            }
            if row.kind == "rewrite":
                content["suggestion_ids"] = applied_suggestion_ids
            if row.kind == "edit":
                content["edit_ids"] = applied_edit_ids
            if row.kind == "layout" or (row.source_refs or {}).get("legacy_kind") == "patch_plan":
                content["op_counts"] = _op_counts(changes)
            artifact = ArtifactRow(
                id=new_id("art"),
                task_id=row.task_id,
                step_id=None,
                kind=artifact_kind,
                name=name,
                sha256=stored.sha256,
                size_bytes=stored.size_bytes,
                content=content,
                confirmed=False,
                role=None,
                filename=filename,
                media_type=stored.media_type,
                storage_path=stored.relative_path,
                origin="derived",
                parent_artifact_id=base.id,
                created_at=utcnow(),
            )
            self.session.add(artifact)
            self.session.flush()
        now = utcnow()
        self.store.set_active_artifact(row.task_id, artifact.id)
        result = {
            "changes": changes,
            "sha256": artifact.sha256,
            "skipped": skipped,
            "suggestion_ids": applied_suggestion_ids,
            "edit_ids": applied_edit_ids,
            "accepted_item_ids": applied_item_ids,
            "changeset_id": row.id,
            "reused": reused,
        }
        row.status = "applied"
        row.applied_artifact_id = artifact.id
        row.applied_at = now
        row.updated_at = now
        row.result = result
        for item in items:
            item.status = "applied"
            item.decided_at = now
        self.session.flush()
        self._projection_sync(row, artifact, result)
        if not reused:
            self.store.append_event(
                row.task_id,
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
                        "changeset_id": row.id,
                    },
                    actor=Actor.agent,
                ),
            )
        self.session.flush()
        return ChangeSetApplyResult(
            changeset=row,
            artifact=artifact,
            changes=changes,
            skipped=skipped,
            applied_item_ids=applied_item_ids,
            applied_suggestion_ids=applied_suggestion_ids,
            applied_edit_ids=applied_edit_ids,
            reused=reused,
            result=result,
        )

    # ------------------------------------------------------------------ 复核/渲染

    def verify(
        self, changeset_id: str, *, not_applied_code: str = "changeset_not_applied"
    ) -> dict[str, Any]:
        row = self.get(changeset_id)
        if not row.applied_artifact_id:
            raise ConflictError("变更集尚未应用，无可复核的派生文件", code=not_applied_code)
        artifact = self.session.get(ArtifactRow, row.applied_artifact_id)
        if artifact is None or artifact.storage_path is None:
            raise NotFoundError("派生 Artifact", row.applied_artifact_id)
        if self.storage is None:
            raise ConflictError("缺少产物存储", code="storage_unavailable")
        pack_row = self.store.current_rule_pack(row.task_id)
        if pack_row is None or pack_row.status != "confirmed":
            raise ConflictError("规则包尚未确认", code="rule_pack_not_confirmed")
        pack = RulePack.from_dict(pack_row.content)
        derived_path = self.storage.resolve(artifact.storage_path)
        derived_ir = parse_docx(
            derived_path,
            filename=artifact.filename or artifact.name,
            sha256=artifact.sha256,
            size_bytes=artifact.size_bytes,
        )
        report = audit_document(derived_ir, pack)
        base = self.session.get(ArtifactRow, row.base_artifact_id)
        if base is None:
            raise NotFoundError("基线 Artifact", row.base_artifact_id)
        base_findings = _audit_findings_for_base(
            self.session, self.store, self.storage, row.task_id, base, pack
        )
        remaining = [finding.to_dict() for finding in report.findings]
        remaining_keys = {(item["rule_path"], item["locator"]) for item in remaining}
        resolved = [
            item
            for item in base_findings
            if (item["rule_path"], item["locator"]) not in remaining_keys
        ]
        counts: dict[str, int] = {"resolved": len(resolved), "remaining": len(remaining)}
        for severity in ("P0", "P1", "P2", "P3"):
            counts[severity] = report.counts.get(severity, 0)
        return {
            "resolved": resolved,
            "remaining": remaining,
            "needs_review": list((row.source_refs or {}).get("skipped") or []),
            "counts": counts,
            "checksum": report.checksum,
        }

    def render(
        self, changeset_id: str, *, not_applied_code: str = "changeset_not_applied"
    ) -> tuple[ArtifactRow, int]:
        row = self.get(changeset_id)
        if not row.applied_artifact_id:
            raise ConflictError("变更集尚未应用，没有可渲染的文件", code=not_applied_code)
        artifact = self.session.get(ArtifactRow, row.applied_artifact_id)
        if artifact is None or artifact.storage_path is None:
            raise NotFoundError("派生 Artifact", row.applied_artifact_id)
        if self.storage is None or self.settings is None:
            raise ConflictError("缺少渲染能力", code="render_unavailable")
        max_bytes = int(self.settings.max_upload_mb) * 1024 * 1024
        legacy_id = str((row.source_refs or {}).get("legacy_id") or row.id)
        try:
            with tempfile.TemporaryDirectory() as tmp:
                result = render_docx(self.storage.resolve(artifact.storage_path), Path(tmp))
                with result.pdf_path.open("rb") as handle:
                    stored = self.storage.save(
                        row.task_id, f"{legacy_id}.pdf", handle, max_bytes=max_bytes
                    )
        except RenderUnavailable as exc:
            raise ConflictError(str(exc), code="render_unavailable") from exc
        pdf_artifact = ArtifactRow(
            id=new_id("art"),
            task_id=row.task_id,
            step_id=None,
            kind="rendered_pdf",
            name=f"{legacy_id}:rendered.pdf",
            sha256=stored.sha256,
            size_bytes=stored.size_bytes,
            content={"base_artifact_id": artifact.id, "pages": result.page_count},
            confirmed=False,
            role=None,
            filename=f"{legacy_id}.pdf",
            media_type=stored.media_type,
            storage_path=stored.relative_path,
            origin="rendered",
            created_at=utcnow(),
        )
        self.session.add(pdf_artifact)
        self.session.flush()
        return pdf_artifact, result.page_count


def describe_changeset_item(item: ChangeSetItemRow) -> dict[str, Any]:
    return {
        "id": item.id,
        "changeset_id": item.changeset_id,
        "task_id": item.task_id,
        "locator": item.locator,
        "node_id": item.node_id,
        "operation": item.operation,
        "target": dict(item.target or {}),
        "before": item.before,
        "after": item.after,
        "reason": item.reason,
        "source": item.source,
        "source_ref": item.source_ref,
        "severity": item.severity,
        "risk": item.risk,
        "status": item.status,
        "diff": item.diff,
        "order_no": item.order_no,
        "created_at": item.created_at,
        "decided_at": item.decided_at,
    }


def describe_changeset(row: ChangeSetRow, items: list[ChangeSetItemRow]) -> dict[str, Any]:
    return {
        "id": row.id,
        "task_id": row.task_id,
        "kind": row.kind,
        "title": row.title,
        "summary": row.summary,
        "base_artifact_id": row.base_artifact_id,
        "base_sha256": row.base_sha256,
        "status": row.status,
        "approval_id": row.approval_id,
        "applied_artifact_id": row.applied_artifact_id,
        "result": row.result,
        "source_refs": row.source_refs,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
        "approved_at": row.approved_at,
        "applied_at": row.applied_at,
        "items": items,
    }


__all__ = [
    "ChangeSetApplyResult",
    "ChangeSetService",
    "describe_changeset",
    "describe_changeset_item",
]
