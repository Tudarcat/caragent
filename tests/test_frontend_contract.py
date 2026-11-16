"""前端与后端的契约测试（不需要浏览器）。

本机没法 headless 截图（firefox 在 niri 下拿不到 framebuffer），所以用静态分析
代替：
1. `app.js` 里 `$("xxx")` 引用的每个 id，`index.html` 里必须真的存在
   —— 这是 UI 白屏最常见的原因（拼错一个 id，`$()` 返回 null，脚本直接崩）。
2. 前端调用的每个接口，后端必须真的有对应路由。
3. SSE 事件类型：前端处理的分支 ⊆ 后端会发的事件类型。
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from caragent.events import Event
from caragent.web.server import create_app

STATIC = Path(__file__).resolve().parent.parent / "caragent" / "web" / "static"


def _read(name: str) -> str:
    return (STATIC / name).read_text(encoding="utf-8")


def test_all_js_id_references_exist_in_html():
    html = _read("index.html")
    js = _read("app.js")
    html_ids = set(re.findall(r'id="([^"]+)"', html))
    js_ids = set(re.findall(r'\$\("([^"]+)"\)', js))
    missing = js_ids - html_ids
    assert not missing, f"app.js 引用了 index.html 里不存在的 id: {sorted(missing)}"
    # 反向：HTML 里有多余的 id 不算错（可能给 CSS 用），这里只查一边


def test_frontend_calls_exist_in_backend():
    """前端 fetch 的路径必须能在后端找到（含路径参数）。"""
    js = _read("app.js")
    called = set(re.findall(r'fetch\("(/api/[^"?]+)', js))
    called |= {re.sub(r"\$\{[^}]+\}", "{x}", c) for c in called}

    app = create_app()
    routes = set()
    for r in app.routes:
        p = getattr(r, "path", None)
        if p:
            routes.add(p)

    def norm(p: str) -> str:
        return re.sub(r"\{[^}]+\}", "{x}", p)

    route_norm = {norm(r) for r in routes}
    missing = {norm(c) for c in called} - route_norm
    assert not missing, f"前端调用了后端不存在的接口: {sorted(missing)}；现有: {sorted(route_norm)}"


def test_sse_event_types_handled_by_frontend():
    """后端会发的每种事件，前端 switch 里都应该有分支（否则用户看不到反馈）。"""
    js = _read("app.js")
    handled = set(re.findall(r'case "([a-z_]+)":', js))
    # 后端 Event 工厂产出的类型
    produced = {
        "status", "user", "assistant_delta", "thinking_delta", "assistant", "tool_call",
        "tool_result", "confirm_request", "confirm_resolved", "question_request",
        "question_resolved", "error", "done",
    }
    missing = produced - handled
    assert not missing, f"前端没有处理这些事件: {sorted(missing)}"


def test_event_factories_produce_declared_types():
    """Event 的工厂方法产生的 type 必须在 EventType 字面量里。"""
    from typing import get_args

    from caragent.events import EventType

    allowed = set(get_args(EventType))
    samples = [
        Event.status(a=1), Event.user("hi"), Event.delta("x"), Event.assistant("y"),
        Event.tool_call("id", "car_move", {}), Event.tool_result("id", "car_move", {}, 0.1),
        Event.confirm_request("r", "car_move", {}, "why", 10),
        Event.confirm_resolved("r", True, "operator"),
        Event.question_request("q", "?", ["a"], 10), Event.question_resolved("q", "a", "operator"),
        Event.error("e"), Event.done(True),
    ]
    for ev in samples:
        assert ev.type in allowed, f"{ev.type} 不在 EventType 里"
        assert isinstance(ev.to_dict()["data"], dict)


def test_flash_targets_exist_in_html():
    """对话结论要锚定到仪表：FIELD_RULES 里引用的每个 cell id 都必须真实存在。"""
    import re as _re

    js = _read("app.js")
    html = _read("index.html")
    html_ids = set(_re.findall(r'id="([^"]+)"', html))
    block = js[js.index("const FIELD_RULES"): js.index("function anchorToInstruments")]
    targets = set(_re.findall(r'"(tel-[a-z]+)"', block))
    assert targets, "FIELD_RULES 里没找到任何 tel-* 目标"
    missing = targets - html_ids
    assert not missing, f"高亮目标在 HTML 里不存在: {sorted(missing)}"


def test_no_hardcoded_absolute_urls_in_frontend():
    """前端不能写死 host:port（换端口就废了）。"""
    js = _read("app.js")
    assert "127.0.0.1" not in js
    assert "localhost" not in js
