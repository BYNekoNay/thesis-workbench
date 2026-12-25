"""规则引擎：模板候选规则提取、规则包合并/比较、确定性格式审计。

纯逻辑包，不依赖数据库、HTTP 与模型；消耗 DocumentIR，产出可定位的问题清单。
"""

from rule_engine.audit import AuditReport, Finding, audit_document
from rule_engine.coverage import coverage_report, rule_has_checker
from rule_engine.models import (
    PackStatus,
    Rule,
    RuleChange,
    RuleDiff,
    RulePack,
    RuleSource,
    RuleStatus,
    Severity,
    SourceKind,
    diff_packs,
    merge_layers,
    rules_checksum,
)
from rule_engine.presets import BUILTIN_RULE_PACKS, PRESET_QUOTE, get_preset_rule_pack
from rule_engine.template import analyze_template

__all__ = [
    "BUILTIN_RULE_PACKS",
    "PRESET_QUOTE",
    "AuditReport",
    "Finding",
    "PackStatus",
    "Rule",
    "RuleChange",
    "RuleDiff",
    "RulePack",
    "RuleSource",
    "RuleStatus",
    "Severity",
    "SourceKind",
    "analyze_template",
    "audit_document",
    "coverage_report",
    "diff_packs",
    "get_preset_rule_pack",
    "merge_layers",
    "rule_has_checker",
    "rules_checksum",
]
