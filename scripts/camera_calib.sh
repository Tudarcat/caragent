#!/usr/bin/env bash
# 读取相机的 /camera_info（内参 + 畸变系数）并写入 config/camera.yaml。
# 桥接运行时会优先用实时 /camera_info；这份文件是离线后备/记录。
#   ./scripts/camera_calib.sh          写 config/camera.yaml
#   ./scripts/camera_calib.sh /tmp/c.yaml
source "$(dirname "${BASH_SOURCE[0]}")/_ros.sh"

OUT="${1:-$REPO_ROOT/config/camera.yaml}"
echo "ROS 环境: $(ros_describe)"
ros_run python3 "$REPO_ROOT/ros/camera_info_dump.py" \
  --topic "$(cfg_get ros.camera_info)" --out "$OUT"
