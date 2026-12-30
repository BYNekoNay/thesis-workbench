"""v1.4.0-alpha：AI 全文结构诊断服务与批量安全落盘。

诊断阶段调用真实/mock 模型生成 ``StructureDiagnosis`` 并持久化快照；
落盘阶段只信任诊断快照中明确列出的标题 locator，先改标题编号文本与标题样式，
再衔接现有排版规则，最后对**原始原稿**一次 ``apply_patch`` 并硬校验对象零丢失、
正文零删改。
"""

from __future__ import annotations

import hashlib
import re
import shutil
import tempfile
import time
from datetime import UTC
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from app.agent.layout_fix import latest_base_artifact
from app.agent.layout_plan import build_layout_operations
from app.agent.structure_diagnose import (
    DEFAULT_STRUCTURE_DIAGNOSE_MAX_TOKENS,
    CaptionDiagnosisItem,
    CaptionReferenceItem,
    StructureDiagnosis,
    StructureDiagnosisParseError,
    build_caption_diagnosis,
    build_structure_messages,  # noqa: F401 - 对外可观测/测试复用
    caption_core_title,
    core_title_text,
    diagnose_structure,
    is_heading_candidate,
    serialize_document,
)
from app.domain.errors import ConflictError, DomainError
from app.domain.events import Actor, EventType, PendingEvent
from app.models.agent import ArtifactRow
from app.persistence.store import TaskStore, canonical_json, new_id, sha256_text, utcnow
from document_ir import DocumentIR
from document_ir.models import NodeKind
from document_ir.relations import build_relations
from docx_engine import parse_docx
from docx_engine.patches import (
    PatchError,
    PatchOperation,
    apply_patch,
    is_fixed_unnumbered_heading,
    trim_redundant_toc_gap_pages,
)
from docx_engine.redline import build_redline_docx
from docx_engine.text_diff import diff_document_ir
from docx_engine.toc_refresh import TocRefreshResult, refresh_toc_fields
from rule_engine import PackStatus, RulePack, audit_document

_NUMBER_PREFIX_RE = re.compile(r"^\s*\d+(?:\.\d+)*\.?\s*")


# --------------------------------------------------------------------------- 小工具


def _style_heading_level(style: str | None) -> int | None:
    match = re.match(r"^(?:heading|标题)\s*([1-9])$", (style or "").strip(), flags=re.IGNORECASE)
    if match:
        value = int(match.group(1))
        return value if value <= 3 else None
    return None


def _created_at_key(row: ArtifactRow) -> float:
    value = row.created_at
    if value is None:
        return 0.0
    aware = value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    return aware.timestamp()


def _artifact_brief(row: ArtifactRow) -> dict[str, Any]:
    return {
        "id": row.id,
        "kind": row.kind,
        "name": row.name,
        "sha256": row.sha256,
        "size_bytes": row.size_bytes,
        "filename": row.filename,
        "media_type": row.media_type,
        "origin": row.origin,
        "parent_artifact_id": row.parent_artifact_id,
        "download_path": f"/api/v1/artifacts/{row.id}/download" if row.storage_path else None,
    }


def _build_outline(diagnosis: StructureDiagnosis) -> list[dict[str, Any]]:
    roots: list[dict[str, Any]] = []
    stack: list[tuple[int, dict[str, Any]]] = []
    for heading in diagnosis.headings:
        node = {
            "locator": heading.locator,
            "level": heading.level,
            "current_text": heading.current_text,
            "suggested_text": heading.suggested_text,
            "action": heading.action,
            "reason": heading.reason,
            "children": [],
        }
        while stack and stack[-1][0] >= heading.level:
            stack.pop()
        if stack:
            stack[-1][1]["children"].append(node)
        else:
            roots.append(node)
        stack.append((heading.level, node))
    return roots


def _resolve_heading_style(ir: DocumentIR, level: int) -> str:
    for candidate in (f"标题{level}", f"Heading {level}", f"Heading{level}"):
        if candidate in ir.styles_detail:
            return candidate
    raise DomainError(
        f"文档中不存在 {level} 级标题样式（标题{level}/Heading {level}）",
        code="heading_style_missing",
        status_code=422,
        details={"level": level},
    )


def _section_roles(diagnosis: StructureDiagnosis, section_count: int) -> list[str]:
    role_by_index = {item.section_index: item.role for item in diagnosis.sections}
    # 兜底：AI 漏判的节视为 body（最宽松，仅影响页眉页脚/正文样式判定，不参与文本修改）。
    return [role_by_index.get(index, "body") for index in range(section_count)]


def _require_confirmed_pack(store: TaskStore, task_id: str) -> RulePack:
    pack_row = store.current_rule_pack(task_id)
    if pack_row is None:
        raise ConflictError("该任务还没有规则包", code="no_rule_pack")
    pack = RulePack.from_dict(pack_row.content)
    if pack.status is not PackStatus.confirmed:
        raise ConflictError("规则包尚未确认，不能执行结构落盘", code="rule_pack_not_confirmed")
    return pack


def _load_source_ir(
    base: ArtifactRow,
    storage: Any,
) -> tuple[Path, DocumentIR]:
    source = storage.resolve(base.storage_path or "")
    if not source.exists():
        raise ConflictError("原稿文件不存在", code="artifact_file_missing")
    if hashlib.sha256(source.read_bytes()).hexdigest() != base.sha256:
        raise ConflictError("原稿哈希与上传时不一致", code="artifact_integrity_error")
    ir = parse_docx(
        source,
        filename=base.filename or base.name,
        sha256=base.sha256,
        size_bytes=base.size_bytes,
    )
    return source, ir


def _find_diagnosis_artifact(
    store: TaskStore, task_id: str, diagnosis_id: str | None
) -> ArtifactRow:
    rows = [row for row in store.artifacts(task_id) if row.kind == "structure_diagnosis"]
    if diagnosis_id:
        for row in rows:
            if (
                row.id == diagnosis_id
                or row.name == diagnosis_id
                or row.content.get("diagnosis_id") == diagnosis_id
            ):
                return row
        raise ConflictError(
            "结构诊断快照不存在或不属于当前任务",
            code="diagnosis_not_found",
            details={"diagnosis_id": diagnosis_id},
        )
    if not rows:
        raise ConflictError("该任务尚未执行过 AI 全文结构诊断", code="no_structure_diagnosis")
    return sorted(rows, key=_created_at_key)[-1]


# --------------------------------------------------------------------------- 诊断


def diagnose_task_structure(
    session: Session,
    task_id: str,
    storage: Any,
    gateway: Any,
    *,
    max_tokens: int | None = DEFAULT_STRUCTURE_DIAGNOSE_MAX_TOKENS,
) -> dict[str, Any]:
    started = time.perf_counter()
    store = TaskStore(session)
    store.require_task(task_id)
    base = latest_base_artifact(store, task_id)
    if base is None or not base.storage_path:
        raise ConflictError("没有可诊断的论文原稿", code="no_thesis_artifact")
    _source, ir = _load_source_ir(base, storage)
    serialized = serialize_document(ir)

    try:
        outcome = diagnose_structure(ir, gateway, task_id=task_id, max_tokens=max_tokens)
    except StructureDiagnosisParseError as exc:
        raise DomainError(
            f"AI 结构诊断输出无法解析：{exc}",
            code="structure_diagnosis_invalid",
            status_code=502,
        ) from exc

    diagnosis_dict = outcome.diagnosis.model_dump(mode="json")
    caption_items, caption_reference_items = build_caption_diagnosis(ir, outcome.diagnosis)
    captions_dict = [item.model_dump(mode="json") for item in caption_items]
    caption_references_dict = [item.model_dump(mode="json") for item in caption_reference_items]
    diagnosis_id = new_id("diag")
    created_at = utcnow()
    snapshot_content: dict[str, Any] = {
        "diagnosis_id": diagnosis_id,
        "task_id": task_id,
        "base_artifact_id": base.id,
        "base_sha256": base.sha256,
        "base_name": base.name,
        "document_sha256": base.sha256,
        "serialized_chars": len(serialized),
        "paragraph_count": len(list(ir.of_kind(NodeKind.paragraph))),
        "provider": outcome.provider,
        "model": outcome.model,
        "model_version": outcome.model_version,
        "degraded": outcome.degraded,
        "attempts": outcome.attempts,
        "token_usage": outcome.usage_dict(),
        "latency_ms": round(float(outcome.latency_ms), 2),
        "diagnosis": diagnosis_dict,
        "captions": captions_dict,
        "caption_references": caption_references_dict,
        "validation_warnings": list(outcome.validation_warnings),
        "created_at": created_at.isoformat(),
    }
    artifact, _ = store.record_artifact(
        task_id=task_id,
        step_id=None,
        kind="structure_diagnosis",
        name=f"structure_diagnosis-{diagnosis_id}.json",
        content=snapshot_content,
    )
    session.flush()

    outline = _build_outline(outcome.diagnosis)
    response: dict[str, Any] = {
        "task_id": task_id,
        "diagnosis_id": diagnosis_id,
        "diagnosis_artifact": _artifact_brief(artifact),
        "base_artifact_id": base.id,
        "base_sha256": base.sha256,
        "document_sha256": base.sha256,
        "provider": outcome.provider,
        "model": outcome.model,
        "model_version": outcome.model_version,
        "degraded": outcome.degraded,
        "attempts": outcome.attempts,
        "token_usage": outcome.usage_dict(),
        "total_tokens": outcome.total_tokens,
        "latency_ms": round(float(outcome.latency_ms), 2),
        "elapsed_ms": round((time.perf_counter() - started) * 1000, 2),
        "sections": diagnosis_dict["sections"],
        "headings": diagnosis_dict["headings"],
        "non_body_locators": diagnosis_dict["non_body_locators"],
        "captions": captions_dict,
        "caption_references": caption_references_dict,
        "outline": outline,
        "diagnosis": diagnosis_dict,
        "validation_warnings": list(outcome.validation_warnings),
    }
    return response


# --------------------------------------------------------------------------- 批量落盘


def _normalize_items(
    diagnosis: StructureDiagnosis,
    items: list[dict[str, Any]] | None,
) -> tuple[dict[str, tuple[int, str]], set[str]]:
    """返回 accepted_map(locator -> (level, text)) 与显式拒绝/未采纳的标题 locator。"""
    by_locator = {heading.locator: heading for heading in diagnosis.headings}
    accepted: dict[str, tuple[int, str]] = {}
    if items is None:
        for heading in diagnosis.headings:
            if heading.action != "keep":
                accepted[heading.locator] = (int(heading.level), heading.suggested_text.strip())
        return accepted, set()

    seen: set[str] = set()
    for raw in items:
        locator = str(raw.get("locator") or "").strip()
        if not locator:
            raise DomainError(
                "items 中存在空的 locator", code="invalid_structure_apply", status_code=422
            )
        if locator in seen:
            raise DomainError(
                f"items 中 locator 重复：{locator}",
                code="invalid_structure_apply",
                status_code=422,
                details={"locator": locator},
            )
        seen.add(locator)
        heading = by_locator.get(locator)
        if heading is None:
            raise DomainError(
                f"locator {locator} 不在本次结构诊断的 headings 中，拒绝越界修改",
                code="locator_not_in_diagnosis",
                status_code=422,
                details={"locator": locator},
            )
        if not raw.get("accepted", True):
            continue
        level = raw.get("level")
        if level is None:
            final_level = int(heading.level)
        elif isinstance(level, int) and not isinstance(level, bool) and level in (1, 2, 3):
            final_level = level
        else:
            raise DomainError(
                f"{locator} 的 level 非法，只允许 1/2/3",
                code="invalid_structure_apply",
                status_code=422,
                details={"locator": locator, "level": level},
            )
        raw_text = raw.get("suggested_text")
        final_text = (
            raw_text.strip()
            if isinstance(raw_text, str) and raw_text.strip()
            else heading.suggested_text.strip()
        )
        accepted[locator] = (final_level, final_text)
    return accepted, {loc for loc in by_locator if loc not in accepted and loc in seen}


def _validate_heading_change(
    node_text: str,
    target_text: str,
    locator: str,
) -> None:
    old = node_text.strip()
    new = target_text.strip()
    if core_title_text(old) != core_title_text(new):
        raise DomainError(
            f"{locator} 拟改写标题核心文字，已拒绝（仅允许修改编号/点号/编号后空格）",
            code="structure_text_tampering",
            status_code=422,
            details={"locator": locator, "original": old, "suggested": new},
        )
    if old == new:
        return
    if is_fixed_unnumbered_heading(old) and _NUMBER_PREFIX_RE.match(new) is not None:
        raise DomainError(
            f"{locator} 属于固定不编号特殊章节，禁止添加数字章号前缀，已拒绝",
            code="structure_fixed_heading_numbered",
            status_code=422,
            details={"locator": locator, "original": old, "suggested": new},
        )
    old_match = _NUMBER_PREFIX_RE.match(old)
    new_match = _NUMBER_PREFIX_RE.match(new)
    if new_match is None:
        raise DomainError(
            f"{locator} 拟对非编号标题或正文段落改字，已拒绝",
            code="structure_text_tampering",
            status_code=422,
            details={"locator": locator, "original": old, "suggested": new},
        )
    if old_match is None:
        # 标题样式已确认但原稿漏写编号：仅当新文本是「补编号 + 原核心标题」时放行。
        if new[new_match.end() :].strip() != old:
            raise DomainError(
                f"{locator} 拟改动标题编号之外的空格/文字，已拒绝",
                code="structure_text_tampering",
                status_code=422,
                details={"locator": locator, "original": old, "suggested": new},
            )
        return
    if old[old_match.end() :] != new[new_match.end() :]:
        raise DomainError(
            f"{locator} 拟改动标题编号之外的空格/文字，已拒绝",
            code="structure_text_tampering",
            status_code=422,
            details={"locator": locator, "original": old, "suggested": new},
        )


def _normalize_caption_selection(
    items: list[CaptionDiagnosisItem] | list[CaptionReferenceItem],
    raw_items: list[dict[str, Any]] | None,
    *,
    scope: str,
) -> set[str]:
    """按 id 或 locator 解析用户勾选；传 None 默认全选。"""
    if raw_items is None:
        return {item.id for item in items}
    by_id = {item.id: item for item in items}
    seen_raw: set[str] = set()
    accepted: set[str] = set()
    for raw in raw_items:
        raw_id = raw.get("id")
        target_ids: list[str] = []
        if isinstance(raw_id, str) and raw_id.strip():
            item = by_id.get(raw_id.strip())
            if item is None:
                raise DomainError(
                    f"{scope} 中不存在条目 {raw_id!r}，拒绝越界修改",
                    code="locator_not_in_diagnosis",
                    status_code=422,
                    details={"scope": scope, "id": raw_id},
                )
            target_ids = [item.id]
        else:
            locator = str(raw.get("locator") or "").strip()
            if not locator:
                raise DomainError(
                    f"{scope} 中存在空的 locator",
                    code="invalid_structure_apply",
                    status_code=422,
                )
            matches = [item for item in items if item.locator == locator]
            if isinstance(raw.get("textbox"), bool):
                want_box = bool(raw["textbox"])
                matches = [item for item in matches if getattr(item, "textbox", False) is want_box]
            box_index = raw.get("textbox_index")
            if isinstance(box_index, int) and not isinstance(box_index, bool):
                matches = [
                    item for item in matches if getattr(item, "textbox_index", None) == box_index
                ]
            if not matches:
                raise DomainError(
                    f"locator {locator} 不在本次结构诊断的 {scope} 中，拒绝越界修改",
                    code="locator_not_in_diagnosis",
                    status_code=422,
                    details={"scope": scope, "locator": locator},
                )
            target_ids = [item.id for item in matches]
        for target_id in target_ids:
            if target_id in seen_raw:
                raise DomainError(
                    f"{scope} 中条目 {target_id} 重复出现",
                    code="invalid_structure_apply",
                    status_code=422,
                )
            seen_raw.add(target_id)
            if raw.get("accepted", True):
                accepted.add(target_id)
    return accepted


def _validate_caption_change(old_text: str, new_text: str, locator: str) -> None:
    old = old_text.strip()
    new = new_text.strip()
    if old == new:
        return
    old_prefix = old[:1]
    new_prefix = new[:1]
    old_bare = re.match(r"^\s*\d+\s*[.．]\s*\d+(?![\d.．])\s*\S", old)
    allowed_prefix = (old_prefix in {"图", "表"} and old_prefix == new_prefix) or (
        old_bare is not None and new_prefix == "图"
    )
    if not allowed_prefix:
        raise DomainError(
            f"{locator} 题注只能修改编号与空格，不能改变图/表类型（裸编号图题可补「图」前缀）",
            code="structure_text_tampering",
            status_code=422,
            details={"locator": locator, "original": old, "suggested": new},
        )
    if caption_core_title(old) != caption_core_title(new):
        raise DomainError(
            f"{locator} 题注拟改写题名核心文字，已拒绝（仅允许修改编号/点号/空格）",
            code="structure_text_tampering",
            status_code=422,
            details={"locator": locator, "original": old, "suggested": new},
        )


def _relations_summary(report: Any) -> dict[str, Any]:
    issue_counts: dict[str, int] = {}
    for issue in report.issues:
        issue_counts[issue.code] = issue_counts.get(issue.code, 0) + 1
    key_codes = (
        "duplicate_number",
        "caption_chapter_mismatch",
        "numbering_gap",
        "out_of_order",
        "dangling_citation",
        "caption_without_object",
    )
    summary: dict[str, Any] = {code: issue_counts.get(code, 0) for code in key_codes}
    summary.update(
        {
            "total_issues": len(report.issues),
            "issue_counts": issue_counts,
            "figures": int(report.counts.get("figures", 0)),
            "tables": int(report.counts.get("tables", 0)),
            "captions": int(report.counts.get("captions", 0)),
            "citations": int(report.counts.get("citations", 0)),
            "issues": [issue.to_dict() for issue in report.issues if issue.code in key_codes],
        }
    )
    return summary


def apply_task_structure(
    session: Session,
    task_id: str,
    storage: Any,
    max_bytes: int,
    *,
    diagnosis_id: str | None,
    items: list[dict[str, Any]] | None,
    captions: list[dict[str, Any]] | None = None,
    caption_references: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    started = time.perf_counter()
    store = TaskStore(session)
    store.require_task(task_id)
    pack = _require_confirmed_pack(store, task_id)
    base = latest_base_artifact(store, task_id)
    if base is None or not base.storage_path:
        raise ConflictError("没有可修复的论文原稿", code="no_thesis_artifact")

    diag_row = _find_diagnosis_artifact(store, task_id, diagnosis_id)
    diag_content = diag_row.content or {}
    resolved_diag_id = str(diag_content.get("diagnosis_id") or diag_row.id)
    if diag_content.get("base_sha256") != base.sha256:
        raise ConflictError(
            "结构诊断生成后原稿版本已变化，请重新执行 AI 全文结构诊断",
            code="diagnosis_base_mismatch",
            details={
                "diagnosis_base_sha256": diag_content.get("base_sha256"),
                "current_base_sha256": base.sha256,
            },
        )
    try:
        diagnosis = StructureDiagnosis.model_validate(diag_content.get("diagnosis"))
    except Exception as exc:
        raise ConflictError(
            f"结构诊断快照损坏，无法执行落盘：{exc}",
            code="diagnosis_snapshot_corrupt",
        ) from exc

    source, base_ir = _load_source_ir(base, storage)
    paragraphs = list(base_ir.of_kind(NodeKind.paragraph))
    node_by_locator = {node.locator.uri: node for node in paragraphs}

    if "captions" in diag_content and "caption_references" in diag_content:
        try:
            caption_items = [
                CaptionDiagnosisItem.model_validate(raw)
                for raw in (diag_content.get("captions") or [])
            ]
            caption_reference_items = [
                CaptionReferenceItem.model_validate(raw)
                for raw in (diag_content.get("caption_references") or [])
            ]
        except Exception as exc:
            raise ConflictError(
                f"结构诊断快照中的题注/引用数据损坏：{exc}",
                code="diagnosis_snapshot_corrupt",
            ) from exc
    else:
        caption_items, caption_reference_items = build_caption_diagnosis(base_ir, diagnosis)
    accepted_caption_ids = _normalize_caption_selection(caption_items, captions, scope="captions")
    accepted_reference_ids = _normalize_caption_selection(
        caption_reference_items, caption_references, scope="caption_references"
    )

    accepted_map, explicit_rejected = _normalize_items(diagnosis, items)
    struct_ops: list[dict[str, Any]] = []
    applied_headings: list[dict[str, Any]] = []
    skipped_headings: list[dict[str, Any]] = []
    caption_locators = {item.locator for item in caption_items}

    for locator, (target_level, target_text) in accepted_map.items():
        node = node_by_locator.get(locator)
        if node is None:
            raise DomainError(
                f"locator {locator} 不存在于原稿段落",
                code="invalid_structure_apply",
                status_code=422,
                details={"locator": locator},
            )
        if locator in caption_locators and node.level is None:
            skipped_headings.append(
                {"locator": locator, "reason": "该段落已由题注链路处理，不按标题改写"}
            )
            continue
        original_text = (node.text or "").strip()
        if (
            is_fixed_unnumbered_heading(original_text)
            and _NUMBER_PREFIX_RE.match(target_text.strip()) is not None
        ):
            skipped_headings.append(
                {
                    "locator": locator,
                    "reason": "固定不编号特殊章节禁止添加数字章号前缀，已拦截跳过",
                }
            )
            continue
        if not is_heading_candidate(node):
            raise DomainError(
                f"locator {locator} 不是可信标题候选，拒绝按标题修改（防篡改正文）",
                code="structure_text_tampering",
                status_code=422,
                details={"locator": locator},
            )
        _validate_heading_change(original_text, target_text, locator)
        current_level = (
            node.level if node.level in (1, 2, 3) else (_style_heading_level(node.style) or 0)
        )
        rewrite_needed = target_text.strip() != original_text
        style_needed = target_level != current_level
        if not rewrite_needed and not style_needed:
            skipped_headings.append(
                {"locator": locator, "reason": "与当前文本和层级一致，无需改动"}
            )
            continue
        if rewrite_needed:
            struct_ops.append(
                {
                    "op": "rewrite_heading_text",
                    "target_locator": locator,
                    "old_value": original_text,
                    "new_value": target_text.strip(),
                    "rule_id": "structure.heading_text",
                    "confidence": 1.0,
                }
            )
        style_name: str | None = None
        if style_needed:
            style_name = _resolve_heading_style(base_ir, target_level)
            struct_ops.append(
                {
                    "op": "set_paragraph_style",
                    "target_locator": locator,
                    "old_value": node.style,
                    "new_value": style_name,
                    "rule_id": "structure.heading_style",
                    "confidence": 1.0,
                }
            )
        applied_headings.append(
            {
                "locator": locator,
                "old_text": original_text,
                "new_text": target_text.strip(),
                "old_level": current_level or None,
                "new_level": target_level,
                "style_name": style_name,
                "rewritten": rewrite_needed,
                "restyled": style_needed,
            }
        )

    # ---------------- 图表题注重编号（含图形文本框）与正文引用联动
    caption_rewrite_expected: dict[str, str] = {}
    reference_rewrite_expected: dict[str, str] = {}
    textbox_expected: dict[str, dict[int, str]] = {}
    applied_captions: list[dict[str, Any]] = []
    skipped_captions: list[dict[str, Any]] = []
    applied_caption_references: list[dict[str, Any]] = []
    skipped_caption_references: list[dict[str, Any]] = []
    caption_by_id = {item.id: item for item in caption_items}

    for cap in caption_items:
        if cap.id not in accepted_caption_ids:
            if cap.action == "renumber":
                skipped_captions.append(
                    {"id": cap.id, "locator": cap.locator, "reason": "用户取消勾选"}
                )
            continue
        if cap.action == "keep" or cap.current_text.strip() == cap.suggested_text.strip():
            continue
        node = node_by_locator.get(cap.locator)
        if node is None:
            raise DomainError(
                f"题注 locator {cap.locator} 不存在于原稿段落",
                code="invalid_structure_apply",
                status_code=422,
                details={"locator": cap.locator},
            )
        _validate_caption_change(cap.current_text, cap.suggested_text, cap.locator)
        if cap.textbox:
            box_index = cap.textbox_index if cap.textbox_index is not None else 0
            box_captions = (node.meta or {}).get("textbox_captions") or []
            if (
                not isinstance(box_captions, list)
                or box_index < 0
                or box_index >= len(box_captions)
                or str(box_captions[box_index]).strip() != cap.current_text.strip()
            ):
                raise ConflictError(
                    "诊断快照中的图形文本框题注与原稿不一致，请重新诊断",
                    code="diagnosis_stale_caption",
                    details={"locator": cap.locator, "textbox_index": box_index},
                )
            struct_ops.append(
                {
                    "op": "rewrite_textbox",
                    "target_locator": cap.locator,
                    "old_value": cap.current_text.strip(),
                    "new_value": cap.suggested_text.strip(),
                    "rule_id": "structure.caption_textbox_renumber",
                    "confidence": 1.0,
                }
            )
            textbox_expected.setdefault(cap.locator, {})[box_index] = cap.suggested_text.strip()
        else:
            if (node.text or "").strip() != cap.current_text.strip():
                raise ConflictError(
                    "诊断快照中的题注文本与原稿不一致，请重新诊断",
                    code="diagnosis_stale_caption",
                    details={"locator": cap.locator},
                )
            struct_ops.append(
                {
                    "op": "rewrite_caption_text",
                    "target_locator": cap.locator,
                    "old_value": cap.current_text.strip(),
                    "new_value": cap.suggested_text.strip(),
                    "rule_id": "structure.caption_renumber",
                    "confidence": 1.0,
                }
            )
            caption_rewrite_expected[cap.locator] = cap.suggested_text.strip()
        applied_captions.append(
            {
                "id": cap.id,
                "locator": cap.locator,
                "kind": cap.kind,
                "textbox": cap.textbox,
                "textbox_index": cap.textbox_index,
                "old_number": cap.old_number,
                "new_number": cap.new_number,
                "old_text": cap.current_text,
                "new_text": cap.suggested_text,
            }
        )

    # 防跨页：表题注自身写 keepNext；图题注让紧邻上方含图形对象（drawing/pict/object）
    # 的非空段落写 keepNext。覆盖所有诊断题注（包含保持原样的题注），不只改写项。
    keep_next_locators: set[str] = set()
    paragraph_index_by_locator = {node.locator.uri: idx for idx, node in enumerate(paragraphs)}

    def _previous_graphic_locator(caption_locator: str) -> str | None:
        caption_index = paragraph_index_by_locator.get(caption_locator)
        if caption_index is None:
            return None
        for cursor in range(caption_index - 1, -1, -1):
            candidate = paragraphs[cursor]
            meta = candidate.meta or {}
            if (candidate.text or "").strip() or meta.get("has_object"):
                if meta.get("image_objects"):
                    return candidate.locator.uri
                return None
        return None

    for cap in caption_items:
        if cap.textbox:
            continue
        target_locator: str | None = None
        if cap.kind == "table":
            target_locator = cap.locator
        else:
            target_locator = _previous_graphic_locator(cap.locator)
        if target_locator is None or target_locator in keep_next_locators:
            continue
        keep_next_locators.add(target_locator)
        struct_ops.append(
            {
                "op": "set_keep_with_next",
                "target_locator": target_locator,
                "old_value": None,
                "new_value": True,
                "rule_id": "structure.caption_keep_next",
                "confidence": 1.0,
            }
        )

    references_by_locator: dict[str, list[CaptionReferenceItem]] = {}
    for ref in caption_reference_items:
        if ref.id not in accepted_reference_ids:
            skipped_caption_references.append(
                {"id": ref.id, "locator": ref.locator, "reason": "用户取消勾选"}
            )
            continue
        linked_caption = caption_by_id.get(ref.caption_id)
        if (
            linked_caption is not None
            and linked_caption.action == "renumber"
            and linked_caption.id not in accepted_caption_ids
        ):
            skipped_caption_references.append(
                {
                    "id": ref.id,
                    "locator": ref.locator,
                    "reason": "对应题注未勾选，联动引用同步跳过",
                }
            )
            continue
        references_by_locator.setdefault(ref.locator, []).append(ref)

    for locator, ref_items in references_by_locator.items():
        node = node_by_locator.get(locator)
        if node is None:
            raise DomainError(
                f"引用 locator {locator} 不存在于原稿段落",
                code="invalid_structure_apply",
                status_code=422,
                details={"locator": locator},
            )
        original_text = node.text or ""
        expected_text = original_text
        for ref in sorted(ref_items, key=lambda item: item.start, reverse=True):
            if (
                ref.start < 0
                or ref.end > len(expected_text)
                or ref.start >= ref.end
                or expected_text[ref.start : ref.end] != ref.current_token
            ):
                raise ConflictError(
                    "诊断快照中的正文引用位置与原稿不一致，请重新诊断",
                    code="diagnosis_stale_reference",
                    details={"locator": locator, "reference_id": ref.id},
                )
            expected_text = (
                expected_text[: ref.start] + ref.replacement_text + expected_text[ref.end :]
            )
        if expected_text == original_text:
            skipped_caption_references.append({"locator": locator, "reason": "引用文本无需变更"})
            continue
        struct_ops.append(
            {
                "op": "rewrite_reference_text",
                "target_locator": locator,
                "old_value": original_text,
                "new_value": expected_text,
                "rule_id": "structure.caption_reference_link",
                "confidence": 1.0,
            }
        )
        reference_rewrite_expected[locator] = expected_text
        for ref in sorted(ref_items, key=lambda item: item.start):
            applied_caption_references.append(
                {
                    "id": ref.id,
                    "locator": ref.locator,
                    "kind": ref.kind,
                    "old_number": ref.old_number,
                    "new_number": ref.new_number,
                    "current_token": ref.current_token,
                    "suggested_token": ref.suggested_token,
                    "current_text": ref.current_text,
                    "suggested_text": ref.suggested_text,
                    "paragraph_new_text": expected_text,
                    "caption_locator": ref.caption_locator,
                }
            )

    # 用户未勾选/取消勾选的诊断标题：禁止后续自动排版再偷偷切标题样式。
    unaccepted_heading_locators = {
        heading.locator
        for heading in diagnosis.headings
        if heading.locator not in accepted_map and heading.action != "keep"
    } | explicit_rejected
    # 防止显式拒绝后又因 accepted=False 被遗漏。
    unaccepted_heading_locators = {
        loc for loc in unaccepted_heading_locators if loc not in accepted_map
    }

    roles = _section_roles(diagnosis, len(base_ir.sections))
    non_body = [
        locator
        for locator in diagnosis.non_body_locators
        if locator in node_by_locator
        and locator not in {heading.locator for heading in diagnosis.headings}
    ]
    non_body_set = set(non_body)

    with tempfile.TemporaryDirectory(prefix="tsw-structure-") as tmp:
        tmp_dir = Path(tmp)
        stage1 = tmp_dir / "stage1.docx"
        struct_outcome_changes: list[dict[str, Any]] = []
        if struct_ops:
            try:
                struct_outcome = apply_patch(
                    source=source,
                    target=stage1,
                    operations=[PatchOperation.from_dict(op) for op in struct_ops],
                    rules=pack.rules,
                )
                struct_outcome_changes = list(struct_outcome.changes)
            except PatchError as exc:
                raise ConflictError(
                    f"标题结构补丁执行失败：{exc.message}",
                    code=exc.code,
                    details={
                        **(getattr(exc, "details", None) or {}),
                        "object_loss_detected": exc.code == "object_loss_detected",
                    },
                ) from exc
            stage1_sha = hashlib.sha256(stage1.read_bytes()).hexdigest()
            stage1_ir = parse_docx(
                stage1,
                filename="stage1.docx",
                sha256=stage1_sha,
                size_bytes=stage1.stat().st_size,
            )
        else:
            shutil.copyfile(source, stage1)
            stage1_ir = base_ir

        stage1_report = audit_document(
            stage1_ir,
            pack,
            section_roles=roles,
            non_body_locators=non_body_set,
        )
        findings = list(stage1_report.to_dict()["findings"])
        filtered_findings: list[dict[str, Any]] = []
        for finding in findings:
            locator = str(finding.get("locator") or "")
            path = str(finding.get("rule_path") or "")
            if locator in unaccepted_heading_locators and (
                path == "headings.numbering" or path.startswith("styles.heading_")
            ):
                continue
            if locator in non_body_set and path.startswith("styles.body."):
                continue
            filtered_findings.append(finding)
        layout_ops, layout_skipped = build_layout_operations(
            filtered_findings,
            set(),
            rules=pack.rules,
        )

        merged_ops: list[dict[str, Any]] = []
        seen_struct_ops: set[tuple[str, str]] = set()
        seen_layout_ops: set[tuple[str, str]] = set()
        for op in struct_ops:
            merged_ops.append(op)
            seen_struct_ops.add((str(op.get("op")), str(op.get("target_locator"))))
        for op in layout_ops:
            key = (str(op.get("op")), str(op.get("target_locator")))
            if key in seen_struct_ops or key in seen_layout_ops:
                continue
            seen_layout_ops.add(key)
            merged_ops.append(op)

        final_target = tmp_dir / "patched.docx"
        final_changes: list[dict[str, Any]] = []
        if merged_ops:
            try:
                outcome = apply_patch(
                    source=source,
                    target=final_target,
                    operations=[PatchOperation.from_dict(op) for op in merged_ops],
                    rules=pack.rules,
                )
            except PatchError as exc:
                raise ConflictError(
                    f"安全落盘失败：{exc.message}",
                    code=exc.code,
                    details={
                        **(getattr(exc, "details", None) or {}),
                        "object_loss_detected": exc.code
                        in {
                            "object_loss_detected",
                            "object_duplicated_detected",
                            "object_media_corrupted",
                        },
                    },
                ) from exc
            final_changes = list(outcome.changes)
        else:
            shutil.copyfile(source, final_target)

        final_bytes_sha = hashlib.sha256(final_target.read_bytes()).hexdigest()
        final_size = final_target.stat().st_size
        final_ir = parse_docx(
            final_target,
            filename="patched.docx",
            sha256=final_bytes_sha,
            size_bytes=final_size,
        )

        diff = diff_document_ir(
            base_ir,
            final_ir,
            base_sha256=base.sha256,
            revised_sha256=final_bytes_sha,
        )
        media_integrity = diff.summary.media_integrity
        if not media_integrity.intact or media_integrity.lost_objects_count:
            raise ConflictError(
                "落盘后媒体/对象完整性校验失败，已中止保存",
                code="media_integrity_failed",
                details={"media_integrity": media_integrity.model_dump(mode="json")},
            )

        allowed_heading_rewrite = {
            op["target_locator"] for op in struct_ops if op.get("op") == "rewrite_heading_text"
        }
        allowed_rewrite = (
            set(allowed_heading_rewrite)
            | set(caption_rewrite_expected)
            | set(reference_rewrite_expected)
        )
        final_paragraphs = list(final_ir.of_kind(NodeKind.paragraph))
        if len(final_paragraphs) != len(paragraphs):
            raise ConflictError(
                "落盘后段落数量发生变化，已中止保存",
                code="body_text_mutated",
                details={
                    "before": len(paragraphs),
                    "after": len(final_paragraphs),
                },
            )
        final_node_by_locator = {node.locator.uri: node for node in final_paragraphs}
        for before_node, after_node in zip(paragraphs, final_paragraphs, strict=True):
            before_text = before_node.text or ""
            after_text = after_node.text or ""
            if before_text == after_text:
                continue
            locator = before_node.locator.uri
            if locator in allowed_heading_rewrite:
                if core_title_text(before_text) != core_title_text(after_text):
                    raise ConflictError(
                        "落盘后标题核心文字发生变化，已中止保存",
                        code="body_text_mutated",
                        details={"locator": locator},
                    )
                continue
            if locator in caption_rewrite_expected:
                if after_text.strip() != caption_rewrite_expected[locator]:
                    raise ConflictError(
                        "落盘后题注文本与确认的修订不一致，已中止保存",
                        code="body_text_mutated",
                        details={"locator": locator, "after": after_text[:120]},
                    )
                if caption_core_title(before_text) != caption_core_title(after_text):
                    raise ConflictError(
                        "落盘后题注题名核心文字发生变化，已中止保存",
                        code="body_text_mutated",
                        details={"locator": locator},
                    )
                continue
            if locator in reference_rewrite_expected:
                if after_text.strip() != reference_rewrite_expected[locator].strip():
                    raise ConflictError(
                        "落盘后正文图表引用文本与确认的联动修订不一致，已中止保存",
                        code="body_text_mutated",
                        details={"locator": locator, "after": after_text[:160]},
                    )
                continue
            raise ConflictError(
                "落盘后非目标段落出现文本变化，已中止保存",
                code="body_text_mutated",
                details={
                    "locator": locator,
                    "before": before_text[:120],
                    "after": after_text[:120],
                },
            )

        # 所有已确认的题注/引用修订必须在最终稿中逐一落地，否则拒绝保存。
        for locator, expected_caption in caption_rewrite_expected.items():
            final_node = final_node_by_locator.get(locator)
            if final_node is None or (final_node.text or "").strip() != expected_caption:
                raise ConflictError(
                    "落盘后题注重编号未按预期生效，已中止保存",
                    code="caption_rewrite_missing",
                    details={"locator": locator, "expected": expected_caption},
                )
        for locator, expected_reference in reference_rewrite_expected.items():
            final_node = final_node_by_locator.get(locator)
            if final_node is None or (final_node.text or "").strip() != expected_reference.strip():
                raise ConflictError(
                    "落盘后正文引用联动未按预期生效，已中止保存",
                    code="reference_rewrite_missing",
                    details={"locator": locator},
                )
        for locator, expected_by_index in textbox_expected.items():
            final_node = final_node_by_locator.get(locator)
            final_boxes = (
                (final_node.meta or {}).get("textbox_captions") if final_node is not None else None
            )
            if not isinstance(final_boxes, list):
                raise ConflictError(
                    "落盘后图形文本框题注丢失，已中止保存",
                    code="textbox_caption_missing",
                    details={"locator": locator},
                )
            for box_index, expected_text in expected_by_index.items():
                if (
                    box_index < 0
                    or box_index >= len(final_boxes)
                    or str(final_boxes[box_index]).strip() != expected_text
                ):
                    raise ConflictError(
                        "落盘后图形文本框题注未按预期生效，已中止保存",
                        code="textbox_caption_missing",
                        details={
                            "locator": locator,
                            "textbox_index": box_index,
                            "expected": expected_text,
                        },
                    )

        body_deleted_chars = 0
        for before_node, after_node in zip(paragraphs, final_paragraphs, strict=True):
            if before_node.locator.uri in allowed_rewrite:
                continue
            before_text = before_node.text or ""
            after_text = after_node.text or ""
            if before_text == after_text:
                continue
            matcher = SequenceMatcher(None, before_text, after_text, autojunk=False)
            for tag, i1, i2, _j1, _j2 in matcher.get_opcodes():
                if tag in {"delete", "replace"}:
                    body_deleted_chars += i2 - i1
        if body_deleted_chars:
            raise ConflictError(
                "落盘后正文段落出现删字，已中止保存",
                code="body_text_mutated",
                details={"body_deleted_chars": body_deleted_chars},
            )

        # 目录与第 1 章之间仅移除“纯空硬分页”段；段落含 sectPr/域/图形/书签等一律保留。
        trimmed_blank_locators = trim_redundant_toc_gap_pages(final_target)
        if trimmed_blank_locators:
            final_changes.append(
                {
                    "op": "trim_toc_gap_blank_pages",
                    "locators": trimmed_blank_locators,
                    "count": len(trimmed_blank_locators),
                }
            )
            final_bytes_sha = hashlib.sha256(final_target.read_bytes()).hexdigest()
            final_size = final_target.stat().st_size
            final_ir = parse_docx(
                final_target,
                filename="patched.docx",
                sha256=final_bytes_sha,
                size_bytes=final_size,
            )
            cleaned_paragraphs = list(final_ir.of_kind(NodeKind.paragraph))
            if len(cleaned_paragraphs) != len(final_paragraphs) - len(set(trimmed_blank_locators)):
                raise ConflictError(
                    "目录后空页清理导致非预期段落变化，已中止保存",
                    code="body_text_mutated",
                    details={
                        "before": len(final_paragraphs),
                        "after": len(cleaned_paragraphs),
                        "expected_removed": len(set(trimmed_blank_locators)),
                    },
                )

        relations_report = build_relations(final_ir)
        relations_summary = _relations_summary(relations_report)

        # XML 脏标记已随 apply_patch 写盘；此处再尝试静默实算刷新目录/域。
        # 失败/无 Office 环境自动降级为 dirty_flag_only，不阻断落盘。
        toc_result = refresh_toc_fields(final_target)
        if toc_result.refreshed:
            final_bytes_sha = hashlib.sha256(final_target.read_bytes()).hexdigest()
            final_size = final_target.stat().st_size

        # 一次对象完整性校验已通过，保存最终稿与红绿修订对比稿。
        key = hashlib.sha256(
            canonical_json(
                {
                    "base": base.sha256,
                    "diagnosis_id": resolved_diag_id,
                    "operations": merged_ops,
                }
            ).encode()
        ).hexdigest()[:12]
        artifact_name = f"structure-{key}.docx"
        existing_artifact = next(
            (
                row
                for row in store.artifacts(task_id)
                if row.name == artifact_name and row.kind == "patched_docx"
            ),
            None,
        )
        if existing_artifact is not None:
            artifact = existing_artifact
            reused = True
            existing_content = existing_artifact.content or {}
            toc_result = TocRefreshResult(
                bool(existing_content.get("toc_refreshed", toc_result.refreshed)),
                str(existing_content.get("toc_refresh_method", toc_result.method)),
                toc_result.detail,
            )
        else:
            with final_target.open("rb") as handle:
                stored = storage.save(task_id, artifact_name, handle, max_bytes=max_bytes)
            op_counts: dict[str, int] = {}
            for change in final_changes:
                op_key = str(change.get("op") or "unknown")
                op_counts[op_key] = op_counts.get(op_key, 0) + 1
            artifact = ArtifactRow(
                id=new_id("art"),
                task_id=task_id,
                step_id=None,
                kind="patched_docx",
                name=artifact_name,
                sha256=stored.sha256,
                size_bytes=stored.size_bytes,
                content={
                    "base_artifact_id": base.id,
                    "base_sha256": base.sha256,
                    "diagnosis_id": resolved_diag_id,
                    "operation_count": len(merged_ops),
                    "structure_operation_count": len(struct_ops),
                    "layout_operation_count": len(layout_ops),
                    "op_counts": op_counts,
                    "changes": final_changes[:250],
                    "toc_refreshed": toc_result.refreshed,
                    "toc_refresh_method": toc_result.method,
                },
                confirmed=False,
                role=None,
                filename=artifact_name,
                media_type=stored.media_type,
                storage_path=stored.relative_path,
                origin="derived",
                parent_artifact_id=base.id,
                created_at=utcnow(),
            )
            session.add(artifact)
            session.flush()
            reused = False
        store.set_active_artifact(task_id, artifact.id)

        redline_name = f"structure-redline-{key}.docx"
        redline_path = tmp_dir / "redline.docx"
        redline_result = build_redline_docx(
            source,
            final_target,
            redline_path,
            author="论文规范工作台 AI",
        )
        existing_redline = next(
            (
                row
                for row in store.artifacts(task_id)
                if row.name == redline_name and row.kind == "redline_docx"
            ),
            None,
        )
        if existing_redline is not None:
            redline_row = existing_redline
        else:
            with redline_path.open("rb") as handle:
                redline_stored = storage.save(task_id, redline_name, handle, max_bytes=max_bytes)
            redline_row = ArtifactRow(
                id=new_id("art"),
                task_id=task_id,
                step_id=None,
                kind="redline_docx",
                name=redline_name,
                sha256=redline_stored.sha256,
                size_bytes=redline_stored.size_bytes,
                content={
                    "base_artifact_id": base.id,
                    "revised_artifact_id": artifact.id,
                    "diagnosis_id": resolved_diag_id,
                    **redline_result.to_metadata(),
                },
                confirmed=False,
                role=None,
                filename=redline_name,
                media_type=redline_stored.media_type,
                storage_path=redline_stored.relative_path,
                origin="derived",
                parent_artifact_id=artifact.id,
                created_at=utcnow(),
            )
            session.add(redline_row)
            session.flush()

    # 用最终稿 + AI 节角色 / non_body_locators 复审，并刷新 audit.json。
    final_report = audit_document(
        final_ir,
        pack,
        section_roles=roles,
        non_body_locators=non_body_set,
    )
    audit_payload = final_report.to_dict()
    audit_payload["document_sha256"] = artifact.sha256
    audit_payload["artifact_id"] = artifact.id
    audit_payload["structure_diagnosis_id"] = resolved_diag_id
    existing_audit = next(
        (row for row in store.artifacts(task_id) if row.name == "audit.json"),
        None,
    )
    if existing_audit is not None:
        existing_audit.content = audit_payload
        serialized_audit = canonical_json(audit_payload)
        existing_audit.sha256 = sha256_text(serialized_audit)
        existing_audit.size_bytes = len(serialized_audit.encode("utf-8"))
        audit_row = existing_audit
        session.flush()
    else:
        audit_row, _ = store.record_artifact(
            task_id=task_id,
            step_id=None,
            kind="audit_report",
            name="audit.json",
            content=audit_payload,
        )
    findings_out = list(audit_payload.get("findings") or [])
    audit_out = {
        "artifact_id": audit_row.id,
        "rule_pack": audit_payload.get("rule_pack"),
        "counts": audit_payload.get("counts") or {},
        "checksum": audit_payload.get("checksum"),
        "findings": findings_out,
        "total": len(findings_out),
        "fixable_count": sum(1 for item in findings_out if item.get("fixable")),
    }

    op_counts_final: dict[str, int] = {}
    for change in final_changes:
        op_key = str(change.get("op") or "unknown")
        op_counts_final[op_key] = op_counts_final.get(op_key, 0) + 1

    store.append_event(
        task_id,
        PendingEvent(
            type=EventType.artifact_created,
            payload={
                "artifact_id": artifact.id,
                "name": artifact.name,
                "kind": artifact.kind,
                "sha256": artifact.sha256,
                "origin": "derived",
                "base_sha256": base.sha256,
                "operation_count": len(merged_ops),
                "diagnosis_id": resolved_diag_id,
            },
            actor=Actor.agent,
        ),
    )
    store.append_event(
        task_id,
        PendingEvent(
            type=EventType.audit_updated,
            payload={
                "artifact_id": audit_row.id,
                "document_sha256": artifact.sha256,
                "counts": audit_payload.get("counts") or {},
                "fixable_count": audit_out["fixable_count"],
            },
            actor=Actor.agent,
        ),
    )

    return {
        "task_id": task_id,
        "diagnosis_id": resolved_diag_id,
        "base_artifact_id": base.id,
        "artifact": {**_artifact_brief(artifact), "reused": reused},
        "redline": {
            **_artifact_brief(redline_row),
            "changed": redline_result.changed,
            "text_changes": redline_result.text_changes,
            "format_changes": redline_result.format_changes,
            "skipped_complex": redline_result.skipped_complex,
        },
        "applied_headings": applied_headings,
        "skipped_headings": skipped_headings,
        "applied_captions": applied_captions,
        "skipped_captions": skipped_captions,
        "applied_caption_references": applied_caption_references,
        "skipped_caption_references": skipped_caption_references,
        "relations_summary": relations_summary,
        "toc_refreshed": toc_result.refreshed,
        "toc_refresh_method": toc_result.method,
        "skipped": (
            list(layout_skipped) + skipped_headings + skipped_captions + skipped_caption_references
        )[:200],
        "changes": final_changes[:250],
        "structure_changes": struct_outcome_changes[:100],
        "op_counts": op_counts_final,
        "diff": {"summary": diff.summary.model_dump(mode="json")},
        "diff_summary": diff.summary.model_dump(mode="json"),
        "audit": audit_out,
        "safety": {
            "media_intact": media_integrity.intact,
            "lost_objects_count": media_integrity.lost_objects_count,
            "media_integrity": media_integrity.model_dump(mode="json"),
            "body_deleted_chars": body_deleted_chars,
            "object_loss_detected": False,
            "paragraph_count_before": len(paragraphs),
            "paragraph_count_after": len(final_paragraphs),
        },
        "elapsed_ms": round((time.perf_counter() - started) * 1000, 2),
    }


__all__ = [
    "apply_task_structure",
    "diagnose_task_structure",
    "serialize_document",
]
