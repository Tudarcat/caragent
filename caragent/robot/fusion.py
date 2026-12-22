"""相机-雷达投影融合（用于对齐测试/调试）。

标定来源：
* 相机：/camera_info 的 K/D（CameraCalib）
* 外参：/tf_static 中的 base_footprint -> laser / camera_link
* 激光：/scan（2D，z=0）

坐标变换（ROS 约定）：
    base_footprint: x 前, y 左, z 上
    camera_link:    x 前, y 左, z 上（本车安装为 yaw=0）
    optical frame:  x 右, y 下, z 前 = R_link_optical @ camera_link
    laser:          x 前, y 左, z 上

2D 激光的 z 坐标固定在雷达安装高度；投影后的点会沿该高度的一条线分布，
这是 2D 雷达的固有特性（不是投影错误）。用它来核对左右方位/距离与画面的对应关系。
"""

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass

import numpy as np

from .camera import CameraCalib

# link (x 前, y 左, z 上) -> optical (x 右, y 下, z 前)
LINK_FROM_OPTICAL = np.array(
    [
        [0.0, 0.0, 1.0, 0.0],
        [-1.0, 0.0, 0.0, 0.0],
        [0.0, -1.0, 0.0, 0.0],
        [0.0, 0.0, 0.0, 1.0],
    ],
    dtype=np.float64,
)


def quat_to_matrix(q: list[float] | tuple[float, ...]) -> np.ndarray:
    """四元数 (x,y,z,w) -> 旋转矩阵。"""
    x, y, z, w = (float(v) for v in q)
    n = math.sqrt(x * x + y * y + z * z + w * w) or 1.0
    x, y, z, w = x / n, y / n, z / n, w / n
    return np.array(
        [
            [1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
            [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
            [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)],
        ],
        dtype=np.float64,
    )


def transform_from_xyz_quat(xyz, quat) -> np.ndarray:
    T = np.eye(4, dtype=np.float64)
    T[:3, :3] = quat_to_matrix(quat)
    T[:3, 3] = np.asarray(xyz, dtype=np.float64)
    return T


def lookup_transform(transforms: list[dict], target_frame: str, source_frame: str) -> np.ndarray:
    """在 tf_static 列表里找 target_frame <- source_frame 的 4x4 矩阵。

    找不到会抛 LookupError。只依赖静态 TF，不启动 ROS 客户端。
    """
    adj: dict[str, list[tuple[str, np.ndarray]]] = {}
    for t in transforms:
        p, c = t.get("parent"), t.get("child")
        if not p or not c:
            continue
        T = transform_from_xyz_quat(t.get("translation", [0, 0, 0]), t.get("rotation", [0, 0, 0, 1]))
        adj.setdefault(p, []).append((c, T))
        adj.setdefault(c, []).append((p, np.linalg.inv(T)))
    if target_frame not in adj:
        raise LookupError(f"TF 里没有 frame {target_frame!r}")
    q = deque([(target_frame, np.eye(4))])
    seen = {target_frame}
    while q:
        node, T_target_node = q.popleft()
        if node == source_frame:
            return T_target_node
        for nb, T_node_nb in adj.get(node, []):
            if nb in seen:
                continue
            seen.add(nb)
            q.append((nb, T_target_node @ T_node_nb))
    raise LookupError(f"找不到 {target_frame} <- {source_frame} 的静态变换")


def new_camera_matrix(camera: CameraCalib, alpha: float = 0.0) -> tuple[np.ndarray, np.ndarray]:
    """返回 (K_new, K_original)。需要 OpenCV。"""
    import cv2

    K = np.asarray(camera.K, dtype=np.float64).reshape(3, 3)
    D = np.asarray(camera.D, dtype=np.float64)
    newK, _roi = cv2.getOptimalNewCameraMatrix(K, D, (camera.width, camera.height), float(alpha))
    return newK, K


def project_scan(
    scan: dict,
    camera: CameraCalib,
    T_base_laser: np.ndarray,
    T_base_camera: np.ndarray,
    *,
    alpha: float = 0.0,
    max_range: float = 6.0,
    min_range: float = 0.05,
) -> dict:
    """把 /scan 投到去畸变后的相机像素平面。

    返回 dict：u/v（全部有效点，可能落在画面外）、visible、distance、bearing_deg、
    K_new、width、height。
    """
    ranges = np.asarray(
        [np.nan if v is None else float(v) for v in scan.get("ranges", [])], dtype=np.float32
    )
    n = ranges.shape[0]
    if n == 0:
        return {"u": np.zeros(0), "v": np.zeros(0), "visible": np.zeros(0, bool),
                "distance": np.zeros(0), "bearing_deg": np.zeros(0), "width": camera.width, "height": camera.height}
    ang = float(scan.get("angle_min", -math.pi)) + np.arange(n, dtype=np.float64) * float(
        scan.get("angle_increment", 2 * math.pi / n)
    )
    valid = np.isfinite(ranges) & (ranges > min_range) & (ranges <= max_range)
    r = ranges[valid].astype(np.float64)
    a = ang[valid]
    # 2D 激光：z=0（laser 坐标系）
    p_l = np.stack([r * np.cos(a), r * np.sin(a), np.zeros_like(r), np.ones_like(r)], axis=1)
    p_b = (T_base_laser @ p_l.T).T
    p_c = (np.linalg.inv(T_base_camera) @ p_b.T).T
    # camera_link -> optical：x_opt=-y, y_opt=-z, z_opt=x
    x_o = -p_c[:, 1]
    y_o = -p_c[:, 2]
    z_o = p_c[:, 0]
    K_new, _K = new_camera_matrix(camera, alpha)
    front = z_o > 0.10
    u = np.full_like(z_o, np.nan)
    v = np.full_like(z_o, np.nan)
    u[front] = K_new[0, 0] * x_o[front] / z_o[front] + K_new[0, 2]
    v[front] = K_new[1, 1] * y_o[front] / z_o[front] + K_new[1, 2]
    visible = front & (u >= 0) & (u < camera.width) & (v >= 0) & (v < camera.height)
    return {
        "u": u,
        "v": v,
        "visible": visible,
        "distance": r,
        "bearing_deg": np.degrees(a),
        "K_new": K_new,
        "width": camera.width,
        "height": camera.height,
    }


def ground_guide_polylines(
    camera: CameraCalib,
    T_base_camera: np.ndarray,
    half_width_m: float,
    *,
    near_m: float = 0.0,
    far_m: float = 10.0,
    samples: int = 200,
    alpha: float = 0.0,
) -> dict[str, np.ndarray]:
    """把车体两侧的地面边界线（base_footprint 的 z=0 平面）投到相机图。

    相机参数/外参完全来自标定：用同一 K_new 与相机位姿把地面直线 y=±half 投影；
    因此消失点、近大远小都由相机模型决定，不是手工画的两条斜线。
    返回 {"left": (N,2) 像素..., "right": ...}（点已按深度/有限性过滤）。
    """
    import cv2

    K_new, _K = new_camera_matrix(camera, alpha)
    T_cam_base = np.linalg.inv(T_base_camera)
    xs = np.linspace(float(near_m), float(far_m), int(samples))
    out: dict[str, np.ndarray] = {}
    for name, side in (("left", 1.0), ("right", -1.0)):
        p_b = np.stack(
            [xs, np.full_like(xs, side * half_width_m), np.zeros_like(xs), np.ones_like(xs)], axis=1
        )
        p_c = (T_cam_base @ p_b.T).T
        x_o = -p_c[:, 1]
        y_o = -p_c[:, 2]
        z_o = p_c[:, 0]
        ok = z_o > 0.12
        u = np.full_like(z_o, np.nan)
        v = np.full_like(z_o, np.nan)
        u[ok] = K_new[0, 0] * x_o[ok] / z_o[ok] + K_new[0, 2]
        v[ok] = K_new[1, 1] * y_o[ok] / z_o[ok] + K_new[1, 2]
        ok &= np.isfinite(u) & np.isfinite(v) & (np.abs(u) < 1e5) & (np.abs(v) < 1e5)
        out[name] = np.column_stack([u[ok], v[ok]])
    return out


def render_fusion(
    image_bytes: bytes,
    scan: dict,
    camera: CameraCalib,
    T_base_laser: np.ndarray,
    T_base_camera: np.ndarray,
    *,
    alpha: float = 0.0,
    input_undistorted: bool = False,
    max_range: float = 6.0,
    quality: int = 85,
    body_half_width_m: float | None = None,
    ground_far_m: float = 10.0,
) -> tuple[bytes, dict]:
    """在相机图上画激光点（按距离着色）。返回 (JPEG, stats)。"""
    import cv2

    arr = np.frombuffer(image_bytes, dtype=np.uint8)
    img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
    if img is None:
        raise ValueError("图像解码失败")
    h, w = img.shape[:2]
    K = np.asarray(camera.K, dtype=np.float64).reshape(3, 3)
    D = np.asarray(camera.D, dtype=np.float64)
    K_new, _ = cv2.getOptimalNewCameraMatrix(K, D, (camera.width, camera.height), float(alpha))
    if not input_undistorted:
        img = cv2.undistort(img, K, D, None, K_new)
    # 车体宽度的两条地面边界线（由相机内参+外参把 base_footprint z=0 平面上的直线投影）
    if body_half_width_m is not None and body_half_width_m > 0:
        guides = ground_guide_polylines(
            camera, T_base_camera, float(body_half_width_m), far_m=ground_far_m, alpha=alpha
        )
        for pts in guides.values():
            if len(pts) >= 2:
                cv2.polylines(img, [np.round(pts).astype(np.int32)], False, (0, 255, 0), 2, cv2.LINE_AA)
    proj = project_scan(scan, camera, T_base_laser, T_base_camera, alpha=alpha, max_range=max_range)
    out = img.copy()
    u, v, vis, dist = proj["u"], proj["v"], proj["visible"], proj["distance"]
    in_frame = 0
    for uu, vv, dd in zip(u, v, dist):
        if not (np.isfinite(uu) and np.isfinite(vv) and 0 <= uu < w and 0 <= vv < h):
            continue
        in_frame += 1
        if dd < 1.5:
            col = (0, 80, 255)      # BGR：近=橙红
        elif dd < 3.0:
            col = (0, 175, 255)     # 琥珀
        else:
            col = (230, 180, 40)    # 远=淡蓝
        cv2.circle(out, (int(round(uu)), int(round(vv))), 3, col, -1)
    # 最近 3 个画面内点的文本标注
    order = np.argsort(np.where(vis, dist, 1e9))[:3]
    for i in order:
        if not vis[i]:
            continue
        x, y = int(round(u[i])), int(round(v[i]))
        cv2.circle(out, (x, y), 7, (0, 0, 255), 1)
        cv2.putText(out, f"{dist[i]:.2f}m", (x + 9, y - 6), cv2.FONT_HERSHEY_SIMPLEX, 0.45, (0, 0, 255), 1, cv2.LINE_AA)
    # 图例
    cv2.putText(out, "lidar on camera: <1.5m orange, 1.5-3m amber, >3m blue", (8, 20),
                cv2.FONT_HERSHEY_SIMPLEX, 0.45, (240, 240, 240), 1, cv2.LINE_AA)
    if body_half_width_m is not None and body_half_width_m > 0:
        cv2.putText(out, f"green = car body width {2 * body_half_width_m:.2f} m (ground)", (8, 40),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.45, (0, 255, 0), 1, cv2.LINE_AA)
    ok, buf = cv2.imencode(".jpg", out, [int(cv2.IMWRITE_JPEG_QUALITY), int(quality)])
    if not ok:
        raise ValueError("JPEG 编码失败")
    stats = {
        "total_points": int(len(dist)),
        "in_frame": int(in_frame),
        "nearest_in_frame_m": round(float(dist[vis].min()), 2) if np.any(vis) else None,
        "nearest_in_frame_bearing_deg": round(float(proj["bearing_deg"][vis][np.argmin(dist[vis])]), 1)
        if np.any(vis) else None,
        "width": camera.width,
        "height": camera.height,
        "body_width_m": round(2 * body_half_width_m, 2) if body_half_width_m else None,
    }
    return buf.tobytes(), stats
