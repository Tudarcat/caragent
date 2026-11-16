"""事件总线的数据结构：agent 核心只管"发出事件"，web 层只管"怎么渲染"。

这样 UI 和核心完全解耦：换 UI（Web / TUI / 微信机器人）时核心一行都不用改。
"""

from __future__ import annotations

import time
import uuid
from dataclasses import asdict, dataclass, field
from typing import Any, Literal

EventType = Literal[
    "status",           # 运行时状态（链路/模型/就绪）
    "user",             # 用户消息
    "assistant_delta",  # 流式文本增量
    "thinking_delta",   # 推理模型的思考过程（可折叠展示）
    "assistant",        # 一段完整的助手文本
    "tool_call",        # 模型决定调用工具
    "tool_result",      # 工具执行结果
    "confirm_request",  # 需要人工确认
    "confirm_resolved", # 确认结果
    "question_request", # agent 向操作员提问
    "question_resolved",# 操作员的回答
    "error",            # 错误
    "done",             # 本轮结束
]


def _new_id() -> str:
    return uuid.uuid4().hex[:12]


@dataclass
class Event:
    type: EventType
    data: dict[str, Any] = field(default_factory=dict)
    ts: float = field(default_factory=time.time)
    id: str = field(default_factory=_new_id)

    def to_dict(self) -> dict:
        return {"type": self.type, "data": self.data, "ts": self.ts, "id": self.id}

    @staticmethod
    def status(**kw) -> "Event":
        return Event("status", kw)

    @staticmethod
    def user(text: str, images: int = 0) -> "Event":
        return Event("user", {"text": text, "images": images})

    @staticmethod
    def delta(text: str) -> "Event":
        return Event("assistant_delta", {"text": text})

    @staticmethod
    def assistant(text: str) -> "Event":
        return Event("assistant", {"text": text})

    @staticmethod
    def thinking_delta(text: str) -> "Event":
        return Event("thinking_delta", {"text": text})

    @staticmethod
    def tool_call(call_id: str, name: str, args: dict) -> "Event":
        return Event("tool_call", {"call_id": call_id, "name": name, "args": args})

    @staticmethod
    def tool_result(call_id: str, name: str, result: dict, duration_s: float) -> "Event":
        return Event(
            "tool_result",
            {"call_id": call_id, "name": name, "result": result, "duration_s": round(duration_s, 3)},
        )

    @staticmethod
    def confirm_request(req_id: str, name: str, args: dict, summary: str, timeout_s: float) -> "Event":
        return Event(
            "confirm_request",
            {"request_id": req_id, "name": name, "args": args, "summary": summary, "timeout_s": timeout_s},
        )

    @staticmethod
    def confirm_resolved(req_id: str, approved: bool, by: str) -> "Event":
        return Event("confirm_resolved", {"request_id": req_id, "approved": approved, "by": by})

    @staticmethod
    def question_request(req_id: str, question: str, options: list[str], timeout_s: float) -> "Event":
        return Event(
            "question_request",
            {"request_id": req_id, "question": question, "options": options, "timeout_s": timeout_s},
        )

    @staticmethod
    def question_resolved(req_id: str, answer: str, by: str) -> "Event":
        return Event("question_resolved", {"request_id": req_id, "answer": answer, "by": by})

    @staticmethod
    def error(message: str, detail: str = "", hint: str = "") -> "Event":
        """三段式报错：发生了什么(message) / 细节(detail) / 下一步(hint)。"""
        return Event("error", {"message": message, "detail": detail, "hint": hint})

    @staticmethod
    def limit(rounds: int, max_rounds: int) -> "Event":
        """单轮工具轮数用尽（不是等确认，是这一轮主动收尾）。"""
        return Event("limit", {"rounds": rounds, "max_rounds": max_rounds})

    def done(ok: bool = True, reason: str = "") -> "Event":
        return Event("done", {"ok": ok, "reason": reason})


def event_to_json(ev: Event) -> dict:
    d = asdict(ev)
    d.pop("ts", None)
    return {"type": ev.type, "data": ev.data, "ts": ev.ts, "id": ev.id}
