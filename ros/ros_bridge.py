#!/usr/bin/env python3
"""ROS2 <-> ZMQ 桥接（容器内运行，Python 3.10 + rclpy，不需要 torch）。

    /image_raw/compressed ─┐
    /scan                 ─┼─▶ 打包 ──▶ policy_server.py (:5541)
    /odom, /cmd_vel       ─┘              │
                                          ▼
    /cmd_vel_raw  ◀────────── 解包 (v, ω) ◀── (:5542)

然后由 cmd_shaper.py 把 /cmd_vel_raw 整形/限幅/雷达保底后发到 /cmd_vel。

依赖（容器内）：
    apt-get install -y python3-numpy python3-zmq

自测（不需要策略服务）：
    python3 ros_bridge.py --selftest
"""

from __future__ import annotations

import argparse
import pickle
import sys
import time

import math

import numpy as np

PKG_DOC = __doc__


class Bridge:
    def __init__(self, args) -> None:  # noqa: ANN001
        import rclpy
        from geometry_msgs.msg import Twist
        from nav_msgs.msg import Odometry
        from rclpy.node import Node
        from rclpy.qos import HistoryPolicy, QoSProfile, ReliabilityPolicy
        from sensor_msgs.msg import CameraInfo, CompressedImage, Image, LaserScan

        self.rclpy = rclpy
        self.Node = Node
        self.msg_twist = Twist

        node = Node("r550_ros_bridge")
        self.node = node
        self.args = args
        self.zmq = __import__("zmq")
        self.ctx = self.zmq.Context.instance()
        self.pub = self.ctx.socket(self.zmq.PUB)
        self.pub.bind(f"tcp://*:{args.obs_port}")
        self.sub = self.ctx.socket(self.zmq.SUB)
        self.sub.connect(f"tcp://127.0.0.1:{args.act_port}")
        self.sub.setsockopt(self.zmq.SUBSCRIBE, b"act")
        self.sub.setsockopt(self.zmq.CONFLATE, 1)

        self.camera: dict | None = None
        self.camera_t = 0.0
        self.img_bytes: bytes | None = None
        self.img_t = 0.0
        self.scan: dict | None = None
        self.scan_t = 0.0
        self.v = 0.0
        self.w = 0.0
        self.x = 0.0
        self.y = 0.0
        self.yaw = 0.0
        self.v_cmd = 0.0
        self.w_cmd = 0.0
        self.last_act_t = 0.0
        self.last_pub_t = 0.0
        self.n_img = 0
        self.n_act = 0
        self.received_any = False

        qos = QoSProfile(depth=1, reliability=ReliabilityPolicy.BEST_EFFORT, history=HistoryPolicy.KEEP_LAST)

        if args.compressed:
            node.create_subscription(CompressedImage, args.image_topic, self._on_compressed, qos)
        else:
            node.create_subscription(Image, args.image_topic, self._on_image, qos)
        node.create_subscription(LaserScan, args.scan_topic, self._on_scan, qos)
        # CameraInfo 由 usb_cam 以 RELIABLE 发布；用相同 QoS，否则收不到
        from rclpy.qos import ReliabilityPolicy as _Rel

        cam_qos = QoSProfile(depth=1, reliability=_Rel.RELIABLE, history=HistoryPolicy.KEEP_LAST)
        node.create_subscription(CameraInfo, args.camera_info_topic, self._on_camera_info, cam_qos)
        node.create_subscription(Odometry, args.odom_topic, self._on_odom, 10)
        node.create_subscription(Twist, args.cmd_topic, self._on_cmd, 10)

        self.cmd_pub = node.create_publisher(Twist, args.out_topic, 10)
        node.create_timer(1.0 / args.rate, self._tick_publish)
        node.create_timer(0.02, self._tick_actions)
        node.get_logger().info(
            f"bridge: {args.image_topic} + {args.scan_topic} + {args.odom_topic} -> ZMQ:{args.obs_port}; "
            f"ZMQ:{args.act_port} -> {args.out_topic}  {args.rate}Hz"
        )

    # ---- ROS 回调 -------------------------------------------------
    def _on_camera_info(self, msg) -> None:  # noqa: ANN001
        first = self.camera is None
        self.camera = {
            "width": int(msg.width),
            "height": int(msg.height),
            "distortion_model": str(msg.distortion_model),
            "K": [float(x) for x in msg.k],
            "D": [float(x) for x in msg.d],
            "R": [float(x) for x in msg.r],
            "P": [float(x) for x in msg.p],
            "frame_id": str(msg.header.frame_id),
        }
        self.camera_t = time.time()
        if first:
            self.node.get_logger().info(
                f"camera_info: {msg.width}x{msg.height} {msg.distortion_model} "
                f"fx={msg.k[0]:.1f} fy={msg.k[4]:.1f}"
            )

    def _on_compressed(self, msg) -> None:  # noqa: ANN001
        self.img_bytes = bytes(msg.data)
        self.img_t = time.time()
        self.n_img += 1

    def _on_image(self, msg) -> None:  # noqa: ANN001
        import cv2

        enc = (msg.encoding or "").lower()
        h, w, step = int(msg.height), int(msg.width), int(msg.step)
        buf = np.frombuffer(msg.data, dtype=np.uint8)
        if enc in ("rgb8", "bgr8"):
            arr = buf.reshape(h, step)[:, : w * 3].reshape(h, w, 3)
            if enc == "rgb8":
                arr = arr[:, :, ::-1]
        elif enc in ("mono8", "8uc1"):
            arr = cv2.cvtColor(buf.reshape(h, step)[:, :w], cv2.COLOR_GRAY2BGR)
        else:
            self.node.get_logger().warn(f"不支持的编码 {enc}（改用 compressed 话题）", throttle_duration_sec=5.0)
            return
        ok, enc_img = cv2.imencode(".jpg", arr, [int(cv2.IMWRITE_JPEG_QUALITY), self.args.jpeg_quality])
        if ok:
            self.img_bytes = enc_img.tobytes()
            self.img_t = time.time()
            self.n_img += 1

    def _on_scan(self, msg) -> None:  # noqa: ANN001
        self.scan = {
            "ranges": np.asarray(msg.ranges, dtype=np.float32),
            "angle_min": float(msg.angle_min),
            "angle_increment": float(msg.angle_increment),
        }
        self.scan_t = time.time()

    def _on_odom(self, msg) -> None:  # noqa: ANN001
        self.v = float(msg.twist.twist.linear.x)
        self.w = float(msg.twist.twist.angular.z)
        # 位姿：给上层 agent 做闭环控制（"再往前 0.5m"）用
        ps = msg.pose.pose
        self.x = float(ps.position.x)
        self.y = float(ps.position.y)
        q = ps.orientation
        # yaw = atan2(2(wz+xy), 1-2(y^2+z^2))
        self.yaw = float(
            math.atan2(2.0 * (q.w * q.z + q.x * q.y), 1.0 - 2.0 * (q.y * q.y + q.z * q.z))
        )

    def _on_cmd(self, msg) -> None:  # noqa: ANN001
        self.v_cmd = float(msg.linear.x)
        self.w_cmd = float(msg.angular.z)

    def _clearance(self) -> dict:
        """正前/左/右/正后四个锥角内的最近距离（米）。给 agent 判断空间用。

        都是"该扇形内最近回波"，不是"路径是否可通"——所以偏保守。
        rear 是后加的：倒车以前没有任何净空数据。
        """
        sc = self.scan
        if not sc:
            return {}
        r = sc["ranges"]
        if len(r) == 0:
            return {}
        import math

        ang = sc["angle_min"] + np.arange(len(r), dtype=np.float32) * sc["angle_increment"]
        out = {}
        for name, center, half in (
            ("front", 0.0, 30.0),
            ("left", math.pi / 2, 35.0),
            ("right", -math.pi / 2, 35.0),
            ("rear", math.pi, 35.0),
        ):
            diff = (ang - center + math.pi) % (2 * math.pi) - math.pi
            sel = np.abs(diff) <= math.radians(half)
            vals = r[sel]
            vals = vals[np.isfinite(vals) & (vals > 0.05)]
            out[name] = float(vals.min()) if vals.size else None
        return out

    # ---- ZMQ ------------------------------------------------------
    def _tick_publish(self) -> None:
        # 只要雷达还在就继续发布车况：相机挂了不该让里程计/雷达一起"失踪"。
        if self.scan is None:
            self.node.get_logger().warn("等雷达中…", throttle_duration_sec=3.0)
            return
        now = time.time()
        image_age = (now - self.img_t) if self.img_t else None
        image_ok = self.img_bytes is not None and image_age is not None and image_age <= self.args.stale
        if not image_ok:
            self.node.get_logger().warn(
                f"图像不可用（age={image_age if image_age is not None else -1:.1f}s），"
                "继续发布雷达/里程计",
                throttle_duration_sec=5.0,
            )
        obs = {
            "t": now,
            "image_jpeg": self.img_bytes if image_ok else None,
            "image_age_s": round(image_age, 3) if image_age is not None else None,
            "scan": self.scan,
            "camera": self.camera,
            "v": self.v,
            "w": self.w,
            "pose": {
                "x": self.x,
                "y": self.y,
                "yaw": self.yaw,
                "clearance": self._clearance(),
            },
            "v_cmd": self.v_cmd,
            "w_cmd": self.w_cmd,
        }
        self.pub.send_multipart([b"obs", pickle.dumps(obs, protocol=5)])
        self.last_pub_t = now

    def _tick_actions(self) -> None:
        # 非阻塞收策略动作
        while self.sub.poll(0):
            try:
                _topic, payload = self.sub.recv_multipart()
                d = pickle.loads(payload)
            except Exception:  # noqa: BLE001
                continue
            self.v_cmd = float(d["v"])
            self.w_cmd = float(d["w"])
            self.last_act_t = time.time()
            self.n_act += 1
            msg = self.msg_twist()
            msg.linear.x = self.v_cmd
            msg.angular.z = self.w_cmd
            self.cmd_pub.publish(msg)

        # 看门狗：策略断了就急停（cmd_shaper 自己的看门狗也会兜底，这里是双保险）
        if self.last_act_t and time.time() - self.last_act_t > self.args.watchdog:
            if self.v_cmd != 0.0 or self.w_cmd != 0.0:
                self.node.get_logger().warn("策略超时，发布零速", throttle_duration_sec=2.0)
            self.v_cmd = 0.0
            self.w_cmd = 0.0


def selftest() -> int:
    """不连 ROS：验证 pickle 往返与尺寸。"""
    n = 360
    obs = {
        "t": time.time(),
        "image_jpeg": b"\xff\xd8fake\xff\xd9",
        "scan": {"ranges": np.zeros(n, dtype=np.float32), "angle_min": -3.14, "angle_increment": 0.017},
        "v": 0.0,
        "w": 0.0,
        "v_cmd": 0.0,
        "w_cmd": 0.0,
    }
    b = pickle.dumps(obs, protocol=5)
    back = pickle.loads(b)
    assert back["scan"]["ranges"].shape == (n,)
    print(f"pickle roundtrip ok, {len(b)} bytes")
    try:
        import zmq  # noqa: F401

        print("pyzmq ok")
    except ImportError:
        print("pyzmq 缺失：apt-get install -y python3-zmq")
    try:
        import rclpy  # noqa: F401

        print("rclpy ok")
    except ImportError:
        print("rclpy 缺失（应本应在容器内运行）")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--image-topic", default="/image_raw/compressed")
    ap.add_argument("--compressed", action="store_true", default=None)
    ap.add_argument("--scan-topic", default="/scan")
    ap.add_argument("--camera-info-topic", default="/camera_info")
    ap.add_argument("--odom-topic", default="/odom")
    ap.add_argument("--cmd-topic", default="/cmd_vel")
    ap.add_argument("--out-topic", default="/cmd_vel_raw")
    ap.add_argument("--obs-port", type=int, default=5541)
    ap.add_argument("--act-port", type=int, default=5542)
    ap.add_argument("--rate", type=float, default=10.0)
    ap.add_argument("--jpeg-quality", type=int, default=80)
    ap.add_argument("--watchdog", type=float, default=0.4)
    ap.add_argument("--stale", type=float, default=1.0)
    ap.add_argument("--selftest", action="store_true")
    args = ap.parse_args()

    if args.selftest:
        return selftest()
    if args.compressed is None:  # 按话题名猜
        args.compressed = "compressed" in args.image_topic

    import rclpy

    rclpy.init()
    bridge = Bridge(args)
    try:
        rclpy.spin(bridge.node)
    except KeyboardInterrupt:
        pass
    finally:
        bridge.node.destroy_node()
        rclpy.shutdown()
    return 0


if __name__ == "__main__":
    sys.exit(main())
