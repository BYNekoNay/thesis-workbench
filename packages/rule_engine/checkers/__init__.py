"""检查器注册表：领域 checker 显式声明 SUPPORTED_RULES，由 coverage 自动聚合。"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

from rule_engine.checkers import headings, page, references, sections, tables_captions
from rule_engine.checkers.common import AuditContext

CHECKER_MODULES: tuple[Any, ...] = (page, headings, sections, tables_captions, references)
CHECKERS: tuple[Callable[[AuditContext], None], ...] = tuple(
    module.run for module in CHECKER_MODULES
)


def aggregate_supported_rules(modules: Sequence[Any] = CHECKER_MODULES) -> frozenset[str]:
    rules: set[str] = set()
    for module in modules:
        rules.update(module.SUPPORTED_RULES)
    return frozenset(rules)


SUPPORTED_RULES: frozenset[str] = aggregate_supported_rules()

__all__ = [
    "CHECKERS",
    "CHECKER_MODULES",
    "SUPPORTED_RULES",
    "aggregate_supported_rules",
]
