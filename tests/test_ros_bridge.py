"""桥接的降级行为：相机挂了，雷达/里程计仍应继续发布。"""

from __future__ import annotations

import pickle
import time
from types import SimpleNamespace

import numpy as np

from ros.ros_bridge import Bridge


class _Logger:
    def __init__(self):
        self.warnings = []

    def info(self, *a, **k):
        pass

    def warn(self, *a, **k):
        self.warnings.append(a[0] if a else "")


class _Node:
    def __init__(self):
        self.log = _Logger()

    def get_logger(self):
        return self.log


class _Pub:
    def __init__(self):
        self.frames = []

    def send_multipart(self, parts):
        self.frames.append(parts)


def _bridge(image_age: float) -> Bridge:
    b = Bridge.__new__(Bridge)
    b.args = SimpleNamespace(stale=1.0)
    n = 16
    b.scan = {"ranges": np.full(n, 2.0, dtype=np.float32), "angle_min": -np.pi, "angle_increment": 2 * np.pi / n}
    b.img_bytes = b"jpeg-bytes"
    b.img_t = time.time() - image_age
    b.node = _Node()
    b.pub = _Pub()
    b.v = 0.0
    b.w = 0.0
    b.x = 0.0
    b.y = 0.0
    b.yaw = 0.0
    b.v_cmd = 0.0
    b.w_cmd = 0.0
    b.last_pub_t = 0.0
    b.camera = None
    return b


def _obs(b: Bridge) -> dict:
    b._tick_publish()
    assert b.pub.frames, "应该已经发布了一帧 obs"
    return pickle.loads(b.pub.frames[-1][1])


def test_publishes_telemetry_when_image_is_stale():
    b = _bridge(image_age=10.0)
    obs = _obs(b)
    assert obs["image_jpeg"] is None
    assert obs["image_age_s"] >= 9
    assert obs["scan"]["ranges"].shape == (16,)
    assert obs["pose"]["clearance"]["front"] == 2.0
    assert any("图像不可用" in w for w in b.node.log.warnings)


def test_includes_image_when_fresh():
    b = _bridge(image_age=0.1)
    obs = _obs(b)
    assert obs["image_jpeg"] == b"jpeg-bytes"
    assert obs["image_age_s"] < 1.0


def test_waits_for_lidar_but_not_for_image():
    b = _bridge(image_age=0.1)
    b.scan = None
    b._tick_publish()
    assert not b.pub.frames, "没有雷达时不应该发布（安全数据缺失）"
