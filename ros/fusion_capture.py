#!/usr/bin/env python3
"""一次性抓取融合测试所需的数据（相机帧 + 雷达 + camera_info + 静态 TF）。

在 Humble 容器内运行，输出目录在 host 可访问的 $HOME 下：
    bundle.json + frame.jpg
"""

from __future__ import annotations

import argparse
import json
import math
import sys
import time
from pathlib import Path


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--image-topic", default="/image_raw/compressed")
    ap.add_argument("--scan-topic", default="/scan")
    ap.add_argument("--camera-info-topic", default="/camera_info")
    ap.add_argument("--tf-static-topic", default="/tf_static")
    ap.add_argument("--timeout", type=float, default=10.0)
    args = ap.parse_args()

    import rclpy
    from rclpy.node import Node
    from rclpy.qos import DurabilityPolicy, HistoryPolicy, QoSProfile, ReliabilityPolicy
    from sensor_msgs.msg import CameraInfo, CompressedImage, LaserScan
    from tf2_msgs.msg import TFMessage

    rclpy.init()
    node = Node("fusion_capture_once")
    state: dict = {"img": None, "scan": None, "camera": None, "tf": {}}

    qos_best = QoSProfile(depth=1, reliability=ReliabilityPolicy.BEST_EFFORT, history=HistoryPolicy.KEEP_LAST)
    qos_rel = QoSProfile(depth=1, reliability=ReliabilityPolicy.RELIABLE, history=HistoryPolicy.KEEP_LAST)
    qos_tf = QoSProfile(depth=10, reliability=ReliabilityPolicy.RELIABLE, durability=DurabilityPolicy.TRANSIENT_LOCAL, history=HistoryPolicy.KEEP_LAST)

    def on_img(msg: CompressedImage) -> None:
        if state["img"] is None:
            state["img"] = bytes(msg.data)

    def on_scan(msg: LaserScan) -> None:
        if state["scan"] is None:
            state["scan"] = msg

    def on_camera(msg: CameraInfo) -> None:
        if state["camera"] is None:
            state["camera"] = msg

    def on_tf(msg: TFMessage) -> None:
        for t in msg.transforms:
            # 用 (parent, child) 做键：同一 child 可能同时由 URDF 和 base_to_* 发布
            # （base_footprint->camera_link 与 base_link->camera_link 不一致），不能互相覆盖。
            state["tf"][(t.header.frame_id, t.child_frame_id)] = {
                "parent": t.header.frame_id,
                "child": t.child_frame_id,
                "translation": [t.transform.translation.x, t.transform.translation.y, t.transform.translation.z],
                "rotation": [t.transform.rotation.x, t.transform.rotation.y, t.transform.rotation.z, t.transform.rotation.w],
            }

    node.create_subscription(CompressedImage, args.image_topic, on_img, qos_best)
    node.create_subscription(LaserScan, args.scan_topic, on_scan, qos_best)
    node.create_subscription(CameraInfo, args.camera_info_topic, on_camera, qos_rel)
    node.create_subscription(TFMessage, args.tf_static_topic, on_tf, qos_tf)

    def ready() -> bool:
        return (
            state["img"] is not None
            and state["scan"] is not None
            and state["camera"] is not None
            and any(c == "laser" for _p, c in state["tf"])
            and any(c == "camera_link" for _p, c in state["tf"])
        )

    t0 = time.time()
    while time.time() - t0 < args.timeout and not ready():
        rclpy.spin_once(node, timeout_sec=0.1)
    if not ready():
        missing = [k for k, v in (("image", state["img"]), ("scan", state["scan"]), ("camera_info", state["camera"])) if v is None]
        if not any(c == "laser" for _p, c in state["tf"]) or not any(c == "camera_link" for _p, c in state["tf"]):
            missing.append("tf_static(laser/camera_link)")
        print(f"[error] 抓取超时，缺少: {missing}", file=sys.stderr)
        node.destroy_node()
        rclpy.try_shutdown()
        return 2

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    frame_path = out_dir / "frame.jpg"
    frame_path.write_bytes(state["img"])

    scan = state["scan"]
    cam = state["camera"]
    ranges = [float(x) if math.isfinite(x) else None for x in scan.ranges]
    bundle = {
        "captured_at": time.time(),
        "image": str(frame_path),
        "base_frame": "base_footprint",
        "laser_frame": scan.header.frame_id,
        "camera_frame": cam.header.frame_id,
        "scan": {
            "ranges": ranges,
            "angle_min": float(scan.angle_min),
            "angle_increment": float(scan.angle_increment),
            "range_min": float(scan.range_min),
            "range_max": float(scan.range_max),
        },
        "camera": {
            "width": int(cam.width),
            "height": int(cam.height),
            "distortion_model": cam.distortion_model,
            "frame_id": cam.header.frame_id,
            "K": [float(x) for x in cam.k],
            "D": [float(x) for x in cam.d],
            "R": [float(x) for x in cam.r],
            "P": [float(x) for x in cam.p],
        },
        "tf": list(state["tf"].values()),
    }
    (out_dir / "bundle.json").write_text(json.dumps(bundle, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"saved {frame_path} and bundle.json; tf entries={len(state['tf'])}")
    node.destroy_node()
    rclpy.try_shutdown()
    return 0


if __name__ == "__main__":
    sys.exit(main())
