"""统一修复管线：结构/编号/排版/编辑一次跑完，并重新审计给出质量报告。

与 ``analysis.py`` 里三个单步接口的关系：

- 单步接口保留给“只想改一类”的脚本；
- 批量与需要可信结论的调用走这里：每一步都基于最新派生稿，最后重新解析、重新审计、
  重新跑关系检查，明确列出“已解决 / 还可自动修 / 需人工”；
- 任何未验证的修复都不标成完成，避免出现“audit_before 有 72 条、after 仍有 31 条 P1，
  但批量报告写未达标 0”的口径问题。
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any, Literal

from sqlalchemy.orm import Session

from app.agent.agent_tools import AgentToolContext, run_numbering_fixes, run_structure_fixes
from app.agent.edit_apply import apply_accepted_edits
from app.agent.layout_fix import fix_typography, latest_base_artifact
from app.agent.layout_plan import FIXABLE_PREFIXES
from app.domain.errors import ConflictError
from app.models.agent import ArtifactRow
from app.persistence.artifacts import load_task_ir
from app.persistence.store import TaskStore, canonical_json
from document_ir import DocumentIR
from document_ir.relations import build_relations
from docx_engine import parse_docx
from rule_engine import PackStatus, RulePack, audit_document, coverage_report

FixCategory = Literal["structure", "numbering", "typography", "edits"]
ALL_CATEGORIES: tuple[FixCategory, ...] = ("structure", "numbering", "edits", "typography")

# 关系层里可由编号修复器处理的缺陷；其余（悬空引用、未引用对象等）必须人工决定。
AUTO_FIXABLE_RELATION_CODES = frozenset(
    {"duplicate_number", "numbering_gap", "caption_chapter_mismatch"}
)


@dataclass(slots=True)
class FixRunReport:
    base_artifact_id: str
    base_artifact_name: str
    base_sha256: str
    derived_artifact_id: str | None
    derived_artifact_name: str | None
    derived_sha256: str | None
    passes: int
    converged: bool
    audit_before: dict[str, Any]
    audit_after: dict[str, Any]
    resolved: list[str] = field(default_factory=list)
    remaining_auto_fixable: int = 0
    remaining_manual: int = 0
    manual_items: list[dict[str, Any]] = field(default_factory=list)
    changes: dict[str, int] = field(default_factory=dict)
    relation_issues: list[dict[str, Any]] = field(default_factory=list)
    coverage: dict[str, Any] = field(default_factory=dict)
    errors: list[dict[str, Any]] = field(default_factory=list)
    checksum: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "base_artifact": {
                "id": self.base_artifact_id,
                "name": self.base_artifact_name,
                "sha256": self.base_sha256,
            },
            "derived_artifact": (
                {
                    "id": self.derived_artifact_id,
                    "name": self.derived_artifact_name,
                    "sha256": self.derived_sha256,
                }
                if self.derived_artifact_id is not None
                else None
            ),
            "passes": self.passes,
            "converged": self.converged,
            "audit_before": self.audit_before,
            "audit_after": self.audit_after,
            "resolved": self.resolved,
            "remaining_auto_fixable": self.remaining_auto_fixable,
            "remaining_manual": self.remaining_manual,
            "manual_items": self.manual_items,
            "changes": self.changes,
            "relation_issues": self.relation_issues,
            "coverage": self.coverage,
            "errors": self.errors,
            "checksum": self.checksum,
        }


def _artifact_ir(session: Session, storage: Any, task_id: str, artifact: ArtifactRow) -> DocumentIR:
    """取指定 Artifact 的 DocumentIR：原稿走已解析缓存，派生稿现场解析。"""
    if artifact.role == "thesis" or artifact.kind == "source_file":
        return load_task_ir(session, task_id)
    if artifact.storage_path:
        path = storage.resolve(artifact.storage_path)
        return parse_docx(
            path,
            filename=artifact.filename or artifact.name,
            sha256=artifact.sha256,
            size_bytes=artifact.size_bytes,
        )
    return load_task_ir(session, task_id)


def _audit_payload(report: Any) -> dict[str, Any]:
    payload = report.to_dict()
    findings = list(payload.get("findings") or [])
    return {
        "counts": payload.get("counts") or {},
        "checksum": payload.get("checksum"),
        "findings": findings,
        "rule_pack": payload.get("rule_pack"),
    }


def _finding_key(finding: dict[str, Any]) -> str:
    return str(finding.get("id") or "")


def _is_auto_fixable(finding: dict[str, Any]) -> bool:
    path = str(finding.get("rule_path") or "")
    if not finding.get("fixable"):
        return False
    return path.startswith(FIXABLE_PREFIXES)


def _fingerprint(code: str, locator: str, current: Any, expected: Any) -> str:
    material = {
        "code": code,
        "locator": locator,
        "current": current,
        "expected": expected,
    }
    return "mi-" + hashlib.sha256(canonical_json(material).encode()).hexdigest()[:16]


def _manual_from_finding(finding: dict[str, Any]) -> dict[str, Any]:
    code = f"audit:{finding.get('rule_path') or 'unknown'}"
    locator = str(finding.get("locator") or "")
    current = finding.get("current")
    expected = finding.get("expected")
    return {
        "fingerprint": _fingerprint(code, locator, current, expected),
        "code": code,
        "severity": finding.get("severity"),
        "category": finding.get("category"),
        "locator": locator,
        "message": finding.get("message"),
        "current": current,
        "expected": expected,
        "suggested_action": (
            "该问题不在当前自动修复范围内，需人工确认后处理"
            if not finding.get("fixable")
            else "该问题可自动修复但本轮未收敛，需人工确认"
        ),
        "source": "audit",
    }


def _manual_item(
    *,
    code: str,
    locator: str = "",
    message: str = "",
    current: Any = None,
    expected: Any = None,
    severity: str | None = None,
    category: str | None = None,
    suggested_action: str = "需人工确认",
    source: str = "fix",
) -> dict[str, Any]:
    return {
        "fingerprint": _fingerprint(code, locator, current, expected),
        "code": code,
        "severity": severity,
        "category": category,
        "locator": locator,
        "message": message,
        "current": current,
        "expected": expected,
        "suggested_action": suggested_action,
        "source": source,
    }


def _dedupe(items: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: set[str] = set()
    result: list[dict[str, Any]] = []
    for item in items:
        fingerprint = str(item.get("fingerprint") or "")
        if not fingerprint or fingerprint in seen:
            continue
        seen.add(fingerprint)
        result.append(item)
    return result


def _apply_new_edits(
    *,
    session: Session,
    store: TaskStore,
    storage: Any,
    task_id: str,
    categories: set[str],
    max_bytes: int,
    apply: bool,
    edit_apply_callback: Callable[[list[str]], Any] | None = None,
) -> dict[str, Any]:
    """跑结构/编号修复并应用“本轮新增”提案；也应用用户已经接受的编辑。"""
    before = {row.id for row in store.edits(task_id)}
    context = AgentToolContext(
        session=session,
        store=store,
        task_id=task_id,
        storage=storage,
        max_bytes=max_bytes,
    )
    structure = run_structure_fixes(context) if "structure" in categories else {}
    numbering = run_numbering_fixes(context) if "numbering" in categories else {}

    for result in (structure, numbering):
        if result.get("error") == "document_not_ready":
            raise ConflictError(
                str(result.get("message") or "论文尚未解析"), code="document_not_parsed"
            )

    session.flush()
    new_rows = [row for row in store.edits(task_id) if row.id not in before]
    accepted = [row for row in store.edits(task_id) if row.status == "accepted"]
    if not new_rows and not accepted:
        return {
            "structure": structure,
            "numbering": numbering,
            "applied": 0,
            "artifact": None,
            "changes": [],
        }
    if not apply:
        return {
            "structure": structure,
            "numbering": numbering,
            "applied": 0,
            "artifact": None,
            "changes": [],
            "proposed": len(new_rows),
        }

    for row in new_rows:
        if row.status == "pending":
            store.decide_edit(row.id, decision="accepted")
    session.flush()

    if edit_apply_callback is not None:
        result = edit_apply_callback(
            [row.id for row in store.edits(task_id) if row.status == "accepted"]
        )
    else:
        # 补丁基稿是 active 派生稿时，原文核对必须用它自己的 IR，
        # 否则 locator 指向的段落文本仍是原稿，会把已改过的段落判成“原文已变”。
        base = latest_base_artifact(store, task_id)
        ir = (
            _artifact_ir(session, storage, task_id, base)
            if base is not None
            else load_task_ir(session, task_id)
        )
        result = apply_accepted_edits(
            store=store,
            storage=storage,
            task_id=task_id,
            ir=ir,
            max_bytes=max_bytes,
        )
        store.mark_edits_applied(list(result.applied_edit_ids), artifact_id=result.artifact.id)
    session.flush()
    return {
        "structure": structure,
        "numbering": numbering,
        "applied": len(result.applied_edit_ids),
        "artifact": result.artifact,
        "changes": list(result.changes),
        "skipped": list(result.skipped),
        "reused": result.reused,
    }


def _collect_manual(
    *,
    audit_after: dict[str, Any],
    relation_report: Any,
    fix_result: dict[str, Any],
    layout: dict[str, Any],
) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    audit_pairs = {
        (str(finding.get("locator") or ""), str(finding.get("rule_path") or ""))
        for finding in audit_after.get("findings") or []
    }
    for finding in audit_after.get("findings") or []:
        if _is_auto_fixable(finding):
            continue
        items.append(_manual_from_finding(finding))

    for issue in relation_report.issues:
        if issue.code in AUTO_FIXABLE_RELATION_CODES:
            continue
        items.append(
            _manual_item(
                code=f"relation:{issue.code}",
                locator=issue.locator,
                message=issue.message,
                severity=issue.severity,
                category="relation",
                suggested_action="引用/题注关系需要人决定，工具不自动补写或改名",
                source="relation",
            )
        )

    for name in ("structure", "numbering"):
        result = fix_result.get(name) or {}
        for entry in result.get("needs_review") or []:
            items.append(
                _manual_item(
                    code=f"{name}:needs_review",
                    locator=str(entry.get("locator") or ""),
                    message=str(entry.get("reason") or entry.get("message") or ""),
                    current=entry.get("text"),
                    expected=None,
                    severity="P2",
                    category=name,
                    suggested_action="需要人工确认后再改",
                    source=name,
                )
            )
        for entry in result.get("duplicates") or []:
            items.append(
                _manual_item(
                    code=f"{name}:duplicate",
                    locator=str(entry.get("locator") or ""),
                    message=str(entry.get("text") or "重复标题/编号"),
                    severity="P2",
                    category=name,
                    suggested_action="重名或重复编号需要用户决定含义，工具不改名",
                    source=name,
                )
            )
        for entry in result.get("dangling") or []:
            items.append(
                _manual_item(
                    code=f"{name}:dangling",
                    locator=str(entry.get("locator") or ""),
                    message=str(entry.get("message") or entry.get("code") or "悬空引用"),
                    severity=entry.get("severity"),
                    category=name,
                    suggested_action="需要人决定改引用还是补对象，工具不猜",
                    source=name,
                )
            )

    for entry in layout.get("skipped") or []:
        pair = (str(entry.get("locator") or ""), str(entry.get("rule_path") or ""))
        if pair in audit_pairs:
            # 同一问题已经作为审计 finding 进入人工项，不再重复一条“排版跳过”。
            continue
        items.append(
            _manual_item(
                code=f"typography:{entry.get('rule_path') or 'skipped'}",
                locator=pair[0],
                message=str(entry.get("message") or entry.get("reason") or ""),
                current=entry.get("current"),
                expected=entry.get("expected"),
                category="typography",
                suggested_action="规则未覆盖或不属于可自动修复的排版项",
                source="typography",
            )
        )

    return _dedupe(items)


def _report_checksum(report: FixRunReport) -> str:
    payload = {
        "base_sha256": report.base_sha256,
        "derived_sha256": report.derived_sha256,
        "audit_after": [
            {
                "id": item.get("id"),
                "severity": item.get("severity"),
                "rule_path": item.get("rule_path"),
                "locator": item.get("locator"),
                "current": item.get("current"),
                "expected": item.get("expected"),
            }
            for item in (report.audit_after.get("findings") or [])
        ],
        "manual_items": [
            {
                "fingerprint": item.get("fingerprint"),
                "severity": item.get("severity"),
                "locator": item.get("locator"),
            }
            for item in report.manual_items
        ],
        "coverage": report.coverage,
        "converged": report.converged,
    }
    return hashlib.sha256(canonical_json(payload).encode()).hexdigest()


def _merge_pass_results(target: dict[str, Any], incoming: dict[str, Any]) -> None:
    """跨轮累积人工项，避免后一轮空结果覆盖前一轮发现。"""
    for name in ("structure", "numbering"):
        source = incoming.get(name) or {}
        section = target.setdefault(name, {})
        for key in ("needs_review", "duplicates", "dangling", "edits"):
            if source.get(key):
                section.setdefault(key, []).extend(source[key])


def run_fix_pipeline(
    *,
    session: Session,
    store: TaskStore,
    task_id: str,
    storage: Any,
    max_bytes: int,
    categories: Iterable[str] = ALL_CATEGORIES,
    max_passes: int = 2,
    apply: bool = True,
    edit_apply_callback: Callable[[list[str]], Any] | None = None,
    typography_fn: Callable[..., dict[str, Any]] | None = None,
) -> FixRunReport:
    """执行统一修复管线。返回报告；调用方负责 commit。"""
    selected = {category for category in categories if category in ALL_CATEGORIES}
    if not selected:
        raise ConflictError("没有选择任何修复类别", code="no_fix_categories")
    max_passes = max(1, min(int(max_passes), 3))

    pack_row = store.current_rule_pack(task_id)
    if pack_row is None:
        raise ConflictError("该任务还没有规则包", code="no_rule_pack")
    pack = RulePack.from_dict(pack_row.content)
    if pack.status is not PackStatus.confirmed:
        raise ConflictError("规则包尚未确认，不能修复", code="rule_pack_not_confirmed")

    base = latest_base_artifact(store, task_id)
    if base is None:
        raise ConflictError("没有可修复的论文原稿", code="no_thesis_artifact")

    base_ir = _artifact_ir(session, storage, task_id, base)
    before = _audit_payload(audit_document(base_ir, pack))
    coverage = coverage_report(pack)

    merged_fix: dict[str, Any] = {"structure": {}, "numbering": {}}
    merged_layout_skipped: list[dict[str, Any]] = []
    layout: dict[str, Any] = {}
    errors: list[dict[str, Any]] = []
    passes = 0
    cumulative_changes = {"structure": 0, "numbering": 0, "edits": 0, "typography": 0}

    for pass_index in range(1, max_passes + 1):
        passes = pass_index
        fix_result: dict[str, Any] = {}
        if selected & {"structure", "numbering", "edits"}:
            try:
                fix_result = _apply_new_edits(
                    session=session,
                    store=store,
                    storage=storage,
                    task_id=task_id,
                    categories=selected,
                    max_bytes=max_bytes,
                    apply=apply,
                    edit_apply_callback=edit_apply_callback,
                )
            except ConflictError as exc:
                if exc.code == "no_accepted_edits":
                    fix_result = {"applied": 0, "artifact": None, "changes": []}
                else:
                    raise
            _merge_pass_results(merged_fix, fix_result)
            cumulative_changes["structure"] += int(
                (fix_result.get("structure") or {}).get("created") or 0
            )
            cumulative_changes["numbering"] += int(
                (fix_result.get("numbering") or {}).get("created") or 0
            )
            cumulative_changes["edits"] += int(fix_result.get("applied") or 0)

        if "typography" in selected:
            typo_runner = typography_fn or fix_typography
            layout = typo_runner(
                store=store,
                session=session,
                task_id=task_id,
                storage=storage,
                max_bytes=max_bytes,
                apply=apply,
            )
            merged_layout_skipped.extend(layout.get("skipped") or [])
            if layout.get("error"):
                errors.append({"stage": "typography", "code": layout["error"]})
            cumulative_changes["typography"] += int(layout.get("applied") or 0)

        final = latest_base_artifact(store, task_id)
        if final is None:
            raise ConflictError("修复后没有派生稿", code="no_derived_artifact")
        final_ir = _artifact_ir(session, storage, task_id, final)
        after = _audit_payload(audit_document(final_ir, pack))
        relation_report = build_relations(final_ir)

        auto_fixable = [item for item in (after.get("findings") or []) if _is_auto_fixable(item)]
        if not auto_fixable:
            break

    # 用最终一轮的结果构造报告（循环变量在最后一次迭代中已更新）。
    final = latest_base_artifact(store, task_id)
    if final is None:
        raise ConflictError("修复后没有派生稿", code="no_derived_artifact")
    final_ir = _artifact_ir(session, storage, task_id, final)
    after = _audit_payload(audit_document(final_ir, pack))
    relation_report = build_relations(final_ir)

    before_ids = {_finding_key(item) for item in (before.get("findings") or [])}
    after_findings = list(after.get("findings") or [])
    after_ids = {_finding_key(item) for item in after_findings}
    resolved = sorted(before_ids - after_ids)
    auto_fixable = [item for item in after_findings if _is_auto_fixable(item)]
    manual_items = _collect_manual(
        audit_after=after,
        relation_report=relation_report,
        fix_result=merged_fix,
        layout={"skipped": merged_layout_skipped},
    )

    report = FixRunReport(
        base_artifact_id=base.id,
        base_artifact_name=base.name,
        base_sha256=base.sha256,
        derived_artifact_id=final.id if final.id != base.id else None,
        derived_artifact_name=final.name if final.id != base.id else None,
        derived_sha256=final.sha256 if final.id != base.id else None,
        passes=passes,
        converged=not auto_fixable,
        audit_before=before,
        audit_after=after,
        resolved=resolved,
        remaining_auto_fixable=len(auto_fixable),
        remaining_manual=len(manual_items),
        manual_items=manual_items,
        changes=dict(cumulative_changes),
        relation_issues=[item.to_dict() for item in relation_report.issues],
        coverage=coverage,
        errors=errors,
    )
    report.checksum = _report_checksum(report)
    return report


__all__ = ["ALL_CATEGORIES", "FixRunReport", "run_fix_pipeline"]
