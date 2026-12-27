"""规则包与审计的 REST 接口。

- 规则包按版本存储，编辑生成新版本，旧版本永不覆盖；
- 审计只读已确认的规则包，报告来自步骤产出的 ``audit.json`` Artifact。
"""

from __future__ import annotations

import json
from dataclasses import replace
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, Field

from app.agent.guards import RULE_PACK_APPROVAL, require_approval, require_approval_or_local
from app.api.tasks import ConfirmationOut, SessionDep
from app.core.errors import ApiError
from app.domain.confirmation import ConfirmationKind
from app.domain.errors import ConflictError, NotFoundError
from app.domain.events import Actor, EventType, PendingEvent
from app.persistence.artifacts import find_artifact
from app.persistence.store import TaskStore, utcnow
from rule_engine.models import (
    PackStatus,
    Rule,
    RulePack,
    RuleSource,
    RuleStatus,
    SourceKind,
    diff_packs,
)
from rule_engine.school_packs import (
    SchoolPackError,
    load_school_pack,
    school_pack_catalog,
)
from rule_engine.spec_extractor import (
    SpecExtractionError,
    extract_rules_from_file,
    extract_rules_from_text,
    load_spec_document,
    merge_llm_enhancement,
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


class RulePackExportOut(BaseModel):
    schema_version: str = "rule-pack-export/v1"
    pack_id: str
    version: int
    status: str
    checksum: str
    exported_at: str
    pack: dict[str, Any]


class ImportRulePackIn(BaseModel):
    task_id: str = Field(min_length=1)
    pack: dict[str, Any]
    status: Literal["draft", "confirmed"] = "draft"


_IMPORTABLE_STATUSES = {"confirmed", "needs_review", "disabled", "inferred"}


def _validate_import(pack: RulePack) -> None:
    """导入校验：规则必须有路径、状态可导入、确认/待确认规则必须有原文引文。"""
    problems: list[str] = []
    if not pack.rules:
        problems.append("规则包没有任何规则")
    for path, rule in pack.rules.items():
        if not path.strip():
            problems.append("存在空的规则路径")
        if rule.status.value not in _IMPORTABLE_STATUSES:
            problems.append(f"{path}: 状态 {rule.status.value} 不允许导入")
        if (
            rule.status.value in {"confirmed", "needs_review"}
            and not (rule.source.quote or "").strip()
        ):
            problems.append(f"{path}: 缺少原文引文（quote）")
    if problems:
        raise ApiError(
            "invalid_rule_pack",
            "规则包校验未通过",
            status_code=422,
            details={"problems": problems[:20]},
        )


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


class SchoolPackIn(BaseModel):
    preset: str = Field(default="panzhihua_thesis", min_length=1, pattern=r"^[A-Za-z0-9_-]+$")


class RulePackCatalogItemOut(BaseModel):
    id: str
    name: str
    description: str
    category: str
    rule_count: int
    document_type: str = "thesis"


class RulePackCatalogOut(BaseModel):
    packs: list[RulePackCatalogItemOut]


class ExtractRulesFromSpecIn(BaseModel):
    spec_text: str | None = Field(default=None, max_length=200_000)
    spec_artifact_id: str | None = Field(default=None, min_length=1)
    filename: str | None = Field(default=None, max_length=255)
    school: str | None = Field(default=None, max_length=80)
    use_llm: bool = False


class SpecEvidenceOut(BaseModel):
    path: str
    value: Any
    evidence: str
    confidence: float
    line: int | None = None
    page: int | None = None


class ExtractRulesFromSpecOut(BaseModel):
    pack: RulePackOut
    extracted_count: int
    evidence: list[SpecEvidenceOut]
    unresolved_clauses: list[str]
    warnings: list[str]
    used_llm: bool


@router.get(
    "/rules/packs",
    response_model=RulePackCatalogOut,
    summary="内置规则包列表（国标/学科通用/校级元数据）",
)
def list_builtin_rule_packs() -> RulePackCatalogOut:
    try:
        items = school_pack_catalog()
    except SchoolPackError as exc:
        raise ApiError("rule_pack_catalog_error", str(exc), status_code=500) from exc
    return RulePackCatalogOut(packs=[RulePackCatalogItemOut(**item) for item in items])


@router.post(
    "/tasks/{task_id}/rules/from-spec",
    response_model=ExtractRulesFromSpecOut,
    status_code=201,
    summary="从学校格式规范文档抽取草稿规则包（确定性解析 + 可选 LLM 增强）",
)
def extract_rules_from_spec(
    task_id: str, payload: ExtractRulesFromSpecIn, request: Request, session: SessionDep
) -> ExtractRulesFromSpecOut:
    store = TaskStore(session)
    task = store.require_task(task_id)
    spec_text = (payload.spec_text or "").strip() or None
    artifact_id = (payload.spec_artifact_id or "").strip() or None
    if bool(spec_text) == bool(artifact_id):
        raise ApiError(
            "invalid_spec_input",
            "请且仅请提供 spec_text（粘贴规范文本）或 spec_artifact_id（已上传规范文档）之一",
            status_code=422,
        )

    pack_id = f"spec-{task_id[-12:]}"
    existing = store.rule_pack_versions(pack_id)
    next_version = existing[-1].version + 1 if existing else 1
    parent_version = existing[-1].version if existing else None
    filename = (payload.filename or "").strip() or None

    try:
        if spec_text is not None:
            result = extract_rules_from_text(
                spec_text,
                filename=filename or "粘贴的规范文本",
                school=payload.school,
                pack_id=pack_id,
                version=next_version,
                parent_version=parent_version,
            )
            source_text = spec_text
        else:
            assert artifact_id is not None
            row = find_artifact(session, task_id, artifact_id)
            if row.storage_path is None:
                raise ApiError(
                    "invalid_spec_artifact",
                    "该产物不是可读取的规范文档文件",
                    status_code=422,
                )
            storage = request.app.state.artifact_store
            path = storage.resolve(row.storage_path)
            spec_filename = filename or row.filename or row.name
            result = extract_rules_from_file(
                path,
                filename=spec_filename,
                school=payload.school,
                pack_id=pack_id,
                version=next_version,
                parent_version=parent_version,
            )
            _, source_text = load_spec_document(path, filename=spec_filename)
    except SpecExtractionError as exc:
        raise ApiError(exc.code, exc.message, status_code=422) from exc

    if payload.use_llm:
        result = merge_llm_enhancement(
            result,
            source_text,
            request.app.state.model_gateway,
            task_id=task_id,
        )

    if not result.pack.rules:
        raise ApiError(
            "no_rules_extracted",
            "未能从规范文档中抽取到可自动建规则的格式条款，请检查文档内容或改用手工规则包",
            status_code=422,
            details={
                "unresolved_clauses": list(result.unresolved_clauses)[:20],
                "warnings": list(result.warnings),
            },
        )

    pack = result.pack
    store.save_rule_pack(
        task_id=task_id,
        pack=pack,
        status=PackStatus.draft.value,
        version=next_version,
        parent_version=parent_version,
    )
    task.rule_pack_id = pack.pack_id
    task.rule_pack_version = next_version
    store.touch(task)
    session.commit()
    return ExtractRulesFromSpecOut(
        pack=_pack_out(pack),
        extracted_count=len(pack.rules),
        evidence=[SpecEvidenceOut(**item.to_dict()) for item in result.evidence],
        unresolved_clauses=list(result.unresolved_clauses),
        warnings=list(result.warnings),
        used_llm=result.used_llm,
    )


@router.post(
    "/tasks/{task_id}/rules/school",
    response_model=RulePackOut,
    summary="写入学校规范规则包（每条规则都带原文引文，直接 confirmed）",
)
def apply_school_pack(
    task_id: str, payload: SchoolPackIn, request: Request, session: SessionDep
) -> RulePackOut:
    store = TaskStore(session)
    task = store.require_task(task_id)
    # 学校包默认就是 confirmed；非本地环境不能静默跳过规则确认门禁。
    require_approval_or_local(store, request, task_id, RULE_PACK_APPROVAL, consume=False)
    try:
        pack = load_school_pack(payload.preset)
    except SchoolPackError as exc:
        raise NotFoundError("学校规则包", payload.preset) from exc
    # 规则包行以 (pack_id, version) 为主键；同一学校包在多任务里要各自成行，
    # 用任务 id 尾段做后缀，既避免主键冲突，也让每个任务的版本历史独立。
    pack = replace(pack, pack_id=f"school-{payload.preset}-{task_id[-12:]}")

    existing = store.current_rule_pack(task_id)
    if existing is not None:
        if existing.checksum == pack.checksum:
            return _pack_out(RulePack.from_dict(existing.content))
        raise ConflictError(
            "该任务已有不同内容的规则包，不能覆盖历史版本",
            code="rule_pack_conflict",
            details={"existing_pack_id": existing.pack_id, "preset": payload.preset},
        )

    row = store.save_rule_pack(
        task_id=task_id,
        pack=pack,
        status=PackStatus.confirmed.value,
        version=1,
        parent_version=None,
    )
    task.rule_pack_id = row.pack_id
    task.rule_pack_version = row.version
    store.touch(task)
    session.commit()
    return _pack_out(pack)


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


@router.get(
    "/rule-packs/{pack_id}/export",
    response_model=RulePackExportOut,
    summary="导出规则包（JSON，含 checksum 与完整规则）",
)
def export_rule_pack(
    pack_id: str,
    session: SessionDep,
    version: Annotated[int | None, Query(ge=1)] = None,
) -> RulePackExportOut:
    store = TaskStore(session)
    rows = store.rule_pack_versions(pack_id)
    if not rows:
        raise NotFoundError("规则包", pack_id)
    row = store.get_rule_pack(pack_id, version) if version is not None else rows[-1]
    pack = RulePack.from_dict(row.content)
    return RulePackExportOut(
        pack_id=pack.pack_id,
        version=pack.version,
        status=pack.status.value,
        checksum=pack.checksum,
        exported_at=utcnow().isoformat().replace("+00:00", "Z"),
        pack=pack.to_dict(),
    )


@router.post(
    "/rule-packs/import",
    response_model=RulePackOut,
    status_code=201,
    summary="导入规则包（校验 quote/status，生成新版本）",
)
def import_rule_pack(payload: ImportRulePackIn, session: SessionDep) -> RulePackOut:
    store = TaskStore(session)
    task = store.require_task(payload.task_id)
    try:
        pack = RulePack.from_dict(payload.pack)
    except (KeyError, TypeError, ValueError) as exc:
        raise ApiError(
            "invalid_rule_pack", f"规则包 JSON 无法解析：{exc}", status_code=422
        ) from exc
    _validate_import(pack)

    if payload.status == "confirmed":
        # 导入即确认会直接参与审计/修复，必须有一张用户批准的规则包确认单。
        require_approval(store, task.id, RULE_PACK_APPROVAL, consume=False)

    pack_id = pack.pack_id.strip() or f"imported-{task.id[-12:]}"
    if len(pack_id) > 100:
        # 预留 -<12位任务后缀> 后的 120 字符上限。
        raise ApiError(
            "invalid_rule_pack",
            f"规则包 pack_id 不能超过 100 字符，收到 {len(pack_id)} 字符",
            status_code=422,
        )
    existing = store.rule_pack_versions(pack_id)
    if any(row.task_id != task.id for row in existing):
        # 同名规则包属于别的任务：加任务后缀，避免 (pack_id, version) 主键冲突。
        pack_id = f"{pack_id}-{task.id[-12:]}"
        existing = store.rule_pack_versions(pack_id)
    next_version = existing[-1].version + 1 if existing else 1
    imported = replace(
        pack,
        pack_id=pack_id,
        version=next_version,
        status=PackStatus(payload.status),
        parent_version=existing[-1].version if existing else None,
    )
    store.save_rule_pack(
        task_id=task.id,
        pack=imported,
        status=payload.status,
        version=next_version,
        parent_version=imported.parent_version,
    )
    task.rule_pack_id = pack_id
    task.rule_pack_version = next_version
    store.touch(task)
    session.commit()
    return _pack_out(imported)


@router.post(
    "/tasks/{task_id}/rules/request-confirmation",
    response_model=ConfirmationOut,
    summary="为当前规则包发起确认（供界面批准后调用 /rules/confirm）",
)
def request_rule_confirmation(task_id: str, session: SessionDep) -> ConfirmationOut:
    store = TaskStore(session)
    store.require_task(task_id)
    row = store.current_rule_pack(task_id)
    if row is None:
        raise NotFoundError("规则包", task_id)
    pending = next(
        (
            item
            for item in store.confirmations(task_id)
            if item.kind == ConfirmationKind.rule_batch.value and item.status == "pending"
        ),
        None,
    )
    if pending is not None:
        return ConfirmationOut.model_validate(pending)

    pack = RulePack.from_dict(row.content)
    confirmation = store.create_confirmation(
        task_id=task_id,
        step_id="rules",
        kind=ConfirmationKind.rule_batch,
        title="确认规则包",
        summary=(
            f"规则包 v{row.version} 共 {len(pack.rules)} 条规则；确认后才会参与审计与自动修复。"
        ),
        items=[
            {
                "id": rule.path,
                "label": rule.path,
                "detail": json.dumps(rule.value, ensure_ascii=False)[:200],
                "status": rule.status.value,
                "quote": rule.source.quote,
            }
            for rule in list(pack.rules.values())[:50]
        ],
        payload={"pack_id": row.pack_id, "version": row.version},
    )
    store.append_event(
        task_id,
        PendingEvent(
            type=EventType.confirmation_requested,
            payload={
                "confirmation_id": confirmation.id,
                "kind": confirmation.kind,
                "title": confirmation.title,
            },
            actor=Actor.user,
        ),
    )
    session.commit()
    return ConfirmationOut.model_validate(confirmation)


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
