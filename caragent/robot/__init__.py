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


def create_link(robot_cfg, vision_cfg=None, tools_cfg=None) -> RobotLink:
    """robot.link = fake | zmq

    vision_cfg 决定雷达图怎么画（bev / strip、量程、安全圈半径）。
    """
    if robot_cfg.link == "fake":
        return FakeLink(robot_cfg)
    if robot_cfg.link == "zmq":
        link = ZMQLink(robot_cfg)
        if vision_cfg is not None:
            link.lidar_style = getattr(vision_cfg, "lidar_style", "bev")
            link.lidar_range_m = float(getattr(vision_cfg, "lidar_range_m", 6.0))
        if tools_cfg is not None:
            link.stop_m = float(tools_cfg.drive.stop_front_m)
            link.slow_m = float(tools_cfg.drive.slow_front_m)
        return link
    raise ValueError(f"未知的 robot.link: {robot_cfg.link!r}（可选 fake / zmq）")
