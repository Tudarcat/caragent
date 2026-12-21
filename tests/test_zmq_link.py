"""ZMQLink 的 obs→snapshot 转换。

这条路径以前只有真车（有 scan）才会走到，用 fake 跑测试永远发现不了问题——
上一次就是 `clr` 在雷达渲染分支里被引用、但赋值在后面，报 UnboundLocalError，
表现成"agent 起来了但看不到画面"。
"""

from __future__ import annotations

import time

import numpy as np

from caragent.config import load_config
from caragent.robot.zmq_link import ZMQLink


def _obs(n: int = 720) -> dict:
    ang_min, inc = -np.pi, 2 * np.pi / n
    ranges = np.full(n, 8.0, dtype=np.float32)
    ang = ang_min + np.arange(n) * inc
    ranges[np.abs(ang) < np.radians(20)] = 1.05          # 前方 1.05 m
    ranges[np.abs(ang - np.pi / 2) < np.radians(20)] = 2.0
    ranges[np.abs(ang + np.pi / 2) < np.radians(20)] = 0.31
    ranges[np.abs(np.abs(ang) - np.pi) < np.radians(20)] = 3.1   # 后方 3.1 m
    return {
        "t": time.time(),
        "image_jpeg": b"\xff\xd8fakejpeg\xff\xd9",
        "scan": {"ranges": ranges, "angle_min": ang_min, "angle_increment": inc},
        "v": 0.0,
        "w": 0.0,
        "pose": {
            "x": 1.0, "y": 2.0, "yaw": 0.5,
            "clearance": {"front": 1.05, "left": 2.0, "right": 0.31, "rear": 3.1},
        },
    }


async def test_snapshot_converts_obs_with_scan():
    """有 scan 的 obs（真车情形）必须能转成快照，且四向净空都对。"""
    cfg = load_config()
    link = ZMQLink(cfg.robot)
    link._latest = _obs()
    link._latest_at = time.monotonic()

    s = await link.snapshot()
    assert s.front_m == 1.05
    assert s.left_m == 2.0
    assert s.right_m == 0.31
    assert s.rear_m == 3.1
    assert s.x == 1.0 and s.y == 2.0 and s.yaw == 0.5
    assert s.lidar_jpeg, "应该渲染出雷达图"
    assert s.stale is False


async def test_snapshot_survives_missing_clearance():
    """老桥接没有 rear 字段时，不能崩，rear 退化成 inf。"""
    cfg = load_config()
    link = ZMQLink(cfg.robot)
    obs = _obs()
    obs["pose"]["clearance"] = {"front": 1.0, "left": 1.0, "right": 1.0}
    link._latest = obs
    link._latest_at = time.monotonic()

    s = await link.snapshot()
    assert s.rear_m == float("inf")
    assert s.front_m == 1.0


async def test_snapshot_without_scan_still_works():
    """还没收到雷达时也不能崩（启动瞬间就是这种状态）。"""
    cfg = load_config()
    link = ZMQLink(cfg.robot)
    obs = _obs()
    obs["scan"] = {"ranges": np.zeros(0, dtype=np.float32), "angle_min": -3.14, "angle_increment": 0.01}
    link._latest = obs
    link._latest_at = time.monotonic()

    s = await link.snapshot()
    assert s.lidar_jpeg is None
    assert s.front_m == 1.05


def _calib_from_file() -> dict:
    import yaml

    return yaml.safe_load(open("config/camera.yaml", encoding="utf-8"))


def _valid_jpeg() -> bytes:
    import io

    from PIL import Image

    arr = np.full((480, 640, 3), 120, dtype=np.uint8)
    buf = io.BytesIO()
    Image.fromarray(arr).save(buf, format="JPEG", quality=85)
    return buf.getvalue()


async def test_snapshot_undistorts_with_live_camera_info():
    """桥接转发 /camera_info 时，快照里的图像应已去畸变，且元信息完整。"""
    cfg = load_config()
    link = ZMQLink(cfg.robot)
    obs = _obs()
    obs["image_jpeg"] = _valid_jpeg()
    obs["camera"] = _calib_from_file()
    link._latest = obs
    link._latest_at = time.monotonic()

    s = await link.snapshot()
    cam = s.extra["camera"]
    assert cam["undistorted"] is True
    assert cam["available"] is True
    assert cam["source"] == "camera_info"
    assert cam["fov_x_deg"] > 0
    assert s.image_jpeg and s.image_jpeg != obs["image_jpeg"]
    # describe()（也就是 /api/status 和 car_state 看到的那份）要带上相机信息
    assert s.describe()["camera"]["undistorted"] is True


async def test_snapshot_uses_fallback_camera_file():
    """没有 /camera_info 时退到 config/camera.yaml，不能是原图。"""
    cfg = load_config()
    link = ZMQLink(cfg.robot)
    link.camera_file = "config/camera.yaml"
    obs = _obs()
    obs["image_jpeg"] = _valid_jpeg()
    link._latest = obs
    link._latest_at = time.monotonic()

    s = await link.snapshot()
    cam = s.extra["camera"]
    assert cam["undistorted"] is True
    assert "camera.yaml" in cam["source"]


async def test_snapshot_undistort_disabled_keeps_raw():
    cfg = load_config()
    link = ZMQLink(cfg.robot)
    from caragent.robot.camera import Undistorter

    link._undistorter = Undistorter(alpha=0.0, enabled=False)
    obs = _obs()
    obs["image_jpeg"] = _valid_jpeg()
    obs["camera"] = _calib_from_file()
    link._latest = obs
    link._latest_at = time.monotonic()

    s = await link.snapshot()
    assert s.image_jpeg == obs["image_jpeg"]
    assert s.extra["camera"]["available"] is True
    assert s.extra["camera"]["undistorted"] is False
