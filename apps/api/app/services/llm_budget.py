"""任务级 LLM 预算熔断（M4-B）。

在模型外发前校验当前任务的累计调用次数与 Token 用量：超过任务配置
（``tasks.max_llm_calls`` / ``max_llm_tokens``）或全局默认上限时，抛
``BudgetExceeded``（HTTP 409 ``llm_budget_exceeded``），拒绝外发。

用量按 ``model_calls`` 审计表聚合：只统计真正拿到模型响应的调用
（status 为 succeeded / degraded），被授权/预算拦下的调用不计入用量。
Token 用量为 prompt_tokens + completion_tokens（空值按 0 计）。
"""

from __future__ import annotations

from collections.abc import Callable

from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.models.agent import ModelCallRow, TaskRow
from app.services.wallet import check_wallet_balance
from model_gateway.errors import BudgetExceeded

_COUNTED_STATUSES = ("succeeded", "degraded")


def task_llm_usage(session: Session, task_id: str) -> tuple[int, int]:
    """返回 (used_calls, used_tokens)：该任务已消耗的调用次数与 Token 总量。"""
    rows = session.execute(
        select(
            func.count(ModelCallRow.id),
            func.coalesce(func.sum(ModelCallRow.prompt_tokens), 0),
            func.coalesce(func.sum(ModelCallRow.completion_tokens), 0),
        ).where(
            ModelCallRow.task_id == task_id,
            ModelCallRow.status.in_(_COUNTED_STATUSES),
        )
    ).one()
    used_calls = int(rows[0] or 0)
    used_tokens = int(rows[1] or 0) + int(rows[2] or 0)
    return used_calls, used_tokens


def task_llm_limits(session: Session, task_id: str, settings: Settings) -> tuple[int, int]:
    """返回 (max_calls, max_tokens)：任务级配置优先，为空回落全局默认。"""
    task = session.get(TaskRow, task_id)
    max_calls = settings.default_max_llm_calls
    max_tokens = settings.default_max_llm_tokens
    if task is not None:
        if task.max_llm_calls is not None:
            max_calls = int(task.max_llm_calls)
        if task.max_llm_tokens is not None:
            max_tokens = int(task.max_llm_tokens)
    return max_calls, max_tokens


def check_llm_budget(session: Session, task_id: str, settings: Settings) -> None:
    """超限抛 ``BudgetExceeded``；钱包余额不足抛 ``QuotaExceeded``；否则静默返回。"""
    used_calls, used_tokens = task_llm_usage(session, task_id)
    max_calls, max_tokens = task_llm_limits(session, task_id, settings)
    if used_calls >= max_calls or used_tokens >= max_tokens:
        raise BudgetExceeded(
            f"本任务的模型用量已达上限（调用 {used_calls}/{max_calls} 次，"
            f"Token {used_tokens}/{max_tokens}），已拒绝继续外发。"
            "请调高任务预算或新建任务后再试。",
            details={
                "used_calls": used_calls,
                "max_calls": max_calls,
                "used_tokens": used_tokens,
                "max_tokens": max_tokens,
            },
        )
    if bool(getattr(settings, "wallet_enforce_balance", False)):
        task = session.get(TaskRow, task_id)
        owner_id = (getattr(task, "owner_id", None) if task is not None else None) or "local-user"
        check_wallet_balance(session, owner_id, enforce=True)


def make_budget_guard(
    session_factory: sessionmaker[Session], settings: Settings
) -> Callable[[str], None]:
    """构造绑定到独立会话的预算钩子，供 ``ModelGateway.complete`` 在外发前调用。"""

    def guard(task_id: str) -> None:
        with session_factory() as session:
            check_llm_budget(session, task_id, settings)

    return guard


__all__ = [
    "check_llm_budget",
    "make_budget_guard",
    "task_llm_limits",
    "task_llm_usage",
]
