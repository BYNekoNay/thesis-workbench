"""Agent 循环：只读工具自主执行、非只读工具一律拦下、各类硬上限生效。"""

from __future__ import annotations

from typing import Any, cast

from app.agent.agent_tools import AgentToolContext, AgentToolSpec
from app.agent.orchestrator import AgentLoop
from model_gateway import ModelUnavailable
from model_gateway.gateway import ModelGateway
from model_gateway.providers.mock import MockProvider
from model_gateway.types import ToolCall

PARAMS: dict[str, Any] = {
    "type": "object",
    "properties": {},
    "required": [],
    "additionalProperties": False,
}


def _spec(name: str, *, access: str = "read", handler=None) -> AgentToolSpec:
    return AgentToolSpec(
        name=name,
        description="测试用工具",
        parameters=PARAMS,
        access=cast(Any, access),
        handler=handler or (lambda _ctx, _args: {"ok": True}),
    )


def _context() -> AgentToolContext:
    # 工具实现由测试注入，循环本身不碰数据库。
    return cast(AgentToolContext, object())


def _loop(provider: MockProvider, tools: list[AgentToolSpec], **kwargs: Any) -> AgentLoop:
    gateway = ModelGateway(provider, allow_external=False)
    return AgentLoop(gateway=gateway, tools={spec.name: spec for spec in tools}, **kwargs)


def test_degraded_fallback_is_never_shown_as_the_answer() -> None:
    """承重：外部模型限流/超时降级到 mock 时，占位文本不能当回答返回给用户。"""
    provider = MockProvider(
        failures=[ModelUnavailable("429 rate limited"), ModelUnavailable("429")]
    )
    gateway = ModelGateway(provider, allow_external=False, fallback=MockProvider(), max_attempts=2)
    loop = AgentLoop(gateway=gateway, tools={})

    turn = loop.run(_context(), [], user_message="帮我把标题改一下")

    assert turn.stopped_reason == "unavailable"
    assert turn.degraded is True
    assert "mock:agent" not in turn.reply
    assert "原稿未受影响" in turn.reply


def test_read_tool_runs_and_model_then_answers() -> None:
    provider = MockProvider(
        tool_call_script=[[ToolCall(id="c1", name="overview", arguments={"x": 1})]]
    )
    loop = _loop(provider, [_spec("overview")])

    turn = loop.run(_context(), [], user_message="这篇论文有什么")

    assert turn.stopped_reason == "answered"
    assert turn.tool_traces[0].status == "ok"
    assert turn.rounds == 2
    assert provider.calls == 2


def test_write_tool_is_never_executed_by_the_model() -> None:
    """承重：非只读工具必须停在待确认，模型没有自行放行的路径。"""
    executed: list[dict[str, Any]] = []

    def handler(_ctx: Any, args: dict[str, Any]) -> dict[str, Any]:
        executed.append(args)
        return {"ok": True}

    provider = MockProvider(
        tool_call_script=[[ToolCall(id="c1", name="apply_patch", arguments={"plan": "p1"})]]
    )
    loop = _loop(provider, [_spec("apply_patch", access="write", handler=handler)])

    turn = loop.run(_context(), [], user_message="帮我改掉")

    assert turn.stopped_reason == "needs_confirmation"
    assert turn.pending_tool == "apply_patch"
    assert turn.pending_arguments == {"plan": "p1"}
    assert turn.tool_traces[0].status == "needs_confirmation"
    assert executed == [], "工具绝不能被模型直接触发执行"


def test_unknown_tool_feeds_error_back_without_breaking_the_turn() -> None:
    provider = MockProvider(tool_call_script=[[ToolCall(id="c1", name="nope", arguments={})]])
    loop = _loop(provider, [_spec("overview")])

    turn = loop.run(_context(), [], user_message="试试不存在的工具")

    assert turn.stopped_reason == "answered"
    assert turn.tool_traces[0].status == "unknown_tool"


def test_tool_exception_is_reported_not_raised() -> None:
    def boom(_ctx: Any, _args: dict[str, Any]) -> dict[str, Any]:
        raise RuntimeError("数据库炸了")

    provider = MockProvider(tool_call_script=[[ToolCall(id="c1", name="overview", arguments={})]])
    loop = _loop(provider, [_spec("overview", handler=boom)])

    turn = loop.run(_context(), [], user_message="看看结构")

    assert turn.stopped_reason == "answered"
    assert turn.tool_traces[0].status == "error"
    assert "RuntimeError" in turn.tool_traces[0].detail


def test_tool_budget_stops_runaway_loops() -> None:
    provider = MockProvider(
        tool_call_script=[
            [
                ToolCall(id="c1", name="overview", arguments={}),
                ToolCall(id="c2", name="overview", arguments={}),
            ]
        ]
    )
    loop = _loop(provider, [_spec("overview")], max_tool_calls=1)

    turn = loop.run(_context(), [], user_message="连调两次")

    assert turn.stopped_reason == "tool_budget"
    assert len(turn.tool_traces) == 1


def test_max_rounds_stops_a_model_that_never_answers() -> None:
    provider = MockProvider(
        tool_call_script=[
            [ToolCall(id=f"c{index}", name="overview", arguments={})] for index in range(5)
        ]
    )
    loop = _loop(provider, [_spec("overview")], max_rounds=2)

    turn = loop.run(_context(), [], user_message="一直查")

    assert turn.stopped_reason == "max_rounds"
    assert turn.rounds == 2
    assert provider.calls == 2
