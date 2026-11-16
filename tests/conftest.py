"""共享测试夹具：假车 + 假 LLM + 可观察事件的上下文。

原则：**测试不依赖网络、不花 token、不依赖真车**。
所以用的是 FakeLink（本地仿真走廊）+ ScriptedChatModel（脚本化模型）。
"""

from __future__ import annotations

import asyncio

import pytest

from caragent.config import (
    AppConfig,
    FakeLinkConfig,
    LLMConfig,
    RobotConfig,
    ToolsConfig,
    VisionConfig,
)
from caragent.events import Event
from caragent.llm.fake import FakeProvider
from caragent.robot.fake_link import FakeLink
from caragent.tools import ConfirmBroker, ToolContext, make_tools


class Recorder:
    """收集事件的假 emit。"""

    def __init__(self) -> None:
        self.events: list[Event] = []

    async def __call__(self, ev: Event) -> None:
        self.events.append(ev)

    def of(self, type_: str) -> list[Event]:
        return [e for e in self.events if e.type == type_]


async def wait_event(rec: Recorder, type_: str, timeout: float = 5.0) -> Event:
    """等某个事件出现（轮询，简单可靠）。"""
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while loop.time() < end:
        found = rec.of(type_)
        if found:
            return found[-1]
        await asyncio.sleep(0.01)
    raise TimeoutError(f"没有等到事件 {type_}；已有：{[e.type for e in rec.events]}")


@pytest.fixture(autouse=True)
def _hermetic_env(monkeypatch):
    """所有测试强制走假模型 + 假车，不读真实配置、不联网、不花钱。

    这样 `pytest` 在任何机器、任何环境变量下结果都一致。
    """
    from caragent.config import load_config

    monkeypatch.setenv("CARAGENT_LLM_PROVIDER", "fake")
    monkeypatch.setenv("CARAGENT_ROBOT_LINK", "fake")
    load_config.cache_clear()
    yield
    load_config.cache_clear()


@pytest.fixture
def fake_cfg() -> AppConfig:
    cfg = AppConfig()
    cfg.robot = RobotConfig(
        link="fake",
        linear_max=0.30,
        angular_max=0.90,
        fake=FakeLinkConfig(corridor_length_m=12.0, corridor_width_m=1.8, latency_ms=0.0),
    )
    cfg.tools = ToolsConfig()
    cfg.vision = VisionConfig()
    cfg.llm = LLMConfig(provider="fake", model="script")
    return cfg


@pytest.fixture
async def link(fake_cfg):
    lk = FakeLink(fake_cfg.robot)
    await lk.start()
    yield lk
    await lk.close()


@pytest.fixture
async def ctx(fake_cfg, link):
    rec = Recorder()
    c = ToolContext(
        robot=link,
        robot_cfg=fake_cfg.robot,
        tools_cfg=fake_cfg.tools,
        vision_cfg=fake_cfg.vision,
        emit=rec,
        confirm=ConfirmBroker(rec, timeout_s=1.0),
    )
    c.recorder = rec  # type: ignore[attr-defined]
    yield c


@pytest.fixture
def tools(ctx):
    return {t.name: t for t in make_tools(ctx)}


@pytest.fixture
def fake_llm(fake_cfg):
    return FakeProvider(fake_cfg.llm).build()
