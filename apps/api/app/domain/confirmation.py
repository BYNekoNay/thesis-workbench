"""确认节点的纯逻辑：状态与决策的合法组合。

计划 R-008：规则确认、修复计划、内容建议和最终导出必须是独立确认节点，
且确认要按批次进行。这里只负责"一次决议之后确认单是什么状态"，
不碰数据库、不碰 HTTP，方便把边界情况钉死。
"""

from __future__ import annotations

from enum import StrEnum

from app.domain.errors import DomainError


class ConfirmationKind(StrEnum):
    task_plan = "task_plan"
    inspection_review = "inspection_review"
    rule_batch = "rule_batch"
    audit_review = "audit_review"
    relations_review = "relations_review"
    rewrite_scope = "rewrite_scope"
    suggestion_review = "suggestion_review"
    export_review = "export_review"
    # 对话式 Agent 专用：模型想调用会对外发送正文的工具，需要人先授权。
    # 与 rewrite_scope 分开，是因为它由 Agent 循环产生，不属于步骤流。
    agent_external_call = "agent_external_call"
    # 修复计划：人要看过"将改动哪些地方"才允许写到副本上。
    patch_plan = "patch_plan"
    # 批量接受/自动应用对话式修改提案。
    edit_batch = "edit_batch"
    # 统一变更集（ChangeSet）审批：payload.changeset_id 精确绑定、一次性消费。
    changeset_review = "changeset_review"


class ConfirmationStatus(StrEnum):
    pending = "pending"
    approved = "approved"
    rejected = "rejected"
    edited = "edited"


class Decision(StrEnum):
    approved = "approved"
    rejected = "rejected"
    edited = "edited"


_DECISION_TO_STATUS: dict[Decision, ConfirmationStatus] = {
    Decision.approved: ConfirmationStatus.approved,
    Decision.rejected: ConfirmationStatus.rejected,
    Decision.edited: ConfirmationStatus.edited,
}


class ConfirmationConflict(DomainError):
    """同一确认单被以不同决议重复提交。"""

    code = "confirmation_already_resolved"
    status_code = 409

    def __init__(self, current: ConfirmationStatus, requested: Decision) -> None:
        self.current = current
        self.requested = requested
        super().__init__(
            f"确认单已经是 {current.value}，不能再提交 {requested.value}；"
            "相同决议的重复提交会被当作幂等成功",
            details={"current": current.value, "requested": requested.value},
        )


def resolve(current: ConfirmationStatus, decision: Decision) -> ConfirmationStatus:
    """返回决议后的确认状态。

    - pending + 任意决议 → 对应状态；
    - 已决议 + **相同**决议 → 幂等，返回原状态（调用方据此跳过重复事件）；
    - 已决议 + 不同决议 → ``ConfirmationConflict``。
    """
    target = _DECISION_TO_STATUS[decision]
    if current is ConfirmationStatus.pending:
        return target
    if current is target:
        return current
    raise ConfirmationConflict(current, decision)


def is_resolved(status: ConfirmationStatus) -> bool:
    return status is not ConfirmationStatus.pending


__all__ = [
    "ConfirmationConflict",
    "ConfirmationKind",
    "ConfirmationStatus",
    "Decision",
    "is_resolved",
    "resolve",
]
