"""规则覆盖率：哪些已确认规则真的有检查器。

审计报告只能说明“在现有规则下没有发现问题”，不能说明“学校规范全覆盖”。
这个模块把这件事显式化：规则包里的每条 confirmed 规则，要么映射到
``audit_document`` 的某个检查，要么列进 ``unchecked_confirmed_rules``，
由质量报告和批量门禁决定是否放行。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from rule_engine.checkers import SUPPORTED_RULES as _CHECKER_SUPPORTED_RULES
from rule_engine.models import RulePack, RuleStatus

# 从 ``rule_engine.checkers`` 注册表自动聚合：每个领域 checker 显式声明
# ``SUPPORTED_RULES``，新增检查项时只需改对应 checker，不再手工同步本文件。
SUPPORTED_RULE_PATHS: frozenset[str] = _CHECKER_SUPPORTED_RULES

SUPPORTED_RULE_PREFIXES: tuple[str, ...] = ()


def rule_has_checker(path: str) -> bool:
    """该规则路径是否真的有审计检查器（精确匹配，避免通配虚报）。"""
    return path in SUPPORTED_RULE_PATHS


def _rule_list(rules: Sequence[Mapping[str, object]]) -> list[dict[str, object]]:
    return sorted((dict(item) for item in rules), key=lambda item: str(item.get("path") or ""))


def coverage_report(pack: RulePack) -> dict[str, Any]:
    """返回规则覆盖率；没有 confirmed 规则时指标为 ``None``，不伪造成 0/1。"""
    confirmed: list[dict[str, object]] = []
    needs_review: list[dict[str, object]] = []
    for rule in pack.rules.values():
        entry = {
            "path": rule.path,
            "value": rule.value,
            "status": rule.status.value,
            "source": rule.source.describe(),
        }
        if rule.status is RuleStatus.confirmed and rule.value is not None:
            confirmed.append(entry)
        elif rule.status is RuleStatus.needs_review:
            needs_review.append(entry)

    checked = [item for item in confirmed if rule_has_checker(str(item["path"]))]
    unchecked = [item for item in confirmed if not rule_has_checker(str(item["path"]))]

    total = len(confirmed)
    ratio = (len(checked) / total) if total else None
    return {
        "confirmed_rules": _rule_list(confirmed),
        "checked_rules": _rule_list(checked),
        "unchecked_confirmed_rules": _rule_list(unchecked),
        "needs_review_rules": _rule_list(needs_review),
        "confirmed_count": total,
        "checked_count": len(checked),
        "unchecked_count": len(unchecked),
        "coverage_ratio": ratio,
    }


__all__ = [
    "SUPPORTED_RULE_PATHS",
    "SUPPORTED_RULE_PREFIXES",
    "coverage_report",
    "rule_has_checker",
]
