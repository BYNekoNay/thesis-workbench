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
   ``write`` 会改文件——后两者必须经确认，由编排层拦截，不依赖模型自觉；
3. 只读工具永远不写任何文件。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal

from sqlalchemy.orm import Session

from app.agent.suggestion_flow import DEFAULT_MAX_PARAGRAPHS, generate_suggestions
from app.persistence.artifacts import load_task_ir
from app.persistence.store import TaskStore
from document_ir import DocumentIR
from document_ir.relations import build_relations
from model_gateway.errors import ModelGatewayError
from rule_engine import RulePack, Severity, audit_document

Access = Literal["read", "external", "write"]
AgentToolHandler = Callable[["AgentToolContext", dict[str, Any]], dict[str, Any]]

MAX_LISTED = 40
MAX_TEXT_PREVIEW = 300
_SEVERITY_ORDER = [item.value for item in Severity]


@dataclass(frozen=True, slots=True)
class AgentToolContext:
    session: Session
    store: TaskStore
    task_id: str
    # 只有 external/write 类工具会用到；只读工具不需要，测试里也可以不传。
    gateway: Any = None
    registry: Any = None

    def ir(self) -> DocumentIR:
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

    headings = [
        {"level": node.level, "text": _clip(node.text)}
        for node in ir.nodes
        if node.level is not None
    ]
    counts: dict[str, int] = {}
    for node in ir.nodes:
        counts[node.kind.value] = counts.get(node.kind.value, 0) + 1

    return {
        "filename": ir.source.filename,
        "parser": ir.source.parser,
        "media_type": ir.source.media_type,
        "page_count": ir.source.page_count,
        "node_counts": counts,
        "headings": headings[:MAX_LISTED],
        "heading_total": len(headings),
        "section_count": len(ir.sections),
        "warnings": list(ir.warnings)[:5],
    }


def _rule_pack_or_error(ctx: AgentToolContext) -> tuple[RulePack | None, dict[str, Any] | None]:
    pack = ctx.rule_pack()
    if pack is None:
        return None, _error(
            "no_rule_pack",
            "该任务还没有规则包。需要先用模板提取规则，并经过用户确认后才能审计。",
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


def _paragraphs(ctx: AgentToolContext, args: dict[str, Any]) -> dict[str, Any]:
    try:
        ir = ctx.ir()
    except Exception as exc:
        return _error("document_not_ready", str(exc))

    paragraphs = [node for node in ir.nodes if node.kind.value == "paragraph" and node.text]
    limit = int(args.get("limit") or 10)
    limit = max(1, min(limit, MAX_LISTED))
    return {
        "total": len(paragraphs),
        "returned": min(len(paragraphs), limit),
        "paragraphs": [
            {
                "index": index,
                "node_id": node.id,
                "locator": node.locator.uri,
                "text": _clip(node.text),
                "style": node.style,
                "level": node.level,
            }
            for index, node in enumerate(paragraphs[:limit])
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
            name="list_paragraphs",
            description="按原稿顺序读取正文段落，用于定位与引用具体文字。",
            parameters=_object(
                {"limit": {"type": "integer", "description": "最多返回多少段，默认 10"}}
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


def build_agent_tool_map() -> dict[str, AgentToolSpec]:
    return {spec.name: spec for spec in build_agent_tools()}


__all__ = [
    "Access",
    "AgentToolContext",
    "AgentToolSpec",
    "build_agent_tool_map",
    "build_agent_tools",
]
