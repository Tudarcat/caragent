#!/usr/bin/env bash
# 相机 + 雷达融合测试：抓一帧相机/雷达/camera_info/tf_static，投影并出叠加图。
#   PY=/path/to/venv/bin/python ./scripts/fusion_test.sh [输出图]
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/_ros.sh"
PY="${PY:-python3}"
OUT="${1:-$REPO_ROOT/docs/fusion-test.jpg}"
CAP_DIR="${CARAGENT_FUSION_DIR:-$HOME/.cache/caragent/fusion}"
mkdir -p "$CAP_DIR"

echo "ROS 环境: $(ros_describe)"
ros_run python3 "$REPO_ROOT/ros/fusion_capture.py" --out-dir "$CAP_DIR"
"$PY" "$REPO_ROOT/tools/fusion_render.py" --bundle "$CAP_DIR/bundle.json" --out "$OUT"
