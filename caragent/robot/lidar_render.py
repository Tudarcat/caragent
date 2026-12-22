"""雷达扫描 -> 极坐标条带图（给模型看"左右还有多少空间"）。

采用填充式条带设计，这里自带一份最小实现，不依赖外部项目，避免耦合。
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


# ══════════════════════════════════════════════════════════════════════════
# 俯视散点图（BEV）—— 车在中心、上=前
#
# 为什么换掉上面的极坐标条：条带图把方位角压成横轴，左右空间关系被毁掉，
# 模型没法判断"哪边是通的"。俯视图和自动驾驶数据集里的 BEV 一致，
# 模型有现成的先验；再把禁行线/慢速线画成同心圆，
# 让"图形"和 car_state 的"数字"能对得上。
# ══════════════════════════════════════════════════════════════════════════

_BG = (10, 14, 18)
_GRID = (30, 40, 48)
_RAY = (40, 55, 66)
_TICK = (52, 70, 84)
_TEXT = (140, 165, 182)
_CAR = (240, 244, 248)
_STOP = (225, 70, 60)      # 禁行圈（半径由配置传进来）
_SLOW = (225, 170, 60)     # 慢速圈


def _pt_color(r: float) -> tuple[int, int, int]:
    if r < 0.5:
        return (255, 92, 72)
    if r < 1.5:
        return (255, 178, 84)
    if r < 3.0:
        return (140, 214, 232)
    return (92, 148, 172)


def render_bev(
    ranges: np.ndarray,
    angle_min: float,
    angle_increment: float,
    size: int = 480,
    range_m: float = 6.0,
    stop_m: float = 0.2,
    slow_m: float = 0.6,
    min_range: float = 0.10,
    stats: dict | None = None,
    path: dict | None = None,
) -> np.ndarray:
    """返回 (size, size, 3) uint8 RGB 的俯视散点图。

    约定：车在画面正中，**上=车头方向**，左=车左。同心圆每 1 m 一圈，
    0/90/180/270 四条主射线，外圈每 30° 一个短刻度。
    """
    from PIL import Image, ImageDraw, ImageFont

    img = Image.new("RGB", (size, size), _BG)
    d = ImageDraw.Draw(img, "RGBA")
    cx = cy = size / 2.0
    margin = 14
    scale = (size / 2.0 - margin) / max(range_m, 0.5)   # 像素/米

    def w2s(fx: float, fy: float) -> tuple[float, float]:
        return cx - fy * scale, cy - fx * scale

    # —— 距离圈（每 1 m）——
    for m in range(1, int(range_m) + 1):
        rr = m * scale
        d.ellipse([cx - rr, cy - rr, cx + rr, cy + rr], outline=_GRID, width=1)
    # —— 主射线 0/90/180/270 ——
    for deg in (0, 90, 180, 270):
        a = np.radians(deg)
        ex, ey = w2s(range_m * np.cos(a), range_m * np.sin(a))
        d.line([cx, cy, ex, ey], fill=_RAY, width=1)
    # —— 外圈 30° 刻度 ——
    rr = range_m * scale
    for deg in range(0, 360, 30):
        if deg % 90 == 0:
            continue
        a = np.radians(deg)
        x0, y0 = w2s(0.93 * range_m * np.cos(a), 0.93 * range_m * np.sin(a))
        x1, y1 = w2s(range_m * np.cos(a), range_m * np.sin(a))
        d.line([x0, y0, x1, y1], fill=_TICK, width=1)

    # —— 安全圈：禁行 / 慢速（半径由配置传入，默认 0.2 / 0.6 m）——
    for m, col in ((slow_m, _SLOW), (stop_m, _STOP)):
        rr = m * scale
        d.ellipse([cx - rr, cy - rr, cx + rr, cy + rr], outline=(*col, 170), width=2 if m == stop_m else 1)

    # —— 点云 ——
    r = np.asarray(ranges, dtype=np.float32)
    n = r.shape[0]
    if n:
        good = np.isfinite(r) & (r > min_range) & (r <= range_m)
        rr_ = r[good]
        aa = angle_min + np.arange(n, dtype=np.float32)[good] * angle_increment
        fx, fy = rr_ * np.cos(aa), rr_ * np.sin(aa)
        px = np.clip((cx - fy * scale).astype(np.int32), 0, size - 1)
        py = np.clip((cy - fx * scale).astype(np.int32), 0, size - 1)
        arr = np.asarray(img).copy()
        for k in range(rr_.shape[0]):
            c = _pt_color(float(rr_[k]))
            for dx, dy in ((0, 0), (1, 0), (0, 1), (1, 1)):
                yy, xx = py[k] + dy, px[k] + dx
                if 0 <= yy < size and 0 <= xx < size:
                    arr[yy, xx] = c
        img = Image.fromarray(arr)
        d = ImageDraw.Draw(img, "RGBA")

    # —— 车：居中朝上的三角 ——
    d.polygon([(cx, cy - 11), (cx - 8, cy + 7), (cx + 8, cy + 7)], fill=_CAR)
    d.ellipse([cx - 2, cy - 2, cx + 2, cy + 2], fill=_BG)

    # —— 文字：只放 ASCII，避免小字号下中文糊掉 ——
    try:
        font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 12)
        small = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 10)
    except Exception:  # noqa: BLE001
        font = small = ImageFont.load_default()

    def label(txt, x, y, f=font, col=_TEXT, anchor="mm"):
        d.text((x, y), txt, font=f, fill=col, anchor=anchor)

    label("F", cx, 10, col=(210, 225, 235))          # 前
    label("B", cx, size - 8)
    label("L", 8, cy)
    label("R", size - 9, cy)
    for m in range(2, int(range_m) + 1, 2):          # 前向轴上的距离刻度
        yy = cy - m * scale
        label(f"{m}m", cx + 15, yy, f=small, anchor="lm")
    label(f"R={range_m:g}m", size - 6, size - 8, f=small, anchor="rs")

    # 车体走廊净空（前/后）——和四向锥角数字分开标，避免把侧前方桌角当成正前方
    if path:
        def fmtp(x):
            return "---" if x is None else f"{x:.2f}"
        label(
            f"PATH F {fmtp(path.get('front_m'))} B {fmtp(path.get('rear_m'))}",
            7, size - 62, f=small, col=_TEXT, anchor="ls",
        )

    # 把三向净空直接写成数字：模型读字比量像素可靠得多（实测它会左右判反）
    if stats:
        f_m, l_m, r_m = stats.get("front"), stats.get("left"), stats.get("right")
        b_m = stats.get("rear")

        def col_of(x):
            if x is None:
                return _TEXT
            if x < stop_m:
                return _STOP
            if x < slow_m:
                return _SLOW
            return _TEXT

        def fmt(x):
            return "---" if x is None else f"{x:.2f}"

        base_y = size - 46
        label(f"F {fmt(f_m)} m", 7, base_y, f=font, col=col_of(f_m), anchor="ls")
        label(f"L {fmt(l_m)}", 7, base_y + 17, f=font, col=col_of(l_m), anchor="ls")
        label(f"R {fmt(r_m)}", 66, base_y + 17, f=font, col=col_of(r_m), anchor="ls")
        if b_m is not None:
            label(f"B {fmt(b_m)}", 126, base_y + 17, f=font, col=col_of(b_m), anchor="ls")
    else:
        label(f"stop {stop_m:g} / slow {slow_m:g}", 6, size - 8, f=small, anchor="ls")

    return np.asarray(img)
