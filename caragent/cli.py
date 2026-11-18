"""命令行入口。

    caragent                     启动 Web UI（默认 127.0.0.1:8848）
    caragent --fake              强制用仿真车（不看配置文件）
    caragent --port 9000         换端口
    caragent --check             只做自检：配置 / key / 模型 / 链路 / 工具，不启动服务
    caragent --chat "往前 0.5 米" 不开浏览器，直接在终端跑一轮（调试用）
"""

from __future__ import annotations

import argparse
import os
import asyncio
import sys

from .config import config_path, load_config, mask_key, resolve_api_key


def _print_check(cfg) -> int:
    from .llm.registry import create_llm
    from .robot import create_link
    from .tools import build_schemas

    print("=" * 62)
    print("小车 agent 自检")
    print("=" * 62)
    print(f"配置文件      : {config_path()}")
    print(f"LLM provider  : {cfg.llm.provider}")
    print(f"LLM model     : {cfg.llm.model}")
    print(f"base_url      : {cfg.llm.base_url}")
    print(f"api key       : {mask_key(resolve_api_key(cfg.llm))}")
    print(f"robot link    : {cfg.robot.link}  (v<={cfg.robot.linear_max} m/s, w<={cfg.robot.angular_max} rad/s)")

    ok = True
    try:
        handle = create_llm(cfg.llm)
        m = handle.meta
        print(f"模型能力      : vision={m.supports_vision} tool_msg_vision={m.vision_in_tool_message}")
        print(f"              : {m.notes}")
    except Exception as exc:  # noqa: BLE001
        print(f"❌ 模型初始化失败: {type(exc).__name__}: {exc}")
        ok = False

    schemas = build_schemas(cfg.robot, cfg.tools.limits)
    print(f"工具          : {', '.join(schemas)} + car_state  （共 8 个）")

    async def _probe_link():
        link = create_link(cfg.robot, cfg.vision, cfg.tools)
        await link.start()
        try:
            snap = await link.snapshot()
            print(f"链路快照      : {snap.describe()}")
            print(f"              图像 {'有' if snap.image_jpeg else '无'} / 雷达图 {'有' if snap.lidar_jpeg else '无'}")
            return not snap.stale
        finally:
            await link.close()

    try:
        alive = asyncio.run(_probe_link())
        print(f"链路状态      : {'✅ 正常' if alive else '⚠️ 数据过期/未连接'}")
        ok = ok and alive
    except Exception as exc:  # noqa: BLE001
        print(f"❌ 链路失败: {type(exc).__name__}: {exc}")
        ok = False

    print("-" * 62)
    print("结论:", "✅ 可以启动" if ok else "⚠️ 有问题（见上）")
    return 0 if ok else 1


async def _chat_once(cfg, text: str) -> int:
    """终端里跑一轮，方便不开浏览器调试。"""
    from .events import Event
    from .session import Session

    sess = Session(cfg)
    await sess.start()

    async def drain():
        while True:
            ev = await sess.events.get()
            d = ev.data
            prefix = {
                "assistant_delta": "",
                "assistant": "\n🤖 ",
                "tool_call": "🔧 ",
                "tool_result": "   ↳ ",
                "error": "❌ ",
                "done": "\n—— 本轮结束 ——\n",
            }.get(ev.type, None)
            if prefix is None:
                continue
            if ev.type == "tool_call":
                print(f"\n🔧 {d.get('name')} {d.get('args')}")
            elif ev.type == "tool_result":
                r = d.get("result", {})
                print(f"   ↳ {'✓' if r.get('ok') else '✗'} {r.get('summary', '')[:160]}")
            elif ev.type == "assistant_delta":
                print(d.get("text", ""), end="", flush=True)
            elif ev.type == "assistant":
                print(f"\n🤖 {d.get('text', '')}")
            elif ev.type == "error":
                print(f"❌ {d.get('message')} {d.get('detail', '')}")
            elif ev.type == "done":
                print("\n—— 本轮结束 ——")
                return

    task = asyncio.create_task(drain())
    await sess.user_say(text)
    try:
        await asyncio.wait_for(task, timeout=180)
    except asyncio.TimeoutError:
        print("（超时）")
    await sess.close()
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="caragent", description="多模态 LLM 小车 agent")
    ap.add_argument("--config", default=None, help="配置文件路径")
    ap.add_argument("--fake", action="store_true", help="强制用仿真车（robot.link=fake）")
    ap.add_argument("--zmq", action="store_true", help="强制连实车（robot.link=zmq）")
    ap.add_argument("--port", type=int, default=None)
    ap.add_argument("--host", default=None)
    ap.add_argument("--check", action="store_true", help="只自检，不启动服务")
    ap.add_argument("--chat", default=None, help="终端里跑一轮后退出")
    args = ap.parse_args(argv)

    cfg = load_config(args.config)
    if args.fake:
        cfg.robot.link = "fake"
    if args.zmq:
        cfg.robot.link = "zmq"
    if args.port:
        cfg.web.port = args.port
    if args.host:
        cfg.web.host = args.host

    if args.check:
        return _print_check(cfg)
    if args.chat:
        return asyncio.run(_chat_once(cfg, args.chat))

    import uvicorn

    from .web.server import create_app

    app = create_app()
    url = f"http://{cfg.web.host}:{cfg.web.port}"
    print("=" * 62)
    print(f"小车 agent 启动中 …  {url}")
    print(f"  模型: {cfg.llm.provider}/{cfg.llm.model}   链路: {cfg.robot.link}")
    print("  提示: 空格键急停；--check 可先自检")
    print("=" * 62)
    # SSE 是长连接，uvicorn 的优雅退出会一直等它断——导致 SIGTERM 杀不掉、只能 -9。
    # 这里给一个硬退出兜底：收到信号后最多等 2 秒。
    import signal
    import threading

    def _force_exit(signum, _frame):
        print(f"\n收到信号 {signum}，2 秒内退出…（SSE 长连接不会阻塞）", flush=True)
        threading.Timer(2.0, lambda: os._exit(0)).start()

    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            signal.signal(sig, _force_exit)
        except Exception:  # noqa: BLE001
            pass

    # 注意：uvicorn 在 startup 时**会覆盖**上面装的自定义 signal handler，
    # 所以真正管用的是它自己的优雅退出超时。SSE 是长连接，不设这个会一直等。
    uvicorn.run(
        app,
        host=cfg.web.host,
        port=cfg.web.port,
        log_level="info",
        timeout_graceful_shutdown=3,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
