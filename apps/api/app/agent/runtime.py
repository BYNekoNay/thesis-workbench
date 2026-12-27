"""Agent 运行期：把状态机、事件流、确认节点和产物串成一条可恢复的流程。

关键约束（对应计划 KTD-001 / R-002 / R-008）：

1. 每一次状态变化都走 ``ensure_transition`` 白名单，并写一条
   ``task.status_changed``；磁盘快照可以用事件流重放校验。
2. 确认节点是硬闸门：``awaiting_confirmation`` 下不能执行下一步，
   只能提交确认、暂停或失败。
3. 步骤执行是幂等的：产物按 (task_id, name) 去重，事件 seq 由唯一约束兜底，
   因此"同一请求重试两次"不会产生第二份产物或第二个事件。
4. 本类只 flush，不 commit；事务边界属于 API 层，这样调用方可以连同幂等记录一起提交。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Any

from app.agent.steps import STEP_HANDLERS, StepContext, steps_for
from app.domain.confirmation import (
    ConfirmationKind,
    ConfirmationStatus,
    Decision,
    resolve,
)
from app.domain.errors import ConflictError
from app.domain.events import Actor, EventType, PendingEvent
from app.domain.task import (
    InvalidTransition,
    TaskStatus,
    ensure_transition,
    is_terminal,
)
from app.models.agent import ArtifactRow, ConfirmationRow, StepRow, TaskRow
from app.persistence.store import TaskStore, utcnow
from app.tools.builtin import build_tool_registry
from app.tools.registry import ToolRegistry
from model_gateway import ModelGateway
from rule_engine.models import PackStatus, Rule, RulePack, RuleSource, RuleStatus, SourceKind


@dataclass(frozen=True, slots=True)
class TaskView:
    task: TaskRow
    steps: list[StepRow]
    artifacts: list[ArtifactRow]
    confirmations: list[ConfirmationRow]

    @property
    def pending_confirmation(self) -> ConfirmationRow | None:
        for confirmation in self.confirmations:
            if confirmation.status == ConfirmationStatus.pending.value:
                return confirmation
        return None


class TaskRuntime:
    def __init__(
        self,
        store: TaskStore,
        registry: ToolRegistry | None = None,
        gateway: ModelGateway | None = None,
    ) -> None:
        self.store = store
        self.registry = registry if registry is not None else build_tool_registry()
        self.gateway = gateway

    # ------------------------------------------------------------------ 读

    def view(self, task: TaskRow) -> TaskView:
        return TaskView(
            task=task,
            steps=self.store.steps(task.id),
            artifacts=self.store.artifacts(task.id),
            confirmations=self.store.confirmations(task.id),
        )

    def get(self, task_id: str) -> TaskView:
        return self.view(self.store.require_task(task_id))

    # ------------------------------------------------------------------ 建单

    def create(self, goal: str, *, content_review: bool = False) -> TaskView:
        steps = steps_for(content_review=content_review)
        task = self.store.create_task(goal, content_review=content_review)
        self._emit(
            task,
            EventType.task_created,
            {
                "goal": goal,
                "planned_steps": len(steps),
                "content_review": content_review,
            },
            actor=Actor.user,
        )
        self._transition(task, TaskStatus.collecting)
        self._transition(task, TaskStatus.planned)
        self.store.create_steps(task, steps)
        self._advance(task)
        return self.view(task)

    # ------------------------------------------------------------------ 推进

    def run(self, task_id: str) -> TaskView:
        task = self.store.require_task(task_id)
        status = TaskStatus(task.status)

        if is_terminal(status):
            raise InvalidTransition(status, TaskStatus.running)
        if status is TaskStatus.awaiting_confirmation:
            raise ConflictError(
                "还有待确认的节点，先提交确认再继续",
                code="confirmation_pending",
                details={
                    "confirmation_id": getattr(self.store.pending_confirmation(task.id), "id", None)
                },
            )

        recovered = self._reset_stale_steps(task)
        if status is TaskStatus.paused:
            pending = self.store.pending_confirmation(task.id)
            if pending is not None:
                # 暂停时还有确认单在，恢复必须回到"等确认"，不能越过这道闸门。
                self._emit_resumed(
                    task, status, pending_confirmation=pending.id, recovered=recovered
                )
                self._transition(task, TaskStatus.awaiting_confirmation)
                return self.view(task)

            self._emit_resumed(task, status, recovered=recovered)
            self._transition(task, TaskStatus.planned)
            self._transition(task, TaskStatus.running)
        elif status in {TaskStatus.created, TaskStatus.collecting, TaskStatus.planned}:
            if status is TaskStatus.created:
                self._transition(task, TaskStatus.collecting)
            if status in {TaskStatus.created, TaskStatus.collecting}:
                self._transition(task, TaskStatus.planned)
            self._transition(task, TaskStatus.running)
        elif recovered:
            # 上一次进程在步骤执行中退出：这里不静默续跑，而是把恢复写进事件。
            self._emit_resumed(task, status, recovered=recovered)

        self._advance(task)
        return self.view(task)

    def _emit_resumed(
        self,
        task: TaskRow,
        from_status: TaskStatus,
        *,
        pending_confirmation: str | None = None,
        recovered: list[str] | None = None,
    ) -> None:
        payload: dict[str, Any] = {"from": from_status.value}
        if pending_confirmation is not None:
            payload["pending_confirmation"] = pending_confirmation
        if recovered:
            payload["recovered_steps"] = recovered
            payload["reason"] = "stale_step_recovery"
        self._emit(task, EventType.task_resumed, payload)

    def pause(self, task_id: str, *, reason: str = "user") -> TaskView:
        task = self.store.require_task(task_id)
        status = TaskStatus(task.status)
        if status is TaskStatus.paused:
            return self.view(task)
        if is_terminal(status):
            raise InvalidTransition(status, TaskStatus.paused)
        self._transition(task, TaskStatus.paused, reason=reason)
        return self.view(task)

    # ------------------------------------------------------------------ 确认

    def resolve_confirmation(
        self,
        task_id: str,
        confirmation_id: str,
        decision: Decision,
        *,
        items: list[dict[str, Any]] | None = None,
        note: str | None = None,
        advance: bool = True,
    ) -> TaskView:
        task = self.store.require_task(task_id)
        confirmation = self.store.require_confirmation(task_id, confirmation_id)
        status = TaskStatus(task.status)
        # 对话授权单属于消息恢复路径；API 侧（step_id 为 suggestions/edits）发起的
        # 润色范围、应用润色、批量应用确认单是独立授权单，只记录人的决定，绝不推进主状态机。
        # 步骤处理器（step_xxx）在主流程中发出的同名确认单仍走正常推进逻辑。
        auxiliary_kinds = {
            ConfirmationKind.rewrite_scope.value,
            ConfirmationKind.suggestion_review.value,
            ConfirmationKind.edit_batch.value,
        }
        if confirmation.kind in {
            ConfirmationKind.agent_external_call.value,
            ConfirmationKind.changeset_review.value,
        } or (
            confirmation.kind in auxiliary_kinds
            and (
                confirmation.step_id in {"suggestions", "edits"}
                or status is not TaskStatus.awaiting_confirmation
            )
        ):
            current = ConfirmationStatus(confirmation.status)
            next_status = resolve(current, decision)
            if next_status is not current:
                confirmation.status = next_status.value
                confirmation.resolved_at = utcnow()
                confirmation.resolved_by = Actor.user.value
                confirmation.decision_note = note
                if items is not None:
                    confirmation.items = items
                self._emit(
                    task,
                    EventType.confirmation_resolved,
                    {
                        "confirmation_id": confirmation.id,
                        "kind": confirmation.kind,
                        "decision": next_status.value,
                        "item_count": len(confirmation.items),
                    },
                    actor=Actor.user,
                )
            if confirmation.kind == ConfirmationKind.changeset_review.value:
                from app.services.changesets import ChangeSetService

                ChangeSetService(self.store.session).sync_confirmation_resolution(confirmation)
            return self.view(task)

        if status is not TaskStatus.awaiting_confirmation:
            raise ConflictError(
                "只有在等待确认的状态下才能提交确认",
                code="confirmation_not_applicable",
                details={"task_status": status.value},
            )

        current = ConfirmationStatus(confirmation.status)
        next_status = resolve(current, decision)  # 相同决议重复提交 → 幂等返回原状态
        if next_status is current:
            return self.view(task)

        confirmation.status = next_status.value
        confirmation.resolved_at = utcnow()
        confirmation.resolved_by = Actor.user.value
        confirmation.decision_note = note
        if items is not None:
            confirmation.items = items
        if confirmation.kind == ConfirmationKind.rule_batch.value and decision is Decision.edited:
            self._apply_edited_rule_items(task, items or [])

        self._emit(
            task,
            EventType.confirmation_resolved,
            {
                "confirmation_id": confirmation.id,
                "kind": confirmation.kind,
                "decision": next_status.value,
                "item_count": len(confirmation.items),
            },
            actor=Actor.user,
        )

        if next_status is ConfirmationStatus.rejected:
            # 拒绝不等于回滚：已产出的报告与产物全部保留（验收样例 4）。
            self._transition(
                task,
                TaskStatus.paused,
                reason=f"confirmation_rejected:{confirmation.kind}",
            )
            return self.view(task)

        if confirmation.kind == ConfirmationKind.rule_batch.value:
            # 规则确认是审计的前置门禁：批准/修改后才把规则包置为 confirmed。
            self.store.confirm_rule_pack(task)

        self._transition(task, TaskStatus.running)
        if advance:
            self._advance(task)
        return self.view(task)

    def advance_task(
        self, task_id: str, *, before_step: Callable[[], None] | None = None
    ) -> TaskView:
        """推进下一步；``before_step`` 由 API 层传入，在步骤处理器执行前提交前序写入。"""
        task = self.store.require_task(task_id)
        self._advance(task, before_step=before_step)
        return self.view(task)

    # ------------------------------------------------------------------ 内部

    def _apply_edited_rule_items(self, task: TaskRow, items: list[dict[str, Any]]) -> None:
        """把用户在 Decision.edited 中修改的规则值合入新的草稿版本。"""
        current = self.store.current_rule_pack(task.id)
        if current is None or not items:
            return
        pack = RulePack.from_dict(current.content)
        rules: dict[str, Rule] = dict(pack.rules)
        changed = False
        for item in items:
            if not isinstance(item, dict):
                continue
            path = str(item.get("path") or item.get("id") or item.get("label") or "").strip()
            if path not in rules:
                continue
            old = rules[path]
            new_value = _edited_rule_value(item, old.value)
            if new_value is None:
                continue
            rules[path] = replace(
                old,
                value=new_value,
                status=RuleStatus.confirmed,
                source=RuleSource(kind=SourceKind.user, confidence=1.0),
            )
            changed = True
        if not changed:
            return
        next_version = current.version + 1
        updated = replace(
            pack,
            version=next_version,
            parent_version=current.version,
            status=PackStatus.draft,
            rules=rules,
        )
        self.store.save_rule_pack(
            task_id=task.id,
            pack=updated,
            status=PackStatus.draft.value,
            version=next_version,
            parent_version=current.version,
        )
        task.rule_pack_version = next_version
        self.store.touch(task)

    def _advance(self, task: TaskRow, *, before_step: Callable[[], None] | None = None) -> None:
        """执行到下一个确认节点或任务终态。"""
        while True:
            step = self.store.next_pending_step(task.id)
            if step is None:
                self._transition(task, TaskStatus.completed)
                return
            self._run_step(task, step, before_step=before_step)
            status = TaskStatus(task.status)
            # 步骤失败会把任务置为 failed；此时必须停下，不能继续去找"下一步"。
            if status is TaskStatus.awaiting_confirmation or is_terminal(status):
                return

    def _run_step(
        self,
        task: TaskRow,
        step: StepRow,
        *,
        before_step: Callable[[], None] | None = None,
    ) -> None:
        if TaskStatus(task.status) is not TaskStatus.running:
            self._transition(task, TaskStatus.running)

        step.status = "running"
        step.started_at = utcnow()
        task.current_step_id = step.id
        self.store.touch(task)
        self._emit(
            task,
            EventType.step_started,
            {"step_id": step.id, "seq": step.seq, "name": step.name, "kind": step.kind},
        )
        if before_step is not None:
            before_step()

        handler = STEP_HANDLERS.get(step.kind)
        if handler is None:
            self._fail_step(task, step, f"unknown_step_kind:{step.kind}")
            return

        try:
            outcome = handler(
                task,
                step,
                StepContext(store=self.store, tools=self.registry, gateway=self.gateway),
            )
        except Exception as exc:
            # 失败原因要能被人读懂：只写类名会让"所有文件解析失败"变得无从排查。
            self._fail_step(task, step, f"{type(exc).__name__}: {exc}"[:300])
            return

        if outcome.tool_name:
            payload: dict[str, Any] = {
                "tool": outcome.tool_name,
                "step_id": step.id,
                **outcome.tool_payload,
            }
            if outcome.tool_result is not None:
                payload["status"] = outcome.tool_result.status.value
                payload["confidence"] = outcome.tool_result.confidence
                payload["needs_confirmation"] = outcome.tool_result.needs_confirmation
                payload["evidence_count"] = len(outcome.tool_result.evidence)
            self._emit(task, EventType.tool_called, payload)

        artifact, created = self.store.record_artifact(
            task_id=task.id,
            step_id=step.id,
            kind=outcome.artifact_kind,
            name=outcome.artifact_name,
            content=outcome.content,
        )
        if created:
            self._emit(
                task,
                EventType.artifact_created,
                {
                    "artifact_id": artifact.id,
                    "name": artifact.name,
                    "kind": artifact.kind,
                    "sha256": artifact.sha256,
                    "size_bytes": artifact.size_bytes,
                },
            )

        step.status = "completed"
        step.completed_at = utcnow()
        step.output = {"artifact_id": artifact.id, "artifact_name": artifact.name}
        self.store.touch(task)
        self._emit(
            task,
            EventType.step_completed,
            {"step_id": step.id, "seq": step.seq, "artifact": artifact.name},
        )

        if outcome.confirmation is not None:
            draft = outcome.confirmation
            confirmation = self.store.create_confirmation(
                task_id=task.id,
                step_id=step.id,
                kind=draft.kind,
                title=draft.title,
                summary=draft.summary,
                items=draft.items,
            )
            self._emit(
                task,
                EventType.confirmation_requested,
                {
                    "confirmation_id": confirmation.id,
                    "kind": confirmation.kind,
                    "title": confirmation.title,
                    "item_count": len(draft.items),
                },
            )
            self._transition(task, TaskStatus.awaiting_confirmation)

    def _fail_step(self, task: TaskRow, step: StepRow, reason: str) -> None:
        step.status = "failed"
        step.completed_at = utcnow()
        self.store.touch(task)
        self._emit(
            task,
            EventType.step_failed,
            {"step_id": step.id, "seq": step.seq, "reason": reason},
        )
        self._transition(task, TaskStatus.failed, reason=f"step_failed:{step.kind}:{reason}"[:500])

    def _reset_stale_steps(self, task: TaskRow) -> list[str]:
        """进程在步骤执行中崩溃后，把卡在 running 的步骤改回 pending。

        处理器是确定性的，产物按名字去重，因此重放安全；这里不静默跳过，
        而是把恢复过的 step_id 写进 ``task.resumed`` 事件。
        """
        recovered: list[str] = []
        for step in self.store.steps(task.id):
            if step.status == "running":
                step.status = "pending"
                step.started_at = None
                recovered.append(step.id)
        if recovered:
            self.store.touch(task)
        return recovered

    def _transition(
        self,
        task: TaskRow,
        target: TaskStatus,
        *,
        reason: str | None = None,
    ) -> None:
        current = TaskStatus(task.status)
        ensure_transition(current, target)
        task.status = target.value
        if target is TaskStatus.paused:
            task.pause_reason = reason or "user"
        elif target is TaskStatus.failed:
            task.failure_reason = reason
        elif target in {TaskStatus.running, TaskStatus.planned}:
            task.pause_reason = None
        self.store.touch(task)

        payload: dict[str, Any] = {"from": current.value, "to": target.value}
        if reason:
            payload["reason"] = reason
        self._emit(task, EventType.task_status_changed, payload)

        if target is TaskStatus.paused:
            self._emit(task, EventType.task_paused, {"reason": payload.get("reason", "user")})
        elif target is TaskStatus.completed:
            self._emit(task, EventType.task_completed, {"steps": len(self.store.steps(task.id))})
        elif target is TaskStatus.failed:
            self._emit(task, EventType.task_failed, {"reason": reason or "unknown"})

    def _emit(
        self,
        task: TaskRow,
        event_type: EventType,
        payload: dict[str, Any],
        *,
        actor: Actor = Actor.agent,
    ) -> None:
        self.store.append_event(
            task.id, PendingEvent(type=event_type, payload=payload, actor=actor)
        )
        self.store.touch(task)


__all__ = ["TaskRuntime", "TaskView"]


_SENTINEL = object()


def _edited_rule_value(item: dict[str, Any], old_value: Any) -> Any:
    """从编辑项中提取并尽量按原值类型转换新的规则值。"""
    raw: Any = _SENTINEL
    for key in ("value", "new_value", "expected"):
        if key in item:
            raw = item[key]
            break
    if raw is _SENTINEL and "detail" in item:
        text = str(item.get("detail") or "").strip()
        raw = text.split("（", 1)[0].strip()
    if raw is _SENTINEL or raw is None:
        return None
    if isinstance(old_value, bool):
        if isinstance(raw, bool):
            return raw
        lowered = str(raw).strip().lower()
        if lowered in {"true", "1", "yes"}:
            return True
        if lowered in {"false", "0", "no"}:
            return False
        return raw
    if isinstance(old_value, (int, float)):
        try:
            number = float(str(raw).strip())
        except (TypeError, ValueError):
            return raw
        return int(number) if isinstance(old_value, int) and number.is_integer() else number
    if isinstance(old_value, (dict, list)):
        if isinstance(raw, (dict, list)):
            return raw
        try:
            import json

            return json.loads(str(raw))
        except (TypeError, ValueError):
            return raw
    return raw
