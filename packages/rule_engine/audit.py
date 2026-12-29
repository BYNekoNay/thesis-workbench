"""格式审计：DocumentIR + 已确认 RulePack → 可定位的问题清单。

纯函数，不碰数据库/网络/模型：同一份 IR 与同一份规则包必然得到同一份报告
（计划 KTD-003 / 0.3 验收）。只执行 ``confirmed`` 规则；``inferred`` 规则不参与判定。

本模块只负责编排、排序与报告封装；领域检查器位于 ``rule_engine.checkers``。
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable, Sequence

from document_ir import DocumentIR
from rule_engine.checkers import CHECKERS
from rule_engine.checkers.common import (
    AuditContext,
    AuditReport,
    Finding,
    _canonical,
    _confirmed,
)
from rule_engine.checkers.headings import heading_numbers, is_plausible_heading
from rule_engine.models import SEVERITY_ORDER, RulePack

SEVERITY_RANK = {severity: index for index, severity in enumerate(SEVERITY_ORDER)}
CAPTION_SCOPES = (("图", "figures", "figure"), ("表", "tables", "table"))


def audit_document(
    ir: DocumentIR,
    pack: RulePack,
    *,
    section_roles: Sequence[str] | None = None,
    non_body_locators: Iterable[str] | None = None,
) -> AuditReport:
    rules = _confirmed(pack.rules)
    ctx = AuditContext(
        ir=ir,
        rules=rules,
        section_roles=tuple(section_roles) if section_roles is not None else None,
        non_body_locators=frozenset(non_body_locators or ()),
    )
    for checker in CHECKERS:
        checker(ctx)

    findings = sorted(
        ctx.findings,
        key=lambda item: (SEVERITY_RANK[item.severity], item.category, item.locator, item.id),
    )
    counts = {severity.value: 0 for severity in SEVERITY_ORDER}
    for finding in findings:
        counts[finding.severity.value] += 1

    checksum = hashlib.sha256(
        _canonical(
            [
                [
                    finding.severity.value,
                    finding.rule_path,
                    finding.locator,
                    finding.current,
                    finding.expected,
                ]
                for finding in findings
            ]
        ).encode()
    ).hexdigest()

    return AuditReport(
        findings=tuple(findings),
        rule_pack_id=pack.pack_id,
        rule_pack_version=pack.version,
        rule_pack_checksum=pack.checksum,
        counts=counts,
        checksum=checksum,
    )


__all__ = ["AuditReport", "Finding", "audit_document", "heading_numbers", "is_plausible_heading"]
