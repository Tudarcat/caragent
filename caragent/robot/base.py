"""与小车连接层的抽象。

agent 核心只认 `RobotLink` 这三个动作：
    snapshot()  拿一帧状态（含图像）
    cmd()       下发速度
    estop()     立刻停

这样 `fake_link`（本地仿真）和 `zmq_link`（接本项目 `ros/ros_bridge.py`）可以互换，
测试和实车走完全相同的上层代码。
"""

from __future__ import annotations

import math
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field

import numpy as np


@dataclass
class RobotSnapshot:
    """某一时刻的车况。所有长度单位 m、角度 rad、速度 m/s 与 rad/s。"""

    t: float = 0.0
    v: float = 0.0
    w: float = 0.0
    x: float = 0.0
    y: float = 0.0
    yaw: float = 0.0
    # 四个方向的净空（正前 / 左 / 右 / 正后），没测到就是 inf
    # 正后这一路是后加的：以前倒车完全没有净空保护，等于盲开
    front_m: float = math.inf
    left_m: float = math.inf
    right_m: float = math.inf
    rear_m: float = math.inf
    # 图像（JPEG 字节，直接能塞给 LLM）
    image_jpeg: bytes | None = None
    # 雷达俯视图（可选，vision.include_lidar 打开时才有）
    lidar_jpeg: bytes | None = None
    # 数据是否过期（链路断/仿真未启动）
    stale: bool = False
    extra: dict = field(default_factory=dict)

    def pose(self) -> tuple[float, float, float]:
        return self.x, self.y, self.yaw

    def describe(self) -> dict:
        """给 LLM 看的结构化描述（不含图像本体）。"""
        d = {
            "pose_m": {"x": round(self.x, 3), "y": round(self.y, 3), "yaw_deg": round(math.degrees(self.yaw), 1)},
            "velocity": {"linear_mps": round(self.v, 3), "angular_rps": round(self.w, 3)},
            "clearance_m": {
                "front": _round(self.front_m),
                "left": _round(self.left_m),
                "right": _round(self.right_m),
                "rear": _round(self.rear_m),
            },
            "stale": self.stale,
        }
        cam = (self.extra or {}).get("camera")
        if cam:
            d["camera"] = cam
        age = (self.extra or {}).get("age_s")
        if age is not None:
            d["age_s"] = age
        return d


def _round(v: float, nd: int = 2) -> float | None:
    if not math.isfinite(v):
        return None
    return round(v, nd)


class RobotLink(ABC):
    """所有连接实现的基类。"""

    def __init__(self, robot_cfg) -> None:  # caragent.config.RobotConfig
        self.cfg = robot_cfg

    async def start(self) -> None:  # noqa: B027 - 默认空实现
        """建立连接、启动后台线程/任务。"""

    @abstractmethod
    async def snapshot(self) -> RobotSnapshot:
        """取当前车况。实现应保证这个调用很快（<50ms），不做长时间等待。"""

    @abstractmethod
    async def cmd(self, linear: float, angular: float) -> None:
        """下发速度指令（调用方已负责 clamp）。"""

    async def estop(self) -> None:
        """立刻停止。默认实现是连发几次零速度。"""
        for _ in range(max(1, self.cfg.stop_repeat)):
            await self.cmd(0.0, 0.0)

    async def close(self) -> None:  # noqa: B027 - 默认空实现
        """关闭连接，释放资源。"""


def clamp(value: float, lo: float, hi: float) -> tuple[float, float]:
    """返回 (clamped_value, 被截掉的量)。截断量会在工具结果里如实报告。"""
    if value > hi:
        return hi, value - hi
    if value < lo:
        return lo, value - lo
    return value, 0.0


def wrap_angle(a: float) -> float:
    """把角度归一到 (-pi, pi]。"""
    return (a + math.pi) % (2 * math.pi) - math.pi


def yaw_delta(a0: float, a1: float) -> float:
    """从 a0 转到 a1 的最短角差（逆时针为正）。"""
    return wrap_angle(a1 - a0)


def project_travel(p0: tuple[float, float], yaw0: float, p1: tuple[float, float]) -> float:
    """在一段时间内沿初始朝向走过的距离（投影），用来判断闭环"走了多远"。

    用投影而不是直线距离：转弯时直线距离会偏小，投影更接近真实前进量。
    """
    dx, dy = p1[0] - p0[0], p1[1] - p0[1]
    return dx * math.cos(yaw0) + dy * math.sin(yaw0)


def _jpeg_rgb(img: np.ndarray, quality: int = 80) -> bytes:
    """RGB ndarray -> JPEG bytes（已经是 RGB，不再翻通道）。"""
    import io

    from PIL import Image

    buf = io.BytesIO()
    Image.fromarray(img.astype(np.uint8)).save(buf, format="JPEG", quality=int(quality))
    return buf.getvalue()


def jpeg_from_bgr(img: np.ndarray, quality: int = 80) -> bytes:
    """BGR ndarray -> JPEG bytes"""
    import io

    from PIL import Image

    rgb = img[:, :, ::-1] if img.shape[2] == 3 else img
    buf = io.BytesIO()
    Image.fromarray(rgb.astype(np.uint8)).save(buf, format="JPEG", quality=int(quality))
    return buf.getvalue()


def bgr_from_jpeg(data: bytes) -> np.ndarray:
    import io

    from PIL import Image

    img = Image.open(io.BytesIO(data)).convert("RGB")
    return np.asarray(img)[:, :, ::-1].copy()


def now() -> float:
    return time.monotonic()
