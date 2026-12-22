#!/usr/bin/env python3
"""把 /api/status 的 JSON 读成一行人话。脚本里用：curl -s .../api/status | python3 tools/status.py

不用内联 -c 拼字符串，避免引号转义把错误吞掉（踩过一次：agent 明明起来了却报"没响应"）。
"""

from __future__ import annotations

import json
import sys


def main() -> int:
    try:
        d = json.load(sys.stdin)
    except Exception as exc:  # noqa: BLE001
        print(f"读不到状态：{exc}")
        return 1

    s = d.get("snapshot") or {}
    c = s.get("clearance_m") or {}
    p = s.get("pose_m") or {}
    v = s.get("velocity") or {}

    def num(x, nd=2):
        return "—" if x is None else f"{x:.{nd}f}"

    print(f"agent    : 就绪={d.get('ready')}  链路={d.get('link')}  模型={d.get('model')}  "
          f"推理={d.get('reasoning_effort')}  stale={s.get('stale')}  busy={d.get('busy')}")
    print(f"净空     : 前 {num(c.get('front'))} / 左 {num(c.get('left'))} / 右 {num(c.get('right'))}"
          f" / 后 {num(c.get('rear'))} m")
    ang = s.get("clearance_at_deg") or {}
    if ang:
        print("最近点方位: " + "  ".join(f"{k}={v:+.0f}°" for k, v in ang.items() if v is not None))
    path = s.get("path") or {}
    if path:
        print(f"走廊净空 : 前 {num(path.get('front_m'))} / 后 {num(path.get('rear_m'))} m"
              f" (半宽 {path.get('half_width_m')} m)")
    print(f"位姿     : ({num(p.get('x'))}, {num(p.get('y'))})  yaw {num(p.get('yaw_deg'), 1)}°  "
          f"v {num(v.get('linear_mps'))} m/s  ω {num(v.get('angular_rps'))} rad/s")
    cam = s.get("camera") or {}
    if cam:
        print(f"相机     : {cam.get('width')}x{cam.get('height')} {cam.get('model', '')} "
              f"fov={cam.get('fov_x_deg')}° 去畸变={cam.get('undistorted')} source={cam.get('source')}")
    if d.get("startup_error"):
        print(f"启动错误 : {d['startup_error']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
