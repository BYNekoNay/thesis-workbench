"""规则包与审计的 REST 接口。

- 规则包按版本存储，编辑生成新版本，旧版本永不覆盖；
- 审计只读已确认的规则包，报告来自步骤产出的 ``audit.json`` Artifact。
"""

from __future__ import annotations

from dataclasses import replace
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Query
from pydantic import BaseModel, Field

from app.agent.guards import RULE_PACK_APPROVAL, require_approval
from app.api.tasks import SessionDep
from app.domain.errors import ConflictError, NotFoundError
from app.persistence.store import TaskStore
from rule_engine.models import (
    PackStatus,
    Rule,
    RulePack,
    RuleSource,
    RuleStatus,
    SourceKind,
    diff_packs,
)

router = APIRouter(prefix="/api/v1", tags=["rules"])


class RuleSourceOut(BaseModel):
    kind: str
    file: str | None = None
    page: int | None = None
    style_name: str | None = None
    quote: str | None = None
    confidence: float


class RuleOut(BaseModel):
    path: str
    value: Any
    status: str
    scope: str
    exceptions: list[str]
    source: RuleSourceOut


class RulePackOut(BaseModel):
    pack_id: str
    version: int
    status: str
    school: str
    college: str | None = None
    degree: str | None = None
    year: int | None = None
    document_type: str
    checksum: str
    parent_version: int | None = None
    created_at: str
    rules: list[RuleOut]
    conflicts: dict[str, list[RuleOut]]


class RuleOverrideIn(BaseModel):
    path: str = Field(min_length=1)
    value: Any
    status: Literal["confirmed", "disabled", "needs_review"] = "confirmed"


class UpdateRulesIn(BaseModel):
    rules: list[RuleOverrideIn] = Field(min_length=1)


class RuleVersionOut(BaseModel):
    version: int
    status: str
    checksum: str
    rule_count: int
    created_at: str
    confirmed_at: str | None = None


class RuleVersionsOut(BaseModel):
    pack_id: str
    versions: list[RuleVersionOut]


class RuleCompareOut(BaseModel):
    pack_id: str
    from_version: int
    to_version: int
    diff: dict[str, Any]


class AuditOut(BaseModel):
    task_id: str
    rule_pack: dict[str, Any] | None = None
    counts: dict[str, int] = Field(default_factory=dict)
    checksum: str | None = None
    findings: list[dict[str, Any]] = Field(default_factory=list)


def _rule_out(rule: Rule) -> RuleOut:
    return RuleOut(
        path=rule.path,
        value=rule.value,
        status=rule.status.value,
        scope=rule.scope,
        exceptions=list(rule.exceptions),
        source=RuleSourceOut(**rule.source.to_dict()),
    )


def _pack_out(pack: RulePack) -> RulePackOut:
    return RulePackOut(
        pack_id=pack.pack_id,
        version=pack.version,
        status=pack.status.value,
        school=pack.school,
        college=pack.college,
        degree=pack.degree,
        year=pack.year,
        document_type=pack.document_type,
        checksum=pack.checksum,
        parent_version=pack.parent_version,
        created_at=pack.created_at,
        rules=[_rule_out(rule) for rule in pack.rules.values()],
        conflicts={
            path: [_rule_out(rule) for rule in items] for path, items in pack.conflicts.items()
        },
    )


@router.get("/tasks/{task_id}/rules", response_model=RulePackOut, summary="当前规则包")
def get_rules(task_id: str, session: SessionDep) -> RulePackOut:
    store = TaskStore(session)
    store.require_task(task_id)
    row = store.current_rule_pack(task_id)
    if row is None:
        raise NotFoundError("规则包", task_id)
    return _pack_out(RulePack.from_dict(row.content))


@router.put("/tasks/{task_id}/rules", response_model=RulePackOut, summary="修改规则（生成新版本）")
def update_rules(task_id: str, payload: UpdateRulesIn, session: SessionDep) -> RulePackOut:
    store = TaskStore(session)
    task = store.require_task(task_id)
    row = store.current_rule_pack(task_id)
    if row is None:
        raise NotFoundError("规则包", task_id)

    pack = RulePack.from_dict(row.content)
    rules = dict(pack.rules)
    for override in payload.rules:
        existing = rules.get(override.path)
        if existing is None:
            source = RuleSource(kind=SourceKind.user, quote="用户新增规则", confidence=1.0)
        else:
            source = replace(existing.source, kind=SourceKind.user, confidence=1.0)
        rules[override.path] = Rule(
            path=override.path,
            value=override.value,
            source=source,
            status=RuleStatus(override.status),
            scope=existing.scope if existing is not None else "global",
            exceptions=existing.exceptions if existing is not None else (),
        )

    new_pack = pack.with_rules(rules, version=pack.version + 1)
    store.save_rule_pack(
        task_id=task_id,
        pack=new_pack,
        status=PackStatus.draft.value,
        version=new_pack.version,
        parent_version=pack.version,
    )
    task.rule_pack_id = new_pack.pack_id
    task.rule_pack_version = new_pack.version
    store.touch(task)
    session.commit()
    return _pack_out(new_pack)


@router.post("/tasks/{task_id}/rules/confirm", response_model=RulePackOut, summary="确认当前规则包")
def confirm_rules(task_id: str, session: SessionDep) -> RulePackOut:
    store = TaskStore(session)
    task = store.require_task(task_id)
    if store.current_rule_pack(task_id) is None:
        raise NotFoundError("规则包", task_id)
    # 规则一旦置为 confirmed 就会参与审计，所以必须有人批准过这批规则。
    require_approval(store, task_id, RULE_PACK_APPROVAL)
    row = store.confirm_rule_pack(task)
    session.commit()
    return _pack_out(RulePack.from_dict(row.content))


@router.get(
    "/rule-packs/{pack_id}/versions", response_model=RuleVersionsOut, summary="规则包版本列表"
)
def list_versions(pack_id: str, session: SessionDep) -> RuleVersionsOut:
    rows = TaskStore(session).rule_pack_versions(pack_id)
    if not rows:
        raise NotFoundError("规则包", pack_id)
    return RuleVersionsOut(
        pack_id=pack_id,
        versions=[
            RuleVersionOut(
                version=row.version,
                status=row.status,
                checksum=row.checksum,
                rule_count=len(row.content.get("rules", [])),
                created_at=row.content.get("created_at", ""),
                confirmed_at=row.confirmed_at.isoformat() if row.confirmed_at else None,
            )
            for row in rows
        ],
    )


@router.get(
    "/rule-packs/{pack_id}/compare", response_model=RuleCompareOut, summary="比较两个规则版本"
)
def compare_versions(
    pack_id: str,
    session: SessionDep,
    from_version: Annotated[int, Query(ge=1)],
    to_version: Annotated[int, Query(ge=1)],
) -> RuleCompareOut:
    store = TaskStore(session)
    old = RulePack.from_dict(store.get_rule_pack(pack_id, from_version).content)
    new = RulePack.from_dict(store.get_rule_pack(pack_id, to_version).content)
    return RuleCompareOut(
        pack_id=pack_id,
        from_version=from_version,
        to_version=to_version,
        diff=diff_packs(old, new).to_dict(),
    )


@router.get("/tasks/{task_id}/audit", response_model=AuditOut, summary="审计报告")
def get_audit(task_id: str, session: SessionDep) -> AuditOut:
    store = TaskStore(session)
    store.require_task(task_id)
    report_row = next((row for row in store.artifacts(task_id) if row.name == "audit.json"), None)
    if report_row is None:
        raise NotFoundError("审计报告", task_id)
    content = report_row.content
    if content.get("skipped"):
        raise ConflictError(
            "审计被跳过，没有可用的报告",
            code="audit_skipped",
            details={"reason": content.get("reason")},
        )
    return AuditOut(
        task_id=task_id,
        rule_pack=content.get("rule_pack"),
        counts=content.get("counts") or {},
        checksum=content.get("checksum"),
        findings=content.get("findings") or [],
    )


__all__ = ["router"]
