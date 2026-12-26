"""副作用动作的准入守卫。

规则：任何会**把正文发到外部**或**写文件**的动作，都必须引用一张"已由人批准、
且尚未用过"的确认单。

为什么这条能挡住模型自我放行：确认单只能通过 ``POST /confirmations/{id}`` 置为
approved，而那个端点不在 Agent 的工具面里。模型即使能拼出 HTTP 请求，也只能发起
确认（等人在界面上点头），不能让单子变成 approved。

消费是一次性的：``consumed_at`` 条件更新保证同一张单不会二次生效，重放会拿到
``confirmation_already_consumed``。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from fastapi import Request

from app.core.config import AppEnv
from app.domain.confirmation import ConfirmationKind, ConfirmationStatus
from app.domain.errors import ConflictError
from app.models.agent import ConfirmationRow
from app.persistence.store import TaskStore, utcnow


@dataclass(frozen=True, slots=True)
class ApprovalRequirement:
    """某个动作需要什么样的确认单。"""

    kind: ConfirmationKind
    action: str  # 人类可读，用于报错
    code: str  # 缺少确认单时的错误码


def require_approval(
    store: TaskStore,
    task_id: str,
    requirement: ApprovalRequirement,
    *,
    match: Callable[[ConfirmationRow], bool] | None = None,
    consume: bool = True,
) -> ConfirmationRow:
    """找出并（默认）消费一张符合条件的已批准确认单。

    ``match`` 用于把确认单绑定到具体对象（例如某条消息、某个修复计划），
    避免"用 A 的授权去做 B 的事"。
    """
    candidates = [
        row
        for row in store.confirmations(task_id)
        if row.kind == requirement.kind.value
        and row.status == ConfirmationStatus.approved.value
        and row.consumed_at is None
        and (match is None or match(row))
    ]
    if not candidates:
        raise ConflictError(
            f"{requirement.action}需要先有一张用户批准的「{requirement.kind.value}」确认单",
            code=requirement.code,
        )

    # 取最新的一张，语义上最贴近用户刚刚点过的那次批准。
    chosen = candidates[-1]
    if not consume:
        return chosen

    consumed = store.consume_confirmation(
        chosen.id,
        marker={"consumed_by": requirement.code, "consumed_at": utcnow().isoformat()},
    )
    if not consumed:
        raise ConflictError("这张确认单已经被用过了", code="confirmation_already_consumed")
    return chosen


RULE_PACK_APPROVAL = ApprovalRequirement(
    kind=ConfirmationKind.rule_batch,
    action="确认规则包",
    code="rule_approval_required",
)

EXTERNAL_SEND_APPROVAL = ApprovalRequirement(
    kind=ConfirmationKind.rewrite_scope,
    action="向外部模型发送正文",
    code="rewrite_scope_required",
)

WRITE_COPY_APPROVAL = ApprovalRequirement(
    kind=ConfirmationKind.suggestion_review,
    action="把润色应用到副本",
    code="suggestion_review_required",
)

EXPORT_APPROVAL = ApprovalRequirement(
    kind=ConfirmationKind.export_review,
    action="导出交付包",
    code="export_review_required",
)

PATCH_PLAN_APPROVAL = ApprovalRequirement(
    kind=ConfirmationKind.patch_plan,
    action="把修复计划应用到副本",
    code="patch_plan_approval_required",
)

EDIT_BATCH_APPROVAL = ApprovalRequirement(
    kind=ConfirmationKind.edit_batch,
    action="批量应用对话式修改",
    code="edit_batch_approval_required",
)


def is_local_mode(request: Request) -> bool:
    settings = request.app.state.settings
    return settings.app_env in {AppEnv.local, AppEnv.test}


def require_approval_or_local(
    store: TaskStore,
    request: Request,
    task_id: str,
    requirement: ApprovalRequirement,
    *,
    match: Callable[[ConfirmationRow], bool] | None = None,
    consume: bool = True,
) -> ConfirmationRow | None:
    """受控的本地/测试快捷通道；其他环境必须走确认单。"""
    if is_local_mode(request):
        return None
    return require_approval(store, task_id, requirement, match=match, consume=consume)


__all__ = [
    "EDIT_BATCH_APPROVAL",
    "EXPORT_APPROVAL",
    "EXTERNAL_SEND_APPROVAL",
    "PATCH_PLAN_APPROVAL",
    "RULE_PACK_APPROVAL",
    "WRITE_COPY_APPROVAL",
    "ApprovalRequirement",
    "is_local_mode",
    "require_approval",
    "require_approval_or_local",
]
