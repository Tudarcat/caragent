"""本地仿真的假车：一条走廊，能前进/转弯/撞墙，能出图。

为什么需要它：项目的大部分时间是在"车上不在手边"的时候开发的。
有了假车，agent 循环、工具逻辑、UI、闭环控制都能在本地跑通，
换到真车只是把 `robot.link` 从 `fake` 改成 `zmq`。

物理约束（和真车一致的部分）：
* 速度受 `robot.linear_max / angular_max` 限制（调用方已 clamp，这里再兜一层）
* 撞到墙就不许再往前（闭环 `car_drive` 会因此检测到"卡住"）
* 有固定链路延迟 `latency_ms`
"""

from __future__ import annotations

import asyncio
import math

import numpy as np

from .base import RobotLink, RobotSnapshot, clamp, jpeg_from_bgr, now
from .lidar_render import render_polar


class FakeLink(RobotLink):
    def __init__(self, robot_cfg) -> None:
        super().__init__(robot_cfg)
        c = robot_cfg.fake
        self.length = float(c.corridor_length_m)
        self.half_w = float(c.corridor_width_m) / 2.0
        self.latency = float(c.latency_ms) / 1000.0
        # 真车实测特性：指令下发到起转有死区、停指令后还滑行。
        # 默认 0（老测试快），需要复现真车难度的测试自己打开。
        self.dead_s = float(getattr(c, "dead_s", 0.0))
        self.tau_s = float(getattr(c, "tau_s", 0.25))
        self._pending: list[tuple[float, float, float]] = []   # (生效时刻, v, w)
        self.iw, self.ih = int(c.image_width), int(c.image_height)

        # 状态
        self.x = 0.5
        self.y = 0.0
        self.yaw = 0.0
        self.v = 0.0
        self.w = 0.0
        self._cmd_v = 0.0
        self._cmd_w = 0.0
        self._t = 0.0
        self._task: asyncio.Task | None = None
        self._lock = asyncio.Lock()

    # ---------------- 生命周期 ----------------
    async def start(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._loop(), name="fake-link-physics")

    async def close(self) -> None:
        if self._task:
            self._task.cancel()
            self._task = None

    # ---------------- 物理 ----------------
    async def _loop(self) -> None:
        dt = 0.02  # 50Hz
        while True:
            await asyncio.sleep(dt)
            async with self._lock:
                self._step(dt)

    def _step(self, dt: float) -> None:
        self._t += dt
        # 死区：到下发的命令要等 dead_s 才生效
        while self._pending and self._pending[0][0] <= self._t:
            _, cv, cw = self._pending.pop(0)
            self._cmd_v, self._cmd_w = cv, cw
        # 一阶跟随，模拟底盘响应（tau_s 越大越"肉"、滑行越久）
        self.v += (self._cmd_v - self.v) * min(1.0, dt / max(self.tau_s, 1e-3))
        self.w += (self._cmd_w - self.w) * min(1.0, dt / max(self.tau_s * 1.4, 1e-3))

        nx = self.x + self.v * math.cos(self.yaw) * dt
        ny = self.y + self.v * math.sin(self.yaw) * dt
        nyaw = self.yaw + self.w * dt

        # 边界：撞墙则原地停
        if nx < 0.0 or nx > self.length or abs(ny) > self.half_w:
            self.v = 0.0
            self._cmd_v = 0.0
        else:
            self.x, self.y = nx, ny
        self.yaw = (nyaw + math.pi) % (2 * math.pi) - math.pi

    # ---------------- 感知 ----------------
    def _cast(self, ang_world: float, max_range: float = 8.0) -> float:
        """从当前位置沿世界坐标角度射一条线，返回到最近墙的距离。"""
        dx, dy = math.cos(ang_world), math.sin(ang_world)
        best = max_range
        # 车尾墙 x=0
        if dx < -1e-6:
            t = (0.0 - self.x) / dx
            if t > 0:
                y = self.y + t * dy
                if abs(y) <= self.half_w:
                    best = min(best, t)
        # 尽头墙 x=length
        if dx > 1e-6:
            t = (self.length - self.x) / dx
            if t > 0:
                y = self.y + t * dy
                if abs(y) <= self.half_w:
                    best = min(best, t)
        # 左右墙 y=±half_w
        for wall in (self.half_w, -self.half_w):
            if abs(dy) > 1e-6:
                t = (wall - self.y) / dy
                if t > 0:
                    x = self.x + t * dx
                    if 0.0 <= x <= self.length:
                        best = min(best, t)
        return float(best)

    def _scan(self, n: int = 360) -> tuple[np.ndarray, float, float]:
        ang_min = -math.pi
        inc = 2 * math.pi / n
        ranges = np.array(
            [self._cast(self.yaw + ang_min + i * inc) for i in range(n)], dtype=np.float32
        )
        return ranges, ang_min, inc

    def _render_view(self) -> np.ndarray:
        """画一张透视走廊图。BGR uint8。

        不是照片级，但足以表达：朝向、横向偏移、离尽头还有多远、是否贴墙。
        """
        from PIL import Image, ImageDraw

        W, H = self.iw, self.ih
        img = Image.new("RGB", (W, H), (48, 44, 40))
        d = ImageDraw.Draw(img)

        # 地平线
        d.rectangle([0, H // 2, W, H], fill=(96, 96, 96))
        d.line([(0, H // 2), (W, H // 2)], fill=(150, 150, 150), width=2)

        # 消失点：横向偏移与朝向都会让它左右移动
        lateral = self.y / self.half_w            # -1..1
        vp_x = W / 2 - lateral * W * 0.35
        vp_x += math.sin(self.yaw) * W * 0.45
        vp_x = max(20, min(W - 20, vp_x))

        # 透视引导线（墙/地/顶交界）
        for x_edge in (0, W):
            d.line([(x_edge, H), (vp_x, H // 2)], fill=(120, 120, 120), width=3)
            d.line([(x_edge, 0), (vp_x, H // 2)], fill=(70, 66, 60), width=3)

        # 尽头的门：越近越大
        dist_end = max(0.25, self._cast(self.yaw) if abs(math.cos(self.yaw)) > 0.2 else 0.25)
        scale = min(1.0, 3.0 / dist_end)
        dw, dh = int(W * 0.10 + W * 0.28 * scale), int(H * 0.12 + H * 0.45 * scale)
        d.rectangle(
            [vp_x - dw / 2, H // 2 - dh / 2, vp_x + dw / 2, H // 2 + dh / 2],
            fill=(120, 170, 210),
            outline=(220, 220, 220),
        )

        # 地面横条：随前进移动，给模型"运动感"
        phase = (self.x * 1.7) % 1.0
        for k in range(6):
            frac = (k + phase) / 6.0
            y_line = H // 2 + (H // 2) * (frac**1.8)
            if y_line < H:
                width = int(2 + 6 * frac)
                d.line([(0, y_line), (W, y_line)], fill=(110, 110, 110), width=width)

        # 贴墙提示：太靠边时画一条红色警示带
        if abs(lateral) > 0.75:
            side = 0 if lateral > 0 else W - 60
            d.rectangle([side, 0, side + 60, H], fill=(60, 60, 190))

        return np.asarray(img)[:, :, ::-1].copy()

    async def snapshot(self) -> RobotSnapshot:
        async with self._lock:
            ranges, ang_min, inc = self._scan()
            img = self._render_view()
            front = self._cast(self.yaw)
            rear = self._cast(self.yaw + math.pi)
            return RobotSnapshot(
                t=now(),
                v=self.v,
                w=self.w,
                x=self.x,
                y=self.y,
                yaw=self.yaw,
                front_m=front,
                left_m=self._cast(self.yaw + math.pi / 2),
                right_m=self._cast(self.yaw - math.pi / 2),
                rear_m=rear,
                front_at_deg=0.0,
                left_at_deg=90.0,
                right_at_deg=-90.0,
                rear_at_deg=180.0,
                # 仿真没有完整的走廊分析：用前/后值近似，保证控制逻辑与真车同构
                path_front_m=front,
                path_rear_m=rear,
                path_half_width_m=float(getattr(self.cfg, "path_half_width_m", 0.22)),
                scan={"ranges": ranges, "angle_min": ang_min, "angle_increment": inc},
                image_jpeg=jpeg_from_bgr(img, quality=80),
                lidar_jpeg=jpeg_from_bgr(
                    render_polar(ranges, ang_min, inc), quality=80
                ),
                stale=False,
                extra={"source": "fake", "scan_points": int(ranges.shape[0])},
            )

    # ---------------- 下发指令 ----------------
    async def cmd(self, linear: float, angular: float) -> None:
        cls = self.cfg
        v, _ = clamp(float(linear), -cls.linear_max, cls.linear_max)
        w, _ = clamp(float(angular), -cls.angular_max, cls.angular_max)
        if self.latency > 0:
            await asyncio.sleep(self.latency)
        async with self._lock:
            if self.dead_s > 0:
                self._pending.append((self._t + self.dead_s, v, w))
            else:
                self._cmd_v, self._cmd_w = v, w
