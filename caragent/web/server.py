"""FastAPI 服务：只做"搬运"，不含任何 agent 逻辑。

    POST /api/chat      用户说一句话（立即返回，后台跑）
    GET  /api/events    SSE 事件流（delta / tool_call / tool_result / confirm ...）
    POST /api/confirm   允许/拒绝危险动作
    POST /api/answer    回答 agent 的提问
    POST /api/estop     急停
    GET  /api/frame     实时画面（JPEG，前端 2Hz 轮询）
    GET  /api/status    状态快照（模型、链路、车况）

为什么用 SSE 而不是 WebSocket：事件是**单向**的（服务器→浏览器），
用户的输入走普通 POST。SSE 自带断线重连、实现简单、调试时 `curl` 就能看。
"""

from __future__ import annotations

import asyncio
import json
import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel, Field

from ..config import load_config
from ..events import Event
from ..session import Session

log = logging.getLogger(__name__)
STATIC_DIR = Path(__file__).parent / "static"


class ChatIn(BaseModel):
    text: str = Field(min_length=1, max_length=4000)
    attach_image: bool | None = None


class ConfirmIn(BaseModel):
    request_id: str
    approved: bool


class AnswerIn(BaseModel):
    request_id: str
    answer: str = Field(default="", max_length=2000)


class ReasoningIn(BaseModel):
    level: str


def create_app(session: Session | None = None) -> FastAPI:
    cfg = load_config()
    state: dict = {"session": session, "startup_error": None}

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        sess = state["session"] or Session(cfg)
        state["session"] = sess
        try:
            await sess.start()
        except Exception as exc:  # noqa: BLE001
            # 启动失败也要把服务拉起来：UI 上要能看到"为什么失败"
            log.exception("会话启动失败")
            state["startup_error"] = f"{type(exc).__name__}: {exc}"
            await sess.emit(Event.error("启动失败", state["startup_error"]))
        yield
        await sess.close()

    app = FastAPI(title="caragent", version="0.1.0", lifespan=lifespan)
    app.state.cfg = cfg
    app.state.holder = state

    def sess() -> Session:
        s = state["session"]
        if s is None:
            raise HTTPException(503, "会话尚未初始化")
        return s

    def frontend_config(si) -> dict:
        """前端需要的运行参数（阈值由后端配置决定，前端不写死）。"""
        c = si.cfg
        return {
            "robot_link": c.robot.link,
            "linear_max": c.robot.linear_max,
            "angular_max": c.robot.angular_max,
            "confirm_enabled": c.tools.confirm.enabled,
            "stop_front_m": c.tools.drive.stop_front_m,
            "stop_rear_m": c.tools.drive.stop_rear_m,
            "slow_front_m": c.tools.drive.slow_front_m,
            "slow_speed_mps": c.tools.drive.slow_speed_mps,
        }

    # ---------------- 页面 ----------------
    @app.get("/")
    async def index():
        """把首屏状态直接注入 HTML：刷新时不会先看到一排占位符再跳变。"""
        f = STATIC_DIR / "index.html"
        if not f.exists():
            return JSONResponse({"error": "找不到前端文件"}, status_code=500)
        si = state["session"]
        html = f.read_text(encoding="utf-8")
        if si is not None:
            boot = {
                "status": {**si.status.to_dict(), "startup_error": state.get("startup_error")},
                "snapshot": await si.snapshot_dict(),
                "history": si.history(),
                "pending": si.pending_info(),
                "config": frontend_config(si),
            }
            # 注意 </script> 转义：history 里可能有用户输入的任意文本
            payload = json.dumps(boot, ensure_ascii=False).replace("</", "<\\/")
            html = html.replace("<!--BOOT-->", f"<script>window.__CARAGENT_BOOT__={payload};</script>")
        return HTMLResponse(html)

    @app.get("/static/{name}")
    async def static_file(name: str):
        f = STATIC_DIR / name
        if not f.is_file() or not f.resolve().is_relative_to(STATIC_DIR.resolve()):
            raise HTTPException(404)
        return FileResponse(f)

    # ---------------- 状态 ----------------
    @app.get("/api/status")
    async def api_status():
        s = sess()
        d = s.status.to_dict()
        d["startup_error"] = state.get("startup_error")
        d["snapshot"] = await s.snapshot_dict()
        d["pending"] = s.pending_info()
        d["config"] = frontend_config(s)
        return d

    @app.post("/api/reasoning")
    async def api_reasoning(body: ReasoningIn):
        """切换大模型推理强度：low / medium / high。"""
        s = sess()
        if s.status.busy:
            raise HTTPException(409, "正在执行中，等本轮结束或急停后再切换")
        try:
            await s.set_reasoning_effort(body.level)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(409, str(exc)) from exc
        return {"ok": True, "reasoning_effort": s.status.reasoning_effort}

    # ---------------- 对话 ----------------
    @app.post("/api/chat")
    async def api_chat(body: ChatIn):
        s = sess()
        if s.status.busy:
            raise HTTPException(409, "正在执行中，请等待或先急停")
        # 后台跑，立刻返回：一轮可能几十秒
        asyncio.create_task(s.user_say(body.text, body.attach_image))
        return {"ok": True}

    @app.get("/api/history")
    async def api_history():
        return {"history": sess().history()}

    @app.post("/api/reset")
    async def api_reset():
        s = sess()
        if s.status.busy:
            raise HTTPException(409, "正在执行中，不能清空")
        s.messages = []
        s.status.turns = 0
        await s.emit(Event.assistant("（对话已清空，车况与连接保持不变）"))
        return {"ok": True}

    # ---------------- 事件流 ----------------
    @app.get("/api/events")
    async def api_events(request: Request):
        s = sess()

        async def gen():
            q = s.subscribe()          # 独立队列：不会有上一轮的积压事件
            try:
                # 首帧就把车况一起带上：避免刷新后先看到一排"—"再跳变
                first = {**s.status.to_dict(), "snapshot": await s.snapshot_dict()}
                yield _sse({"type": "status", "data": first, "ts": 0})
                while True:
                    if await request.is_disconnected():
                        break
                    try:
                        ev = await asyncio.wait_for(q.get(), timeout=15.0)
                    except asyncio.TimeoutError:
                        yield ": ping\n\n"  # 心跳，防中间层掐断
                        continue
                    yield _sse(ev.to_dict())
            finally:
                s.unsubscribe(q)

        return StreamingResponse(
            gen(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "Connection": "keep-alive"},
        )

    # ---------------- 人工介入 ----------------
    @app.post("/api/confirm")
    async def api_confirm(body: ConfirmIn):
        ok = sess().resolve_confirm(body.request_id, body.approved)
        return {"ok": ok}

    @app.post("/api/answer")
    async def api_answer(body: AnswerIn):
        ok = sess().answer_question(body.request_id, body.answer)
        return {"ok": ok}

    @app.post("/api/estop")
    async def api_estop():
        await sess().estop()
        return {"ok": True}

    # ---------------- 实时画面 ----------------
    @app.get("/api/frame")
    async def api_frame():
        s = sess()
        jpeg = await s.latest_frame()
        if not jpeg:
            return Response(status_code=204)
        return Response(content=jpeg, media_type="image/jpeg", headers={"Cache-Control": "no-store"})

    @app.get("/api/frame/{call_id}.jpg")
    async def api_frame_of_tool(call_id: str):
        """工具当时真正看到的画面（用于在活动轨迹里贴缩略图）。"""
        jpeg = sess().frame_for(call_id)
        if not jpeg:
            return Response(status_code=204)
        return Response(content=jpeg, media_type="image/jpeg",
                        headers={"Cache-Control": "private, max-age=600"})

    @app.get("/api/tools")
    async def api_tools():
        """把工具签名暴露给 UI（"能力面板"），也方便调试。"""
        from ..tools import TOOL_DESCRIPTIONS, TOOL_NAMES

        return {"tools": [{"name": n, "description": TOOL_DESCRIPTIONS.get(n, "")} for n in TOOL_NAMES]}

    return app


def _sse(payload: dict) -> str:
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


app = create_app()
