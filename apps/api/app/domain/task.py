"""任务与步骤的状态机（纯逻辑，无 IO）。

设计来源：计划的 KTD-001「显式状态机高于自由 Agent 循环」。
模型输出只能提出下一步或工具参数，不能自行跳过确认状态；因此这里只暴露
一张白名单转移表 + 两个纯函数，运行期（``app/agent/runtime.py``）必须经过它。
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from enum import StrEnum
from typing import Final

from app.domain.errors import DomainError


class TaskStatus(StrEnum):
    created = "created"
    collecting = "collecting"
    planned = "planned"
    awaiting_confirmation = "awaiting_confirmation"
    running = "running"
    paused = "paused"
    completed = "completed"
    failed = "failed"


class StepStatus(StrEnum):
    pending = "pending"
    running = "running"
    completed = "completed"
    failed = "failed"


TERMINAL_STATUSES: Final[frozenset[TaskStatus]] = frozenset(
    {TaskStatus.completed, TaskStatus.failed}
)

# 白名单：任何未列出的转移都是非法转移。
ALLOWED_TRANSITIONS: Final[dict[TaskStatus, frozenset[TaskStatus]]] = {
    TaskStatus.created: frozenset({TaskStatus.collecting, TaskStatus.failed}),
    TaskStatus.collecting: frozenset({TaskStatus.planned, TaskStatus.paused, TaskStatus.failed}),
    TaskStatus.planned: frozenset(
        {
            TaskStatus.running,
            TaskStatus.awaiting_confirmation,
            TaskStatus.paused,
            TaskStatus.failed,
        }
    ),
    TaskStatus.running: frozenset(
        {
            TaskStatus.awaiting_confirmation,
            TaskStatus.paused,
            TaskStatus.completed,
            TaskStatus.failed,
        }
    ),
    TaskStatus.awaiting_confirmation: frozenset(
        {
            TaskStatus.running,
            TaskStatus.planned,
            TaskStatus.paused,
            TaskStatus.failed,
        }
    ),
    TaskStatus.paused: frozenset(
        {
            TaskStatus.planned,
            TaskStatus.running,
            TaskStatus.awaiting_confirmation,
            TaskStatus.failed,
        }
    ),
    TaskStatus.completed: frozenset(),
    TaskStatus.failed: frozenset(),
}


class InvalidTransition(DomainError):
    """A transition outside ``ALLOWED_TRANSITIONS`` was attempted."""

    code = "invalid_transition"
    status_code = 409

    def __init__(self, current: TaskStatus, target: TaskStatus) -> None:
        self.current = current
        self.target = target
        allowed = ", ".join(sorted(ALLOWED_TRANSITIONS.get(current, frozenset()))) or "（无）"
        super().__init__(
            f"任务状态不能从 {current.value} 转移到 {target.value}；允许的目标：{allowed}",
            details={"current": current.value, "target": target.value},
        )


def allowed_targets(current: TaskStatus) -> frozenset[TaskStatus]:
    return ALLOWED_TRANSITIONS.get(current, frozenset())


def ensure_transition(current: TaskStatus, target: TaskStatus) -> None:
    if target not in allowed_targets(current):
        raise InvalidTransition(current, target)


def is_terminal(status: TaskStatus) -> bool:
    return status in TERMINAL_STATUSES


def rebuild_status(events: Iterable[tuple[str, Mapping[str, object]]]) -> TaskStatus:
    """从事件流重放任务状态。

    ``task.status_changed`` 是审计主干；其余事件不携带状态，重放时忽略。
    这是「快照 + 事件」模型的自检工具：磁盘上的快照必须等于重放结果。
    """
    status = TaskStatus.created
    for event_type, payload in events:
        if event_type != "task.status_changed":
            continue
        target = payload.get("to")
        if not isinstance(target, str):
            msg = f"task.status_changed 事件缺少合法的 to 字段: {target!r}"
            raise ValueError(msg)
        parsed = TaskStatus(target)
        ensure_transition(status, parsed)
        status = parsed
    return status


__all__ = [
    "ALLOWED_TRANSITIONS",
    "TERMINAL_STATUSES",
    "InvalidTransition",
    "StepStatus",
    "TaskStatus",
    "allowed_targets",
    "ensure_transition",
    "is_terminal",
    "rebuild_status",
]
