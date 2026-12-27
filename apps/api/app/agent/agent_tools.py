"""面向对话的工具面（Agent tools）。

与 ``app/tools/registry.py`` 的分工：

- registry 里的工具入参是**完整数据对象**（``ir`` / ``rule_pack`` 各是一大坨 JSON），
  那是给代码调用的契约；
- 这里是给**模型**调用的门面：参数只有"看什么、看多少"，数据由服务端自己装载。
  模型永远拿不到、也不需要 IR JSON。

三条纪律：

1. 工具内部出错不抛异常，而是返回 ``{"error": code, "message": ...}``，
   让模型看见失败原因并自己调整，这是 Agent 循环能收敛的前提；
2. ``access`` 标明权限级别：``read`` 可直接执行，``external`` 会触发对外发送，
   ``write`` 会写任务记录或文件——后两者必须经确认，由编排层拦截，不依赖模型自觉；
3. 只读工具永远不写任何文件，也不写任务记录。
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Any, Literal

from sqlalchemy.orm import Session

from app.agent.suggestion_flow import DEFAULT_MAX_PARAGRAPHS, generate_suggestions
from app.persistence.artifacts import (
    ir_artifact_name,
    load_active_ir,
    load_task_ir,
    make_artifact_lookup,
)
from app.persistence.store import TaskStore
from app.tools.inspect_document import parse_document_file
from document_ir import DocumentIR
from document_ir.guards import unsafe_empty_paragraph_reason
from document_ir.relations import (
    CAPTION_RE,
    CITE_EQ_RE,
    CITE_FIG_RE,
    CITE_TAB_RE,
    REF_ENTRY_RE,
    REF_MARK_RE,
    bare_caption,
    build_relations,
    parse_caption,
)
from model_gateway.errors import ModelGatewayError
from rule_engine import (
    RulePack,
    RuleSource,
    RuleStatus,
    Severity,
    SourceKind,
    analyze_template,
    audit_document,
    get_preset_rule_pack,
)
from rule_engine.audit import heading_numbers, is_plausible_heading
from rule_engine.models import PackStatus

Access = Literal["read", "external", "write"]
AgentToolHandler = Callable[["AgentToolContext", dict[str, Any]], dict[str, Any]]

MAX_LISTED = 40
MAX_HEADING_LIST = 80
MAX_TEXT_PREVIEW = 300
MAX_EDITS_PER_CALL = 20
MAX_NEW_TEXT = 2000
_SEVERITY_ORDER = [item.value for item in Severity]


@dataclass(frozen=True, slots=True)
class AgentToolContext:
    session: Session
    store: TaskStore
    task_id: str
    # 只有 external/write 类工具会用到；只读工具不需要，测试里也可以不传。
    gateway: Any = None
    registry: Any = None
    # 提取模板规则时若模板还没解析，用它现场解析一次（只读原稿、产出派生 IR）。
    artifact_store: Any = None
    # 排版修复需要读写文件：由对话/接口装配上下文时注入。
    storage: Any = None
    max_bytes: int | None = None
    # 应用配置：写工具经 ChangeSetService 应用时据此判定 local/test 直通或审批门禁（M4-B）。
    settings: Any = None

    def ir(self) -> DocumentIR:
        storage = self.artifact_store or self.storage
        if storage is not None:
            return load_active_ir(self.session, self.task_id, storage)
        return load_task_ir(self.session, self.task_id)

    def rule_pack(self) -> RulePack | None:
        row = self.store.current_rule_pack(self.task_id)
        return RulePack.from_dict(row.content) if row is not None else None


@dataclass(frozen=True, slots=True)
class AgentToolSpec:
    name: str
    description: str
    parameters: dict[str, Any]
    access: Access
    handler: AgentToolHandler

    def to_openai(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }


def _object(properties: dict[str, Any], required: tuple[str, ...] = ()) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": properties,
        "required": list(required),
        "additionalProperties": False,
    }


def _clip(text: str | None) -> str:
    value = (text or "").strip()
    return value if len(value) <= MAX_TEXT_PREVIEW else value[:MAX_TEXT_PREVIEW] + "…"


def _error(code: str, message: str, **extra: Any) -> dict[str, Any]:
    return {"error": code, "message": message, **extra}


def _overview(ctx: AgentToolContext, _args: dict[str, Any]) -> dict[str, Any]:
    try:
        ir = ctx.ir()
    except Exception as exc:
        return _error("document_not_ready", str(exc))

    heading_nodes = [node for node in ir.nodes if node.level is not None]
    text_counts: dict[str, int] = {}
    for node in heading_nodes:
        text = (node.text or "").strip()
        if text:
            text_counts[text] = text_counts.get(text, 0) + 1

    headings: list[dict[str, Any]] = []
    structure_issues: list[dict[str, Any]] = []
    for node in heading_nodes:
        text = (node.text or "").strip()
        flags: list[str] = []
        numbered = heading_numbers(text)
        if not text:
            flags.append("empty")
        if numbered is not None:
            numbers, spaced = numbered
            if not spaced:
                flags.append("missing_space")
            if node.level and len(numbers) != int(node.level):
                flags.append("level_mismatch")
        if text and text_counts.get(text, 0) > 1:
            flags.append("duplicate_text")

        entry = {
            "level": node.level,
            "text": _clip(node.text),
            "locator": node.locator.uri,
            "node_id": node.id,
            **({"issues": flags} if flags else {}),
        }
        headings.append(entry)
        if flags:
            structure_issues.append(
                {
                    "locator": node.locator.uri,
                    "level": node.level,
                    "text": _clip(node.text),
                    "issues": flags,
                }
            )

    counts: dict[str, int] = {}
    for node in ir.nodes:
        counts[node.kind.value] = counts.get(node.kind.value, 0) + 1

    return {
        "filename": ir.source.filename,
        "parser": ir.source.parser,
        "media_type": ir.source.media_type,
        "page_count": ir.source.page_count,
        "node_counts": counts,
        "headings": headings[:MAX_HEADING_LIST],
        "heading_total": len(headings),
        "structure_issues": structure_issues[:MAX_LISTED],
        "structure_issue_total": len(structure_issues),
        "section_count": len(ir.sections),
        "warnings": list(ir.warnings)[:5],
    }


def _rule_pack_or_error(ctx: AgentToolContext) -> tuple[RulePack | None, dict[str, Any] | None]:
    pack = ctx.rule_pack()
    if pack is None:
        return None, _error(
            "no_rule_pack",
            "该任务还没有规则包。有学校模板就先调用 extract_rules_from_template；"
            "没有模板且用户接受默认标准格式时调用 use_standard_rules。"
            "规则确认后再调用 confirm_rules，然后才能审计；不要要求用户去别的界面操作。",
        )
    return pack, None


def _findings(ctx: AgentToolContext, args: dict[str, Any]) -> dict[str, Any]:
    pack, problem = _rule_pack_or_error(ctx)
    if problem is not None:
        return problem
    assert pack is not None
    if pack.status.value != "confirmed":
        return _error(
            "rule_pack_not_confirmed",
            f"规则包当前状态是 {pack.status.value}，未确认的规则不能当作学校规定执行。",
        )

    try:
        ir = ctx.ir()
    except Exception as exc:
        return _error("document_not_ready", str(exc))

    report = audit_document(ir, pack)
    floor = str(args.get("severity_floor") or "P3")
    if floor not in _SEVERITY_ORDER:
        floor = "P3"
    allowed = set(_SEVERITY_ORDER[: _SEVERITY_ORDER.index(floor) + 1])
    selected = [item for item in report.findings if item.severity.value in allowed]
    limit = int(args.get("limit") or MAX_LISTED)
    limit = max(1, min(limit, MAX_LISTED))

    return {
        "counts": report.counts,
        "returned": min(len(selected), limit),
        "total_matched": len(selected),
        "findings": [
            {
                "severity": item.severity.value,
                "rule_path": item.rule_path,
                "message": item.message,
                "current": item.current,
                "expected": item.expected,
                "locator": item.locator,
                "fixable": item.fixable,
            }
            for item in selected[:limit]
        ],
    }


def _relations(ctx: AgentToolContext, _args: dict[str, Any]) -> dict[str, Any]:
    try:
        report = build_relations(ctx.ir())
    except Exception as exc:
        return _error("document_not_ready", str(exc))

    return {
        "counts": report.counts,
        "issues": [
            {
                "code": item.code,
                "severity": item.severity,
                "message": item.message,
                "locator": item.locator,
            }
            for item in report.issues[:MAX_LISTED]
        ],
        "issue_total": len(report.issues),
    }


def _rules(ctx: AgentToolContext, args: dict[str, Any]) -> dict[str, Any]:
    pack, problem = _rule_pack_or_error(ctx)
    if problem is not None:
        return problem
    assert pack is not None

    only_confirmed = bool(args.get("only_confirmed", False))
    listed = [
        {
            "path": rule.path,
            "value": rule.value,
            "status": rule.status.value,
            "confidence": rule.source.confidence,
            "source": rule.source.describe(),
        }
        for rule in sorted(pack.rules.values(), key=lambda item: item.path)
        if not only_confirmed or rule.status.value == "confirmed"
    ]
    return {
        "pack_status": pack.status.value,
        "rule_total": len(pack.rules),
        "returned": min(len(listed), MAX_LISTED),
        "rules": listed[:MAX_LISTED],
    }


def _template_ir(
    ctx: AgentToolContext,
) -> tuple[DocumentIR | None, dict[str, Any] | None]:
    """取学校模板的 DocumentIR；模板未解析时现场解析一次并落成派生 Artifact。"""
    artifacts = ctx.store.artifacts(ctx.task_id)
    template = next((item for item in artifacts if item.role == "template" and item.filename), None)
    if template is None:
        return None, _error(
            "no_template_artifact",
            "任务里还没有上传学校模板。没有模板时不要凭空编规则："
            "如果用户接受默认标准格式，改用 use_standard_rules（内置国标基线）；"
            "否则请用户先上传 .docx 模板。",
        )

    ir_name = ir_artifact_name(template.filename or "", template.sha256)
    ir_row = next(
        (item for item in artifacts if item.kind == "document_ir" and item.name == ir_name), None
    )
    if ir_row is not None:
        try:
            return DocumentIR.from_dict(ir_row.content), None
        except Exception as exc:
            return None, _error("invalid_template_ir", f"模板解析结果不可用：{exc}")

    if ctx.artifact_store is None:
        return None, _error(
            "template_not_parsed", "模板尚未解析，且当前上下文无法触发解析；请重新上传模板。"
        )
    try:
        ref = make_artifact_lookup(ctx.session, ctx.artifact_store)(template.id)
        ir = parse_document_file(ref)
    except Exception as exc:
        return None, _error("template_parse_failed", f"模板解析失败：{exc}")

    ctx.store.record_artifact(
        task_id=ctx.task_id,
        step_id="agent",
        kind="document_ir",
        name=ir_name,
        content=ir.to_dict(),
    )
    ctx.session.flush()
    return ir, None


def _extract_rules(ctx: AgentToolContext, _args: dict[str, Any]) -> dict[str, Any]:
    """从模板提取候选规则并保存为草稿规则包（不参与审计）。"""
    ir, problem = _template_ir(ctx)
    if problem is not None:
        return problem
    assert ir is not None

    pack = analyze_template(ir, source_file=ir.source.filename)
    if not pack.rules:
        return _error(
            "no_rules_extracted",
            "模板里没有可提取的页边距/样式/标题规则；请确认上传的是带样式的 .docx 模板。",
        )

    current = ctx.store.current_rule_pack(ctx.task_id)
    version = current.version + 1 if current is not None else 1
    pack = replace(
        pack,
        pack_id=f"rp_{ctx.task_id}",
        version=version,
        status=PackStatus.draft,
        parent_version=current.version if current is not None else None,
    )
    ctx.store.save_rule_pack(
        task_id=ctx.task_id,
        pack=pack,
        status=PackStatus.draft.value,
        version=version,
        parent_version=pack.parent_version,
    )
    task = ctx.store.require_task(ctx.task_id)
    task.rule_pack_id = pack.pack_id
    task.rule_pack_version = version
    ctx.store.touch(task)
    ctx.session.flush()

    return {
        "pack_status": PackStatus.draft.value,
        "version": version,
        "rule_count": len(pack.rules),
        "template": ir.source.filename,
        "rules": [
            {
                "path": rule.path,
                "value": rule.value,
                "status": rule.status.value,
                "confidence": rule.source.confidence,
            }
            for rule in sorted(pack.rules.values(), key=lambda item: item.path)[:MAX_LISTED]
        ],
        "note": (
            "已保存为草稿规则包，暂不参与审计。请用中文把关键条目说给用户，"
            "等用户同意后再调用 confirm_rules；有可疑条目可让用户先修改或拒绝。"
        ),
    }


def _confirm_rules(ctx: AgentToolContext, _args: dict[str, Any]) -> dict[str, Any]:
    """把当前草稿规则包确认为学校要求；确认后才会用于审计。"""
    row = ctx.store.current_rule_pack(ctx.task_id)
    if row is None:
        return _error(
            "no_rule_pack", "还没有规则包；请先调用 extract_rules_from_template 提取候选规则。"
        )

    pack = RulePack.from_dict(row.content)
    if pack.status is PackStatus.confirmed:
        return {
            "pack_status": PackStatus.confirmed.value,
            "version": row.version,
            "rule_count": len(pack.rules),
            "note": "该版本已经是确认状态，无需重复确认。",
        }

    row = ctx.store.confirm_rule_pack(ctx.store.require_task(ctx.task_id))
    ctx.session.flush()
    confirmed = RulePack.from_dict(row.content)
    return {
        "pack_status": PackStatus.confirmed.value,
        "version": row.version,
        "rule_count": len(confirmed.rules),
        "confirmed_rules": sorted(confirmed.rules, key=str)[:MAX_LISTED],
        "note": "规则包已确认，现在可以调用 list_format_findings 做格式审计。",
    }


def _standard_rules(ctx: AgentToolContext, args: dict[str, Any]) -> dict[str, Any]:
    """没有学校模板时，用内置标准格式（GB/T 7713.2 基线）直接生成已确认规则包。

    这些值是代码里的默认值，不是学校规定：来源标为 ``user``（用户在本轮授权卡上
    选择使用标准格式），而不是 ``preset``，以便和"未经核对的预设"区分开。
    """
    name = str(args.get("preset") or "gb_t_7713_2")
    preset = get_preset_rule_pack(name)
    if preset is None:
        return _error(
            "unknown_preset",
            f"没有名为 {name} 的内置标准；可选 gb_t_7713_2 / tsinghua_thesis / buaa_thesis。",
        )

    quote = f"用户选择使用内置标准格式（{preset.school}），非学校规范原文"
    rules = {
        path: replace(
            rule,
            status=RuleStatus.confirmed,
            source=RuleSource(kind=SourceKind.user, quote=quote, confidence=1.0),
        )
        for path, rule in preset.rules.items()
    }

    current = ctx.store.current_rule_pack(ctx.task_id)
    version = current.version + 1 if current is not None else 1
    pack = replace(
        preset,
        pack_id=f"rp_{ctx.task_id}",
        version=version,
        status=PackStatus.confirmed,
        rules=rules,
        parent_version=current.version if current is not None else None,
    )
    ctx.store.save_rule_pack(
        task_id=ctx.task_id,
        pack=pack,
        status=PackStatus.confirmed.value,
        version=version,
        parent_version=pack.parent_version,
    )
    task = ctx.store.require_task(ctx.task_id)
    task.rule_pack_id = pack.pack_id
    task.rule_pack_version = version
    ctx.store.touch(task)
    ctx.session.flush()

    return {
        "pack_status": PackStatus.confirmed.value,
        "version": version,
        "preset": name,
        "school": pack.school,
        "rule_count": len(pack.rules),
        "rules": [
            {"path": rule.path, "value": rule.value}
            for rule in sorted(pack.rules.values(), key=lambda item: item.path)
        ],
        "note": (
            "已启用内置标准格式，现在可以调用 list_format_findings。"
            "务必告诉用户：这是国标基线，不是他们学校的具体规定；"
            "如果学校有模板，上传后重新提取规则会更准确（会生成新版本）。"
        ),
    }


def _propose_edits(ctx: AgentToolContext, args: dict[str, Any]) -> dict[str, Any]:
    """记录逐条修改提案（不改原稿）：界面会在原稿对应段落标红，等用户逐条确认。

    这里不修改原稿，但会写 ``edits`` 表；若任务开启自动应用，编排层会在本轮
    直接把新提案写入派生副本。因此它是 ``access="write"``，执行前必须经过用户授权。
    """
    try:
        ir = ctx.ir()
    except Exception as exc:
        return _error("document_not_ready", str(exc))

    raw = args.get("edits")
    if not isinstance(raw, list) or not raw:
        return _error("invalid_edits", "edits 必须是非空数组，每项含 locator 与 new_text")
    if len(raw) > MAX_EDITS_PER_CALL:
        return _error("too_many_edits", f"一次最多提 {MAX_EDITS_PER_CALL} 条修改")

    paragraphs = {node.locator.uri: node for node in ir.nodes if node.kind.value == "paragraph"}
    created: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []

    for index, item in enumerate(raw):
        if not isinstance(item, dict):
            skipped.append({"index": index, "reason": "not_an_object"})
            continue
        locator = str(item.get("locator") or "").strip()
        action = str(item.get("action") or "replace").strip().lower()
        new_text = str(item.get("new_text") or "").strip()
        reason = str(item.get("reason") or "").strip() or "AI 提出的修改"

        node = paragraphs.get(locator)
        if node is None:
            skipped.append({"index": index, "locator": locator, "reason": "paragraph_not_found"})
            continue
        if action not in {"replace", "delete"}:
            skipped.append({"index": index, "locator": locator, "reason": "invalid_action"})
            continue

        original = node.text or ""
        if action == "replace":
            if not new_text:
                skipped.append({"index": index, "locator": locator, "reason": "empty_new_text"})
                continue
            if len(new_text) > MAX_NEW_TEXT:
                skipped.append({"index": index, "locator": locator, "reason": "new_text_too_long"})
                continue
            if new_text == original:
                skipped.append({"index": index, "locator": locator, "reason": "no_change"})
                continue
        else:
            new_text = ""

        row = ctx.store.save_edit(
            task_id=ctx.task_id,
            paragraph_node_id=node.id,
            locator=locator,
            original=original,
            suggested=new_text,
            reason=reason,
            operation=action,
        )
        created.append(
            {
                "id": row.id,
                "locator": locator,
                "operation": row.operation,
                "status": row.status,
                "original": _clip(original),
                "suggested": _clip(new_text),
                "reason": row.reason,
            }
        )

    ctx.session.flush()
    if not created:
        return _error(
            "no_edits_recorded",
            "没有任何修改被记录：请检查 locator 是否来自 list_paragraphs / get_document_overview。",
            skipped=skipped,
        )

    return {
        "created": len(created),
        "edits": created,
        "skipped": skipped,
        "note": (
            "修改提案已记录，尚未改动任何文件。请用中文逐条说明改哪里、改成什么；"
            "用户会在预览里看到标红并逐条接受/拒绝，之后点「应用」才会写入副本。"
        ),
    }


@dataclass(slots=True)
class _HeadingPlan:
    """标题编号规划项：真实标题，或会被提升为标题的伪标题段落。"""

    node: Any
    level: int
    numbers: list[int] | None
    style_name: str | None = None


@dataclass(slots=True)
class _CaptionItem:
    """统一后的题注：正文段落题注，或图形文本框里的题注。"""

    number: str
    locator: str
    node_id: str
    text: str
    is_textbox: bool = False


_BARE_NUMBER_RE = re.compile(r"^(\d+)[.．](\d+)")


def _fix_structure_issues(ctx: AgentToolContext, _args: dict[str, Any]) -> dict[str, Any]:
    """一次性把标题层的确定性格式问题转成修改提案。

    - 编号与标题文字之间缺空格：补一个空格（纯文本改动，可逆）；
    - 空标题：删除整段（通常是误插的空段落/多余分节符段落）；
    - 「像标题但不是标题样式」的编号段落：补全编号并设为对应标题样式
      （例如 Normal 样式里的 "2.31 Eclipse" → "2.3.1 Eclipse" + 标题3）；
    - 章内标题编号重复、跳号、倒退：按出现顺序重排（见 ``_plan_heading_numbering``）；
    - 重复标题文字只报告，不自动改名（需要用户决定含义）。

    每个段落最多只产出一条文字修改，避免"补空格"和"重排编号"各提一条、
    应用时互相覆盖。只记录提案，不改原稿；会写 edits 表并可能在自动应用开启时
    写入派生副本，因此是 write 类工具，必须经用户授权后才执行。
    """
    try:
        ir = ctx.ir()
    except Exception as exc:
        return _error("document_not_ready", str(exc))

    headings = [node for node in ir.nodes if node.level is not None]
    created: list[dict[str, Any]] = []
    duplicates: list[dict[str, Any]] = []
    needs_review: list[dict[str, Any]] = []

    seen: dict[str, str] = {}
    for node in headings:
        text = (node.text or "").strip()
        if not text:
            unsafe = unsafe_empty_paragraph_reason(node.meta)
            if unsafe is not None:
                needs_review.append(
                    {
                        "locator": node.locator.uri,
                        "text": node.text,
                        "reason": f"空标题不自动删除：{unsafe}，删掉会破坏版式",
                    }
                )
                continue
            row = ctx.store.save_edit(
                task_id=ctx.task_id,
                paragraph_node_id=node.id,
                locator=node.locator.uri,
                original=node.text or "",
                suggested="",
                reason="空标题：删除误插的空段落",
                operation="delete",
            )
            created.append(
                {
                    "id": row.id,
                    "locator": node.locator.uri,
                    "operation": "delete",
                    "reason": row.reason,
                }
            )
            continue

        other = seen.get(text)
        if other is not None:
            duplicates.append(
                {
                    "text": text,
                    "locator": node.locator.uri,
                    "first_locator": other,
                }
            )
        else:
            seen[text] = node.locator.uri

    numbering_edits, numbering_review = _plan_heading_numbering(ctx, ir)
    created.extend(numbering_edits)
    needs_review.extend(numbering_review)

    ctx.session.flush()
    if not created:
        return {
            "created": 0,
            "duplicates": duplicates,
            "needs_review": needs_review,
            "note": "没有可自动修正的标题问题；重复标题需要用户决定命名。",
        }
    return {
        "created": len(created),
        "edits": created,
        "duplicates": duplicates,
        "needs_review": needs_review,
        "note": (
            f"已生成 {len(created)} 条标题修复提案（缺空格补空格、空标题删除、"
            "非标题样式编号段落补全并套用标题样式、章内编号重复/跳号/倒退按出现顺序重排）。"
            "重复标题需要用户确认含义，不要自动改名。"
        ),
    }


def _plan_heading_numbering(
    ctx: AgentToolContext, ir: DocumentIR
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """规划标题编号：补空格、伪标题提升、章内重排，每段只产出一条文字提案。

    伪标题（"有编号、但用普通样式"，如 2.3 节下的 ``2.31 Eclipse``）先按父级
    推算出应有的层级与编号，再和真实标题一起按出现顺序检查：

    - 同级编号重复（2.1、2.1）、跳号（2.1、2.3）、倒退（2.2、2.1）→ 改成上一个同级 +1；
    - 该章第一个同级标题保持原样——论文节选或前置章节缺失时把它改成 1 是错的；
    - 章号（H1）本身不动；层级与编号段数不一致、与上级编号不连续的只报告。
    """
    plans: list[_HeadingPlan] = []
    parent_level = 0
    parent_numbers: list[int] | None = None

    for node in ir.nodes:
        if node.kind.value != "paragraph":
            continue
        text = (node.text or "").strip()
        if node.level is not None:
            if not is_plausible_heading(text):
                # 目录行/长句被误套标题样式：不参与编号规划，也不更新父级上下文。
                continue
            parsed = heading_numbers(text)
            plans.append(
                _HeadingPlan(
                    node=node,
                    level=int(node.level),
                    numbers=parsed[0] if parsed is not None else None,
                )
            )
            parent_level = int(node.level)
            parent_numbers = parsed[0] if parsed is not None else None
            continue
        if parent_level == 0 or not parent_numbers:
            continue
        parsed = heading_numbers(text)
        if parsed is None:
            continue
        numbers, _spaced = parsed
        # 取编号后面的标题文字：去掉编号前缀。
        rest = re.sub(r"^\d+(?:\.\d+)*\s*", "", text).strip()
        if not rest or len(rest) > 30:
            continue
        if rest.endswith(("。", "；", "，", ".", ":", "：", "！", "?")):
            continue

        expected_level = parent_level + 1
        normalized = _normalized_numbers(numbers, parent_numbers, expected_level)
        if normalized is None:
            continue
        style_name = _heading_style_name(ir, expected_level)
        if style_name is None:
            continue
        plans.append(
            _HeadingPlan(
                node=node,
                level=expected_level,
                numbers=normalized,
                style_name=style_name,
            )
        )

    ancestors: dict[int, list[int]] = {}
    last_seq: dict[tuple[int, ...], int] = {}
    needs_review: list[dict[str, Any]] = []

    for plan in plans:
        numbers = plan.numbers
        if numbers is None:
            continue
        label = ".".join(str(item) for item in numbers)
        level = plan.level
        if len(numbers) != level:
            needs_review.append(
                {
                    "locator": plan.node.locator.uri,
                    "text": _clip(plan.node.text),
                    "reason": f"编号 {label} 有 {len(numbers)} 段，但样式是 H{level}，"
                    "层级与编号不一致，需人工确认",
                }
            )
            continue
        if level <= 1:
            ancestors[1] = numbers
            continue

        prefix = numbers[:-1]
        parent = ancestors.get(level - 1)
        if parent is None or parent != prefix:
            parent_label = ".".join(str(item) for item in parent) if parent else "（无上级编号）"
            needs_review.append(
                {
                    "locator": plan.node.locator.uri,
                    "text": _clip(plan.node.text),
                    "reason": f"编号 {label} 与上级标题 {parent_label} 不连续，不自动改",
                }
            )
            ancestors[level] = numbers
            last_seq[tuple(prefix)] = numbers[-1]
            continue

        key = tuple(prefix)
        previous = last_seq.get(key)
        if previous is not None and numbers[-1] != previous + 1:
            numbers = [*prefix, previous + 1]
            plan.numbers = numbers
        last_seq[key] = numbers[-1]
        ancestors[level] = numbers

    edits: list[dict[str, Any]] = []
    for plan in plans:
        node = plan.node
        text = (node.text or "").strip()
        match = re.match(r"^(\d+(?:\.\d+)*)(\s*)(.*)$", text)
        new_text = text
        if plan.numbers is not None and match is not None and match.group(3):
            label = ".".join(str(item) for item in plan.numbers)
            spaces = match.group(2) or " "
            new_text = f"{label}{spaces}{match.group(3)}"

        if new_text != text:
            parsed = heading_numbers(text)
            old_numbers = parsed[0] if parsed is not None else None
            if plan.style_name is not None:
                reason = f"补全编号并提升为 H{plan.level} 标题"
            elif old_numbers is not None and old_numbers != plan.numbers:
                old_label = ".".join(str(item) for item in old_numbers)
                new_label = ".".join(str(item) for item in plan.numbers or [])
                reason = f"标题编号按出现顺序重排：{old_label} → {new_label}"
            else:
                reason = "编号与标题文字之间补空格"
            row = ctx.store.save_edit(
                task_id=ctx.task_id,
                paragraph_node_id=node.id,
                locator=node.locator.uri,
                original=node.text or "",
                suggested=new_text,
                reason=reason,
            )
            edits.append(
                {
                    "id": row.id,
                    "locator": node.locator.uri,
                    "operation": "replace",
                    "original": text,
                    "suggested": new_text,
                    "reason": row.reason,
                }
            )

        if plan.style_name is not None:
            row = ctx.store.save_edit(
                task_id=ctx.task_id,
                paragraph_node_id=node.id,
                locator=node.locator.uri,
                original=node.text or "",
                suggested=plan.style_name,
                reason=f"这一行是标题但用了正文样式，改为 {plan.style_name}",
                operation="set_style",
            )
            edits.append(
                {
                    "id": row.id,
                    "locator": node.locator.uri,
                    "operation": "set_style",
                    "suggested": plan.style_name,
                    "reason": row.reason,
                }
            )
    return edits, needs_review


def _normalized_numbers(
    numbers: list[int], parent_numbers: list[int], expected_level: int
) -> list[int] | None:
    """把编号补成 expected_level 段；无法确定时返回 None。"""
    if len(numbers) == expected_level:
        return numbers
    if len(numbers) == expected_level - 1:
        # "2.31"：父级 2.3 的末位是 3，末段 31 以前缀 3 开头 → 子级编号是 1。
        if len(parent_numbers) < 1 or numbers[:-1] != parent_numbers[:-1]:
            return None
        parent_last = str(parent_numbers[-1])
        last_segment = str(numbers[-1])
        if last_segment.startswith(parent_last) and len(last_segment) > len(parent_last):
            child = last_segment[len(parent_last) :]
            if child.isdigit():
                return [*parent_numbers, int(child)]
    return None


def _heading_style_name(ir: DocumentIR, level: int) -> str | None:
    for candidate in (f"标题{level}", f"Heading {level}"):
        if candidate in ir.styles_detail:
            return candidate
    return None


_CHAPTER_HEADING_RE = re.compile(r"^\s*(?:第\s*)?(\d+)\s*(?:章)?\s*")


def _chapter_numbers(ir: DocumentIR) -> dict[str, int | None]:
    """每个节点所在的章号：由它之前最近的 H1 编号标题决定。

    题注自己的编号（"表 2-5"）不可信——它可能被放在第 3 章里；
    真正的位置只能从文档顺序读出来。识别不了章号（摘要、参考文献）返回 None。
    """
    chapters: dict[str, int | None] = {}
    current: int | None = None
    for node in ir.nodes:
        if node.level == 1:
            match = _CHAPTER_HEADING_RE.match(node.text or "")
            current = int(match.group(1)) if match is not None else None
        chapters[node.id] = current
    return chapters


def _caption_items(ir: DocumentIR, kind: str) -> list[_CaptionItem]:
    """正文段落题注 + 图形文本框题注，按文档顺序排列。

    文本框题注不是正文段落，``build_relations`` 的核心配对看不到；解析器把它们
    登记在 ``node.meta["textbox_captions"]``，这里统一进来，参与同一套按章重排。
    """
    items: list[_CaptionItem] = []
    for index, node in enumerate(ir.nodes):
        if node.kind.value != "paragraph":
            continue
        text = node.text or ""
        if node.meta.get("caption_candidate"):
            parsed = parse_caption(text)
            if parsed is not None and parsed[0] == kind:
                items.append(
                    _CaptionItem(
                        number=parsed[1],
                        locator=node.locator.uri,
                        node_id=node.id,
                        text=text,
                    )
                )
        elif node.level is None:
            bare = bare_caption(ir, index, text)
            if bare is not None and bare[0] == kind:
                items.append(
                    _CaptionItem(
                        number=bare[1],
                        locator=node.locator.uri,
                        node_id=node.id,
                        text=text,
                    )
                )
        for box_text in node.meta.get("textbox_captions") or []:
            box_parsed = parse_caption(box_text)
            if box_parsed is None or box_parsed[0] != kind:
                continue
            items.append(
                _CaptionItem(
                    number=box_parsed[1],
                    locator=node.locator.uri,
                    node_id=node.id,
                    text=box_text,
                    is_textbox=True,
                )
            )
    return items


def _stage_pending_edit(
    pending: dict[str, dict[str, Any]],
    node: Any,
    *,
    suggested: str,
    reason: str,
    original: str | None = None,
    operation: str = "replace",
) -> dict[str, Any]:
    entry = pending.get(node.id)
    if entry is None:
        base_text = (node.text or "") if original is None else original
        entry = {
            "node": node,
            "original": base_text,
            "suggested": base_text,
            "reasons": [],
            "operation": operation,
        }
        pending[node.id] = entry
    if suggested != entry["suggested"]:
        entry["suggested"] = suggested
        if reason and reason not in entry["reasons"]:
            entry["reasons"].append(reason)
    elif reason and reason not in entry["reasons"]:
        entry["reasons"].append(reason)
    return entry


def _fix_numbering_issues(ctx: AgentToolContext, _args: dict[str, Any]) -> dict[str, Any]:
    """按**所在章**重排图/表/公式题注编号，并同步更新能唯一确定的正文引用。

    - 题注章号与实际章不符（第 3 章里的「表 2-5 需求」）：按所在章重排为 3-1；
    - 同一章内图 5-2 出现三次、缺 5-3：按出现顺序重排为 5-2、5-3、5-4…
    - 公式「式（2-3）」同理按章重排，并同步正文里的「式（2-3）」引用。
    - 同一旧编号在正文被引用且对应多个题注时，引用无法唯一映射 → 不自动改，列入待人工确认。
    - 编号未变化的题注不产生提案；未引用、悬空引用只报告，改内容需要用户决定。
    """
    try:
        ir = ctx.ir()
    except Exception as exc:
        return _error("document_not_ready", str(exc))

    report = build_relations(ir)
    chapters = _chapter_numbers(ir)
    created: list[dict[str, Any]] = []
    pending: dict[str, dict[str, Any]] = {}
    needs_review: list[dict[str, Any]] = []
    updated_refs = 0

    for kind, pattern, prefix in (
        ("figure", CITE_FIG_RE, "图"),
        ("table", CITE_TAB_RE, "表"),
        ("equation", CITE_EQ_RE, "式"),
    ):
        captions = _caption_items(ir, kind)
        if not captions:
            continue

        groups: dict[int, list[Any]] = {}
        global_captions = 0
        for caption in captions:
            match = re.match(r"^(\d+)-(\d+)$", caption.number)
            if match is None:
                if caption.number.isdigit():
                    global_captions += 1
                else:
                    needs_review.append(
                        {"locator": caption.locator, "reason": "题注编号格式无法解析"}
                    )
                continue
            own_chapter = int(match.group(1))
            actual = chapters.get(caption.node_id)
            groups.setdefault(actual if actual is not None else own_chapter, []).append(caption)
        if global_captions:
            needs_review.append(
                {
                    "reason": f"{kind} 有 {global_captions} 条全域编号（如 图1/表1），"
                    "未按章重排，需人工确认是否改成按章编号",
                }
            )

        counts: dict[str, int] = {}
        for caption in captions:
            counts[caption.number] = counts.get(caption.number, 0) + 1

        mapping: dict[str, str | None] = {}
        for chapter, items in groups.items():
            wrong_chapter = any(int(item.number.split("-")[0]) != chapter for item in items)
            if len(items) == 1 and not wrong_chapter:
                # 单条且章号正确：可能是章内唯一题注，也可能还有未编号的对象；不擅自重排。
                seq = int(items[0].number.split("-")[1])
                if seq != 1:
                    needs_review.append(
                        {
                            "locator": items[0].locator,
                            "reason": f"{kind} {items[0].number} 是该章唯一编号题注，"
                            "编号起点需人工确认",
                        }
                    )
                continue

            targets = [(caption, f"{chapter}-{index}") for index, caption in enumerate(items, 1)]
            if not any(new != caption.number for caption, new in targets):
                continue

            for caption, new in targets:
                mapping[caption.number] = new if counts[caption.number] == 1 else None
                if counts[caption.number] > 1:
                    needs_review.append(
                        {
                            "locator": caption.locator,
                            "reason": f"编号 {caption.number} 重复，正文引用无法唯一映射",
                        }
                    )

            for caption, new in targets:
                if new == caption.number:
                    continue
                node = ir.by_id(caption.node_id)
                if node is None:
                    continue
                original = caption.text
                match = CAPTION_RE.match(original)
                if match is not None:
                    separator = original[match.end(2) : match.start(3)]
                    new_text = (
                        original[: match.start(2)]
                        + new.split("-")[0]
                        + separator
                        + new.split("-")[1]
                        + original[match.end(3) :]
                    )
                else:
                    bare_match = None if caption.is_textbox else _BARE_NUMBER_RE.match(original)
                    if bare_match is None:
                        continue
                    separator = original[bare_match.end(1) : bare_match.start(2)]
                    new_text = (
                        original[: bare_match.start(1)]
                        + new.split("-")[0]
                        + separator
                        + new.split("-")[1]
                        + original[bare_match.end(2) :]
                    )
                if int(caption.number.split("-")[0]) != chapter:
                    reason = f"{kind} 题注章号与所在章不符：{caption.number} → {new}"
                else:
                    reason = f"{kind} 编号按章顺序重排：{caption.number} → {new}"
                if caption.is_textbox:
                    reason += "（图形文本框）"
                operation = "rewrite_textbox" if caption.is_textbox else "replace"
                _stage_pending_edit(
                    pending,
                    node,
                    suggested=new_text,
                    reason=reason,
                    original=original,
                    operation=operation,
                )

        if not mapping:
            continue
        for node in ir.nodes:
            if node.kind.value != "paragraph" or node.meta.get("caption_candidate"):
                continue
            text = pending[node.id]["suggested"] if node.id in pending else (node.text or "")
            if prefix not in text:
                continue
            new_text = _rewrite_references(text, pattern, mapping)
            if not new_text or new_text == text:
                continue
            _stage_pending_edit(
                pending,
                node,
                suggested=new_text,
                reason=f"正文引用同步更新为新的{prefix}编号",
            )
            updated_refs += 1

    ref_updated, ref_review = _fix_reference_entries(ctx, ir, pending)
    updated_refs += ref_updated
    needs_review.extend(ref_review)

    for entry in pending.values():
        suggested = entry["suggested"]
        original = entry["original"]
        if suggested == original:
            continue
        node = entry["node"]
        reason = "；".join(entry["reasons"]) or "编号修复"
        operation = entry["operation"]
        row = ctx.store.save_edit(
            task_id=ctx.task_id,
            paragraph_node_id=node.id,
            locator=node.locator.uri,
            original=original,
            suggested=suggested,
            reason=reason,
            operation=operation,
        )
        created.append(
            {
                "id": row.id,
                "locator": node.locator.uri,
                "operation": operation,
                "original": original,
                "suggested": suggested,
                "reason": row.reason,
            }
        )
    ctx.session.flush()
    for issue in report.issues:
        if issue.code == "references_not_numbered":
            needs_review.append({"locator": issue.locator, "reason": issue.message})
    dangling = [
        issue.to_dict()
        for issue in report.issues
        if issue.code in {"dangling_reference_marker", "caption_without_object"}
    ]
    return {
        "created": len(created),
        "edits": created,
        "needs_review": needs_review[:MAX_LISTED],
        "dangling": dangling[:MAX_LISTED],
        "note": (
            f"已生成 {len(created)} 条编号修复提案，其中正文引用/标记更新 {updated_refs} 处；"
            "图/表/公式题注按章重排；参考文献按正文首次引用顺序重排（没有引用标记时按列表顺序连续编号）。"
            "重复编号导致引用无法唯一映射的、悬空引用与未引用对象只报告，不自动改。"
        ),
    }


def _fix_reference_entries(
    ctx: AgentToolContext, ir: DocumentIR, pending: dict[str, dict[str, Any]]
) -> tuple[int, list[dict[str, Any]]]:
    """按正文首次引用顺序重排参考文献，编号压成 [1]…[N]，同步正文标记。

    - 正文有 [n] 引用：先被引用的条目排到前面，未被引用的条目保持原相对顺序；
    - 正文没有引用标记：退化为按列表顺序连续编号（补充断号、压掉重复）；
    - 旧编号重复导致引用无法唯一对应时不重排条目内容，只报告。
    """
    entries: list[tuple[Any, int, re.Match[str]]] = []
    for node in ir.nodes:
        if node.kind.value != "paragraph":
            continue
        match = REF_ENTRY_RE.match(node.text or "")
        if match is not None:
            entries.append((node, int(match.group(1)), match))
    if not entries:
        return 0, []

    entry_ids = {node.id for node, _old, _match in entries}
    entry_numbers = [old for _node, old, _match in entries]
    duplicates = {number for number in entry_numbers if entry_numbers.count(number) > 1}

    needs_review: list[dict[str, Any]] = []
    if duplicates:
        labels = "、".join(str(item) for item in sorted(duplicates))
        needs_review.append(
            {
                "reason": f"参考文献编号重复（{labels}），正文标记无法唯一对应，未重排条目顺序",
            }
        )

    # 正文首次引用顺序：只认能对上条目的单编号标记；[1-3] 与代码里的 msgs[0] 不参与。
    first_cited: dict[int, int] = {}
    for node in ir.nodes:
        if node.kind.value != "paragraph" or node.id in entry_ids:
            continue
        for match in REF_MARK_RE.finditer(node.text or ""):
            raw = match.group(0)
            if any(separator in raw for separator in ("-", "–", ",", "，")):
                continue
            number = int(match.group(1))
            if number in entry_numbers and number not in first_cited:
                first_cited[number] = len(first_cited)

    if first_cited and not duplicates:
        ordered = [
            entry
            for _index, entry in sorted(
                enumerate(entries),
                key=lambda pair: (
                    (0, first_cited[pair[1][1]]) if pair[1][1] in first_cited else (1, pair[0])
                ),
            )
        ]
    else:
        ordered = list(entries)

    for position, (node, old, _match) in enumerate(entries, 1):
        source_node, source_old, source_match = ordered[position - 1]
        text = pending[node.id]["suggested"] if node.id in pending else (node.text or "")
        source_text = source_node.text or ""
        new_text = (
            source_text[: source_match.start(1)]
            + str(position)
            + source_text[source_match.end(1) :]
        )
        if new_text == text:
            continue
        reason = (
            f"参考文献编号按顺序重排：{old} → {position}"
            if source_old == old
            else f"参考文献按正文首次引用顺序重排：{source_old} → {position}"
        )
        _stage_pending_edit(
            pending,
            node,
            suggested=new_text,
            reason=reason,
            original=node.text or "",
        )

    mapping: dict[int, int | None] = {
        old: (None if duplicates else position)
        for position, (_node, old, _match) in enumerate(ordered, 1)
    }
    updated = 0
    for node in ir.nodes:
        if node.kind.value != "paragraph" or node.id in entry_ids:
            continue
        text = pending[node.id]["suggested"] if node.id in pending else (node.text or "")
        if "[" not in text and "［" not in text:
            continue
        new_text = _rewrite_reference_markers(text, mapping)
        if new_text == text:
            continue
        _stage_pending_edit(pending, node, suggested=new_text, reason="正文参考文献标记同步更新")
        updated += 1
    return updated, needs_review


def _rewrite_reference_markers(text: str, mapping: dict[int, int | None]) -> str:
    def replace(match: re.Match[str]) -> str:
        raw = match.group(0)
        if any(sep in raw for sep in ("-", "–", ",", "，")):
            return raw  # 多编号标记暂不重排，避免猜错范围
        old = int(match.group(1))
        new = mapping.get(old)
        if new is None:
            return raw
        return raw.replace(str(old), str(new), 1)

    return REF_MARK_RE.sub(replace, text)


def _rewrite_references(text: str, pattern: re.Pattern[str], mapping: dict[str, str | None]) -> str:
    def replace(match: re.Match[str]) -> str:
        old = f"{int(match.group(1))}-{int(match.group(2))}"
        new = mapping.get(old)
        if new is None:
            return match.group(0)
        separator = match.group(0)[match.end(1) - match.start(0) : match.start(2) - match.start(0)]
        new_chapter, new_seq = new.split("-")
        return (
            match.group(0)[: match.start(1) - match.start(0)]
            + new_chapter
            + separator
            + new_seq
            + match.group(0)[match.end(2) - match.start(0) :]
        )

    return pattern.sub(replace, text)


def _paragraphs(ctx: AgentToolContext, args: dict[str, Any]) -> dict[str, Any]:
    try:
        ir = ctx.ir()
    except Exception as exc:
        return _error("document_not_ready", str(exc))

    # 包含空段落：它们的 locator（如空标题）与 p[i] 序号一一对应，
    # 只有带上才能让 from_locator 精确定位、也才能按 p[i] 翻页。
    paragraphs = [node for node in ir.nodes if node.kind.value == "paragraph"]
    offset = max(0, int(args.get("offset") or 0))
    from_locator = str(args.get("from_locator") or "").strip()
    if from_locator:
        found = next(
            (
                position
                for position, node in enumerate(paragraphs)
                if node.locator.uri == from_locator
            ),
            None,
        )
        if found is None:
            return _error(
                "paragraph_not_found",
                f"没有找到 {from_locator}；请确认 locator 来自 list_paragraphs 或审计结果。",
            )
        offset = found
    limit = int(args.get("limit") or 10)
    limit = max(1, min(limit, MAX_LISTED))
    selected = paragraphs[offset : offset + limit]
    return {
        "total": len(paragraphs),
        "offset": offset,
        "returned": len(selected),
        "paragraphs": [
            {
                "index": offset + position,
                "node_id": node.id,
                "locator": node.locator.uri,
                "text": _clip(node.text),
                "kind": "heading" if node.level else "paragraph",
                "style": node.style,
                "level": node.level,
            }
            for position, node in enumerate(selected)
        ],
    }


def _propose_rewrites(ctx: AgentToolContext, args: dict[str, Any]) -> dict[str, Any]:
    """生成润色建议。会真实调用外部模型，因此 access=external。

    编排层在未获授权时**不会执行到这里**；能走到这里就说明人已经批准了本次发送。
    参数里刻意没有"发给谁""是否授权"——模型无权决定这些。
    """
    if ctx.gateway is None or ctx.registry is None:
        return _error("model_unavailable", "本轮没有可用的模型网关，无法生成润色建议")

    try:
        ir = ctx.ir()
    except Exception as exc:
        return _error("document_not_ready", str(exc))

    limit = int(args.get("max_paragraphs") or DEFAULT_MAX_PARAGRAPHS)
    limit = max(1, min(limit, DEFAULT_MAX_PARAGRAPHS * 2))

    try:
        batch = generate_suggestions(
            gateway=ctx.gateway,
            registry=ctx.registry,
            store=ctx.store,
            task_id=ctx.task_id,
            ir=ir,
            max_paragraphs=limit,
        )
    except ModelGatewayError as exc:
        return _error("model_failed", exc.message)

    return {
        "generated": len(batch.saved),
        "pending": batch.pending,
        "sending_scope": {
            "destination": batch.scope.destination,
            "external": batch.scope.external,
            "paragraph_count": len(batch.slices),
            "prompt_chars": batch.scope.prompt_chars,
        },
        "suggestions": [
            {
                "id": row.id,
                "paragraph_node_id": row.paragraph_node_id,
                "original": _clip(row.original),
                "suggested": _clip(row.suggested),
                "reason": row.reason,
                "risk": row.risk,
                "status": row.status,
            }
            for row in batch.saved[:MAX_LISTED]
        ],
        "note": "建议已落库但仍需用户逐条接受；本工具不改动原稿。",
    }


def build_agent_tools() -> tuple[AgentToolSpec, ...]:
    return (
        AgentToolSpec(
            name="get_document_overview",
            description=(
                "读取论文结构概览：节点数量、标题层级、页数、解析告警。"
                "在回答任何关于“这篇论文有什么内容/结构”的问题之前先调用它。"
            ),
            parameters=_object({}),
            access="read",
            handler=_overview,
        ),
        AgentToolSpec(
            name="list_format_findings",
            description=(
                "按已确认的规则包审计论文格式，返回可定位的问题清单。"
                "若规则包尚未确认会明确返回 rule_pack_not_confirmed。"
            ),
            parameters=_object(
                {
                    "severity_floor": {
                        "type": "string",
                        "enum": _SEVERITY_ORDER,
                        "description": "只返回不低于该等级的问题，默认 P3（全部）",
                    },
                    "limit": {
                        "type": "integer",
                        "description": "最多返回多少条，默认 40",
                    },
                }
            ),
            access="read",
            handler=_findings,
        ),
        AgentToolSpec(
            name="list_relation_issues",
            description="检查图表、公式、引用的编号与引用关系，返回编号重复、跳号、悬空引用等问题。",
            parameters=_object({}),
            access="read",
            handler=_relations,
        ),
        AgentToolSpec(
            name="list_rules",
            description="列出当前规则包的规则条目：路径、取值、状态、置信度与来源描述。",
            parameters=_object(
                {
                    "only_confirmed": {
                        "type": "boolean",
                        "description": "只列出已确认的规则，默认 false",
                    }
                }
            ),
            access="read",
            handler=_rules,
        ),
        AgentToolSpec(
            name="extract_rules_from_template",
            description=(
                "从任务里已上传的学校模板（role=template）提取候选格式规则，保存为草稿规则包。"
                "草稿不参与审计；工具会请求用户授权后才执行。"
                "当 list_format_findings / list_rules 返回 no_rule_pack 时，先调用本工具。"
            ),
            parameters=_object({}),
            access="write",
            handler=_extract_rules,
        ),
        AgentToolSpec(
            name="confirm_rules",
            description=(
                "把当前草稿规则包确认为学校要求，确认后才会参与格式审计。"
                "必须在用户明确同意后调用；工具会弹出授权卡，由用户批准。"
            ),
            parameters=_object({}),
            access="write",
            handler=_confirm_rules,
        ),
        AgentToolSpec(
            name="use_standard_rules",
            description=(
                "没有上传学校模板时，用内置标准格式（默认 GB/T 7713.2 基线：A4、"
                "上下 30/25mm、左右 30/25mm、正文宋体 12pt）直接启用一套已确认规则。"
                "仅在用户接受默认标准格式时调用；工具会请求用户授权。"
            ),
            parameters=_object(
                {
                    "preset": {
                        "type": "string",
                        "enum": ["gb_t_7713_2", "tsinghua_thesis", "buaa_thesis"],
                        "description": "内置标准名，默认 gb_t_7713_2（国标基线）",
                    }
                }
            ),
            access="write",
            handler=_standard_rules,
        ),
        AgentToolSpec(
            name="propose_edits",
            description=(
                "提出逐条修改：按 locator 替换段落文字或删除整段（如误插的空标题）。"
                "会写修改提案记录，不改原稿；调用前会弹出授权卡，批准后才记录。"
                "若任务开启自动应用，批准后会把提案直接写入派生副本；"
                "否则界面把对应段落标红，用户逐条确认后再写入副本。"
                "locator 必须来自 get_document_overview / list_paragraphs 的真实结果。"
            ),
            parameters=_object(
                {
                    "edits": {
                        "type": "array",
                        "maxItems": MAX_EDITS_PER_CALL,
                        "items": {
                            "type": "object",
                            "properties": {
                                "locator": {
                                    "type": "string",
                                    "description": "段落定位符，如 docx:body/p[402]",
                                },
                                "action": {
                                    "type": "string",
                                    "enum": ["replace", "delete"],
                                    "description": "replace=替换文字（默认）；delete=删除整个段落",
                                },
                                "new_text": {
                                    "type": "string",
                                    "description": "替换后的完整段落文字（action=delete 时忽略）",
                                },
                                "reason": {
                                    "type": "string",
                                    "description": "为什么这样改，会显示在确认卡上",
                                },
                            },
                            "required": ["locator"],
                            "additionalProperties": False,
                        },
                    }
                },
                ("edits",),
            ),
            access="write",
            handler=_propose_edits,
        ),
        AgentToolSpec(
            name="fix_structure_issues",
            description=(
                "一次性修掉标题层格式问题：编号与文字缺空格自动补空格、空标题整段删除、"
                "正文样式里的编号段落（如 2.31 Eclipse）补全编号并套用标题样式、"
                "章内标题编号重复/跳号/倒退按出现顺序重排；重复标题只报告不改名。"
                "批准后记录修改提案；开启自动应用时直接写入派生副本，原稿不变。"
                "调用前会弹出授权卡。用户说「把格式问题全部改掉」时优先调用它。"
            ),
            parameters=_object({}),
            access="write",
            handler=_fix_structure_issues,
        ),
        AgentToolSpec(
            name="fix_numbering_issues",
            description=(
                "检查并修复编号：图/表/公式题注按**所在章**重排（题注章号与所在章不符，"
                "例如第 3 章里的「表 2-5」，会改成 3-1 并把同章后续编号顺移），同步正文引用；"
                "参考文献按正文首次引用顺序重排、编号压成 [1]…[N] 并同步正文 [n] 标记"
                "（正文没有标记时按列表顺序连续编号）。"
                "重复编号导致歧义、悬空引用、未引用对象只报告不改。"
                "批准后记录修改提案；开启自动应用时直接写入派生副本，原稿不变。"
                "调用前会弹出授权卡。用户要求修图表/公式编号或参考文献顺序时调用它。"
            ),
            parameters=_object({}),
            access="write",
            handler=_fix_numbering_issues,
        ),
        AgentToolSpec(
            name="fix_typography_issues",
            description=(
                "按已确认的学校规则包自动修排版：页边距、正文字号/中文字体/固定行距、"
                "H1–H3 字号与中文字体。会写派生副本（排版修复叠在编号/结构修复之上），"
                "因此调用前会弹出授权卡；原稿不变。用户要求修字体、行距、页边距或标题字号时调用。"
                "返回的 ops 是实际改过的类别，ops 里没有的类别不要说已修。"
            ),
            parameters=_object({}),
            access="write",
            handler=_fix_typography_issues,
        ),
        AgentToolSpec(
            name="list_paragraphs",
            description=(
                "按原稿顺序分页读取正文段落，用于定位与引用具体文字。"
                "审计或关系结果里的 locator 可直接用 from_locator 读出该段及其上下文。"
            ),
            parameters=_object(
                {
                    "limit": {"type": "integer", "description": "最多返回多少段，默认 10"},
                    "offset": {
                        "type": "integer",
                        "description": "从第几段开始（0 起，跳过空段落），用于翻页",
                    },
                    "from_locator": {
                        "type": "string",
                        "description": "从该 locator 所在段落开始读，优先于 offset",
                    },
                }
            ),
            access="read",
            handler=_paragraphs,
        ),
        AgentToolSpec(
            name="propose_rewrites",
            description=(
                "为正文段落生成学术表达润色建议。"
                "该工具会把选中段落发送到外部模型，因此必须先获得用户授权；"
                "生成的只是建议，不会修改原稿，需要用户逐条接受。"
            ),
            parameters=_object(
                {
                    "max_paragraphs": {
                        "type": "integer",
                        "description": "最多处理多少段，默认 5，上限 10",
                    }
                }
            ),
            access="external",
            handler=_propose_rewrites,
        ),
    )


def run_structure_fixes(context: AgentToolContext) -> dict[str, Any]:
    """确定性修复：标题缺空格/空标题/伪标题/编号重排。工具与批量接口共用同一实现。"""
    return _fix_structure_issues(context, {})


def run_numbering_fixes(context: AgentToolContext) -> dict[str, Any]:
    """确定性修复：图/表/公式题注按所在章重排 + 参考文献顺序。工具与批量接口共用。"""
    return _fix_numbering_issues(context, {})


def _fix_typography_issues(context: AgentToolContext, _args: dict[str, Any]) -> dict[str, Any]:
    """按已确认规则包修排版：页边距、字号/字体、固定行距、各级标题。

    M4-B 收口：不再直接 ``fix_typography(apply=True)`` 写文件，而是统一走
    ``ChangeSetService``（生成 layout 草稿 → 勾选 → 确认 → 应用）。local/test 按规则
    直通应用并落 changesets 记录；非 local/test 触发 changeset_review 门禁，返回待确认信息。
    """
    if context.storage is None:
        return _error("storage_unavailable", "当前上下文没有文件存储，无法修排版")
    from app.domain.errors import ConflictError
    from app.services.changesets import ChangeSetService

    service = ChangeSetService(
        context.session,
        storage=context.storage,
        settings=context.settings,
        store=context.store,
    )
    try:
        row = service.create_layout_draft(
            context.task_id, source="agent_typography", title="排版修复（对话）"
        )
    except ConflictError as exc:
        if exc.code == "nothing_to_fix":
            return {
                "created": 0,
                "applied": 0,
                "edits": [],
                "skipped": [],
                "note": "没有可自动修复的排版问题（或当前规则包未覆盖这些项）。",
            }
        return _error(exc.code, exc.message)
    except Exception as exc:  # 规则包/原稿状态问题都转成可读错误，不让循环崩掉
        return _error("typography_failed", f"{type(exc).__name__}: {exc}")

    items = service.items(row.id)
    item_ids = [item.id for item in items]
    service.decide_items(row.id, selected_item_ids=item_ids)
    skipped = list((row.source_refs or {}).get("skipped") or [])[:MAX_LISTED]
    try:
        result = service.apply(row.id)
    except ConflictError as exc:
        if exc.code == "changeset_review_required":
            # 非 local/test：生成审批确认单，返回待确认信息（不直通应用）。
            confirmation = service.confirm(row.id)
            return {
                "created": len(item_ids),
                "applied": 0,
                "ops": {},
                "edits": [],
                "skipped": skipped,
                "artifact": None,
                "changeset_id": row.id,
                "confirmation_id": confirmation.id,
                "note": (
                    f"已生成排版修复变更集（{len(item_ids)} 项），需在审批卡确认后应用；原稿未变。"
                ),
            }
        return _error(exc.code, exc.message)

    ops: dict[str, int] = {}
    for change in result.changes:
        name = str(change.get("op") or change.get("kind") or "change")
        ops[name] = ops.get(name, 0) + 1
    detail = "，".join(f"{name} {count} 项" for name, count in ops.items()) or "无"
    applied = len(result.applied_item_ids)
    return {
        "created": len(item_ids),
        "applied": applied,
        "ops": ops,
        "edits": result.changes[:MAX_LISTED],
        "skipped": skipped,
        "artifact": {"id": result.artifact.id, "name": result.artifact.name},
        "changeset_id": row.id,
        "note": f"已按规则包修排版 {applied} 项（{detail}），写入派生副本；原稿未变。",
    }


def build_agent_tool_map() -> dict[str, AgentToolSpec]:
    return {spec.name: spec for spec in build_agent_tools()}


__all__ = [
    "Access",
    "AgentToolContext",
    "AgentToolSpec",
    "build_agent_tool_map",
    "build_agent_tools",
    "run_numbering_fixes",
    "run_structure_fixes",
]
