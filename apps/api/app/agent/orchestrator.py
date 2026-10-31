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
from model_gateway.errors import ModelGatewayError
from model_gateway.types import Message, ModelRequest, ModelResponse, ToolCall

DEFAULT_MAX_ROUNDS = 6
DEFAULT_MAX_TOOL_CALLS = 12
MAX_TOOL_RESULT_CHARS = 8000

SYSTEM_PROMPT = """你是论文格式规范的助手，服务于一个"先审计、再确认、只改副本"的工作台。

工作原则：
1. 任何关于这篇论文的事实（结构、段落、问题清单、规则取值）都必须通过调用工具获得，
   不要凭印象回答。工具返回什么就说什么。
2. 工具报错时，如实告诉用户缺什么（例如规则包还没确认），不要绕过它编一个结论。
3. 你不直接修改论文，也不替用户做决定。需要把正文发给外部模型或写文件时，
   **直接调用对应工具即可**——系统会自动暂停并弹出确认卡请用户授权，
   不需要先用文字征求同意，也不要谎称"已经改好了"。
4. 不要承诺"保证通过学校审核"这类无法保证的结果；不确定就说不确定。
5. 回答用简体中文，先给结论，再给依据（问题条目要带等级和位置）。"""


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
    rounds: int = 0
    degraded: bool = False


def _clip_payload(payload: dict[str, Any]) -> str:
    text = json.dumps(payload, ensure_ascii=False)
    if len(text) <= MAX_TOOL_RESULT_CHARS:
        return text
    head = text[:MAX_TOOL_RESULT_CHARS]
    return json.dumps(
        {"truncated": True, "note": "工具结果过长已截断，请缩小查询范围", "preview": head},
        ensure_ascii=False,
    )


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
    ) -> AgentTurn:
        """跑一轮对话。

        ``seed_calls`` 是**已经由人批准**的工具调用（来自确认单）。它们在这里先执行、
        结果回灌，然后进入正常循环——这是"中断-授权-恢复"的恢复半边。
        调用方必须自己保证这些调用确实被批准过；循环无法替它验证。
        """
        messages: list[Message] = [
            Message(role="system", content=SYSTEM_PROMPT),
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
            except ModelGatewayError as exc:
                return AgentTurn(
                    reply=f"模型暂时不可用：{exc.message}",
                    tool_traces=tuple(traces),
                    stopped_reason="unavailable",
                    rounds=round_index,
                )

            degraded = degraded or response.degraded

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

            for call in response.tool_calls:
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
                    # 非只读工具一律不执行：交回上层建确认单，模型无法自行放行。
                    traces.append(
                        ToolTrace(
                            name=call.name,
                            arguments=call.arguments,
                            status="needs_confirmation",
                            detail=f"access={spec.access}",
                        )
                    )
                    return AgentTurn(
                        reply=response.text.strip()
                        or f"这一步需要你确认后我才能继续（{call.name}）。",
                        tool_traces=tuple(traces),
                        stopped_reason="needs_confirmation",
                        pending_tool=call.name,
                        pending_arguments=call.arguments,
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
