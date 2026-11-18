#!/usr/bin/env python3
"""速度指令整形器 / 安全层（ROS2 节点，容器内运行，Python 3.10 可用）。

作用：
    1. 限幅：把 /cmd_vel_raw 的 v、ω 夹到安全范围
    2. 限加速度：避免遥操作"猛踩油门"式的 bang-bang 数据，也让策略输出更平滑
    3. 雷达安全停车：正前方最近距离 < safety_stop_m 时强制 v=0
    4. 看门狗：一段时间收不到新指令就平滑归零（防止失控冲出去）

数据采集和策略部署都用它，保证 /cmd_vel 的语义完全一致。

    # 采集：teleop_twist_keyboard 发 /cmd_vel_raw，整形后进底盘
    ros2 run teleop_twist_keyboard teleop_twist_keyboard --ros-args -r cmd_vel:=/cmd_vel_raw
    python3 cmd_shaper.py

    # 部署：策略节点发 /cmd_vel_raw
    python3 cmd_shaper.py --input /cmd_vel_raw
"""

from __future__ import annotations

import argparse
import math

import rclpy
from geometry_msgs.msg import Twist
from rclpy.node import Node
from sensor_msgs.msg import LaserScan


class CmdShaper(Node):
    def __init__(self, args) -> None:
        super().__init__("r550_cmd_shaper")
        self.max_v = args.max_linear
        self.max_w = args.max_angular
        self.acc_v = args.acc_linear
        self.acc_w = args.acc_angular
        self.watchdog = args.watchdog
        self.stop_m = args.safety_stop_m
        self.front_deg = args.front_cone
        self.rate = args.rate
        self.allow_reverse = args.allow_reverse
        self.rear_deg = args.rear_cone
        self.max_reverse = abs(args.max_reverse)

        self.t_v = 0.0
        self.t_w = 0.0
        self.c_v = 0.0
        self.c_w = 0.0
        self.last_cmd_t = self.get_clock().now()
        self.front_clear = math.inf
        self.rear_clear = math.inf

        self.pub = self.create_publisher(Twist, args.output, 10)
        self.create_subscription(Twist, args.input, self.on_cmd, 10)
        self.create_subscription(LaserScan, args.scan, self.on_scan, 10)
        self.create_timer(1.0 / self.rate, self.tick)
        self.get_logger().info(
            f"shaper: {args.input} -> {args.output}  "
            f"v<=+{self.max_v}/-{self.max_reverse if self.allow_reverse else 0} w<={self.max_w}  "
            f"安全停车距离={self.stop_m}m(前后)  "
            f"看门狗={self.watchdog}s"
        )

    def on_cmd(self, msg: Twist) -> None:
        v = float(msg.linear.x)
        # 倒车单独限速：以前这里直接 max(v, 0) 把倒车全吃掉了，
        # 表现就是"发了倒车指令但车不动"。
        if v < 0.0:
            if not self.allow_reverse:
                v = 0.0
            else:
                v = max(-self.max_reverse, v)
        else:
            v = min(self.max_v, v)
        self.t_v = v
        self.t_w = max(-self.max_w, min(self.max_w, float(msg.angular.z)))
        self.last_cmd_t = self.get_clock().now()

    def on_scan(self, msg: LaserScan) -> None:
        if not math.isfinite(self.stop_m) or self.stop_m <= 0:
            return
        flim = math.radians(self.front_deg)
        rlim = math.radians(self.rear_deg)
        best_f, best_r = math.inf, math.inf
        for i, r in enumerate(msg.ranges):
            if not math.isfinite(r) or r <= 0.01:
                continue
            a = msg.angle_min + i * msg.angle_increment
            # 归一到 [-pi, pi]
            a = (a + math.pi) % (2 * math.pi) - math.pi
            if abs(a) <= flim and r < best_f:
                best_f = r
            # 后方锥角：以 ±pi 为中心
            if abs(abs(a) - math.pi) <= rlim and r < best_r:
                best_r = r
        self.front_clear = best_f
        self.rear_clear = best_r

    def _slew(self, cur: float, tgt: float, acc: float, dt: float) -> float:
        d = tgt - cur
        step = acc * dt
        return cur + max(-step, min(step, d))

    def tick(self) -> None:
        dt = 1.0 / self.rate
        now = self.get_clock().now()
        age = (now - self.last_cmd_t).nanoseconds * 1e-9
        tv, tw = self.t_v, self.t_w
        if self.watchdog > 0 and age > self.watchdog:
            tv, tw = 0.0, 0.0
        # 雷达安全层：前方太近不许前进，后方太近不许倒车
        if self.front_clear < self.stop_m and tv > 0.0:
            if self.c_v > 0.02:
                self.get_logger().warn(
                    f"前方 {self.front_clear:.2f}m < {self.stop_m:.2f}m，禁止前进",
                    throttle_duration_sec=1.0,
                )
            tv = 0.0
        if self.rear_clear < self.stop_m and tv < 0.0:
            if self.c_v < -0.02:
                self.get_logger().warn(
                    f"后方 {self.rear_clear:.2f}m < {self.stop_m:.2f}m，禁止倒车",
                    throttle_duration_sec=1.0,
                )
            tv = 0.0

        self.c_v = self._slew(self.c_v, tv, self.acc_v, dt)
        self.c_w = self._slew(self.c_w, tw, self.acc_w, dt)

        msg = Twist()
        msg.linear.x = self.c_v
        msg.angular.z = self.c_w
        self.pub.publish(msg)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--input", default="/cmd_vel_raw")
    ap.add_argument("--output", default="/cmd_vel")
    ap.add_argument("--scan", default="/scan")
    ap.add_argument("--max-linear", type=float, default=0.5)
    ap.add_argument("--max-angular", type=float, default=1.2)
    ap.add_argument("--acc-linear", type=float, default=0.8, help="m/s^2 上限")
    ap.add_argument("--acc-angular", type=float, default=2.0, help="rad/s^2 上限")
    ap.add_argument("--watchdog", type=float, default=0.5, help="秒；0 关闭")
    ap.add_argument("--safety-stop-m", type=float, default=0.25, help="0 关闭雷达安全层")
    ap.add_argument("--front-cone", type=float, default=30.0, help="前方锥角半宽（度）")
    ap.add_argument("--rear-cone", type=float, default=35.0, help="后方锥角半宽（度）")
    ap.add_argument("--rate", type=float, default=20.0)
    ap.add_argument("--allow-reverse", action="store_true")
    ap.add_argument("--max-reverse", type=float, default=0.25, help="倒车速度上限 m/s")
    args = ap.parse_args()

    rclpy.init()
    node = CmdShaper(args)
    try:
        rclpy.spin(node)
    except KeyboardInterrupt:
        pass
    finally:
        node.destroy_node()
        if rclpy.ok():
            rclpy.shutdown()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
