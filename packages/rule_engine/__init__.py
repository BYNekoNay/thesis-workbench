"""规则引擎：模板候选规则提取、规则包合并/比较、确定性格式审计。

纯逻辑包，不依赖数据库、HTTP 与模型；消耗 DocumentIR，产出可定位的问题清单。
"""

from rule_engine.audit import AuditReport, Finding, audit_document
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
from rule_engine.template import analyze_template

__all__ = [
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
    "diff_packs",
    "merge_layers",
    "rules_checksum",
]
