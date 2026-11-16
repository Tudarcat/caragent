"""LangGraph 状态机：agent <-> tools 循环。

    START ──▶ agent ──(有 tool_calls)──▶ tools ──▶ agent ──▶ ... ──▶ END

为什么自己写工具执行节点，而不用 `langgraph.prebuilt.ToolNode`
--------------------------------------------------------------
`ToolNode` 会把工具返回值按固定规则转成 `ToolMessage`，我们要做三件它不管的事：
1. 工具返回的是 `ToolResult`（含图像字节），要转成 `text + image_url` 内容块；
2. 每次调用都要发 `tool_call` / `tool_result` 事件给 UI；
3. 参数校验失败（模型给了超范围的值）要变成一条**可读的纠错消息**回给模型，
   而不是抛异常打断整个流程。

这三件事都在 `tools_node` 里，20 行左右，换来完全可控。
"""

from __future__ import annotations

import logging
import time
from typing import Annotated, Any, TypedDict

from langchain_core.messages import AIMessage, AnyMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.tools import BaseTool
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages

from ..config import AppConfig
from ..events import Event
from ..tools import ToolContext, build_content
from .prompts import build_system_prompt

log = logging.getLogger(__name__)


class AgentState(TypedDict):
    messages: Annotated[list[AnyMessage], add_messages]


def _last_ai(messages: list[AnyMessage]) -> AIMessage | None:
    for m in reversed(messages):
        if isinstance(m, AIMessage):
            return m
    return None


def _rounds_this_turn(messages: list) -> int:
    """统计本轮（最后一条人类消息之后）的工具调用轮数。"""
    last_human = -1
    for i, m in enumerate(messages):
        if isinstance(m, HumanMessage):
            last_human = i
    return sum(
        1
        for m in messages[last_human + 1:]
        if isinstance(m, AIMessage) and getattr(m, "tool_calls", None)
    )


def build_graph(ctx: ToolContext, llm, tools: list[BaseTool], cfg: AppConfig):
    """返回编译后的 StateGraph。每个会话独立一份（工具闭包绑定了 ctx）。"""
    llm_with_tools = llm.bind_tools(tools)
    tool_map = {t.name: t for t in tools}
    system = SystemMessage(content=build_system_prompt(cfg))
    max_rounds = cfg.llm.max_rounds

    # ---------------- agent 节点 ----------------
    async def agent_node(state: AgentState) -> dict:
        msgs = [system, *state["messages"]]
        # 只统计"本轮"（最后一条人类消息之后）——否则整段会话累计到上限后
        # 每一句话都会立刻被拦下，agent 再也动不了。
        rounds = _rounds_this_turn(state["messages"])
        if rounds >= max_rounds:
            note = AIMessage(
                content=(
                    f"（这一轮已经连续调了 {rounds} 次工具，到上限了，我先停住不动。"
                    "这不是在等你确认某个动作——是这一轮做完了。回复「继续」我就接着做。）"
                ),
                # 记到消息上，刷新页面后历史回放也能重建"继续"按钮
                additional_kwargs={"round_limit": rounds, "round_limit_max": max_rounds},
            )
            await ctx.emit(Event.assistant(str(note.content)))
            await ctx.emit(Event.limit(rounds, max_rounds))
            return {"messages": [note]}

        if ctx.cancelled():
            msg = AIMessage(content="（已收到急停/取消，本轮停止。）")
            await ctx.emit(Event.assistant(str(msg.content)))
            return {"messages": [msg]}

        buf: list[str] = []
        reasoning_buf: list[str] = []
        gathered = None
        try:
            async for chunk in llm_with_tools.astream(msgs):
                # AIMessageChunk 支持 +=：工具调用的增量参数要靠合并才能还原完整
                gathered = chunk if gathered is None else gathered + chunk
                # DeepSeek 推理模型把思考过程放在 additional_kwargs.reasoning_content
                rc = (chunk.additional_kwargs or {}).get("reasoning_content")
                if rc:
                    reasoning_buf.append(str(rc))
                    await ctx.emit(Event.thinking_delta(str(rc)))
                text = getattr(chunk, "text", "") or ""
                if isinstance(text, str) and text:
                    buf.append(text)
                    await ctx.emit(Event.delta(text))
            text_all = "".join(buf)
        except Exception as exc:  # noqa: BLE001
            log.exception("LLM 调用失败")
            await ctx.emit(
                Event.error(
                    "模型调用失败",
                    str(exc)[:500],
                    "检查 API key 是否有效、网络是否可达；若持续失败可先 --check 自检，或换 CARAGENT_LLM_PROVIDER=fake 验证前端链路。",
                )
            )
            msg = AIMessage(content=f"（模型调用失败：{str(exc)[:300]}）")
            return {"messages": [msg]}

        tool_calls = list(getattr(gathered, "tool_calls", []) or []) if gathered is not None else []
        ai = AIMessage(content=text_all, tool_calls=tool_calls)
        if reasoning_buf:
            ai.additional_kwargs["reasoning_content"] = "".join(reasoning_buf)
        if text_all:
            await ctx.emit(Event.assistant(text_all))
        for tc in tool_calls:
            await ctx.emit(Event.tool_call(tc.get("id", ""), tc.get("name", ""), tc.get("args", {}) or {}))
        return {"messages": [ai]}

    # ---------------- tools 节点 ----------------
    async def tools_node(state: AgentState) -> dict:
        ai = _last_ai(state["messages"])
        if ai is None or not ai.tool_calls:
            return {"messages": []}

        out: list[ToolMessage] = []
        for tc in ai.tool_calls:
            name = tc.get("name", "")
            call_id = tc.get("id", "") or f"call_{int(time.time() * 1000)}"
            args = tc.get("args", {}) or {}
            tool = tool_map.get(name)
            t0 = time.monotonic()

            if tool is None:
                txt = f"未知工具 {name!r}。可用工具：{', '.join(tool_map)}"
                out.append(ToolMessage(content=txt, tool_call_id=call_id, name=name, status="error"))
                await ctx.emit(Event.tool_result(call_id, name, {"ok": False, "summary": txt}, 0.0))
                continue

            # 取消/急停：除 car_stop 外一律不执行
            if ctx.cancelled() and name != "car_stop":
                txt = "已收到急停/取消，本次动作未执行。"
                out.append(ToolMessage(content=txt, tool_call_id=call_id, name=name))
                await ctx.emit(Event.tool_result(call_id, name, {"ok": False, "summary": txt}, 0.0))
                continue

            try:
                result = await tool.ainvoke(args)
            except Exception as exc:  # noqa: BLE001 - 参数校验失败也走这里
                # 把校验错误变成可读消息回给模型，让它自己改参数重试
                txt = (
                    f"参数不合法，动作未执行：{str(exc)[:300]}\n"
                    "请检查参数单位与范围（见工具参数说明），改用更保守的值重试。"
                )
                out.append(ToolMessage(content=txt, tool_call_id=call_id, name=name, status="error"))
                await ctx.emit(
                    Event.tool_result(call_id, name, {"ok": False, "summary": "参数不合法"}, time.monotonic() - t0)
                )
                continue

            dur = time.monotonic() - t0
            content = build_content(result)
            if result.images:
                ctx.keep_frame(call_id, result.images[0])
            out.append(
                ToolMessage(
                    content=content,
                    tool_call_id=call_id,
                    name=name,
                    status="success" if result.ok else "error",
                    additional_kwargs={"duration_s": round(dur, 3)},
                )
            )
            await ctx.emit(Event.tool_result(call_id, name, result.public(), dur))

        return {"messages": out}

    # ---------------- 条件边 ----------------
    def route(state: AgentState) -> str:
        ai = _last_ai(state["messages"])
        if ai is not None and ai.tool_calls:
            return "tools"
        return END

    g = StateGraph(AgentState)
    g.add_node("agent", agent_node)
    g.add_node("tools", tools_node)
    g.add_edge(START, "agent")
    g.add_conditional_edges("agent", route, {"tools": "tools", END: END})
    g.add_edge("tools", "agent")
    return g.compile()


__all__ = ["build_graph", "AgentState"]
