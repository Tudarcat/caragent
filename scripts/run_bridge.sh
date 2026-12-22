#!/usr/bin/env bash
# 容器内运行的 ROS <-> ZMQ 桥接
#
#   /image_raw/compressed + /scan + /odom  ->  ZMQ:5541   给 caragent
#   ZMQ:5542  ->  /cmd_vel_raw                             agent 的动作，再经整形器
#
# 前端是 `python -m caragent.cli --zmq`；两者端口必须和 config/caragent.yaml 的
# robot.zmq.* 一致，这里直接从那两个 endpoint 里端口，避免两处配置漂移。
source "$(dirname "${BASH_SOURCE[0]}")/_ros.sh"

OBS_PORT="$(ep_port "$(cfg_get robot.zmq.obs_endpoint)")"
ACT_PORT="$(ep_port "$(cfg_get robot.zmq.act_endpoint)")"
CMD_TOPIC="$(cfg_get ros.cmd_raw)"

echo "ROS 环境: $(ros_describe)"
ros_run python3 -c 'import zmq, numpy' 2>/dev/null || {
  c_red "[error] 容器里缺 pyzmq/numpy，先跑 ./scripts/install_deps.sh"
  exit 1
}

c_blu ">>> 桥接: $(cfg_get ros.image) + $(cfg_get ros.lidar) + $(cfg_get ros.odom) -> ZMQ:$OBS_PORT"
c_blu ">>>       ZMQ:$ACT_PORT -> $CMD_TOPIC   (${OBS_PORT}/${ACT_PORT}, $(cfg_get ros.bridge.rate_hz)Hz)"

COMPRESSED=""
[ "$(cfg_get ros.image_is_compressed)" = "true" ] && COMPRESSED="--compressed"

ros_run_tty python3 "$REPO_ROOT/ros/ros_bridge.py" \
  --image-topic "$(cfg_get ros.image)" \
  $COMPRESSED \
  --scan-topic "$(cfg_get ros.lidar)" \
  --camera-info-topic "$(cfg_get ros.camera_info)" \
  --tf-static-topic "$(cfg_get ros.tf_static)" \
  --corridor-half-width "$(cfg_get robot.path_half_width_m)" \
  --odom-topic "$(cfg_get ros.odom)" \
  --cmd-topic "$CMD_TOPIC" \
  --out-topic "$CMD_TOPIC" \
  --obs-port "$OBS_PORT" \
  --act-port "$ACT_PORT" \
  --rate "$(cfg_get ros.bridge.rate_hz)"
