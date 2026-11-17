#!/usr/bin/env bash
# ══════════════════════════════════════════════════════════════════════
# 小车端控制：在小车上起底盘/雷达/相机，以及诊断
#
#   ./scripts/car.sh check      全面诊断（网络 / SSH / 车端 ROS / 本机容器 / DDS 发现）
#   ./scripts/car.sh sensors    起底盘 + 雷达 + 相机（agent 需要全套）
#   ./scripts/car.sh chassis    只起底盘（不含雷达/相机）
#   ./scripts/car.sh camera     只起相机
#   ./scripts/car.sh stop       停掉车上所有 ROS 节点并清理 DDS 共享内存
#   ./scripts/car.sh topics     列出车上的话题（走 Humble 容器）
#   ./scripts/car.sh echo /odom 看某个话题
#   ./scripts/car.sh ssh        登录小车
#
# 说明：相机图像不需要在这里另开通道 —— agent 通过 scripts/run_bridge.sh
# 订阅 /image_raw/compressed 拿到帧。
#
# 这个脚本从 ~/桌面/ROS/connect_wheeltec.sh 收编过来，只保留 agent 真正用到的部分
# （录包/建图/rviz 那些属于 smolvla 的数据管线）。踩过的坑都留在注释里。
# ══════════════════════════════════════════════════════════════════════
set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=_ros.sh
source "$SCRIPT_DIR/_ros.sh"

ROBOT_IP="${ROBOT_IP:-192.168.0.100}"
ROBOT_USER="${ROBOT_USER:-wheeltec}"
ROBOT_PASS="${ROBOT_PASS:-dongguan}"
WORK_DIR="${WHEELTEC_HOME:-$HOME/.wheeltec}"
mkdir -p "$WORK_DIR"

# 车上的 ROS 环境：域 42 + 两个 setup.bash
ROBOT_SETUP="export ROS_DOMAIN_ID=$ROS_DOMAIN; export RMW_IMPLEMENTATION=${CAR_ROBOT_RMW:-rmw_fastrtps_cpp}; source /opt/ros/humble/setup.bash >/dev/null 2>&1; source /home/wheeltec/wheeltec_ros2/install/setup.bash >/dev/null 2>&1"

# ---------------------------------------------------------------- SSH
ASKPASS="$WORK_DIR/askpass.sh"
init_askpass() { printf '#!/bin/sh\nprintf "%%s\\n" %q\n' "$ROBOT_PASS" > "$ASKPASS"; chmod 700 "$ASKPASS"; }
have_key() { [ -f "$WORK_DIR/id_ed25519" ]; }

ssh_opts=(-o StrictHostKeyChecking=no -o UserKnownHostsFile="$WORK_DIR/known_hosts"
          -o ConnectTimeout=5 -o ServerAliveInterval=15 -o NumberOfPasswordPrompts=1)

robot_ssh() {
    init_askpass
    local keyarg=()
    have_key && keyarg=(-i "$WORK_DIR/id_ed25519")
    SSH_ASKPASS="$ASKPASS" SSH_ASKPASS_REQUIRE=force DISPLAY=:0 \
    setsid -w ssh "${ssh_opts[@]}" "${keyarg[@]}" "$ROBOT_USER@$ROBOT_IP" "$@" 2>&1
}

robot_scp() {
    init_askpass
    local keyarg=()
    have_key && keyarg=(-i "$WORK_DIR/id_ed25519")
    SSH_ASKPASS="$ASKPASS" SSH_ASKPASS_REQUIRE=force DISPLAY=:0 \
    setsid -w scp "${ssh_opts[@]}" "${keyarg[@]}" "$@" 2>&1
}

local_ip() { ip -4 route get "$ROBOT_IP" 2>/dev/null | grep -oP 'src \K[0-9.]+' | head -1; }
local_iface() { ip -4 route get "$ROBOT_IP" 2>/dev/null | grep -oP 'dev \K[^ ]+' | head -1; }

# ---------------------------------------------------------------- 启动
cmd_chassis() {
    local running
    running="$(robot_ssh "pgrep -cf 'wheeltec_robot_[n]ode' || true" | tr -d '\r ' | head -1)"
    if [ "${running:-0}" != "0" ]; then
        c_ylw ">>> 底盘已在运行 (wheeltec_robot_node × $running)，跳过"
    else
        c_blu ">>> 在小车上启动底盘（域 $ROS_DOMAIN，不含雷达）"
        robot_ssh "setsid nohup bash -lc '$ROBOT_SETUP; exec ros2 launch turn_on_wheeltec_robot turn_on_wheeltec_robot.launch.py' > /tmp/wheeltec_bringup.log 2>&1 < /dev/null & sleep 1; echo started" >/dev/null
        sleep 10
    fi
    c_grn ">>> 底盘就绪"
}

cmd_lidar() {
    c_blu ">>> 在小车上启动雷达"
    robot_ssh "setsid nohup bash -lc '$ROBOT_SETUP; exec ros2 launch turn_on_wheeltec_robot wheeltec_lidar.launch.py' > /tmp/wheeltec_lidar.log 2>&1 < /dev/null & sleep 1; echo started" >/dev/null
    sleep 6
}

cmd_camera() {
    c_blu ">>> 检查相机设备节点"
    robot_ssh "ls -l /dev/RgbCam >/dev/null 2>&1 && echo '    /dev/RgbCam 就绪' || echo '    [warn] 没有 /dev/RgbCam'" | sed 's/^/ /'
    c_blu ">>> 在小车上启动相机"
    robot_ssh "setsid nohup bash -lc '$ROBOT_SETUP; exec ros2 launch turn_on_wheeltec_robot wheeltec_camera.launch.py' > /tmp/wheeltec_camera.log 2>&1 < /dev/null & sleep 1; echo started" >/dev/null
    sleep 14
    robot_ssh "bash -lc '$ROBOT_SETUP; echo -n \"   usb_cam 进程数: \"; pgrep -cf usb_cam_node; echo -n \"   图像话题数: \"; timeout 15 ros2 topic list 2>/dev/null | grep -ci image'" | sed 's/^/ /'
    c_ylw "   注意：usb_cam 有个老毛病——进程活着、设备也占着，但不进 ROS 图（Publisher count 0）。"
    c_ylw "        遇到就 ./scripts/car.sh stop && ./scripts/car.sh camera 重来一次。"
}

cmd_start() {
    c_blu ">>> 启动底盘 + 雷达 + 相机"
    cmd_chassis
    cmd_lidar
    c_blu ">>> 小车话题数: $(robot_ssh "bash -lc '$ROBOT_SETUP; timeout 15 ros2 topic list 2>/dev/null | wc -l'")"
    cmd_camera
    c_grn ">>> 车端启动完毕，接下来：./scripts/run_bridge.sh 与 ./scripts/run_shaper.sh（或直接 ./scripts/up.sh）"
}

cmd_stop() {
    c_blu ">>> 停掉车上的 ROS 节点，并清理 DDS 共享内存"
    local b64
    b64="$(base64 -w0 "$REPO_ROOT/tools/robot_cleanup.sh")"
    robot_ssh "echo $b64 | base64 -d > /tmp/robot_cleanup.sh && bash /tmp/robot_cleanup.sh" \
        | grep -E "清理前|剩余|CLEANUP_DONE" | sed 's/^/   /'
    c_grn ">>> 已停止"
}

# ---------------------------------------------------------------- 诊断
cmd_check() {
    hr
    c_blu "1) 网络"
    echo "   小车地址 : $ROBOT_IP"
    echo "   本机网卡 : $(local_iface) ($(local_ip))"
    if timeout 5 ping -c 2 -W 2 "$ROBOT_IP" >/dev/null 2>&1; then
        c_grn "   ✓ ping 通"
    else
        c_red "   ✗ ping 不通 —— 检查小车电源与 WiFi（后面的检查跳过，免得等超时）"
        hr
        return 1
    fi

    hr; c_blu "2) SSH"
    local h
    h="$(robot_ssh 'hostname; uname -m' | tr '\n' ' ')"
    if echo "$h" | grep -q wheeltec; then c_grn "   ✓ SSH 可登录 ($h)"; else c_red "   ✗ SSH 失败: $h"; fi

    hr; c_blu "3) 小车 ROS2 状态（域 $ROS_DOMAIN）"
    robot_ssh "bash -lc '$ROBOT_SETUP; echo -n \"   ROS_DISTRO=\"; echo \$ROS_DISTRO; echo -n \"   话题数=\"; timeout 15 ros2 topic list 2>/dev/null | wc -l'" | sed 's/^/ /'

    hr; c_blu "4) 本机 ROS 容器"
    if [ "$(ros_mode)" = docker ]; then c_grn "   ✓ $ROS_IMAGE 就绪"; else c_red "   ✗ 没有可用容器，先跑 ./scripts/install_deps.sh"; fi

    hr; c_blu "5) DDS 发现（约 15 秒）"
    local n
    n="$(ros_run bash -lc 'source /opt/ros/humble/setup.bash 2>/dev/null; sleep 12; ros2 topic list 2>/dev/null | wc -l' 2>/dev/null | tail -1 | tr -d ' ')"
    if [ "${n:-0}" -ge 8 ]; then
        c_grn "   ✓ 发现 $n 个话题"
        ros_run bash -lc 'source /opt/ros/humble/setup.bash 2>/dev/null; ros2 topic list 2>/dev/null' \
            | grep -E "^/(image_raw|scan|odom|cmd_vel)" | sed 's/^/     /'
    else
        c_red "   ✗ 只发现 ${n:-0} 个话题"
        echo "   排查: 车端没起（./scripts/car.sh start）；WiFi 重连后 IP 可能变了"
    fi
    hr
}

cmd_topics() {
    ros_run bash -lc 'source /opt/ros/humble/setup.bash 2>/dev/null; timeout 20 ros2 topic list 2>/dev/null'
}

cmd_echo() {
    local topic="${1:-/odom}"
    ros_run bash -lc "source /opt/ros/humble/setup.bash 2>/dev/null; timeout 15 ros2 topic echo $topic 2>/dev/null | head -40"
}

cmd_setup() {
    c_blu ">>> 生成 SSH 密钥并推到小车（免密）"
    [ -f "$WORK_DIR/id_ed25519" ] || ssh-keygen -t ed25519 -N "" -f "$WORK_DIR/id_ed25519" -q
    init_askpass
    SSH_ASKPASS="$ASKPASS" SSH_ASKPASS_REQUIRE=force DISPLAY=:0 setsid -w \
        ssh-copy-id -i "$WORK_DIR/id_ed25519.pub" "${ssh_opts[@]}" "$ROBOT_USER@$ROBOT_IP" >/dev/null 2>&1
    c_grn ">>> 完成，后续不用再输密码"
}

usage() {
    sed -n '3,14p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
}

case "${1:-}" in
    check)   cmd_check ;;
    start|sensors) cmd_start ;;
    chassis) cmd_chassis ;;
    lidar)   cmd_lidar ;;
    camera)  cmd_camera ;;
    stop)    cmd_stop ;;
    topics)  cmd_topics ;;
    echo)    shift; cmd_echo "$@" ;;
    setup)   cmd_setup ;;
    ssh)     robot_ssh 'exec bash -l' ;;
    *)       usage ;;
esac
