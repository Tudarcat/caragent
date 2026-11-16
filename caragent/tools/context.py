"""工具的运行时上下文：机器人连接、配置、事件、人工确认闸门。

设计取舍
--------
工具需要 5 样东西：车、配置、发事件、问人、取消标志。
这里用**一个显式上下文对象**注入（工厂函数 `make_tools(ctx)` 闭包捕获），
而不是全局单例或 langgraph 的 InjectedState：

* 每个会话一份，天然支持并发多会话（两个人各开一个页面互不干扰）
* 测试时可以塞假车、假确认器，不需要起 web 服务
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from dataclasses import dataclass, field
from typing import Awaitable, Callable

from ..config import RobotConfig, ToolsConfig, VisionConfig
from ..events import Event
from ..robot.base import RobotLink

log = logging.getLogger(__name__)

EmitFn = Callable[[Event], Awaitable[None]]


class ConfirmBroker:
    """人工确认闸门。

    工具在"危险动作"前 `await confirm.request(...)`：
    * web 层收到 `confirm_request` 事件，弹窗给用户
    * 用户点"允许/拒绝"后调 `resolve()`
    * 超时按**拒绝**处理（安全优先）

    为什么不用 langgraph 的 `interrupt()`：本项目是"单用户 + 长连接"的场景，
    一个 asyncio.Event 就够，而且不依赖 checkpointer、刷新页面也能继续。
    """

    def __init__(self, emit: EmitFn, timeout_s: float = 60.0) -> None:
        self.emit = emit
        self.timeout_s = timeout_s
        self._pending: dict[str, tuple[asyncio.Event, dict]] = {}
        self._asks: dict[str, tuple[asyncio.Event, dict]] = {}
        # 最近一个还没解决的确认请求：刷新页面时用它把弹窗复原
        self._last_request: dict | None = None

    async def request(self, name: str, args: dict, summary: str) -> tuple[bool, str]:
        """返回 (是否批准, 决策来源)。"""
        req_id = f"cfm_{uuid.uuid4().hex[:8]}"
        ev = asyncio.Event()
        box = {"approved": False}
        self._pending[req_id] = (ev, box)
        self._last_request = {
            "request_id": req_id,
            "name": name,
            "args": args,
            "summary": summary,
            "timeout_s": self.timeout_s,
        }
        await self.emit(Event.confirm_request(req_id, name, args, summary, self.timeout_s))
        try:
            await asyncio.wait_for(ev.wait(), timeout=self.timeout_s)
            by = "operator"
        except asyncio.TimeoutError:
            box["approved"] = False
            by = "timeout"
            await self.emit(Event.confirm_resolved(req_id, False, "timeout"))
        # 兜底清理，防止重复 resolve 泄漏
        self._pending.pop(req_id, None)
        self._last_request = None
        return bool(box["approved"]), by

    def resolve(self, req_id: str, approved: bool) -> bool:
        item = self._pending.pop(req_id, None)
        if item is None:
            return False
        ev, box = item
        box["approved"] = bool(approved)
        ev.set()
        return True

    async def ask(self, question: str, options: list[str] | None = None) -> tuple[str, str]:
        """向操作员提问，返回 (答案, 来源)。超时返回空串。"""
        req_id = f"ask_{uuid.uuid4().hex[:8]}"
        ev = asyncio.Event()
        box = {"answer": ""}
        self._asks[req_id] = (ev, box)
        await self.emit(Event.question_request(req_id, question, list(options or []), self.timeout_s))
        try:
            await asyncio.wait_for(ev.wait(), timeout=self.timeout_s)
            by = "operator"
        except asyncio.TimeoutError:
            by = "timeout"
            await self.emit(Event.question_resolved(req_id, "", "timeout"))
        self._asks.pop(req_id, None)
        return str(box["answer"]), by

    def answer(self, req_id: str, answer: str) -> bool:
        item = self._asks.pop(req_id, None)
        if item is None:
            return False
        ev, box = item
        box["answer"] = str(answer)
        ev.set()
        return True

    def pending_info(self) -> dict:
        """给 UI/监控用：现在有没有待处理的确认或提问。"""
        return {
            "confirm": len(self._pending),
            "question": len(self._asks),
            "request": self._last_request,
        }

    def reject_all(self) -> int:
        """会话结束时，把还挂着的确认全部拒绝（避免工具永远等着）。"""
        n = 0
        for _req_id, (ev, box) in list(self._pending.items()):
            box["approved"] = False
            ev.set()
            n += 1
        for _rid, (ev, box) in list(self._asks.items()):
            box["answer"] = ""
            ev.set()
            n += 1
        self._pending.clear()
        self._asks.clear()
        return n


@dataclass
class ToolContext:
    robot: RobotLink
    robot_cfg: RobotConfig
    tools_cfg: ToolsConfig
    vision_cfg: VisionConfig
    emit: EmitFn
    confirm: ConfirmBroker
    cancel: asyncio.Event = field(default_factory=asyncio.Event)
    # 最近一次抓到的画面，供 ask_human 之类在需要时复用
    last_image_jpeg: bytes | None = None
    # 工具看过的帧（按 tool_call_id），给 UI 在轨迹里贴"它当时看到的那一帧"
    frames: dict[str, bytes] = field(default_factory=dict)
    _frame_order: list[str] = field(default_factory=list)

    def keep_frame(self, call_id: str, jpeg: bytes | None) -> None:
        if not call_id or not jpeg:
            return
        self.frames[call_id] = jpeg
        self._frame_order.append(call_id)
        # 只留最近 24 帧，避免长会话把内存吃光
        while len(self._frame_order) > 24:
            old = self._frame_order.pop(0)
            self.frames.pop(old, None)

    def cancelled(self) -> bool:
        return self.cancel.is_set()

    async def emit_result(self, call_id: str, name: str, result: dict, duration_s: float) -> None:
        """工具结果事件：**去掉图像本体**，只留摘要，避免事件流量爆炸。"""
        slim = {k: v for k, v in result.items() if k != "image_jpeg"}
        await self.emit(Event.tool_result(call_id, name, slim, duration_s))
