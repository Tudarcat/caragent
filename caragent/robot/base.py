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
    # 最近点方位角（度，车头=0，左正右负；None=无数据）
    front_at_deg: float | None = None
    left_at_deg: float | None = None
    right_at_deg: float | None = None
    rear_at_deg: float | None = None
    # 车体宽度走廊净空：None=链路没有提供（回退到 front_m/rear_m）；
    # inf=走廊内没有回波（大于量程，可通行）
    path_front_m: float | None = None
    path_rear_m: float | None = None
    path_half_width_m: float = 0.22
    # 12 个固定 30° 扇区 [{deg, m, at, n}, ...]（0°=前，左正）
    sectors: list[dict] = field(default_factory=list)
    # 以下仅供相机-雷达融合工具使用，不进 describe() / 不发给 LLM 文本
    scan: dict | None = None
    camera_calib: object | None = None
    tf_static: list[dict] = field(default_factory=list)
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
        if any(
            x is not None
            for x in (self.front_at_deg, self.left_at_deg, self.right_at_deg, self.rear_at_deg)
        ):
            d["clearance_at_deg"] = {
                "front": _round_angle(self.front_at_deg),
                "left": _round_angle(self.left_at_deg),
                "right": _round_angle(self.right_at_deg),
                "rear": _round_angle(self.rear_at_deg),
            }
        if self.path_front_m is not None or self.path_rear_m is not None:
            d["path"] = {
                "half_width_m": round(self.path_half_width_m, 2),
                "front_m": _round(self.path_front_m) if self.path_front_m is not None else None,
                "rear_m": _round(self.path_rear_m) if self.path_rear_m is not None else None,
            }
        if self.sectors:
            d["sectors"] = self.sectors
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


def _round_angle(v: float | None, nd: int = 1) -> float | None:
    if v is None or not math.isfinite(v):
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
