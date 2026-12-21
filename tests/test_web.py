"""Web 层测试：HTTP 接口 + SSE 事件流 + 人工确认闭环。

用 FastAPI TestClient（同步），配合假模型和假车，不需要起服务器。
"""

from __future__ import annotations

import asyncio
import json
import time

import pytest
from fastapi.testclient import TestClient

from caragent.session import Session
from caragent.web.server import create_app


@pytest.fixture
def client():
    sess = Session()  # 环境变量里已是 fake/fake（见 conftest 的 cfg 默认值）
    app = create_app(sess)
    with TestClient(app) as c:
        c.session = sess  # 方便测试直接观察 Session 的广播
        yield c


def _drain_events(client, want: set[str], timeout: float = 30.0) -> list[dict]:
    """读 SSE 流直到出现 want 里的所有类型（或超时）。"""
    got: list[dict] = []
    seen: set[str] = set()
    start = time.time()
    with client.stream("GET", "/api/events") as r:
        assert r.status_code == 200
        assert r.headers["content-type"].startswith("text/event-stream")
        for line in r.iter_lines():
            if time.time() - start > timeout:
                break
            if not line or not line.startswith("data: "):
                continue
            ev = json.loads(line[6:])
            got.append(ev)
            seen.add(ev["type"])
            if want.issubset(seen):
                break
    return got


def test_index_and_static(client):
    r = client.get("/")
    assert r.status_code == 200 and "UGV-AGENT" in r.text
    assert client.get("/static/app.js").status_code == 200
    assert client.get("/static/style.css").status_code == 200
    # 路径穿越要挡住
    assert client.get("/static/../config.py").status_code == 404


def test_status_reports_model_and_link(client):
    d = client.get("/api/status").json()
    assert d["ready"] is True
    assert d["provider"] == "fake"
    assert d["link"] == "fake"
    assert "pose_m" in d["snapshot"]


def test_frame_returns_jpeg(client):
    r = client.get("/api/frame")
    assert r.status_code == 200
    assert r.headers["content-type"] == "image/jpeg"
    assert r.content[:2] == b"\xff\xd8"


def test_tools_endpoint_lists_all(client):
    names = {t["name"] for t in client.get("/api/tools").json()["tools"]}
    assert {"car_move", "car_drive", "car_turn", "car_look", "car_stop", "ask_human"} <= names


async def test_chat_produces_full_event_sequence(client):
    """一轮对话的完整事件序列（直接订阅 Session，避免 SSE 连接时序干扰）。"""
    q = client.session.subscribe()
    try:
        assert client.post("/api/chat", json={"text": "走一小段"}).status_code == 200
        evs = []
        while True:
            ev = await asyncio.wait_for(q.get(), timeout=30)
            evs.append(ev)
            if ev.type == "done":
                break
    finally:
        client.session.unsubscribe(q)

    types = [e.type for e in evs]
    assert types[0] == "user"
    assert types[-1] == "done"
    assert types.count("tool_call") == 3
    assert types.count("tool_result") == 3
    assert "assistant_delta" in types and "assistant" in types
    # tool_result 里不该带图像本体
    for e in evs:
        if e.type == "tool_result":
            assert "image_jpeg" not in json.dumps(e.data)


async def test_sse_first_event_is_status_with_snapshot(client):
    """新连接的首个事件必须是 status（含车况），这样前端不会先闪一排占位符。"""
    with client.stream("GET", "/api/events") as r:
        assert r.status_code == 200
        assert r.headers["content-type"].startswith("text/event-stream")
        for line in r.iter_lines():
            if line.startswith("data: "):
                ev = json.loads(line[6:])
                assert ev["type"] == "status"
                assert ev["data"]["snapshot"]["pose_m"] is not None
                break


async def test_late_subscriber_does_not_get_stale_events(client):
    """后连上的客户端不应该收到之前积压的旧事件（曾经的真实 bug）。"""
    client.post("/api/chat", json={"text": "走一段"})
    time.sleep(6)  # 让这一轮跑完
    q = client.session.subscribe()
    try:
        # 新订阅者应该拿不到任何历史事件
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(q.get(), timeout=0.5)
    finally:
        client.session.unsubscribe(q)


def test_estop_sets_cancel(client):
    assert client.post("/api/estop").status_code == 200
    assert client.get("/api/status").json()["ready"] is True


def test_chat_rejects_empty_text(client):
    assert client.post("/api/chat", json={"text": ""}).status_code == 422


def test_reset_clears_history(client):
    client.post("/api/chat", json={"text": "走"})
    _drain_events(client, {"done"})
    assert client.post("/api/reset").status_code == 200
    assert client.get("/api/status").json()["turns"] in (0, 1)


def test_history_keeps_tool_text(client):
    """刷新页面回放时，工具结果必须有真实文本（不能只剩"含图像"）。"""
    client.post("/api/chat", json={"text": "走一段"})
    _drain_events(client, {"done"})
    hist = client.get("/api/history").json()["history"]
    results = [h for h in hist if h["kind"] == "tool_result"]
    assert results
    assert any("位置" in r["text"] or "目标" in r["text"] or "已附上" in r["text"] for r in results)


def test_confirm_endpoint_unknown_id_returns_false(client):
    r = client.post("/api/confirm", json={"request_id": "nope", "approved": True})
    assert r.status_code == 200 and r.json()["ok"] is False


def test_reasoning_effort_switch(client):
    d = client.get("/api/status").json()
    assert d["reasoning_effort"] == "low"

    r = client.post("/api/reasoning", json={"level": "high"})
    assert r.status_code == 200, r.text
    assert r.json()["reasoning_effort"] == "high"
    assert client.get("/api/status").json()["reasoning_effort"] == "high"

    # 非法值给可读错误
    r = client.post("/api/reasoning", json={"level": "ultra"})
    assert r.status_code == 400
    assert "low" in r.text


def test_status_exposes_thresholds_for_frontend(client):
    """前端的阈值/限幅来自后端配置，不在 JS 里写死。"""
    cfg = client.get("/api/status").json()["config"]
    assert "stop_front_m" in cfg and "slow_front_m" in cfg
    assert cfg["stop_front_m"] > 0
