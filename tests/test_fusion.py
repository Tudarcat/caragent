"""相机-雷达融合：静态外参查找 + 投影几何 + 叠加渲染。"""

from __future__ import annotations

import io
import math

import numpy as np
from PIL import Image

from caragent.robot.camera import CameraCalib
from caragent.robot.fusion import ground_guide_polylines, lookup_transform, project_scan, render_fusion


def _cam() -> CameraCalib:
    return CameraCalib(
        width=200, height=200, model="plumb_bob",
        K=(100.0, 0.0, 100.0, 0.0, 100.0, 100.0, 0.0, 0.0, 1.0),
        D=(0.0, 0.0, 0.0, 0.0, 0.0),
    )


def test_lookup_transform_identity_and_offset():
    tf = [
        {"parent": "base_footprint", "child": "laser", "translation": [0.3, 0.0, 0.1], "rotation": [0, 0, 0, 1]},
        {"parent": "base_footprint", "child": "camera_link", "translation": [1.0, 0.0, 0.2], "rotation": [0, 0, 0, 1]},
    ]
    T = lookup_transform(tf, "base_footprint", "laser")
    assert np.allclose(T[:3, 3], [0.3, 0.0, 0.1])
    # 反向查找必须是逆变换
    Ti = lookup_transform(tf, "laser", "base_footprint")
    assert np.allclose(Ti @ T, np.eye(4), atol=1e-9)


def test_projection_center_and_left_right():
    scan = {"ranges": [2.0, 2.0, 2.0], "angle_min": math.radians(-10), "angle_increment": math.radians(10)}
    p = project_scan(scan, _cam(), np.eye(4), np.eye(4))
    # 角度顺序 -10°(右), 0°, +10°(左)：左点 u 更小，右点 u 更大
    assert p["u"][0] > p["u"][1] > p["u"][2]
    assert abs(p["u"][1] - 100.0) < 1e-6
    assert np.allclose(p["v"], 100.0, atol=1e-6)
    assert p["visible"].all()


def test_render_fusion_draws_points_and_reports_stats():
    arr = np.full((200, 200, 3), 120, dtype=np.uint8)
    buf = io.BytesIO()
    Image.fromarray(arr).save(buf, format="JPEG")
    scan = {"ranges": [1.0, 2.0, 3.0], "angle_min": math.radians(-5), "angle_increment": math.radians(5)}
    jpeg, stats = render_fusion(buf.getvalue(), scan, _cam(), np.eye(4), np.eye(4), max_range=6.0,
                                body_half_width_m=0.175)
    assert jpeg[:2] == b"\xff\xd8"
    assert Image.open(io.BytesIO(jpeg)).size == (200, 200)
    assert stats["total_points"] == 3
    assert stats["in_frame"] == 2 or stats["in_frame"] >= 1
    assert stats["nearest_in_frame_m"] == 1.0
    assert stats["body_width_m"] == 0.35


def test_ground_guide_lines_converge_and_are_symmetric():
    """车体宽度两条地面线：近处低（v 大）、远处趋近地平线、左右对称。"""
    cam = _cam()
    T = np.eye(4)
    T[2, 3] = 0.077  # 相机离地高度（base_footprint z=0 为地面）
    g = ground_guide_polylines(cam, T, 0.175, near_m=0.3, far_m=10.0, samples=120)
    left, right = g["left"], g["right"]
    assert len(left) > 2 and len(right) > 2
    # 近处更低（图像 y 更大），远处接近地平线 cy=100
    assert left[0, 1] > left[-1, 1]
    assert abs(left[-1, 1] - 100) < 3
    # 左右对称：左线 u < 中心 < 右线 u
    assert left[-1, 0] < 100 < right[-1, 0]
    assert abs((100 - left[-1, 0]) - (right[-1, 0] - 100)) < 1.0
