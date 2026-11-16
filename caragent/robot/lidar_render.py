"""雷达扫描 -> 极坐标条带图（给模型看"左右还有多少空间"）。

与 smolvla 项目里 `r550_vla/lidar.py` 同一套设计（填充式条带），但这里自带一份
最小实现，避免两个项目互相 import 导致耦合。
"""

from __future__ import annotations

import numpy as np


def render_polar(
    ranges: np.ndarray,
    angle_min: float,
    angle_increment: float,
    width: int = 360,
    height: int = 96,
    max_range: float = 4.0,
    min_range: float = 0.10,
) -> np.ndarray:
    """返回 (height, width, 3) uint8，BGR。

    x 轴 = 方位角（0 rad 在左侧，逆时针铺开）
    y 轴 = 距离，底部=近，顶部=max_range
    每个角度画一根从底部填到最近回波的亮条（近处偏红，远处偏蓝）。
    """
    img = np.zeros((height, width, 3), dtype=np.uint8)
    r = np.asarray(ranges, dtype=np.float32).copy()
    n = r.shape[0]
    if n == 0:
        return img
    r[~np.isfinite(r) | (r <= min_range) | (r > max_range)] = np.nan

    angles = angle_min + np.arange(n, dtype=np.float32) * angle_increment
    cols = np.floor(((angles - angle_min) % (2 * np.pi)) / (2 * np.pi) * width).astype(np.int64) % width

    col_min = np.full(width, np.inf, dtype=np.float32)
    np.minimum.at(col_min, cols, np.where(np.isfinite(r), r, np.inf))

    filled = np.isfinite(col_min)
    if not np.any(filled):
        return img
    norm = np.clip(col_min / max_range, 0.0, 1.0)
    top = np.floor((1.0 - norm) * (height - 1)).astype(np.int64)

    rows = np.arange(height, dtype=np.int64)[:, None]
    mask = (rows >= top[None, :]) & filled[None, :]

    near = (1.0 - norm).clip(0, 1)
    base = (120 + 135 * near).astype(np.uint8)
    # BGR：近=偏红，远=偏蓝
    img[:, :, 0] = np.where(mask, (base * (0.30 + 0.20 * (1 - near))).astype(np.uint8)[None, :], 0)
    img[:, :, 1] = np.where(mask, (base * (0.55 + 0.45 * near)).astype(np.uint8)[None, :], 0)
    img[:, :, 2] = np.where(mask, base[None, :], 0)
    img[max(height - 2, 0) :, :] = 40
    return img
