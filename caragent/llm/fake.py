"""假 LLM：不花 token 也能跑通整条链路（测试 / 演示 / 调 UI）。

为什么不用 langchain 的 `GenericFakeChatModel`
--------------------------------------------
它没有实现 `bind_tools`，而我们的 agent 一定要绑定工具（LangGraph 的
agent→tools 循环依赖 tool_calls）。所以这里自己写一个最小 `BaseChatModel`：

* `bind_tools()` 返回自己（脚本里已经写好了 tool_calls，不需要真绑定）
* 每次 `_generate` 吐出脚本里的下一条消息，脚本用完就停在最后一条
* 支持两个模式：`script`（完整演示流程）、`echo`（纯文本回显）
"""

from __future__ import annotations

import uuid
from typing import Any, Iterator

from langchain_core.callbacks import CallbackManagerForLLMRun
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, AIMessageChunk, BaseMessage, HumanMessage
from langchain_core.outputs import ChatGeneration, ChatGenerationChunk, ChatResult
from pydantic import PrivateAttr

from .base import BaseLLMProvider, LLMHandle, LLMMeta


def _tc(name: str, args: dict) -> dict:
    return {"name": name, "args": args, "id": f"call_{uuid.uuid4().hex[:8]}", "type": "tool_call"}


def scripted_steps() -> list[AIMessage]:
    """一条能展示完整流程的脚本：看状态 → 闭环前进 → 看图 → 总结。"""
    return [
        AIMessage(
            content="先看一下当前状态和前方情况。",
            tool_calls=[_tc("car_state", {})],
        ),
        AIMessage(
            content="前方空间够，先闭环往前走 0.4 米。",
            tool_calls=[_tc("car_drive", {"distance_m": 0.4, "linear_mps": 0.12, "reason": "小步前进观察"})],
        ),
        AIMessage(
            content="走完了，再看一眼画面确认位置。",
            tool_calls=[_tc("car_look", {"what": "front", "reason": "确认前进后的画面"})],
        ),
        AIMessage(
            content=(
                "（假模型演示结束）这一轮我做了：读车况 → 闭环前进 0.4 m → 看画面。"
                "接上真实 DeepSeek 后，同样这 8 个工具会由模型按你的指令自由组合。"
            )
        ),
    ]


class ScriptedChatModel(BaseChatModel):
    """按脚本回放的聊天模型。"""

    mode: str = "script"
    _idx: int = PrivateAttr(default=0)
    _script: list[AIMessage] = PrivateAttr(default_factory=list)

    def model_post_init(self, __context: Any) -> None:  # noqa: D401
        self._script = scripted_steps()
        self._idx = 0

    @property
    def _llm_type(self) -> str:
        return f"scripted-{self.mode}"

    def bind_tools(self, tools, **kwargs):  # type: ignore[override]
        # 脚本里已经写死了 tool_calls，不需要真的绑定
        return self

    def _next_message(self, messages: list[BaseMessage]) -> AIMessage:
        if self.mode == "echo":
            last = ""
            for m in reversed(messages):
                if isinstance(m, HumanMessage):
                    last = m.content if isinstance(m.content, str) else "[图片+文字]"
                    break
            return AIMessage(content=f"[echo 假模型] 收到：{last}")
        if self._idx >= len(self._script):
            self._idx = 0  # 循环播放，反复演示不用清空对话
        msg = self._script[self._idx]
        self._idx += 1
        return msg

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        msg = self._next_message(messages)
        return ChatResult(generations=[ChatGeneration(message=msg)])

    def _stream(self, messages, stop=None, run_manager=None, **kwargs) -> Iterator:
        """按字符吐出，模拟流式输出（UI 的流式渲染才能被验证）。"""
        msg = self._next_message(messages)
        text = msg.content if isinstance(msg.content, str) else ""
        for i in range(0, len(text), 6):
            yield ChatGenerationChunk(message=AIMessageChunk(content=text[i : i + 6]))
        yield ChatGenerationChunk(message=AIMessageChunk(content="", tool_calls=msg.tool_calls))


class FakeProvider(BaseLLMProvider):
    """cfg.model 承载模式：script | echo"""

    name = "fake"

    def build(self) -> LLMHandle:
        mode = (self.cfg.model or "script").strip().lower()
        if mode not in ("script", "echo"):
            mode = "script"
        chat = ScriptedChatModel(mode=mode)
        meta = LLMMeta(
            provider="fake",
            model=f"fake-{mode}",
            supports_vision=True,
            vision_in_tool_message=True,
            notes="离线假模型：不产生费用，只用于验证链路与 UI",
        )
        return LLMHandle(chat=chat, meta=meta)
