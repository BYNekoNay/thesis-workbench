"""对话式 Agent 循环。

与 ``runtime.py`` 的分工：

- ``runtime`` 按 ``StepSpec`` 顺序跑确定性流水线，控制流由代码决定；
- 这里把控制流交给模型：它自己决定调哪些工具、调几次，直到给出回答。

但**底线不在模型手里**：

- 每轮/每次工具调用都有硬上限，触到就停，不靠模型自觉收敛；
- 工具按 ``access`` 分级，非 ``read`` 的工具一律不执行，改为返回待确认事项，
  由上层建确认单——模型没有"自己批准自己"的路径；
- 工具结果先截断再回灌，避免一次大 JSON 把上下文撑爆。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from app.agent.agent_tools import AgentToolContext, AgentToolSpec
from model_gateway.errors import BudgetExceeded, ModelGatewayError
from model_gateway.prompt_guard import (
    UNTRUSTED_DATA_SYSTEM_NOTICE,
    wrap_untrusted_thesis_text,
)
from model_gateway.types import Message, ModelRequest, ModelResponse, ToolCall

DEFAULT_MAX_ROUNDS = 10
DEFAULT_MAX_TOOL_CALLS = 16
MAX_TOOL_RESULT_CHARS = 8000

SYSTEM_PROMPT = """你是论文格式规范的助手，服务于一个"先审计、再确认、只改副本"的工作台。

工作原则：
1. 任何关于这篇论文的事实（结构、段落、问题清单、规则取值）都必须通过调用工具获得，
   不要凭印象回答。工具返回什么就说什么。
2. 工具报错时，如实告诉用户缺什么（例如规则包还没确认），不要绕过它编一个结论。
   先看错误 message 调整参数；同一参数连续失败两次就换方法或停下来问用户，不要重复调用。
3. 你不直接修改论文，也不替用户做决定。需要写任务记录/文件或把正文发给外部模型时，
   **直接调用对应工具即可**——系统会自动暂停并弹出确认卡请用户授权，
   不需要先用文字征求同意，也不要谎称"已经改好了"。
4. 不要承诺"保证通过学校审核"这类无法保证的结果；不确定就说不确定。
5. 回答用简体中文，先给结论，再给依据（问题条目要带等级和位置）。
6. 需要格式审计但工具返回 no_rule_pack / rule_pack_not_confirmed 时，你的路径是：
   - 有学校模板：先调用 extract_rules_from_template，等用户在授权卡上批准、
     工具返回候选规则后，用中文把关键条目讲给用户；用户同意后再调用 confirm_rules。
   - 没有模板：调用 use_standard_rules 启用内置标准格式（默认国标基线），
     同样由授权卡确认；并明确告诉用户这是通用标准、不是他们学校的具体规定。
   之后才调用 list_format_findings。**不要说"我没有提取规则的工具"，
   也不要让用户去别的界面手动操作；用户说"没有格式就按标准来"时直接用标准规则。
7. 用户要求修改论文时，按这个顺序做，不要声明"我改不了"：
   a. 先调用 get_document_overview，直接看 structure_issues（每条都带 locator），
      不要用 list_paragraphs 从头翻页扫描全文；
   b. 需要上下文时用 list_paragraphs(from_locator="docx:body/p[N]", limit=5)，
      一次只读目标段落附近；补空格/改编号这类只依赖标题文本的修改，
      直接用 overview 里的 text 生成 new_text，不必再读上下文；
   c. 然后调用 propose_edits，每条给 locator / new_text / reason；
      new_text 必须是替换后的**完整段落文字**；
   d. 空标题、重复标题这类需要人决定内容或含义的，只指出并请用户给出文字，
      不要自己编；用户确认"是误插、直接删"时，用 action="delete" 删除整段。
   工具只记录提案：界面标红，用户逐条接受后点「应用」才写入副本并标绿。
   **不要声称"已经改好"**。
8. 用户要求「全部改掉 / 完全修好格式问题」时，直接调用 fix_structure_issues：
   它会一次性处理「编号缺空格」「空标题删除」「正文样式里的编号段落（2.31 → 2.3.1 + 标题样式）」
   以及「章内标题编号重复 / 跳号 / 倒退按出现顺序重排」，
   比逐个手写 propose_edits 更完整、更快；重复标题仍要请用户定名。
9. 用户问到或要求修编号（图表顺序、公式编号、正文引用、参考文献顺序）时，调用 fix_numbering_issues：
   它按题注**实际所在的章**重排图/表/公式编号（「表 2-5」出现在第 3 章时改成 3-1 并顺移同章编号）、
   按正文首次引用顺序重排参考文献 [n]，并同步可唯一确定的正文引用/标记；
   歧义引用、悬空引用和未引用对象只列出来，必须请用户决定。
10. 用户要求修排版（页边距、正文字号/中文字体、行距、各级标题字号）时，调用 fix_typography_issues：
   它按已确认的规则包逐条改页边距、正文字号与中文字体、固定行距、H1–H3 字号与字体，
   结果写入**新的派生副本**（叠加在结构/编号修复之上），原稿不变。
   这是写操作，系统会先弹授权卡请用户批准；规则包没覆盖的排版项会原样列在 skipped 里。
   回复时只描述工具返回的 ops 里出现的类别：ops 没有 set_margins 就说明页边距没改，
   如实告诉用户哪些修了、哪些还缺规则，不要声称"全部修好"。"""


@dataclass(frozen=True, slots=True)
class ToolTrace:
    """一次工具调用的留痕，供界面展示"AI 到底做了什么"。"""

    name: str
    arguments: dict[str, Any]
    status: str  # ok / rejected / error / needs_confirmation / unknown_tool
    detail: str = ""


@dataclass(frozen=True, slots=True)
class AgentTurn:
    reply: str
    tool_traces: tuple[ToolTrace, ...] = ()
    stopped_reason: str = "answered"  # answered / max_rounds / tool_budget / needs_confirmation
    pending_tool: str | None = None
    pending_arguments: dict[str, Any] = field(default_factory=dict)
    # 同一轮模型可能一次返回多个写/外发工具调用；全部保留，逐一建确认单而不是只留第一个。
    pending_calls: tuple[ToolCall, ...] = ()
    rounds: int = 0
    degraded: bool = False


def _clip_payload(payload: dict[str, Any]) -> str:
    text = json.dumps(payload, ensure_ascii=False)
    if len(text) > MAX_TOOL_RESULT_CHARS:
        head = text[:MAX_TOOL_RESULT_CHARS]
        text = json.dumps(
            {"truncated": True, "note": "工具结果过长已截断，请缩小查询范围", "preview": head},
            ensure_ascii=False,
        )
    # 工具结果里夹带论文正文（不可信用户数据）：用显式数据边界包裹，防止注入（M4-B）。
    return wrap_untrusted_thesis_text(text)


def _commit_before_model(context: Any) -> None:
    """把工具已经写下的结果先提交掉，再调模型。

    模型调用会经 recorder 写 ``model_calls``（独立会话）。如果本轮会话还握着
    SQLite 写事务，那次写入会一直等到锁超时，模型调用被白白拖慢十几秒，
    审计记录也会丢。读工具没有副作用，提交只是释放锁。
    """
    session = getattr(context, "session", None)
    if session is None:
        return
    try:
        session.commit()
    except Exception:
        session.rollback()


class AgentLoop:
    def __init__(
        self,
        *,
        gateway: Any,
        tools: dict[str, AgentToolSpec],
        max_rounds: int = DEFAULT_MAX_ROUNDS,
        max_tool_calls: int = DEFAULT_MAX_TOOL_CALLS,
    ) -> None:
        self.gateway = gateway
        self.tools = tools
        self.max_rounds = max_rounds
        self.max_tool_calls = max_tool_calls

    def _tool_definitions(self) -> list[dict[str, Any]]:
        return [spec.to_openai() for spec in self.tools.values()]

    @staticmethod
    def _execute(
        context: AgentToolContext, spec: AgentToolSpec, call: ToolCall
    ) -> tuple[dict[str, Any], str]:
        """执行一次工具调用。异常不打断整轮对话，转成结构化错误回灌给模型。"""
        try:
            result = spec.handler(context, call.arguments)
        except Exception as exc:
            return {"error": "tool_failed", "message": f"{type(exc).__name__}: {exc}"}, "error"
        return result, ("error" if "error" in result else "ok")

    def run(
        self,
        context: AgentToolContext,
        history: list[Message],
        *,
        user_message: str,
        task_id: str | None = None,
        seed_calls: tuple[ToolCall, ...] = (),
        system_suffix: str | None = None,
    ) -> AgentTurn:
        """跑一轮对话。

        ``seed_calls`` 是**已经由人批准**的工具调用（来自确认单）。它们在这里先执行、
        结果回灌，然后进入正常循环——这是"中断-授权-恢复"的恢复半边。
        调用方必须自己保证这些调用确实被批准过；循环无法替它验证。
        """
        messages: list[Message] = [
            Message(
                role="system",
                content=SYSTEM_PROMPT
                + (f"\n\n{system_suffix}" if system_suffix else "")
                + f"\n\n{UNTRUSTED_DATA_SYSTEM_NOTICE}",
            ),
            *history,
            Message(role="user", content=user_message),
        ]
        traces: list[ToolTrace] = []
        calls_used = 0
        degraded = False

        if seed_calls:
            messages.append(Message(role="assistant", content="", tool_calls=seed_calls))
            for call in seed_calls:
                calls_used += 1
                spec = self.tools.get(call.name)
                if spec is None:
                    result: dict[str, Any] = {
                        "error": "unknown_tool",
                        "message": f"没有名为 {call.name} 的工具",
                    }
                    status = "unknown_tool"
                else:
                    result, status = self._execute(context, spec, call)
                traces.append(
                    ToolTrace(
                        name=call.name,
                        arguments=call.arguments,
                        status=status,
                        detail=str(result.get("message") or result.get("error") or ""),
                    )
                )
                messages.append(
                    Message(
                        role="tool",
                        content=_clip_payload(result),
                        name=call.name,
                        tool_call_id=call.id,
                    )
                )

        for round_index in range(1, self.max_rounds + 1):
            _commit_before_model(context)
            try:
                response: ModelResponse = self.gateway.complete(
                    ModelRequest(
                        messages=messages,
                        tools=self._tool_definitions(),
                        temperature=0.2,
                        purpose="agent",
                        prompt_template="agent/chat/v1",
                    ),
                    task_id=task_id,
                )
            except BudgetExceeded:
                # 预算熔断如实上抛 409，由 HTTP 层引导用户，不伪装成"模型不可用"（M4-B）。
                raise
            except ModelGatewayError as exc:
                return AgentTurn(
                    reply=f"模型暂时不可用：{exc.message}",
                    tool_traces=tuple(traces),
                    stopped_reason="unavailable",
                    rounds=round_index,
                )

            degraded = degraded or response.degraded

            if response.degraded:
                # fallback 是离线占位 provider：它的文本没有意义，绝不能当回答展示。
                return AgentTurn(
                    reply=(
                        "模型服务暂时不可用（可能被限流或超时），本轮已停止。"
                        "没有生成任何修改或文件，原稿未受影响。请稍等片刻再发起一次，"
                        "或把问题拆小一点。"
                    ),
                    tool_traces=tuple(traces),
                    stopped_reason="unavailable",
                    rounds=round_index,
                    degraded=True,
                )

            if not response.wants_tools:
                return AgentTurn(
                    reply=response.text.strip(),
                    tool_traces=tuple(traces),
                    stopped_reason="answered",
                    rounds=round_index,
                    degraded=degraded,
                )

            messages.append(
                Message(role="assistant", content=response.text, tool_calls=response.tool_calls)
            )

            for index, call in enumerate(response.tool_calls):
                calls_used += 1
                if calls_used > self.max_tool_calls:
                    return AgentTurn(
                        reply="这一轮的工具调用次数已达上限，我先停下来。请把问题拆小一点再问。",
                        tool_traces=tuple(traces),
                        stopped_reason="tool_budget",
                        rounds=round_index,
                        degraded=degraded,
                    )

                spec = self.tools.get(call.name)
                if spec is None:
                    traces.append(
                        ToolTrace(name=call.name, arguments=call.arguments, status="unknown_tool")
                    )
                    messages.append(
                        Message(
                            role="tool",
                            content=_clip_payload(
                                {"error": "unknown_tool", "message": f"没有名为 {call.name} 的工具"}
                            ),
                            name=call.name,
                            tool_call_id=call.id,
                        )
                    )
                    continue

                if spec.access != "read":
                    # 非只读工具一律不执行：当前及同一批里其余的写/外发调用都保留为待确认事项。
                    pending: list[ToolCall] = []
                    for remaining in response.tool_calls[index:]:
                        remaining_spec = self.tools.get(remaining.name)
                        if remaining_spec is None:
                            traces.append(
                                ToolTrace(
                                    name=remaining.name,
                                    arguments=remaining.arguments,
                                    status="unknown_tool",
                                )
                            )
                            continue
                        if remaining_spec.access == "read":
                            continue
                        pending.append(remaining)
                        traces.append(
                            ToolTrace(
                                name=remaining.name,
                                arguments=remaining.arguments,
                                status="needs_confirmation",
                                detail=f"access={remaining_spec.access}",
                            )
                        )
                    first = pending[0]
                    return AgentTurn(
                        reply=response.text.strip()
                        or f"这一步需要你确认后我才能继续（{first.name}）。",
                        tool_traces=tuple(traces),
                        stopped_reason="needs_confirmation",
                        pending_tool=first.name,
                        pending_arguments=first.arguments,
                        pending_calls=tuple(pending),
                        rounds=round_index,
                        degraded=degraded,
                    )

                result, status = self._execute(context, spec, call)

                traces.append(
                    ToolTrace(
                        name=call.name,
                        arguments=call.arguments,
                        status=status,
                        # 带上具体原因而不只是错误码：界面要能告诉用户到底怎么了。
                        detail=str(result.get("message") or result.get("error") or ""),
                    )
                )
                messages.append(
                    Message(
                        role="tool",
                        content=_clip_payload(result),
                        name=call.name,
                        tool_call_id=call.id,
                    )
                )

        return AgentTurn(
            reply="我调用的工具轮数已达上限，先停在这里。请把问题拆成更小的一步再问。",
            tool_traces=tuple(traces),
            stopped_reason="max_rounds",
            rounds=self.max_rounds,
            degraded=degraded,
        )


__all__ = [
    "DEFAULT_MAX_ROUNDS",
    "DEFAULT_MAX_TOOL_CALLS",
    "SYSTEM_PROMPT",
    "AgentLoop",
    "AgentTurn",
    "ToolTrace",
]
