"""agent 状态机测试：工具循环、事件顺序、轮数上限、急停打断。

全部用脚本化模型（不花钱、结果确定）。
"""

from __future__ import annotations

import asyncio
from typing import Any

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from pydantic import PrivateAttr

from caragent.agent.graph import build_graph
from caragent.tools import make_tools


def _tc(name: str, args: dict, cid: str = "call_1") -> dict:
    return {"name": name, "args": args, "id": cid, "type": "tool_call"}


class AlwaysToolModel(BaseChatModel):
    """永远返回同一个 tool_call —— 用来测轮数上限。"""

    tool_name: str = "car_state"
    tool_args: dict = {}

    @property
    def _llm_type(self) -> str:
        return "always-tool"

    def bind_tools(self, tools, **kw):  # type: ignore[override]
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs) -> ChatResult:
        msg = AIMessage(content="", tool_calls=[_tc(self.tool_name, dict(self.tool_args))])
        return ChatResult(generations=[ChatGeneration(message=msg)])


async def test_graph_runs_tool_loop(ctx, fake_cfg, fake_llm):
    tools = make_tools(ctx)
    g = build_graph(ctx, fake_llm.chat, tools, fake_cfg)
    out = await g.ainvoke({"messages": [HumanMessage("往前走一点")]})
    msgs = out["messages"]
    # 脚本：state -> drive -> look -> 总结
    assert sum(1 for m in msgs if getattr(m, "tool_calls", None)) == 3
    assert msgs[-1].content and "假模型" in str(msgs[-1].content)

    rec = ctx.recorder  # type: ignore[attr-defined]
    assert len(rec.of("tool_call")) == 3
    assert len(rec.of("tool_result")) == 3
    assert rec.of("done") == []  # done 由 Session 发，不在 graph 里


async def test_tool_result_carries_events_and_images(ctx, fake_cfg, fake_llm):
    tools = make_tools(ctx)
    g = build_graph(ctx, fake_llm.chat, tools, fake_cfg)
    out = await g.ainvoke({"messages": [HumanMessage("看看")]})
    tool_msgs = [m for m in out["messages"] if m.__class__.__name__ == "ToolMessage"]

    def has_image(m) -> bool:
        if not isinstance(m.content, list):
            return False
        raw = any(isinstance(b, dict) and b.get("type") == "image_url" for b in m.content)
        # langchain 会把 image_url 归一化成 {"type": "image", "base64": ...}
        norm = any(b.get("type") == "image" for b in (m.content_blocks or []))
        return raw or norm

    with_img = [m for m in tool_msgs if has_image(m)]
    assert with_img, "car_look 的结果应该包含图像内容块"
    assert with_img[0].name == "car_look"


async def test_max_rounds_guard(ctx, fake_cfg):
    """模型一直要工具时，必须在 max_rounds 处停下，不能无限循环。"""
    cfg = fake_cfg
    cfg.llm.max_rounds = 2
    tools = make_tools(ctx)
    model = AlwaysToolModel(tool_name="car_state", tool_args={})
    g = build_graph(ctx, model, tools, cfg)
    out = await asyncio.wait_for(
        g.ainvoke({"messages": [HumanMessage("一直看状态")]}, config={"recursion_limit": 60}),
        timeout=30,
    )
    ai_msgs = [m for m in out["messages"] if isinstance(m, AIMessage)]
    assert len(ai_msgs) <= cfg.llm.max_rounds + 1
    assert "到上限了" in str(out["messages"][-1].content)
    # 必须明确告诉用户"不是等确认"
    assert "不是在等你确认" in str(out["messages"][-1].content)


async def test_round_limit_counts_per_turn_not_whole_session(ctx, fake_cfg):
    """历史上已经用过很多轮，不应该让下面每一句话都被拦死（旧的真实 bug）。"""
    cfg = fake_cfg
    cfg.llm.max_rounds = 3
    tools = make_tools(ctx)
    model = AlwaysToolModel(tool_name="car_state", tool_args={})
    g = build_graph(ctx, model, tools, cfg)

    # 伪造一段"上几轮已经调了 10 次工具"的历史
    history = []
    for _ in range(5):
        history.append(HumanMessage("上一轮"))
        history.append(AIMessage(content="", tool_calls=[{"id": "c1", "name": "car_state", "args": {}}]))
        history.append(AIMessage(content="", tool_calls=[{"id": "c2", "name": "car_state", "args": {}}]))
        history.append(ToolMessage(content="ok", tool_call_id="c2", name="car_state"))
    out = await asyncio.wait_for(
        g.ainvoke({"messages": [*history, HumanMessage("这一轮开始")]}, config={"recursion_limit": 60}),
        timeout=30,
    )
    ai_tool_msgs = [
        m for m in out["messages"][len(history):]
        if isinstance(m, AIMessage) and m.tool_calls
    ]
    assert len(ai_tool_msgs) == cfg.llm.max_rounds, "本轮应重新获得完整的轮数预算"


async def test_unknown_tool_becomes_readable_error(ctx, fake_cfg):
    tools = make_tools(ctx)
    model = AlwaysToolModel(tool_name="car_fly", tool_args={})
    cfg = fake_cfg
    cfg.llm.max_rounds = 1
    g = build_graph(ctx, model, tools, cfg)
    out = await g.ainvoke({"messages": [HumanMessage("飞起来")]}, config={"recursion_limit": 30})
    tool_msgs = [m for m in out["messages"] if m.__class__.__name__ == "ToolMessage"]
    assert tool_msgs and "未知工具" in str(tool_msgs[0].content)


async def test_invalid_args_become_corrective_message(ctx, fake_cfg):
    """模型给了超范围参数：不能崩，要回一条可读的纠错消息。"""
    tools = make_tools(ctx)
    model = AlwaysToolModel(tool_name="car_move", tool_args={"linear_mps": 5.0, "angular_rps": 0, "duration_s": 1, "reason": "太快"})
    cfg = fake_cfg
    cfg.llm.max_rounds = 1
    g = build_graph(ctx, model, tools, cfg)
    out = await g.ainvoke({"messages": [HumanMessage("冲")]}, config={"recursion_limit": 30})
    tool_msgs = [m for m in out["messages"] if m.__class__.__name__ == "ToolMessage"]
    assert tool_msgs
    assert "参数不合法" in str(tool_msgs[0].content)


async def test_estop_blocks_tool_execution(ctx, fake_cfg, fake_llm):
    """急停后，除 car_stop 外的工具都不应执行。"""
    tools = make_tools(ctx)
    g = build_graph(ctx, fake_llm.chat, tools, fake_cfg)
    ctx.cancel.set()
    out = await g.ainvoke({"messages": [HumanMessage("往前走")]})
    rec = ctx.recorder  # type: ignore[attr-defined]
    # 第一轮 agent 就看到 cancel，直接给终止消息，不产生工具调用
    assert "急停" in str(out["messages"][-1].content) or "取消" in str(out["messages"][-1].content)
    assert len(rec.of("tool_call")) == 0
