"""步骤目录与处理器注册表。

各个步骤的具体执行逻辑已拆分至 ``app.agent.step_handlers`` 对应子模块中：
- ``plan_summary.py``: 任务计划与汇总交付
- ``inspect.py``: 文档结构检查（Mock 与真实解析）
- ``rules.py``: 规则包提取与候选规则确认
- ``audit.py``: 论文格式确定性审计
- ``relations.py``: 图/表/公式/引用关系分析
- ``rewrite.py``: 润色发送范围与建议生成
"""

from __future__ import annotations

from collections.abc import Callable

from app.agent.step_handlers import (
    BASE_STEPS,
    CONTENT_REVIEW_STEPS,
    DEMO_STEPS,
    MOCK_NOTICE,
    ConfirmationDraft,
    StepContext,
    StepOutcome,
    audit_step,
    inspect_step,
    plan_step,
    relations_step,
    rewrite_scope_step,
    rules_step,
    steps_for,
    suggestions_step,
    summarize_step,
)
from app.models.agent import StepRow, TaskRow

# 兼容私有方法别名
_plan = plan_step
_inspect = inspect_step
_rules = rules_step
_audit = audit_step
_relations = relations_step
_rewrite_scope = rewrite_scope_step
_suggestions = suggestions_step
_summarize = summarize_step

STEP_HANDLERS: dict[str, Callable[[TaskRow, StepRow, StepContext], StepOutcome]] = {
    "plan": plan_step,
    "inspect": inspect_step,
    "rules": rules_step,
    "audit": audit_step,
    "relations": relations_step,
    "rewrite_scope": rewrite_scope_step,
    "suggestions": suggestions_step,
    "summarize": summarize_step,
}

__all__ = [
    "BASE_STEPS",
    "CONTENT_REVIEW_STEPS",
    "DEMO_STEPS",
    "MOCK_NOTICE",
    "STEP_HANDLERS",
    "ConfirmationDraft",
    "StepContext",
    "StepOutcome",
    "steps_for",
]
