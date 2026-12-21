"""一个会话（一个浏览器标签页 / 一段对话）。

职责边界
--------
* 持有：机器人连接、LLM、工具上下文、对话历史
* 负责：把"用户说一句话"变成"跑一轮 agent 循环"，把过程中产生的事件放进队列
* **不负责**：HTTP/SSE/HTML。那些在 `caragent/web/` 里，只消费本对象

这样要换 UI（终端、微信、语音）时，只需要重新消费同一个 Session。
"""

from __future__ import annotations

import asyncio
import base64
import logging
import time
from dataclasses import dataclass, field

from langchain_core.messages import HumanMessage

from .agent.graph import build_graph
from .config import AppConfig, load_config
from .events import Event
from .llm.registry import create_llm
from .robot import create_link
from .tools import ConfirmBroker, ToolContext, make_tools

log = logging.getLogger(__name__)


@dataclass
class SessionStatus:
    ready: bool = False
    busy: bool = False
    link: str = "?"
    model: str = "?"
    provider: str = "?"
    supports_vision: bool = False
    notes: str = ""
    turns: int = 0
    error: str | None = None
    reasoning_effort: str | None = None
    extra: dict = field(default_factory=dict)

    def update(self, **kw) -> "SessionStatus":
        for k, v in kw.items():
            setattr(self, k, v)
        return self

    def to_dict(self) -> dict:
        return {
            "ready": self.ready,
            "busy": self.busy,
            "link": self.link,
            "model": self.model,
            "provider": self.provider,
            "supports_vision": self.supports_vision,
            "notes": self.notes,
            "turns": self.turns,
            "error": self.error,
            "reasoning_effort": self.reasoning_effort,
            "extra": self.extra,
        }


class Session:
    def __init__(self, cfg: AppConfig | None = None) -> None:
        self.cfg = cfg or load_config()
        # 每个 SSE 连接一个独立队列：新页面不会收到上一轮积压的旧事件
        self._subscribers: set[asyncio.Queue[Event]] = set()
        self.messages: list = []
        self.status = SessionStatus(
            link=self.cfg.robot.link,
            reasoning_effort=self.cfg.llm.reasoning_effort,
        )
        self._lock = asyncio.Lock()
        self._started = False
        self._confirm = ConfirmBroker(self.emit, timeout_s=self.cfg.tools.confirm.timeout_s)
        self.robot = None
        self.ctx: ToolContext | None = None
        self.graph = None
        self._tools = None
        self._frame_cache: tuple[float, bytes | None] = (0.0, None)

    # ---------------- 生命周期 ----------------
    async def start(self) -> None:
        if self._started:
            return
        handle = create_llm(self.cfg.llm)  # 可能抛 LLMConfigError
        self.robot = create_link(self.cfg.robot, self.cfg.vision, self.cfg.tools)
        self.link_error: str | None = None
        # 上一个实例没退干净时 5542 会短暂被占，重试几次比直接失败友好
        last_exc: Exception | None = None
        for attempt in range(1, 4):
            try:
                await self.robot.start()
                last_exc = None
                break
            except Exception as exc:  # noqa: BLE001
                last_exc = exc
                log.warning("链路启动失败（第 %d 次）：%s", attempt, exc)
                if attempt < 3:
                    await asyncio.sleep(2.0)
        if last_exc is not None:
            self.link_error = f"{type(last_exc).__name__}: {last_exc}"
            raise last_exc
        self.ctx = ToolContext(
            robot=self.robot,
            robot_cfg=self.cfg.robot,
            tools_cfg=self.cfg.tools,
            vision_cfg=self.cfg.vision,
            emit=self.emit,
            confirm=self._confirm,
        )
        tools = make_tools(self.ctx)
        self._tools = tools
        self.graph = build_graph(self.ctx, handle.chat, tools, self.cfg)
        self.status.update(
            ready=True,
            model=handle.meta.model,
            provider=handle.meta.provider,
            supports_vision=handle.meta.supports_vision,
            notes=handle.meta.notes,
            reasoning_effort=self.cfg.llm.reasoning_effort,
        )
        self._started = True
        await self.emit(Event.status(**self.status.to_dict()))

    async def set_reasoning_effort(self, level: str) -> None:
        """运行时切换推理强度（low / medium / high）。

        变更会重建 LLM 和 graph（都是无状态的）；正在执行的回合结束后才能切换。
        """
        if level not in ("low", "medium", "high"):
            raise ValueError(f"推理强度只能是 low / medium / high，收到 {level!r}")
        if not self._started or self.ctx is None or self._tools is None:
            raise RuntimeError("会话尚未启动")
        if self._lock.locked():
            raise RuntimeError("正在执行中，等本轮结束或急停后再切换")
        old = self.cfg.llm.reasoning_effort
        self.cfg.llm.reasoning_effort = level  # type: ignore[assignment]
        try:
            handle = create_llm(self.cfg.llm)
            graph = build_graph(self.ctx, handle.chat, self._tools, self.cfg)
        except Exception:
            self.cfg.llm.reasoning_effort = old
            raise
        self.graph = graph
        self.status.update(
            reasoning_effort=level,
            model=handle.meta.model,
            provider=handle.meta.provider,
            supports_vision=handle.meta.supports_vision,
            notes=handle.meta.notes,
        )
        await self.emit(Event.status(**self.status.to_dict()))

    async def close(self) -> None:
        self._confirm.reject_all()
        if self.robot is not None:
            await self.robot.close()
        self._started = False

    def subscribe(self) -> asyncio.Queue[Event]:
        q: asyncio.Queue[Event] = asyncio.Queue(maxsize=1000)
        self._subscribers.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue[Event]) -> None:
        self._subscribers.discard(q)

    async def emit(self, ev: Event) -> None:
        """广播给所有在线连接；某个连接卡住时丢它最旧的事件，绝不阻塞 agent。"""
        for q in list(self._subscribers):
            if q.full():
                try:
                    q.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            try:
                q.put_nowait(ev)
            except asyncio.QueueFull:
                pass

    # ---------------- 用户输入 ----------------
    async def user_say(self, text: str, attach_image: bool | None = None) -> None:
        if not self._started:
            await self.emit(Event.error("会话未启动", "Session.start() 还没成功"))
            return
        if self._lock.locked():
            await self.emit(Event.error("正在执行中", "上一个动作还没结束。可以先按急停，或等它完成。"))
            return

        async with self._lock:
            self.status.busy = True
            self.ctx.cancel.clear()  # 新一轮开始，清掉上次的急停标志
            await self.emit(Event.user(text))

            want_img = self.cfg.vision.attach_on_user_turn if attach_image is None else attach_image
            content = await self._build_user_content(text, want_img)
            human = HumanMessage(content=content)
            self.messages.append(human)

            try:
                result = await self.graph.ainvoke(
                    {"messages": self.messages},
                    config={"recursion_limit": max(25, self.cfg.llm.max_rounds * 4)},
                )
                self.messages = list(result.get("messages", self.messages))
                self.status.turns += 1
                await self.emit(Event.done(True))
            except Exception as exc:  # noqa: BLE001
                log.exception("agent 运行失败")
                await self.emit(
                    Event.error(
                        "agent 运行失败",
                        str(exc)[:500],
                        "这一轮已中断，车已停。可以重说一次指令，或先看「活动」面板里最后一步的结果。",
                    )
                )
                await self.emit(Event.done(False, str(exc)[:200]))
            finally:
                self.status.busy = False
                await self._safe_stop()

    async def _build_user_content(self, text: str, with_image: bool):
        """用户消息：文本 +（可选）当前画面。让模型一上来就"看见"。"""
        if not with_image or not self.status.supports_vision or self.robot is None:
            return text
        try:
            snap = await self.robot.snapshot()
        except Exception:  # noqa: BLE001
            return text
        imgs: list[bytes] = []
        if snap.image_jpeg:
            imgs.append(snap.image_jpeg)
        if self.cfg.vision.include_lidar and snap.lidar_jpeg:
            imgs.append(snap.lidar_jpeg)
        if not imgs:
            return text
        note = ""
        if snap.image_jpeg:
            cam = (snap.extra or {}).get("camera") or {}
            if cam.get("undistorted"):
                fov = cam.get("fov_x_deg")
                note = f"（附前视相机画面：已去畸变，水平视场 {fov:.0f}°，中心=正前方）" if fov else "（附前视相机画面：已去畸变）"
            else:
                note = "（附前视相机画面）"
        if self.cfg.vision.include_lidar and snap.lidar_jpeg:
            note += "（另附雷达俯视图）"
        parts: list[dict] = [{"type": "text", "text": (text or "（请根据画面判断该怎么做）") + note}]
        for b in imgs:
            parts.append(
                {
                    "type": "image_url",
                    "image_url": {
                        "url": "data:image/jpeg;base64," + base64.b64encode(b).decode("ascii"),
                        "detail": "low",
                    },
                }
            )
        return parts

    # ---------------- 控制面 ----------------
    async def estop(self, reason: str = "操作员按下急停") -> None:
        if self.ctx:
            self.ctx.cancel.set()
        if self.robot:
            await self.robot.estop()
        await self.emit(Event.status(**{**self.status.to_dict(), "estop": True}))
        await self.emit(Event.assistant(f"🛑 {reason}，已停车。"))

    def frame_for(self, call_id: str) -> bytes | None:
        """工具当时看到的画面（没存过就返回 None）。"""
        return self.ctx.frames.get(call_id) if self.ctx else None

    def pending_info(self) -> dict:
        return self._confirm.pending_info()

    def resolve_confirm(self, request_id: str, approved: bool) -> bool:
        ok = self._confirm.resolve(request_id, approved)
        return ok

    def answer_question(self, request_id: str, answer: str) -> bool:
        return self._confirm.answer(request_id, answer)

    async def _safe_stop(self) -> None:
        """一轮结束后确保车是停的（工具内部已经 estop，这里是最后一道保险）。"""
        try:
            if self.robot:
                await self.robot.estop()
        except Exception:  # noqa: BLE001
            log.warning("收尾停车失败", exc_info=True)

    # ---------------- 画面（给 UI 顶栏的实时画面） ----------------
    async def latest_frame(self, max_age_s: float | None = None) -> bytes | None:
        if self.robot is None:
            return None
        hz = max(0.2, self.cfg.web.live_view_hz)
        now = time.monotonic()
        ts, cached = self._frame_cache
        if max_age_s is None and now - ts < 1.0 / hz:
            return cached
        try:
            snap = await self.robot.snapshot()
        except Exception:  # noqa: BLE001
            return cached
        self._frame_cache = (now, snap.image_jpeg)
        return snap.image_jpeg

    def history(self) -> list[dict]:
        """把对话历史压成 UI 可直接渲染的列表（不含图片本体）。

        刷新页面后前端拉一次，就不会"一刷新对话全没了"。
        """
        from langchain_core.messages import AIMessage as _AI
        from langchain_core.messages import HumanMessage as _Human
        from langchain_core.messages import ToolMessage as _Tool

        out: list[dict] = []
        for m in self.messages:
            if isinstance(m, _Human):
                if isinstance(m.content, str):
                    txt = m.content
                else:
                    parts = [b.get("text", "") for b in m.content if isinstance(b, dict) and b.get("type") == "text"]
                    n_img = sum(1 for b in m.content if isinstance(b, dict) and b.get("type") == "image_url")
                    txt = "".join(parts) + (f"（含 {n_img} 张图）" if n_img else "")
                out.append({"kind": "user", "text": txt})
            elif isinstance(m, _AI):
                if m.content:
                    out.append({"kind": "assistant", "text": str(m.content)})
                extra = getattr(m, "additional_kwargs", {}) or {}
                if extra.get("round_limit"):
                    # 刷新页面后要能重建"继续"按钮，所以记进历史
                    out.append(
                        {
                            "kind": "limit",
                            "rounds": extra.get("round_limit"),
                            "max_rounds": extra.get("round_limit_max"),
                        }
                    )
                for tc in (m.tool_calls or []):
                    out.append(
                        {
                            "kind": "tool_call",
                            "call_id": tc.get("id", ""),
                            "name": tc.get("name", ""),
                            "args": tc.get("args", {}),
                        }
                    )
            elif isinstance(m, _Tool):
                if isinstance(m.content, str):
                    txt = m.content
                else:
                    # ToolMessage 内容永远是内容块列表：要把文本拼回来，图只报数量
                    txt = "".join(
                        b.get("text", "") for b in m.content if isinstance(b, dict) and b.get("type") == "text"
                    )
                    n_img = sum(
                        1
                        for b in m.content
                        if isinstance(b, dict) and b.get("type") in ("image_url", "image")
                    )
                    if n_img:
                        txt += f"（含 {n_img} 张图）"
                out.append(
                    {
                        "kind": "tool_result",
                        "call_id": m.tool_call_id,
                        "name": m.name or "",
                        "text": str(txt)[:400],
                        "ok": getattr(m, "status", "success") != "error",
                        "duration_s": (getattr(m, "additional_kwargs", {}) or {}).get("duration_s"),
                    }
                )
        return out

    async def snapshot_dict(self) -> dict:
        if self.robot is None:
            return {}
        try:
            return (await self.robot.snapshot()).describe()
        except Exception:  # noqa: BLE001
            return {}
