"""接本项目 `ros/ros_bridge.py` 的 ZMQ 链路。

链路：
    [容器 py3.10] ros_bridge.py ──obs(pickle)──▶ 5541 ──▶ 本文件
                  ros_bridge.py ◀──act(pickle)── 5542 ◀── 本文件

约定（与本项目 `ros/ros_bridge.py` 对齐）：
* bridge **bind** obs 端口（5541），我们 connect；
* 我们 **bind** act 端口（5542），bridge connect；
* 报文是 pickle，obs 里含 image_jpeg / scan / v,w / pose。

⚠ 端口谁 bind 谁 connect 是写死的：如果两边都 bind，第二次会报
`Address already in use`；都 connect 则永远不会转发。
"""

from __future__ import annotations

import asyncio
import logging
import math
import pickle
import time

import numpy as np

from .base import _jpeg_rgb, RobotLink, RobotSnapshot, clamp, jpeg_from_bgr, now
from .camera import Undistorter
from .lidar_render import render_bev, render_polar

log = logging.getLogger(__name__)


class ZMQLink(RobotLink):
    def __init__(self, robot_cfg) -> None:
        super().__init__(robot_cfg)
        c = robot_cfg.zmq
        self.obs_ep = c.obs_endpoint
        self.act_ep = c.act_endpoint
        self.stale_s = float(c.stale_s)
        self._ctx = None
        self._obs_sock = None
        self._act_sock = None
        self._task: asyncio.Task | None = None
        # 雷达图风格与量程（bev 需要知道安全圈半径；create_link 会用工具配置覆盖）
        self.lidar_style = "bev"
        self.lidar_range_m = 6.0
        self.stop_m = 0.2
        self.slow_m = 0.6
        # 前视相机去畸变（配置/ create_link 会覆盖）
        self.undistort = True
        self.undistort_alpha = 0.0
        self.jpeg_quality = 82
        self.camera_file: str | None = None
        self._undistorter = Undistorter(alpha=self.undistort_alpha, enabled=self.undistort)
        self._cam_file_tried = False
        self._latest: dict | None = None
        self._latest_at = 0.0
        self._seq = 0
        self._rx = 0
        self._errors = 0

    async def start(self) -> None:
        import zmq
        import zmq.asyncio

        # 用独立 Context，不碰全局单例：单例在进程生命周期/多次重建时容易踩到
        # libzmq 的队列断言（fq.cpp:80），实测会把进程直接 core dump。
        self._ctx = zmq.asyncio.Context()
        self._obs_sock = self._ctx.socket(zmq.SUB)
        self._obs_sock.setsockopt(zmq.SUBSCRIBE, b"obs")
        self._obs_sock.setsockopt(zmq.RCVHWM, 4)
        self._obs_sock.setsockopt(zmq.LINGER, 0)
        # 注意：不要用 CONFLATE=1。多帧报文 + CONFLATE 在 libzmq 里会触发
        # "Assertion failed: !_more (src/fq.cpp:80)"，进程直接崩。
        # 改成"收到一条后把积压全部倒掉"，效果一样但稳定。
        self._obs_sock.connect(self.obs_ep)

        self._act_sock = self._ctx.socket(zmq.PUB)
        self._act_sock.setsockopt(zmq.SNDHWM, 10)
        self._act_sock.setsockopt(zmq.LINGER, 0)
        try:
            self._act_sock.bind(self.act_ep)
        except Exception as exc:  # noqa: BLE001
            log.error("act 端口 %s 绑定失败：%s（端口可能被其他进程占用）", self.act_ep, exc)
            raise
        self._task = asyncio.create_task(self._rx_loop(), name="zmq-link-rx")
        log.info("ZMQLink: obs=%s  act=%s", self.obs_ep, self.act_ep)

    async def close(self) -> None:
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
            self._task = None
        for sock in (self._obs_sock, self._act_sock):
            if sock is not None:
                try:
                    sock.close(0)
                except Exception:  # noqa: BLE001
                    pass
        self._obs_sock = None
        self._act_sock = None
        if self._ctx is not None:
            try:
                self._ctx.term()
            except Exception:  # noqa: BLE001
                pass
            self._ctx = None

    async def _rx_loop(self) -> None:
        import zmq

        while True:
            try:
                frames = await self._obs_sock.recv_multipart()
                # 倒掉积压：只保留最新一帧，等价于 CONFLATE 但没有它的坑
                while True:
                    try:
                        frames = await self._obs_sock.recv_multipart(zmq.NOBLOCK)
                    except zmq.Again:
                        break
                self._latest = pickle.loads(frames[-1])
                self._latest_at = time.monotonic()
                self._rx += 1
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                self._errors += 1
                log.warning("obs 解析失败（第 %d 次）：%s", self._errors, exc)
                await asyncio.sleep(0.1)

    # ---------------- 感知 ----------------
    async def snapshot(self) -> RobotSnapshot:
        if self._latest is None:
            return RobotSnapshot(t=now(), stale=True, extra={"source": "zmq", "reason": "还没收到 obs"})

        age = time.monotonic() - self._latest_at
        stale = age > self.stale_s
        d = self._latest
        pose = d.get("pose") or {}
        scan = d.get("scan") or {}
        # 净空要先取出来：雷达图左下角那行 F/L/R/B 数字直接用它
        clr = pose.get("clearance") or {}

        def _clr(name) -> float:
            v = clr.get(name)
            return math.inf if v is None else float(v)

        def _opt_float(name) -> float | None:
            v = clr.get(name)
            return None if v is None else float(v)

        # 走廊净空：桥接总会给 corridor 字典；老桥接没有时保持 None，由工具回退到 front/rear
        cor = clr.get("corridor")
        path_front: float | None = None
        path_rear: float | None = None
        path_half = 0.22
        if isinstance(cor, dict):
            path_half = float(cor.get("half_width_m", path_half))
            # 走廊内没有回波 = 超过量程、可通行 → inf
            path_front = math.inf if cor.get("front_m") is None else float(cor["front_m"])
            path_rear = math.inf if cor.get("rear_m") is None else float(cor["rear_m"])

        lidar_jpeg = None
        ranges = scan.get("ranges")
        if ranges is not None and len(ranges) > 0:
            r_arr = np.asarray(ranges, dtype=np.float32)
            a_min = float(scan.get("angle_min", -math.pi))
            a_inc = float(scan.get("angle_increment", 2 * math.pi / max(len(ranges), 1)))
            if self.lidar_style == "bev":
                # render_bev 返回 RGB，直接交给 PIL（jpeg_from_bgr 会再翻一次通道）
                # 顺手把三向净空写进图里（模型读数字比量像素可靠）
                def _cone(center_deg: float, half_deg: float = 30.0):
                    a0 = math.radians(center_deg - half_deg)
                    a1 = math.radians(center_deg + half_deg)
                    angs = a_min + np.arange(len(r_arr)) * a_inc
                    lo, hi = min(a0, a1), max(a0, a1)
                    m = (angs >= lo) & (angs <= hi) & np.isfinite(r_arr) & (r_arr > 0.05)
                    return float(r_arr[m].min()) if m.any() else None

                img = render_bev(
                    r_arr, a_min, a_inc,
                    range_m=self.lidar_range_m,
                    stop_m=self.stop_m,
                    slow_m=self.slow_m,
                    stats={
                        "front": clr.get("front", _cone(0.0)),
                        "left": clr.get("left", _cone(90.0)),
                        "right": clr.get("right", _cone(-90.0)),
                        "rear": clr.get("rear", _cone(180.0)),
                    },
                    path=clr.get("corridor"),
                )
                lidar_jpeg = _jpeg_rgb(img, quality=80)
            else:
                lidar_jpeg = jpeg_from_bgr(
                    render_polar(r_arr, a_min, a_inc), quality=80
                )

        # 前视相机：去畸变（标定来自桥接转发的 /camera_info，否则读后备文件）
        raw_img = d.get("image_jpeg")
        cam_raw = d.get("camera")
        if cam_raw:
            self._undistorter.configure(cam_raw, source="camera_info")
        elif self.camera_file and not self._undistorter.has_calibration and not self._cam_file_tried:
            self._cam_file_tried = True
            self._undistorter.load_file(self.camera_file)
        img_out, cam_meta = self._undistorter.apply(raw_img, quality=self.jpeg_quality)

        # clearance 在 obs["pose"] 里（不是顶层）
        snap = RobotSnapshot(
            t=now(),
            v=float(d.get("v", 0.0)),
            w=float(d.get("w", 0.0)),
            x=float(pose.get("x", 0.0)),
            y=float(pose.get("y", 0.0)),
            yaw=float(pose.get("yaw", 0.0)),
            front_m=_clr("front"),
            left_m=_clr("left"),
            right_m=_clr("right"),
            rear_m=_clr("rear"),
            front_at_deg=_opt_float("front_at_deg"),
            left_at_deg=_opt_float("left_at_deg"),
            right_at_deg=_opt_float("right_at_deg"),
            rear_at_deg=_opt_float("rear_at_deg"),
            path_front_m=path_front,
            path_rear_m=path_rear,
            path_half_width_m=path_half,
            sectors=list(clr.get("sectors") or []),
            scan=scan or None,
            camera_calib=self._undistorter.calibration,
            tf_static=list(d.get("tf_static") or []),
            image_jpeg=img_out,
            lidar_jpeg=lidar_jpeg,
            stale=stale,
            extra={
                "source": "zmq",
                "age_s": round(age, 3),
                "rx_packets": self._rx,
                "clearance": clr,
                "camera": cam_meta,
            },
        )
        return snap

    # ---------------- 下发指令 ----------------
    async def _send(self, v: float, w: float) -> None:
        if self._act_sock is None:
            return
        self._seq += 1
        payload = pickle.dumps(
            {"v": float(v), "w": float(w), "seq": self._seq, "t": time.time()}, protocol=5
        )
        await self._act_sock.send_multipart([b"act", payload])

    async def cmd(self, linear: float, angular: float) -> None:
        v, _ = clamp(float(linear), -self.cfg.linear_max, self.cfg.linear_max)
        w, _ = clamp(float(angular), -self.cfg.angular_max, self.cfg.angular_max)
        await self._send(v, w)

    async def estop(self) -> None:
        # 连发几帧零速度：UDP/TCP 都可能丢，宁可多发
        for _ in range(max(1, self.cfg.stop_repeat)):
            await self._send(0.0, 0.0)
            await asyncio.sleep(0.02)
