"""相机标定与去畸变。

相机参数来自 `/camera_info`（usb_cam 发布），由桥接转发到 agent；如果收不到，
退回读 `config/camera.yaml`（由 `scripts/camera_calib.sh` 生成）。

去畸变使用 OpenCV：
* 普通针孔模型（plumb_bob / rational_polynomial）：`getOptimalNewCameraMatrix(alpha)`
  + `initUndistortRectifyMap`；
* 鱼眼模型（名称里含 fisheye）：`cv2.fisheye.*`。

输出图尺寸与输入一致，alpha 默认 0（不出现黑边，FOV 比原始略大）。
模型的图像 token 有上限，所以重编码 JPEG 时沿用较低质量。
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

log = logging.getLogger(__name__)


def _fov_deg(fx: float, width: int) -> float | None:
    if not (fx and np.isfinite(fx)) or fx <= 0 or width <= 0:
        return None
    return math.degrees(2.0 * math.atan(width / (2.0 * fx)))


@dataclass(frozen=True)
class CameraCalib:
    width: int
    height: int
    model: str
    K: tuple[float, ...]
    D: tuple[float, ...]
    R: tuple[float, ...] | None = None
    P: tuple[float, ...] | None = None
    frame_id: str = ""
    source: str = ""

    @classmethod
    def from_mapping(cls, m: dict[str, Any], source: str = "camera_info") -> "CameraCalib":
        # 既接受 ROS 风格小写 k/d，也接受我们文件里的 K/D
        k = m.get("K", m.get("k"))
        d = m.get("D", m.get("d"))
        if k is None or d is None:
            raise ValueError("相机标定缺 K 或 D")
        return cls(
            width=int(m.get("width") or 0),
            height=int(m.get("height") or 0),
            model=str(m.get("distortion_model") or m.get("model") or "plumb_bob"),
            K=tuple(float(x) for x in k),
            D=tuple(float(x) for x in d),
            R=tuple(float(x) for x in (m.get("R") or m.get("r") or [])) or None,
            P=tuple(float(x) for x in (m.get("P") or m.get("p") or [])) or None,
            frame_id=str(m.get("frame_id") or ""),
            source=source,
        )


class Undistorter:
    """带缓存的去畸变器（一张图被多次 snapshot 拿到时不会重复解码）。"""

    def __init__(self, alpha: float = 0.0, enabled: bool = True) -> None:
        self.alpha = float(alpha)
        self.enabled = bool(enabled)
        try:
            import cv2  # 延迟导入：fake 链路没有 cv2 也能跑

            self._cv2 = cv2
        except Exception:  # noqa: BLE001
            self._cv2 = None
        self._calib: CameraCalib | None = None
        self._maps = None
        self._new_k: np.ndarray | None = None
        self._meta: dict = {
            "available": False,
            "undistorted": False,
            "reason": "没有收到相机标定",
        }
        self._last_raw: bytes | None = None
        self._last_out: bytes | None = None
        self._last_meta: dict = self._meta

    # ---------------- 标定 ----------------
    def configure(self, data: dict | None, source: str = "camera_info") -> bool:
        """设置标定。返回是否发生变化（True 时会重建映射）。"""
        if not data:
            return False
        try:
            calib = CameraCalib.from_mapping(data, source=source)
        except Exception as exc:  # noqa: BLE001
            log.warning("相机标定无效：%s", exc)
            self._meta = {"available": False, "undistorted": False, "reason": f"标定无效: {exc}"}
            return False
        if calib == self._calib:
            return False
        self._calib = calib
        self._last_raw = None
        self._last_out = None
        if self._cv2 is None:
            self._meta = {
                "available": True,
                "undistorted": False,
                "reason": "当前 Python 没有 OpenCV",
                "width": calib.width,
                "height": calib.height,
                "model": calib.model,
            }
            return True
        if calib.width <= 0 or calib.height <= 0:
            self._meta = {"available": True, "undistorted": False, "reason": "标定缺图像尺寸"}
            return True
        try:
            cv2 = self._cv2
            K = np.asarray(calib.K, dtype=np.float64).reshape(3, 3)
            D = np.asarray(calib.D, dtype=np.float64)
            size = (calib.width, calib.height)
            if "fisheye" in calib.model.lower():
                D = D[:4].reshape(4, 1)
                new_k = cv2.fisheye.estimateNewCameraMatrixForUndistortRectify(
                    K, D, size, np.eye(3), balance=self.alpha
                )
                map1, map2 = cv2.fisheye.initUndistortRectifyMap(
                    K, D, np.eye(3), new_k, size, cv2.CV_16SC2
                )
            else:
                new_k, _roi = cv2.getOptimalNewCameraMatrix(K, D, size, self.alpha)
                map1, map2 = cv2.initUndistortRectifyMap(
                    K, D, None, new_k, size, cv2.CV_16SC2
                )
            self._maps = (map1, map2)
            self._new_k = new_k
            self._meta = {
                "available": True,
                "undistorted": False,       # 还没处理过图；apply 后置 True
                "width": calib.width,
                "height": calib.height,
                "model": calib.model,
                "source": calib.source,
                "frame_id": calib.frame_id,
                "alpha": self.alpha,
                "fov_x_deg": round(_fov_deg(float(new_k[0, 0]), calib.width) or 0.0, 1) or None,
                "fov_y_deg": round(_fov_deg(float(new_k[1, 1]), calib.height) or 0.0, 1) or None,
            }
            log.info(
                "相机标定就绪：%dx%d %s fx=%.1f fov_x=%s° fov_y=%s°",
                calib.width, calib.height, calib.model, new_k[0, 0],
                self._meta["fov_x_deg"], self._meta["fov_y_deg"],
            )
            return True
        except Exception as exc:  # noqa: BLE001
            log.warning("构建去畸变映射失败：%s", exc)
            self._maps = None
            self._meta = {"available": True, "undistorted": False, "reason": f"映射失败: {exc}"}
            return True

    def load_file(self, path: str | Path) -> bool:
        p = Path(path)
        if not p.is_file():
            return False
        try:
            import yaml

            data = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
        except Exception as exc:  # noqa: BLE001
            log.warning("读相机标定文件 %s 失败：%s", p, exc)
            return False
        data = dict(data)
        data.setdefault("source", str(p))
        return self.configure(data, source=str(p))

    # ---------------- 元信息 ----------------
    @property
    def has_calibration(self) -> bool:
        return self._calib is not None

    @property
    def calibration(self) -> CameraCalib | None:
        return self._calib

    @property
    def meta(self) -> dict:
        return dict(self._meta)

    # ---------------- 处理 ----------------
    def apply(self, jpeg: bytes | None, quality: int = 82) -> tuple[bytes | None, dict]:
        """去畸变一帧。失败时原样返回（绝不因为视觉处理失败让链路断掉）。"""
        meta = self.meta
        if jpeg is None:
            return None, meta
        if jpeg is self._last_raw and self._last_out is not None:
            return self._last_out, dict(self._last_meta)
        if not self.enabled:
            return jpeg, {**meta, "undistorted": False, "reason": "配置里关闭了去畸变"}
        if self._maps is None or self._cv2 is None:
            return jpeg, {**meta, "undistorted": False}
        cv2 = self._cv2
        try:
            arr = np.frombuffer(jpeg, dtype=np.uint8)
            img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
            if img is None:
                raise ValueError("JPEG 解码失败")
            h, w = img.shape[:2]
            if (w, h) != (self._calib.width, self._calib.height):
                return jpeg, {
                    **meta,
                    "undistorted": False,
                    "reason": f"图像 {w}x{h} 与标定 {self._calib.width}x{self._calib.height} 不一致",
                }
            out = cv2.remap(img, self._maps[0], self._maps[1], cv2.INTER_LINEAR)
            ok, buf = cv2.imencode(".jpg", out, [int(cv2.IMWRITE_JPEG_QUALITY), int(quality)])
            if not ok:
                raise ValueError("JPEG 编码失败")
            out_bytes = buf.tobytes()
        except Exception as exc:  # noqa: BLE001
            log.warning("去畸变失败：%s", exc)
            return jpeg, {**meta, "undistorted": False, "reason": f"去畸变失败: {exc}"}
        self._last_raw = jpeg
        self._last_out = out_bytes
        self._last_meta = {**meta, "undistorted": True}
        return out_bytes, dict(self._last_meta)
