#!/usr/bin/env python3
"""读取 /camera_info 并保存到 config/camera.yaml（在 Humble 容器里跑）。

用法：
    python3 ros/camera_info_dump.py --topic /camera_info --out config/camera.yaml
"""

from __future__ import annotations

import argparse
import sys
import time


def _dump(info: dict) -> str:
    import yaml

    return yaml.safe_dump(info, sort_keys=False, allow_unicode=True)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--topic", default="/camera_info")
    ap.add_argument("--out", default="config/camera.yaml")
    ap.add_argument("--timeout", type=float, default=10.0)
    args = ap.parse_args()

    import rclpy
    from rclpy.node import Node
    from rclpy.qos import HistoryPolicy, QoSProfile, ReliabilityPolicy
    from sensor_msgs.msg import CameraInfo

    rclpy.init()
    node = Node("camera_info_dump")
    got: dict | None = None

    def cb(msg: CameraInfo) -> None:
        nonlocal got
        got = {
            "source": args.topic,
            "frame_id": msg.header.frame_id,
            "width": int(msg.width),
            "height": int(msg.height),
            "distortion_model": msg.distortion_model,
            "K": [float(x) for x in msg.k],
            "D": [float(x) for x in msg.d],
            "R": [float(x) for x in msg.r],
            "P": [float(x) for x in msg.p],
        }

    node.create_subscription(
        CameraInfo,
        args.topic,
        cb,
        QoSProfile(depth=1, reliability=ReliabilityPolicy.RELIABLE, history=HistoryPolicy.KEEP_LAST),
    )
    t0 = time.time()
    while time.time() - t0 < args.timeout and got is None:
        rclpy.spin_once(node, timeout_sec=0.2)
    node.destroy_node()
    if got is None:
        print(f"[error] {args.timeout:g}s 内没有收到 {args.topic}", file=sys.stderr)
        rclpy.try_shutdown()
        return 2
    with open(args.out, "w", encoding="utf-8") as fh:
        fh.write("# 由 ros/camera_info_dump.py 从 /camera_info 读取并生成\n")
        fh.write(_dump(got))
    print(
        f"已保存 {args.out}: {got['width']}x{got['height']} {got['distortion_model']} "
        f"fx={got['K'][0]:.3f} fy={got['K'][4]:.3f} D={got['D'][:5]}"
    )
    rclpy.try_shutdown()
    return 0


if __name__ == "__main__":
    sys.exit(main())
