"""仓储层：把领域操作落到 SQLite/PostgreSQL 上。

只做"取/存/追加"，不含业务判断；状态合法性与事件顺序由 ``app/agent/runtime.py`` 负责。
幂等性靠数据库唯一约束兜底：
- ``steps.idempotency_key``           同一逻辑步骤只执行一次
- ``artifacts(task_id, name)``        同一任务不产出两份同名产物
- ``events(task_id, seq)``            事件序号不可重复（并发写时直接失败而不是静默乱序）
"""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.domain.confirmation import ConfirmationKind, ConfirmationStatus
from app.domain.errors import ConflictError, NotFoundError
from app.domain.events import EVENT_SCHEMA_VERSION, PendingEvent
from app.domain.task import StepStatus, TaskStatus
from app.models.agent import (
    ArtifactRow,
    ConfirmationRow,
    ConversationRow,
    EditRow,
    EventRow,
    IdempotencyRow,
    MessageRow,
    PatchPlanRow,
    RulePackRow,
    StepRow,
    SuggestionPlanRow,
    SuggestionRow,
    TaskRow,
)
from app.storage.local import LocalArtifactStore
from rule_engine.models import PackStatus, RulePack, RuleStatus


def utcnow() -> datetime:
    return datetime.now(UTC)


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:20]}"


def canonical_json(payload: Any) -> str:
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class StepSpec:
    seq: int
    name: str
    kind: str


class TaskStore:
    def __init__(self, session: Session) -> None:
        self.session = session

    # ------------------------------------------------------------------ 任务

    def create_task(self, goal: str, *, content_review: bool = False) -> TaskRow:
        timestamp = utcnow()
        task = TaskRow(
            id=new_id("task"),
            status=TaskStatus.created.value,
            goal=goal,
            content_review=content_review,
            created_at=timestamp,
            updated_at=timestamp,
        )
        self.session.add(task)
        self.session.flush()
        return task

    def require_task(self, task_id: str) -> TaskRow:
        task = self.session.get(TaskRow, task_id)
        if task is None:
            raise NotFoundError("任务", task_id)
        return task

    def touch(self, task: TaskRow) -> None:
        task.updated_at = utcnow()

    # ------------------------------------------------------------------ 步骤

    def create_steps(self, task: TaskRow, specs: Sequence[StepSpec]) -> list[StepRow]:
        rows = [
            StepRow(
                id=new_id("step"),
                task_id=task.id,
                seq=spec.seq,
                name=spec.name,
                kind=spec.kind,
                status=StepStatus.pending.value,
                idempotency_key=f"{task.id}:step:{spec.seq}",
            )
            for spec in specs
        ]
        self.session.add_all(rows)
        self.session.flush()
        return rows

    def steps(self, task_id: str) -> list[StepRow]:
        statement = select(StepRow).where(StepRow.task_id == task_id).order_by(StepRow.seq)
        return list(self.session.execute(statement).scalars())

    def next_pending_step(self, task_id: str) -> StepRow | None:
        statement = (
            select(StepRow)
            .where(StepRow.task_id == task_id, StepRow.status == StepStatus.pending.value)
            .order_by(StepRow.seq)
            .limit(1)
        )
        return self.session.execute(statement).scalars().first()

    # ------------------------------------------------------------------ 产物

    def artifacts(self, task_id: str) -> list[ArtifactRow]:
        statement = (
            select(ArtifactRow)
            .where(ArtifactRow.task_id == task_id)
            .order_by(ArtifactRow.created_at, ArtifactRow.name)
        )
        return list(self.session.execute(statement).scalars())

    def active_artifact(self, task_id: str) -> ArtifactRow | None:
        task = self.require_task(task_id)
        if not task.active_artifact_id:
            return None
        row = self.session.get(ArtifactRow, task.active_artifact_id)
        if row is None or row.task_id != task_id or not row.storage_path:
            return None
        return row

    def set_active_artifact(self, task_id: str, artifact_id: str) -> ArtifactRow:
        """切换当前派生稿；只允许本任务的 DOCX 文件型 Artifact。"""
        task = self.require_task(task_id)
        row = self.session.get(ArtifactRow, artifact_id)
        if row is None or row.task_id != task_id:
            raise NotFoundError("Artifact", artifact_id)
        if row.kind not in {"source_file", "edited_docx", "patched_docx", "rewritten_docx"}:
            raise ConflictError("该 Artifact 不是可回退的论文版本", code="artifact_not_versionable")
        if not row.storage_path:
            raise ConflictError("该 Artifact 没有文件内容", code="artifact_file_missing")
        task.active_artifact_id = artifact_id
        self.touch(task)
        self.session.flush()
        return row

    def artifact_lineage(self, task_id: str, artifact_id: str) -> list[ArtifactRow]:
        """从指定版本沿 parent_artifact_id 回溯，返回 [自身, 父, 祖父...]。"""
        lineage: list[ArtifactRow] = []
        seen: set[str] = set()
        current: str | None = artifact_id
        while current and current not in seen:
            seen.add(current)
            row = self.session.get(ArtifactRow, current)
            if row is None or row.task_id != task_id:
                break
            lineage.append(row)
            current = row.parent_artifact_id
        return lineage

    def rollback_applied_edits(self, task_id: str, active_artifact_id: str) -> list[EditRow]:
        """回退到某版本时，把不在该谱系上的“已应用”提案退回 pending。

        这样再次应用修改时不会把回退掉的后续编辑重新带回来；用户仍可在
        修改卡里重新确认这些提案。
        """
        lineage_ids = {row.id for row in self.artifact_lineage(task_id, active_artifact_id)}
        reverted: list[EditRow] = []
        for row in self.edits(task_id):
            if row.status == "applied" and row.applied_artifact_id not in lineage_ids:
                row.status = "pending"
                row.applied_artifact_id = None
                row.applied_at = None
                reverted.append(row)
        self.session.flush()
        return reverted

    def record_artifact(
        self,
        *,
        task_id: str,
        step_id: str | None,
        kind: str,
        name: str,
        content: dict[str, Any],
    ) -> tuple[ArtifactRow, bool]:
        """返回 (产物, 是否新建)。同名产物已存在时直接复用，保证重放不产生副本。"""
        existing = self.session.execute(
            select(ArtifactRow).where(ArtifactRow.task_id == task_id, ArtifactRow.name == name)
        ).scalar_one_or_none()
        if existing is not None:
            return existing, False

        serialized = canonical_json(content)
        artifact = ArtifactRow(
            id=new_id("art"),
            task_id=task_id,
            step_id=step_id,
            kind=kind,
            name=name,
            sha256=sha256_text(serialized),
            size_bytes=len(serialized.encode("utf-8")),
            content=content,
            confirmed=False,
            created_at=utcnow(),
        )
        self.session.add(artifact)
        self.session.flush()
        return artifact, True

    def referenced_storage_paths(self, *, task_id: str | None = None) -> set[str]:
        """数据库仍引用的磁盘相对路径（文件型 Artifact），用于 GC 防误删。"""
        statement = select(ArtifactRow.storage_path).where(ArtifactRow.storage_path.is_not(None))
        if task_id is not None:
            statement = statement.where(ArtifactRow.task_id == task_id)
        return {str(path) for path in self.session.execute(statement).scalars() if path}

    def referenced_storage_sha256(self, *, task_id: str | None = None) -> set[str]:
        """数据库仍引用的文件型 Artifact 摘要，配合路径集合做 sha256 级防误删。"""
        statement = select(ArtifactRow.sha256).where(ArtifactRow.storage_path.is_not(None))
        if task_id is not None:
            statement = statement.where(ArtifactRow.task_id == task_id)
        return {str(digest) for digest in self.session.execute(statement).scalars() if digest}

    def delete_artifact(self, artifact_id: str) -> str | None:
        """删除产物记录；若其文件已无任何记录引用，返回待回收的相对路径。"""
        row = self.session.get(ArtifactRow, artifact_id)
        if row is None:
            raise NotFoundError("Artifact", artifact_id)
        storage_path = row.storage_path
        self.session.delete(row)
        self.session.flush()
        if storage_path and storage_path not in self.referenced_storage_paths():
            return storage_path
        return None

    def delete_artifact_file(self, artifact_id: str, storage: LocalArtifactStore) -> int:
        """删除产物记录并同步回收磁盘文件（若仍被其他记录引用则保留文件）。"""
        orphan_path = self.delete_artifact(artifact_id)
        if orphan_path is None:
            return 0
        try:
            return storage.delete(orphan_path)
        except FileNotFoundError:
            return 0

    # -------------------------------------------------------------- 确认节点

    def create_confirmation(
        self,
        *,
        task_id: str,
        step_id: str,
        kind: ConfirmationKind,
        title: str,
        summary: str,
        items: list[dict[str, Any]],
        payload: dict[str, Any] | None = None,
        result: dict[str, Any] | None = None,
    ) -> ConfirmationRow:
        confirmation = ConfirmationRow(
            id=new_id("cfm"),
            task_id=task_id,
            step_id=step_id,
            kind=kind.value,
            status=ConfirmationStatus.pending.value,
            title=title,
            summary=summary,
            items=items,
            payload=payload,
            result=result,
            requested_at=utcnow(),
        )
        self.session.add(confirmation)
        self.session.flush()
        return confirmation

    def confirmations(self, task_id: str) -> list[ConfirmationRow]:
        statement = (
            select(ConfirmationRow)
            .where(ConfirmationRow.task_id == task_id)
            .order_by(ConfirmationRow.requested_at, ConfirmationRow.id)
        )
        return list(self.session.execute(statement).scalars())

    def pending_confirmation(self, task_id: str) -> ConfirmationRow | None:
        statement = (
            select(ConfirmationRow)
            .where(
                ConfirmationRow.task_id == task_id,
                ConfirmationRow.status == ConfirmationStatus.pending.value,
            )
            .order_by(ConfirmationRow.requested_at)
            .limit(1)
        )
        return self.session.execute(statement).scalars().first()

    def require_confirmation(self, task_id: str, confirmation_id: str) -> ConfirmationRow:
        confirmation = self.session.get(ConfirmationRow, confirmation_id)
        if confirmation is None or confirmation.task_id != task_id:
            raise NotFoundError("确认单", confirmation_id)
        return confirmation

    # ------------------------------------------------------------------ 事件

    def next_seq(self, task_id: str) -> int:
        statement = select(func.coalesce(func.max(EventRow.seq), 0)).where(
            EventRow.task_id == task_id
        )
        current = self.session.execute(statement).scalar_one()
        return int(current) + 1

    def append_event(self, task_id: str, event: PendingEvent) -> EventRow:
        row = EventRow(
            id=new_id("evt"),
            task_id=task_id,
            seq=self.next_seq(task_id),
            type=event.type.value,
            occurred_at=event.occurred_at,
            schema_version=EVENT_SCHEMA_VERSION,
            actor=event.actor.value,
            payload=event.redacted_payload(),
        )
        self.session.add(row)
        self.session.flush()
        return row

    def events(self, task_id: str, *, after_seq: int = 0, limit: int = 500) -> list[EventRow]:
        statement = (
            select(EventRow)
            .where(EventRow.task_id == task_id, EventRow.seq > after_seq)
            .order_by(EventRow.seq)
            .limit(limit)
        )
        return list(self.session.execute(statement).scalars())

    def consume_confirmation(self, confirmation_id: str, *, marker: dict[str, Any]) -> bool:
        """把确认单标记为"已用掉"。

        条件更新（``consumed_at IS NULL``）保证同一张单只能被消费一次：
        并发或重放时第二个调用拿到 rowcount=0，调用方应据此拒绝。
        """
        execution = self.session.execute(
            update(ConfirmationRow)
            .where(
                ConfirmationRow.id == confirmation_id,
                ConfirmationRow.consumed_at.is_(None),
            )
            .values(consumed_at=utcnow(), result=marker)
        )
        # DML 的 CursorResult 有 rowcount，但类型标注给的是 Result，取不到这个属性。
        return bool(getattr(execution, "rowcount", 0))

    # ---------------------------------------------------------------- 对话

    def conversation(self, task_id: str) -> ConversationRow | None:
        statement = select(ConversationRow).where(ConversationRow.task_id == task_id)
        return self.session.execute(statement).scalar_one_or_none()

    def ensure_conversation(self, task_id: str) -> ConversationRow:
        """一个任务只有一条对话；并发冲突时靠唯一约束兜底并取回已有那条。"""
        existing = self.conversation(task_id)
        if existing is not None:
            return existing

        now = utcnow()
        row = ConversationRow(id=new_id("conv"), task_id=task_id, created_at=now, updated_at=now)
        try:
            # 用 SAVEPOINT 隔离：唯一约束冲突只回滚这一条插入，不牵连外层事务。
            with self.session.begin_nested():
                self.session.add(row)
        except IntegrityError:
            survivor = self.conversation(task_id)
            if survivor is None:
                raise
            return survivor
        return row

    def messages(
        self, conversation_id: str, *, after_seq: int = 0, limit: int = 200
    ) -> list[MessageRow]:
        statement = (
            select(MessageRow)
            .where(MessageRow.conversation_id == conversation_id, MessageRow.seq > after_seq)
            .order_by(MessageRow.seq)
            .limit(limit)
        )
        return list(self.session.execute(statement).scalars())

    def recent_messages(
        self,
        conversation_id: str,
        *,
        limit: int = 40,
        before_seq: int | None = None,
    ) -> list[MessageRow]:
        """按时间顺序返回最近 limit 条消息（可限定在 before_seq 之前）。"""
        statement = select(MessageRow).where(MessageRow.conversation_id == conversation_id)
        if before_seq is not None:
            statement = statement.where(MessageRow.seq < before_seq)
        statement = statement.order_by(MessageRow.seq.desc()).limit(limit)
        rows = list(self.session.execute(statement).scalars())
        rows.reverse()
        return rows

    def append_message(
        self,
        conversation_id: str,
        *,
        role: str,
        content: str,
        tool_traces: list[dict[str, Any]] | None = None,
        stopped_reason: str | None = None,
    ) -> MessageRow:
        last_error: IntegrityError | None = None
        for _ in range(5):
            current = self.session.execute(
                select(func.coalesce(func.max(MessageRow.seq), 0)).where(
                    MessageRow.conversation_id == conversation_id
                )
            ).scalar_one()
            row = MessageRow(
                id=new_id("msg"),
                conversation_id=conversation_id,
                seq=int(current) + 1,
                role=role,
                content=content,
                tool_traces=tool_traces,
                stopped_reason=stopped_reason,
                created_at=utcnow(),
            )
            try:
                with self.session.begin_nested():
                    self.session.add(row)
                    self.session.flush()
            except IntegrityError as exc:
                last_error = exc
                if row in self.session:
                    self.session.expunge(row)
                continue

            conversation = self.session.get(ConversationRow, conversation_id)
            if conversation is not None:
                conversation.updated_at = row.created_at
            return row
        assert last_error is not None
        raise last_error

    # ---------------------------------------------------------------- 幂等记录

    def idempotency_get(self, key: str) -> IdempotencyRow | None:
        return self.session.get(IdempotencyRow, key)

    def idempotency_put(
        self,
        *,
        key: str,
        scope: str,
        request_hash: str,
        status_code: int,
        response: dict[str, Any],
    ) -> IdempotencyRow:
        row = IdempotencyRow(
            key=key,
            scope=scope,
            request_hash=request_hash,
            status_code=status_code,
            response=response,
            created_at=utcnow(),
        )
        self.session.add(row)
        self.session.flush()
        return row

    # ---------------------------------------------------------------- 规则包

    def current_rule_pack(self, task_id: str) -> RulePackRow | None:
        statement = (
            select(RulePackRow)
            .where(RulePackRow.task_id == task_id)
            .order_by(RulePackRow.version.desc())
            .limit(1)
        )
        return self.session.execute(statement).scalars().first()

    def save_rule_pack(
        self,
        *,
        task_id: str,
        pack: RulePack,
        status: str,
        version: int,
        parent_version: int | None,
    ) -> RulePackRow:
        if len(pack.pack_id) > 120:
            raise ConflictError("规则包 pack_id 不能超过 120 字符", code="rule_pack_id_too_long")
        payload = replace(pack, version=version, status=PackStatus(status)).to_dict()
        row = RulePackRow(
            pack_id=pack.pack_id,
            version=version,
            task_id=task_id,
            status=status,
            checksum=pack.checksum,
            content=payload,
            parent_version=parent_version,
            created_at=utcnow(),
        )
        self.session.add(row)
        self.session.flush()
        return row

    def confirm_rule_pack(self, task: TaskRow) -> RulePackRow:
        """生成一个独立的 confirmed 版本，原草稿行保持不可变。"""
        row = self.current_rule_pack(task.id)
        if row is None:
            raise NotFoundError("规则包", task.id)
        if row.status == PackStatus.confirmed.value:
            task.rule_pack_id = row.pack_id
            task.rule_pack_version = row.version
            return row

        pack = RulePack.from_dict(row.content)
        confirmed = {
            path: replace(rule, status=RuleStatus.confirmed)
            for path, rule in pack.rules.items()
            if rule.status is not RuleStatus.disabled
        }
        next_version = row.version + 1
        pack = replace(
            pack,
            version=next_version,
            parent_version=row.version,
            rules=confirmed,
            status=PackStatus.confirmed,
        )
        payload = pack.to_dict()
        new_row = RulePackRow(
            pack_id=row.pack_id,
            version=next_version,
            task_id=task.id,
            status=PackStatus.confirmed.value,
            checksum=pack.checksum,
            content=payload,
            parent_version=row.version,
            created_at=utcnow(),
            confirmed_at=utcnow(),
        )
        self.session.add(new_row)
        task.rule_pack_id = new_row.pack_id
        task.rule_pack_version = new_row.version
        self.touch(task)
        self.session.flush()
        return new_row

    def rule_pack_versions(self, pack_id: str) -> list[RulePackRow]:
        statement = (
            select(RulePackRow).where(RulePackRow.pack_id == pack_id).order_by(RulePackRow.version)
        )
        return list(self.session.execute(statement).scalars())

    def get_rule_pack(self, pack_id: str, version: int) -> RulePackRow:
        row = self.session.get(RulePackRow, (pack_id, version))
        if row is None:
            raise NotFoundError("规则包版本", f"{pack_id}@{version}")
        return row

    # ---------------------------------------------------------------- 修复计划

    def create_patch_plan(
        self,
        *,
        task_id: str,
        base_artifact_id: str,
        base_sha256: str,
        operations: list[dict[str, Any]],
        skipped: list[dict[str, Any]],
    ) -> PatchPlanRow:
        row = PatchPlanRow(
            id=new_id("plan"),
            task_id=task_id,
            status="draft",
            base_artifact_id=base_artifact_id,
            base_sha256=base_sha256,
            operations=operations,
            skipped=skipped,
            created_at=utcnow(),
        )
        self.session.add(row)
        self.session.flush()
        return row

    def get_patch_plan(self, plan_id: str) -> PatchPlanRow:
        row = self.session.get(PatchPlanRow, plan_id)
        if row is None:
            raise NotFoundError("修复计划", plan_id)
        return row

    def patch_plans(self, task_id: str) -> list[PatchPlanRow]:
        statement = (
            select(PatchPlanRow)
            .where(PatchPlanRow.task_id == task_id)
            .order_by(PatchPlanRow.created_at, PatchPlanRow.id)
        )
        return list(self.session.execute(statement).scalars())

    def confirm_patch_plan(self, plan_id: str) -> PatchPlanRow:
        row = self.get_patch_plan(plan_id)
        if row.status == "applied":
            return row
        row.status = "confirmed"
        row.confirmed_at = utcnow()
        self.session.flush()
        return row

    def mark_patch_plan_applied(
        self,
        plan_id: str,
        *,
        artifact_id: str,
        result: dict[str, Any],
    ) -> PatchPlanRow:
        row = self.get_patch_plan(plan_id)
        row.status = "applied"
        row.applied_artifact_id = artifact_id
        row.result = result
        row.applied_at = utcnow()
        self.session.flush()
        return row

    # ---------------------------------------------------------------- 润色建议

    def save_suggestion(
        self,
        *,
        task_id: str,
        paragraph_node_id: str,
        locator: str,
        original: str,
        suggested: str,
        reason: str,
        risk: str,
        violations: list[str],
        diff: list[dict[str, Any]],
        model_provider: str | None = None,
        model_name: str | None = None,
    ) -> SuggestionRow:
        row = SuggestionRow(
            id=new_id("sug"),
            task_id=task_id,
            paragraph_node_id=paragraph_node_id,
            locator=locator,
            original=original,
            suggested=suggested,
            reason=reason,
            risk=risk,
            status="needs_review" if violations else "pending",
            violations=violations,
            diff=diff,
            model_provider=model_provider,
            model_name=model_name,
            created_at=utcnow(),
        )
        self.session.add(row)
        self.session.flush()
        return row

    def suggestions(self, task_id: str) -> list[SuggestionRow]:
        statement = (
            select(SuggestionRow)
            .where(SuggestionRow.task_id == task_id)
            .order_by(SuggestionRow.created_at)
        )
        return list(self.session.execute(statement).scalars())

    def get_suggestion(self, suggestion_id: str) -> SuggestionRow:
        row = self.session.get(SuggestionRow, suggestion_id)
        if row is None:
            raise NotFoundError("润色建议", suggestion_id)
        return row

    def decide_suggestion(self, suggestion_id: str, *, decision: str) -> SuggestionRow:
        """pending → accepted/rejected；needs_review 只能拒绝；终态重复提交幂等。"""
        row = self.get_suggestion(suggestion_id)
        if decision not in {"accepted", "rejected"}:
            raise ConflictError("decision 只能是 accepted 或 rejected", code="invalid_decision")
        if row.status == decision:
            return row
        if row.status in {"accepted", "rejected"}:
            raise ConflictError(
                f"建议已经是 {row.status}，不能再改为 {decision}",
                code="suggestion_already_decided",
            )
        if row.status == "needs_review" and decision == "accepted":
            raise ConflictError(
                "这条建议改动了受保护内容，必须先人工确认后再接受",
                code="suggestion_blocked",
            )
        row.status = decision
        row.decided_at = utcnow()
        self.session.flush()
        return row

    # ------------------------------------------------------------ 润色应用计划

    def create_suggestion_plan(
        self,
        *,
        task_id: str,
        base_artifact_id: str,
        base_sha256: str,
        suggestion_ids: list[str],
        operations: list[dict[str, Any]],
        skipped: list[dict[str, Any]],
    ) -> SuggestionPlanRow:
        row = SuggestionPlanRow(
            id=new_id("splan"),
            task_id=task_id,
            status="draft",
            base_artifact_id=base_artifact_id,
            base_sha256=base_sha256,
            suggestion_ids=suggestion_ids,
            operations=operations,
            skipped=skipped,
            created_at=utcnow(),
        )
        self.session.add(row)
        self.session.flush()
        return row

    def get_suggestion_plan(self, plan_id: str) -> SuggestionPlanRow:
        row = self.session.get(SuggestionPlanRow, plan_id)
        if row is None:
            raise NotFoundError("润色应用计划", plan_id)
        return row

    def suggestion_plans(self, task_id: str) -> list[SuggestionPlanRow]:
        statement = (
            select(SuggestionPlanRow)
            .where(SuggestionPlanRow.task_id == task_id)
            .order_by(SuggestionPlanRow.created_at, SuggestionPlanRow.id)
        )
        return list(self.session.execute(statement).scalars())

    def confirm_suggestion_plan(self, plan_id: str) -> SuggestionPlanRow:
        row = self.get_suggestion_plan(plan_id)
        if row.status == "applied":
            return row
        if row.status == "draft":
            row.status = "confirmed"
            row.confirmed_at = utcnow()
            self.session.flush()
        return row

    def mark_suggestion_plan_applied(
        self,
        plan_id: str,
        *,
        artifact_id: str,
        result: dict[str, Any],
    ) -> SuggestionPlanRow:
        row = self.get_suggestion_plan(plan_id)
        row.status = "applied"
        row.applied_artifact_id = artifact_id
        row.result = result
        row.applied_at = utcnow()
        self.session.flush()
        return row

    # ------------------------------------------------------------ 修改提案（edits）

    def save_edit(
        self,
        *,
        task_id: str,
        paragraph_node_id: str,
        locator: str,
        original: str,
        suggested: str,
        reason: str,
        operation: str = "replace",
    ) -> EditRow:
        existing = self.session.execute(
            select(EditRow).where(
                EditRow.task_id == task_id,
                EditRow.locator == locator,
                EditRow.suggested == suggested,
                EditRow.operation == operation,
            )
        ).scalar_one_or_none()
        if existing is not None:
            return existing
        row = EditRow(
            id=new_id("edit"),
            task_id=task_id,
            paragraph_node_id=paragraph_node_id,
            locator=locator,
            operation=operation,
            original=original,
            suggested=suggested,
            reason=reason,
            status="pending",
            created_at=utcnow(),
        )
        self.session.add(row)
        self.session.flush()
        return row

    def edits(self, task_id: str) -> list[EditRow]:
        statement = (
            select(EditRow)
            .where(EditRow.task_id == task_id)
            .order_by(EditRow.created_at, EditRow.id)
        )
        return list(self.session.execute(statement).scalars())

    def get_edit(self, edit_id: str) -> EditRow:
        row = self.session.get(EditRow, edit_id)
        if row is None:
            raise NotFoundError("修改提案", edit_id)
        return row

    def decide_edit(self, edit_id: str, *, decision: str) -> EditRow:
        """pending → accepted/rejected；已应用不可改；同一决议重复提交幂等。"""
        row = self.get_edit(edit_id)
        if decision not in {"accepted", "rejected"}:
            raise ConflictError("decision 只能是 accepted 或 rejected", code="invalid_decision")
        if row.status == decision:
            return row
        if row.status in {"accepted", "rejected", "applied"}:
            raise ConflictError(
                f"修改提案已经是 {row.status}，不能再改为 {decision}",
                code="edit_already_decided",
            )
        row.status = decision
        row.decided_at = utcnow()
        self.session.flush()
        return row

    def mark_edits_applied(self, edit_ids: list[str], *, artifact_id: str) -> None:
        for edit_id in edit_ids:
            row = self.get_edit(edit_id)
            row.status = "applied"
            row.applied_artifact_id = artifact_id
            row.applied_at = utcnow()
        self.session.flush()

    def reset_accepted_edits(
        self, task_id: str, *, edit_ids: list[str] | set[str] | None = None
    ) -> list[EditRow]:
        """把已接受但还没应用的提案撤回为 pending（应用失败时回滚状态）。"""
        allowed = set(edit_ids) if edit_ids is not None else None
        rows = [
            row
            for row in self.edits(task_id)
            if row.status == "accepted" and (allowed is None or row.id in allowed)
        ]
        for row in rows:
            row.status = "pending"
            row.decided_at = None
        self.session.flush()
        return rows


__all__ = [
    "EditRow",
    "PatchPlanRow",
    "StepSpec",
    "SuggestionPlanRow",
    "SuggestionRow",
    "TaskStore",
    "canonical_json",
    "new_id",
    "sha256_text",
    "utcnow",
]
