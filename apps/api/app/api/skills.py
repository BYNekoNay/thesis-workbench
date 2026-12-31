"""扩展技能箱：导师批注消化、GB/T 7714 参考文献改写、摘要对齐与学术表达体检。

红线（与第 3 步「一键修格式」「AI 全文结构诊断」物理隔离）：

- 本模块是唯一允许产出**正文改字提案**的入口，且只在用户主动触发时运行；
- 所有改字结果一律写入现有待审提案（``EditRow``，``status=pending``），
  必须经人工逐条批准后由 ChangeSet 应用到派生稿；本模块**绝不写回文档**、
  **绝不产生派生 Artifact**；
- 防编造：确定性规则只修全角符号与空白规范；缺失的作者 / 年份 / 卷期 / 页码一律
  标注「需人工补齐」，绝不臆造补齐；无法确定性执行的改写只报告不生成提案。
"""

from __future__ import annotations

import re
import unicodedata
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Query, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

from app.api.tasks import SessionDep
from app.domain.errors import ConflictError, NotFoundError
from app.models.agent import ArtifactRow, EditRow
from app.persistence.artifacts import latest_thesis_artifact, load_active_ir
from app.persistence.store import TaskStore
from app.services.comment_response_table import render_comment_response_table_html
from app.storage.local import LocalArtifactStore
from document_ir.academic_check import check_academic_writing
from document_ir.models import DocumentIR, DocumentNode, NodeKind
from document_ir.references import (
    ReferenceEntry,
    extract_reference_entries,
    has_fullwidth_reference_marker,
    has_reference_type_marker,
    is_web_reference,
    reference_has_year,
)
from docx_engine.comments import DocxComment, DocxCommentsError, parse_comments_bytes

router = APIRouter(prefix="/api/v1", tags=["skills"])

SKILL_COMMENT = "扩展技能 · 导师批注"
SKILL_REFERENCE = "扩展技能 · 参考文献规范"
SKILL_ACADEMIC = "扩展技能 · 学术表达"

_EDIT_STATUS_LABEL = {
    "applied": "已应用",
    "accepted": "已接受待应用",
    "pending": "待审阅",
    "rejected": "已拒绝",
}
_EDIT_PRIORITY = {"applied": 0, "accepted": 1, "pending": 2, "rejected": 3}

_REPLACE_HINT = re.compile(
    r"(?:改为|修改为|换成|替换为|应改为|建议改为|请改为)\s*[“\"「『]?(.+?)[”\"」』]?\s*$"
)
_DELETE_HINT = re.compile(r"(?:删除|删去|删掉|去掉|移除)")
_SPACE_RUN = re.compile(r"[ \t\u3000]{2,}")
_BRACKET_OPEN_SPACE = re.compile(r"\[\s+")
_BRACKET_CLOSE_SPACE = re.compile(r"\s+\]")
_FULLWIDTH_PUNCTUATION = {
    "［": "[",
    "］": "]",
    "．": ".",
    "，": ",",
    "：": ":",
    "；": ";",
    "（": "(",
    "）": ")",
}
_MAX_REASON = 400


# --------------------------------------------------------------------- 模型


class SkillCommentOut(BaseModel):
    comment_id: str
    author: str | None = None
    date: str | None = None
    comment_text: str
    quoted_text: str = ""
    paragraph_locator: str | None = None
    paragraph_text: str = ""
    in_table: bool = False
    deterministic_available: bool = False
    deterministic_note: str = ""
    handled_status: str = "none"
    edit_id: str | None = None


class SkillCommentsOut(BaseModel):
    task_id: str
    artifact_id: str
    artifact_name: str
    total: int
    comments: list[SkillCommentOut]
    warnings: list[str] = Field(default_factory=list)


class CommentProposeItemIn(BaseModel):
    comment_id: str
    suggested_text: str | None = None
    note: str | None = None


class CommentProposeIn(BaseModel):
    items: list[CommentProposeItemIn] = Field(min_length=1, max_length=50)


class ProposedEditOut(BaseModel):
    edit_id: str
    locator: str
    operation: str
    original: str
    suggested: str
    reason: str
    status: str


class SkippedItemOut(BaseModel):
    key: str
    reason: str
    needs_manual: bool = True


class SkillProposeOut(BaseModel):
    task_id: str
    created: list[ProposedEditOut]
    skipped: list[SkippedItemOut]
    pending_edits: int
    warnings: list[str] = Field(default_factory=list)


class ReferenceIssueOut(BaseModel):
    code: str
    label: str


class SkillReferenceEntryOut(BaseModel):
    index: int
    node_id: str
    locator: str
    text: str
    number: int | None = None
    marker_type: str
    issues: list[ReferenceIssueOut]
    missing_fields: list[str]
    normalized_text: str
    deterministic_available: bool
    normalized_differs: bool


class SkillReferencesOut(BaseModel):
    task_id: str
    total: int
    entries: list[SkillReferenceEntryOut]
    warnings: list[str] = Field(default_factory=list)


class ReferenceProposeItemIn(BaseModel):
    locator: str
    suggested_text: str | None = None


class ReferenceProposeIn(BaseModel):
    items: list[ReferenceProposeItemIn] = Field(min_length=1, max_length=50)


class KeywordAlignmentOut(BaseModel):
    zh_found: bool
    en_found: bool
    zh_locator: str | None = None
    en_locator: str | None = None
    zh_keywords: list[str]
    en_keywords: list[str]
    zh_count: int
    en_count: int
    count_match: bool
    differences: list[str]


class AcademicIssueOut(BaseModel):
    code: str
    category: str
    category_label: str
    locator: str
    node_id: str
    matched_text: str
    paragraph_text: str


class AcademicCheckOut(BaseModel):
    task_id: str
    keyword_alignment: KeywordAlignmentOut
    issues: list[AcademicIssueOut]
    counts: dict[str, int]
    warnings: list[str] = Field(default_factory=list)


class AcademicProposeItemIn(BaseModel):
    locator: str
    matched_text: str
    suggested_text: str | None = None
    note: str | None = None


class AcademicProposeIn(BaseModel):
    items: list[AcademicProposeItemIn] = Field(min_length=1, max_length=50)


# --------------------------------------------------------------------- 内部


def _is_docx(row: ArtifactRow) -> bool:
    filename = row.filename or row.name or ""
    if Path(filename).suffix.lower() == ".docx":
        return True
    return "wordprocessingml" in (row.media_type or "").lower()


def _baseline_docx_row(
    store: TaskStore, task_id: str, artifact_id: str | None = None
) -> ArtifactRow:
    """与 ``load_active_ir`` 同一套基线选择：active 派生稿优先，否则论文原稿。"""

    artifacts = store.artifacts(task_id)
    if artifact_id is not None:
        row = next((item for item in artifacts if item.id == artifact_id), None)
        if row is None:
            raise NotFoundError("Artifact", artifact_id)
        if not row.storage_path or not _is_docx(row):
            raise ConflictError(
                "指定的 Artifact 不是可读取的 DOCX 文件。", code="artifact_not_docx"
            )
        return row
    active = store.active_artifact(task_id)
    if (
        active is not None
        and active.role != "thesis"
        and active.kind != "source_file"
        and active.storage_path
        and _is_docx(active)
    ):
        return active
    thesis = latest_thesis_artifact(artifacts, require_storage=True)
    if thesis is None or not _is_docx(thesis):
        raise ConflictError(
            "当前任务没有可读取的 DOCX 论文文件，无法执行该技能。",
            code="no_docx_artifact",
        )
    return thesis


def _read_docx_bytes(storage: LocalArtifactStore, row: ArtifactRow) -> bytes:
    try:
        return storage.resolve(row.storage_path or "").read_bytes()
    except (FileNotFoundError, OSError) as exc:
        raise ConflictError(
            f"Artifact {row.id} 的文件缺失，无法读取。",
            code="artifact_file_missing",
            details={"artifact_id": row.id, "name": row.name},
        ) from exc


def _parse_comments(storage: LocalArtifactStore, row: ArtifactRow) -> list[DocxComment]:
    try:
        return parse_comments_bytes(_read_docx_bytes(storage, row))
    except DocxCommentsError as exc:
        raise ConflictError(str(exc), code="comments_unreadable") from exc


def _paragraph_nodes(ir: DocumentIR) -> dict[str, DocumentNode]:
    return {node.locator.uri: node for node in ir.of_kind(NodeKind.paragraph)}


def _edits_by_locator(store: TaskStore, task_id: str) -> dict[str, EditRow]:
    """每个 locator 保留优先级最高的一条提案（已应用 > 已接受 > 待审 > 已拒绝）。"""

    chosen: dict[str, EditRow] = {}
    for row in store.edits(task_id):
        current = chosen.get(row.locator)
        if current is None or _EDIT_PRIORITY.get(row.status, 9) < _EDIT_PRIORITY.get(
            current.status, 9
        ):
            chosen[row.locator] = row
    return chosen


def _reason(text: str) -> str:
    cleaned = " ".join(text.split())
    return cleaned[:_MAX_REASON]


def _deterministic_comment_suggestion(
    comment_text: str, paragraph_text: str, quoted_text: str
) -> tuple[str | None, str]:
    """从导师批注里抽取**可确定性执行**的改写；无法执行时只说明原因。"""

    text = (comment_text or "").strip()
    if not text:
        return None, "批注内容为空，需人工补齐改写文本。"
    quoted = (quoted_text or "").strip()
    match = _REPLACE_HINT.search(text)
    if match is not None:
        target = match.group(1).strip().strip("“”\"'「」『』 。.，,")
        if not target:
            return None, "批注中的替换目标为空，需人工补齐改写文本。"
        if not quoted or quoted not in paragraph_text:
            return None, "批注未圈定可替换的原文片段，需人工补齐改写文本。"
        return (
            paragraph_text.replace(quoted, target, 1),
            f"按导师批注将「{quoted[:20]}」改为「{target[:20]}」",
        )
    if _DELETE_HINT.search(text):
        if not quoted or quoted not in paragraph_text:
            return None, "批注未圈定可删除的原文片段，需人工补齐改写文本。"
        new_text = paragraph_text.replace(quoted, "", 1).strip()
        if not new_text:
            return None, "删除后段落为空，需人工确认是否删除整段。"
        return new_text, f"按导师批注删除「{quoted[:20]}」"
    return None, "批注未包含可确定性执行的改写指令，需人工补齐改写文本。"


def _locator_label(locator: str | None) -> str:
    if not locator:
        return "文档位置"
    paragraph = re.match(r"^docx:body/p\[(\d+)\]", locator)
    if paragraph is not None:
        return f"第 {paragraph.group(1)} 段"
    table = re.match(r"^docx:body/tbl\[(\d+)\]", locator)
    if table is not None:
        return f"第 {table.group(1)} 个表格"
    if locator == "docx:references":
        return "参考文献区"
    return "文档位置"


def _normalize_reference_entry(text: str) -> tuple[str, list[str]]:
    """确定性规范化：只处理全角符号与空白，绝不补写任何缺失字段。

    覆盖范围严格限定在 GB/T 7714 结构分隔符（全角方括号 / 数字 / 拉丁字母 /
    句点 / 逗号 / 冒号 / 分号 / 圆括号）与空白，不触碰中文题名内部的正常标点之外的内容。
    """

    fixes: list[str] = []
    converted: list[str] = []
    for char in text:
        mapped = _FULLWIDTH_PUNCTUATION.get(char)
        if mapped is not None:
            converted.append(mapped)
        elif (
            "\uff10" <= char <= "\uff19"
            or "\uff21" <= char <= "\uff3a"
            or "\uff41" <= char <= "\uff5a"
        ):
            converted.append(unicodedata.normalize("NFKC", char))
        else:
            converted.append(char)
    out = "".join(converted)
    if out != text:
        fixes.append("全角括号/标识/分隔符改为半角")
    tightened = _BRACKET_CLOSE_SPACE.sub("]", _BRACKET_OPEN_SPACE.sub("[", out))
    if tightened != out:
        fixes.append("方括号内多余空白清理")
        out = tightened
    collapsed = _SPACE_RUN.sub(" ", out).strip()
    if collapsed != out:
        fixes.append("多余空白折叠")
        out = collapsed
    return out, fixes


def _reference_missing_fields(text: str) -> list[str]:
    missing: list[str] = []
    if not has_reference_type_marker(text):
        missing.append("文献类型标识（如 [J]/[M]/[EB/OL]）")
    if not is_web_reference(text) and not reference_has_year(text):
        missing.append("出版年份")
    return missing


def _reference_issues(text: str) -> list[ReferenceIssueOut]:
    issues: list[ReferenceIssueOut] = []
    if has_fullwidth_reference_marker(text):
        issues.append(
            ReferenceIssueOut(code="reference_fullwidth_punctuation", label="全角括号/标识混用")
        )
    if not has_reference_type_marker(text):
        issues.append(
            ReferenceIssueOut(code="reference_missing_type_marker", label="缺文献类型标识")
        )
    if not is_web_reference(text) and not reference_has_year(text):
        issues.append(ReferenceIssueOut(code="reference_missing_year", label="缺出版年份"))
    return issues


def _reference_entry_out(entry: ReferenceEntry) -> SkillReferenceEntryOut:
    normalized, _fixes = _normalize_reference_entry(entry.text)
    missing = _reference_missing_fields(entry.text)
    return SkillReferenceEntryOut(
        index=entry.index,
        node_id=entry.node_id,
        locator=entry.locator,
        text=entry.text,
        number=entry.number,
        marker_type=entry.marker_type,
        issues=_reference_issues(entry.text),
        missing_fields=missing,
        normalized_text=normalized,
        deterministic_available=normalized != entry.text,
        normalized_differs=normalized != entry.text,
    )


def _propose_out(
    task_id: str, created: list[ProposedEditOut], skipped: list[SkippedItemOut], store: TaskStore
) -> SkillProposeOut:
    pending = sum(1 for row in store.edits(task_id) if row.status == "pending")
    warnings = (
        ["所有改字提案均为待审状态，需在「修改提案」中逐条批准后才会写入派生稿。"]
        if created
        else []
    )
    return SkillProposeOut(
        task_id=task_id,
        created=created,
        skipped=skipped,
        pending_edits=pending,
        warnings=warnings,
    )


def _edit_out(row: EditRow) -> ProposedEditOut:
    return ProposedEditOut(
        edit_id=row.id,
        locator=row.locator,
        operation=row.operation,
        original=row.original,
        suggested=row.suggested,
        reason=row.reason,
        status=row.status,
    )


def _load_ir(
    request: Request, session: SessionDep, task_id: str, artifact_id: str | None
) -> DocumentIR:
    return load_active_ir(
        session, task_id, request.app.state.artifact_store, artifact_id=artifact_id
    )


# --------------------------------------------------------------------- 导师批注


@router.get(
    "/tasks/{task_id}/skills/comments",
    response_model=SkillCommentsOut,
    summary="只读提取当前文档的全部导师批注与段落定位",
)
def list_skill_comments(
    task_id: str,
    request: Request,
    session: SessionDep,
    artifact_id: Annotated[str | None, Query()] = None,
) -> SkillCommentsOut:
    store = TaskStore(session)
    store.require_task(task_id)
    row = _baseline_docx_row(store, task_id, artifact_id)
    comments = _parse_comments(request.app.state.artifact_store, row)
    nodes = _paragraph_nodes(_load_ir(request, session, task_id, artifact_id))
    edits = _edits_by_locator(store, task_id)
    warnings: list[str] = []
    if not comments:
        warnings.append("当前文档没有导师批注（word/comments.xml 为空或不存在）。")

    items: list[SkillCommentOut] = []
    for comment in comments:
        node = nodes.get(comment.paragraph_locator or "")
        paragraph_text = node.text if node is not None and node.text else comment.paragraph_text
        suggested, note = _deterministic_comment_suggestion(
            comment.comment_text, paragraph_text or "", comment.quoted_text
        )
        edit = edits.get(comment.paragraph_locator or "")
        if node is None:
            note = "批注所在位置无法在当前基线中定位到正文段落，需人工处理。"
        items.append(
            SkillCommentOut(
                comment_id=comment.comment_id,
                author=comment.author,
                date=comment.date,
                comment_text=comment.comment_text,
                quoted_text=comment.quoted_text,
                paragraph_locator=comment.paragraph_locator,
                paragraph_text=paragraph_text or "",
                in_table=comment.in_table,
                deterministic_available=bool(suggested) and node is not None,
                deterministic_note=note,
                handled_status=edit.status if edit is not None else "none",
                edit_id=edit.id if edit is not None else None,
            )
        )
    return SkillCommentsOut(
        task_id=task_id,
        artifact_id=row.id,
        artifact_name=row.filename or row.name,
        total=len(items),
        comments=items,
        warnings=warnings,
    )


@router.post(
    "/tasks/{task_id}/skills/comments/propose",
    response_model=SkillProposeOut,
    summary="为勾选的导师批注生成修改提案（写入待审队列，不直接修改文档）",
)
def propose_comment_edits(
    task_id: str,
    payload: CommentProposeIn,
    request: Request,
    session: SessionDep,
) -> SkillProposeOut:
    store = TaskStore(session)
    store.require_task(task_id)
    row = _baseline_docx_row(store, task_id)
    comments = {
        item.comment_id: item for item in _parse_comments(request.app.state.artifact_store, row)
    }
    nodes = _paragraph_nodes(_load_ir(request, session, task_id, None))

    created: list[ProposedEditOut] = []
    skipped: list[SkippedItemOut] = []
    for item in payload.items:
        comment = comments.get(item.comment_id)
        if comment is None:
            skipped.append(
                SkippedItemOut(key=item.comment_id, reason="批注不存在或已从文档中移除。")
            )
            continue
        node = nodes.get(comment.paragraph_locator or "")
        if node is None or not node.text:
            skipped.append(
                SkippedItemOut(
                    key=item.comment_id,
                    reason="批注所在位置无法在当前基线中定位到正文段落，需人工处理。",
                )
            )
            continue
        original = node.text
        user_text = (item.suggested_text or "").strip()
        if user_text:
            suggested = user_text
            reason = _reason(f"{SKILL_COMMENT}：{comment.comment_text}")
        else:
            suggested, note = _deterministic_comment_suggestion(
                comment.comment_text, original, comment.quoted_text
            )
            if suggested is None:
                skipped.append(SkippedItemOut(key=item.comment_id, reason=note))
                continue
            reason = _reason(f"{SKILL_COMMENT}：{note}")
        if item.note:
            reason = _reason(f"{reason}（补充：{item.note}）")
        if suggested == original:
            skipped.append(
                SkippedItemOut(key=item.comment_id, reason="建议文本与原文一致，无需生成提案。")
            )
            continue
        edit_row = store.save_edit(
            task_id=task_id,
            paragraph_node_id=node.id,
            locator=node.locator.uri,
            original=original,
            suggested=suggested,
            reason=reason,
            operation="replace",
        )
        created.append(_edit_out(edit_row))
    session.commit()
    return _propose_out(task_id, created, skipped, store)


@router.get(
    "/tasks/{task_id}/skills/comments/response-table",
    response_class=HTMLResponse,
    summary="生成可打印的《导师意见逐条修改回复表》（HTML）",
)
def comment_response_table(
    task_id: str,
    request: Request,
    session: SessionDep,
    artifact_id: Annotated[str | None, Query()] = None,
) -> HTMLResponse:
    store = TaskStore(session)
    store.require_task(task_id)
    row = _baseline_docx_row(store, task_id, artifact_id)
    comments = _parse_comments(request.app.state.artifact_store, row)
    nodes = _paragraph_nodes(_load_ir(request, session, task_id, artifact_id))
    edits = _edits_by_locator(store, task_id)

    rows: list[dict[str, Any]] = []
    handled = pending = needs_manual = 0
    for seq, comment in enumerate(comments, start=1):
        node = nodes.get(comment.paragraph_locator or "")
        paragraph_text = node.text if node is not None and node.text else comment.paragraph_text
        suggested, note = _deterministic_comment_suggestion(
            comment.comment_text, paragraph_text or "", comment.quoted_text
        )
        edit = edits.get(comment.paragraph_locator or "")
        if edit is not None:
            status_label = _EDIT_STATUS_LABEL.get(edit.status, "未处理")
            before = edit.original or comment.quoted_text or paragraph_text or "—"
            after = edit.suggested or "—"
            note_text = edit.reason
            if edit.status in {"applied", "accepted"}:
                handled += 1
            elif edit.status == "pending":
                pending += 1
        else:
            status_label = "未处理"
            before = comment.quoted_text or paragraph_text or "—"
            after = "—"
            note_text = note if suggested is None else f"可生成提案：{note}"
            if suggested is None:
                needs_manual += 1
        rows.append(
            {
                "seq": seq,
                "locator": comment.paragraph_locator,
                "locator_label": _locator_label(comment.paragraph_locator),
                "author": comment.author,
                "date": comment.date,
                "comment_text": comment.comment_text,
                "quoted_text": comment.quoted_text,
                "before": before,
                "after": after,
                "status_label": status_label,
                "note": note_text,
            }
        )

    html = render_comment_response_table_html(
        paper_name=row.filename or row.name,
        generated_at=datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        rows=rows,
        summary={
            "total": len(rows),
            "handled": handled,
            "pending": pending,
            "needs_manual": needs_manual,
        },
        warnings=["修改提案必须经人工逐条批准后才会写入派生稿。"],
    )
    return HTMLResponse(content=html)


# --------------------------------------------------------------------- 参考文献


@router.get(
    "/tasks/{task_id}/skills/references",
    response_model=SkillReferencesOut,
    summary="只读列出参考文献条目与 GB/T 7714 待修问题",
)
def list_skill_references(
    task_id: str, request: Request, session: SessionDep
) -> SkillReferencesOut:
    store = TaskStore(session)
    store.require_task(task_id)
    ir = _load_ir(request, session, task_id, None)
    entries = extract_reference_entries(ir)
    warnings: list[str] = []
    if not entries:
        warnings.append("未识别到参考文献条目（缺少「参考文献」标题或条目形态）。")
    return SkillReferencesOut(
        task_id=task_id,
        total=len(entries),
        entries=[_reference_entry_out(entry) for entry in entries],
        warnings=warnings,
    )


@router.post(
    "/tasks/{task_id}/skills/references/propose",
    response_model=SkillProposeOut,
    summary="为勾选的参考文献条目生成规范化改写提案（不编造缺失字段）",
)
def propose_reference_edits(
    task_id: str,
    payload: ReferenceProposeIn,
    request: Request,
    session: SessionDep,
) -> SkillProposeOut:
    store = TaskStore(session)
    store.require_task(task_id)
    ir = _load_ir(request, session, task_id, None)
    entries = {entry.locator: entry for entry in extract_reference_entries(ir)}
    nodes = _paragraph_nodes(ir)

    created: list[ProposedEditOut] = []
    skipped: list[SkippedItemOut] = []
    for item in payload.items:
        entry = entries.get(item.locator)
        node = nodes.get(item.locator)
        if entry is None or node is None or not node.text:
            skipped.append(
                SkippedItemOut(key=item.locator, reason="该参考文献条目不存在或已变化。")
            )
            continue
        original = node.text
        missing = _reference_missing_fields(original)
        user_text = (item.suggested_text or "").strip()
        if user_text:
            suggested = user_text
            fixes = ["采用用户提供的改写文本"]
        else:
            suggested, fixes = _normalize_reference_entry(original)
        if suggested == original:
            reason = "缺少可确定性规范化的内容"
            if missing:
                reason = f"{reason}；需人工补齐：{'、'.join(missing)}"
            skipped.append(
                SkippedItemOut(key=item.locator, reason=f"{reason}。", needs_manual=bool(missing))
            )
            continue
        reason_parts = [f"{SKILL_REFERENCE}：{'、'.join(fixes) or '规范化改写'}"]
        if missing:
            reason_parts.append(f"需人工补齐：{'、'.join(missing)}")
        edit_row = store.save_edit(
            task_id=task_id,
            paragraph_node_id=node.id,
            locator=node.locator.uri,
            original=original,
            suggested=suggested,
            reason=_reason("；".join(reason_parts)),
            operation="replace",
        )
        created.append(_edit_out(edit_row))
    session.commit()
    return _propose_out(task_id, created, skipped, store)


# --------------------------------------------------------------------- 学术体检


@router.post(
    "/tasks/{task_id}/skills/academic-check",
    response_model=AcademicCheckOut,
    summary="只读：中英文摘要关键词对齐与口语化/第一人称表述体检",
)
def run_academic_check(task_id: str, request: Request, session: SessionDep) -> AcademicCheckOut:
    store = TaskStore(session)
    store.require_task(task_id)
    report = check_academic_writing(_load_ir(request, session, task_id, None))
    data = report.to_dict()
    alignment = data["keyword_alignment"]
    return AcademicCheckOut(
        task_id=task_id,
        keyword_alignment=KeywordAlignmentOut(**alignment),
        issues=[AcademicIssueOut(**issue) for issue in data["issues"]],
        counts=data["counts"],
        warnings=data["warnings"],
    )


@router.post(
    "/tasks/{task_id}/skills/academic-check/propose",
    response_model=SkillProposeOut,
    summary="为勾选的口语化/第一人称表述生成润色提案（需用户给出改写文本）",
)
def propose_academic_edits(
    task_id: str,
    payload: AcademicProposeIn,
    request: Request,
    session: SessionDep,
) -> SkillProposeOut:
    store = TaskStore(session)
    store.require_task(task_id)
    nodes = _paragraph_nodes(_load_ir(request, session, task_id, None))

    created: list[ProposedEditOut] = []
    skipped: list[SkippedItemOut] = []
    for item in payload.items:
        node = nodes.get(item.locator)
        if node is None or not node.text:
            skipped.append(
                SkippedItemOut(key=item.locator, reason="该段落不存在或已变化，需重新扫描。")
            )
            continue
        original = node.text
        suggested = (item.suggested_text or "").strip()
        if not suggested:
            skipped.append(
                SkippedItemOut(
                    key=f"{item.locator}#{item.matched_text}",
                    reason="未提供改写文本；本技能不做自动润色，需人工补齐改写文本。",
                )
            )
            continue
        if suggested == original:
            skipped.append(
                SkippedItemOut(
                    key=f"{item.locator}#{item.matched_text}",
                    reason="改写文本与原文一致，无需生成提案。",
                )
            )
            continue
        reason = _reason(f"{SKILL_ACADEMIC}：{item.matched_text}")
        if item.note:
            reason = _reason(f"{reason}（补充：{item.note}）")
        edit_row = store.save_edit(
            task_id=task_id,
            paragraph_node_id=node.id,
            locator=node.locator.uri,
            original=original,
            suggested=suggested,
            reason=reason,
            operation="replace",
        )
        created.append(_edit_out(edit_row))
    session.commit()
    return _propose_out(task_id, created, skipped, store)


__all__ = ["router"]
