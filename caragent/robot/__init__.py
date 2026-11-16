"""连接层工厂：按配置创建 fake 或 zmq 连接。"""

from __future__ import annotations

from .base import (
    RobotLink,
    RobotSnapshot,
    bgr_from_jpeg,
    clamp,
    jpeg_from_bgr,
    project_travel,
    wrap_angle,
    yaw_delta,
)
from .fake_link import FakeLink
from .zmq_link import ZMQLink

__all__ = [
    "RobotLink",
    "RobotSnapshot",
    "create_link",
    "FakeLink",
    "ZMQLink",
    "clamp",
    "wrap_angle",
    "yaw_delta",
    "project_travel",
    "jpeg_from_bgr",
    "bgr_from_jpeg",
]


def create_link(robot_cfg) -> RobotLink:
    """robot.link = fake | zmq"""
    if robot_cfg.link == "fake":
        return FakeLink(robot_cfg)
    if robot_cfg.link == "zmq":
        return ZMQLink(robot_cfg)
    raise ValueError(f"未知的 robot.link: {robot_cfg.link!r}（可选 fake / zmq）")
