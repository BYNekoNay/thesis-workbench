"""M2-A 架构守卫：audit 只做编排，领域 checker 显式声明并由 coverage 自动聚合。"""

from __future__ import annotations

from pathlib import Path

from rule_engine import audit_document
from rule_engine.audit import AuditReport, Finding, heading_numbers, is_plausible_heading
from rule_engine.audit import audit_document as audit_from_module
from rule_engine.checkers import (
    CHECKER_MODULES,
    CHECKERS,
    SUPPORTED_RULES,
    headings,
    page,
    references,
    sections,
    tables_captions,
)
from rule_engine.coverage import SUPPORTED_RULE_PATHS


def test_checker_registry_declares_disjoint_supported_rules() -> None:
    assert (page, headings, sections, tables_captions, references) == CHECKER_MODULES
    assert len(CHECKERS) == 5
    for module in CHECKER_MODULES:
        assert isinstance(module.SUPPORTED_RULES, frozenset)
        assert module.SUPPORTED_RULES

    owners: dict[str, str] = {}
    for module in CHECKER_MODULES:
        for rule_path in module.SUPPORTED_RULES:
            assert rule_path not in owners, (
                f"{rule_path} 被 {owners[rule_path]} 与 {module.__name__} 重复声明"
            )
            owners[rule_path] = module.__name__
    assert frozenset(owners) == SUPPORTED_RULES
    assert SUPPORTED_RULE_PATHS == SUPPORTED_RULES
    assert len(SUPPORTED_RULES) == 123


def test_audit_module_is_thin_and_keeps_public_symbols() -> None:
    audit_path = Path(__file__).resolve().parents[2] / "packages" / "rule_engine" / "audit.py"
    assert len(audit_path.read_text(encoding="utf-8").splitlines()) <= 300
    assert audit_from_module is audit_document
    assert callable(audit_document)
    assert AuditReport is not None
    assert Finding is not None
    assert callable(heading_numbers)
    assert callable(is_plausible_heading)
