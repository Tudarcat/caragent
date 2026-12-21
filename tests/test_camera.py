"""相机去畸变：标定读取、FOV 计算、失败兜底。"""

from __future__ import annotations

import io

import numpy as np
from PIL import Image

from caragent.robot.camera import Undistorter


def _jpeg(w: int = 640, h: int = 480) -> bytes:
    # 画几条直线，去畸变后形状不变（这里只验证流程与尺寸）
    arr = np.zeros((h, w, 3), dtype=np.uint8)
    arr[:, :] = (90, 120, 150)
    arr[h // 2 - 2 : h // 2 + 2, :] = (240, 240, 240)
    buf = io.BytesIO()
    Image.fromarray(arr).save(buf, format="JPEG", quality=85)
    return buf.getvalue()


def test_load_calibration_file_and_fov():
    u = Undistorter(alpha=0.0)
    assert u.load_file("config/camera.yaml") is True
    m = u.meta
    assert m["available"] is True
    assert m["width"] == 640 and m["height"] == 480
    assert m["model"] == "plumb_bob"
    # 实测这台相机 alpha=0 的整流后视场约 87.4° x 64.2°
    assert 80 <= m["fov_x_deg"] <= 95
    assert 55 <= m["fov_y_deg"] <= 75


def test_undistort_keeps_size_and_sets_meta():
    u = Undistorter(alpha=0.0)
    u.load_file("config/camera.yaml")
    raw = _jpeg()
    out, meta = u.apply(raw, quality=80)
    assert out is not None and out != raw
    img = Image.open(io.BytesIO(out))
    assert img.size == (640, 480)
    assert meta["undistorted"] is True
    assert meta["fov_x_deg"] > 0
    # 同一帧重复调用走缓存，结果对象一致
    out2, meta2 = u.apply(raw)
    assert out2 is out and meta2["undistorted"] is True


def test_disabled_returns_raw_but_keeps_metadata():
    u = Undistorter(alpha=0.0, enabled=False)
    u.load_file("config/camera.yaml")
    raw = _jpeg()
    out, meta = u.apply(raw)
    assert out is raw
    assert meta["undistorted"] is False
    assert meta["available"] is True


def test_garbage_jpeg_does_not_break_link():
    u = Undistorter(alpha=0.0)
    u.load_file("config/camera.yaml")
    raw = b"not a jpeg"
    out, meta = u.apply(raw)
    assert out is raw
    assert meta["undistorted"] is False
    assert "失败" in meta.get("reason", "")
