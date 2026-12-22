#!/usr/bin/env python3
"""把融合采集的 bundle 渲染成"激光点叠加在相机图"的测试图。"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from caragent.config import load_config  # noqa: E402
from caragent.robot.camera import CameraCalib  # noqa: E402
from caragent.robot.fusion import lookup_transform, render_fusion  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--bundle", required=True)
    ap.add_argument("--out", default=str(ROOT / "docs" / "fusion-test.jpg"))
    ap.add_argument("--alpha", type=float, default=0.0)
    ap.add_argument("--input-undistorted", action="store_true")
    ap.add_argument("--body-width-m", type=float, default=None, help="车体宽度（默认取 config.robot.body_width_m）")
    args = ap.parse_args()

    bp = Path(args.bundle)
    bundle = json.loads(bp.read_text(encoding="utf-8"))
    img_path = Path(bundle["image"])
    if not img_path.is_absolute():
        img_path = bp.parent / img_path
    image = img_path.read_bytes()
    camera = CameraCalib.from_mapping(bundle["camera"], source="fusion_bundle")
    tf = bundle.get("tf", [])
    base = bundle.get("base_frame", "base_footprint")
    laser = bundle.get("laser_frame", "laser")
    cam_frame = bundle.get("camera_frame", "camera")
    T_base_laser = lookup_transform(tf, base, laser)
    try:
        T_base_camera = lookup_transform(tf, base, cam_frame)
    except LookupError:
        T_base_camera = lookup_transform(tf, base, "camera_link")
    body_width = args.body_width_m
    if body_width is None:
        body_width = load_config().robot.body_width_m
    jpeg, stats = render_fusion(
        image,
        bundle["scan"],
        camera,
        T_base_laser,
        T_base_camera,
        alpha=args.alpha,
        input_undistorted=args.input_undistorted,
        body_half_width_m=body_width / 2.0,
    )
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(jpeg)
    print(json.dumps(stats, ensure_ascii=False, indent=2))
    print(f"saved {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
