#!/usr/bin/env bash
# ══════════════════════════════════════════════════════════════════════
# 公共库：读配置 + 在 Humble 容器里执行 ROS 命令
# 被 scripts/*.sh source，不要直接执行
#
# 为什么必须走容器（踩过的坑，别改成宿主机 ROS）：
#   * 本机装的是 ROS2 Jazzy（域 0），车上是 Humble（域 42）。
#     Jazzy 会广播 ParticipantEntitiesInfo 之类的新 builtin 话题，同域时会让车上的
#     wheeltec_robot / 雷达驱动直接崩（Bad alloc deserializing message ...）。
#   * 所以与车通信一律用 Humble 容器，并且统一域 42。
#   * RMW 用 CycloneDDS：实测 FastDDS 下压缩图像只有 0.48 Hz（WiFi 大包被丢包拖死），
#     换 CycloneDDS 后 30 Hz。
# ══════════════════════════════════════════════════════════════════════
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CONFIG="${CARAGENT_CONFIG:-${CONFIG:-$REPO_ROOT/config/caragent.yaml}}"
export REPO_ROOT CONFIG

ROS_IMAGE="${ROS_IMAGE:-wheeltec-humble:latest}"
ROS_DOMAIN="${ROS_DOMAIN_ID:-$(python3 - "$CONFIG" <<'PY'
import sys, yaml
try:
    print(yaml.safe_load(open(sys.argv[1], encoding="utf-8")).get("ros", {}).get("domain_id", 42))
except Exception:
    print(42)
PY
)}"
export ROS_DOMAIN

# ---------------------------------------------------------------- 颜色
c_red()  { printf '\033[31m%s\033[0m\n' "$*"; }
c_grn()  { printf '\033[32m%s\033[0m\n' "$*"; }
c_ylw()  { printf '\033[33m%s\033[0m\n' "$*"; }
c_blu()  { printf '\033[36m%s\033[0m\n' "$*"; }
hr()     { printf '%s\n' "--------------------------------------------------------------"; }

# ---------------------------------------------------------------- 配置
# 从 yaml 读一个值，支持 a.b.c；列表用空格连接，空列表输出空串
cfg_get() {
  python3 - "$CONFIG" "$1" <<'PY'
import sys, yaml
try:
    cfg = yaml.safe_load(open(sys.argv[1], encoding="utf-8")) or {}
except FileNotFoundError:
    print("", end=""); raise SystemExit(0)
node = cfg
for key in sys.argv[2].split("."):
    if not isinstance(node, dict) or key not in node:
        print("", end=""); raise SystemExit(0)
    node = node[key]
if node is None:
    print("", end="")
elif isinstance(node, (list, tuple)):
    print(" ".join(str(x) for x in node), end="")
elif isinstance(node, bool):
    print("true" if node else "false", end="")
else:
    print(node, end="")
PY
}

# 从 tcp://host:port 里取端口
ep_port() { printf '%s' "${1##*:}"; }

# ---------------------------------------------------------------- 容器
ros_mode() {
  if [ -n "${CONTAINER:-}" ]; then echo "exec:$CONTAINER"; return; fi
  if docker image inspect "$ROS_IMAGE" >/dev/null 2>&1; then echo docker; return; fi
  local c
  c=$(docker ps --format '{{.Names}}\t{{.Image}}' 2>/dev/null \
      | awk -F'\t' '$2 ~ /wheeltec/ {print $1; exit}')
  if [ -n "$c" ]; then echo "exec:$c"; return; fi
  if command -v ros2 >/dev/null 2>&1; then echo native; return; fi
  echo none
}

ros_describe() {
  case "$(ros_mode)" in
    docker) echo "Humble 容器（$ROS_IMAGE，域 $ROS_DOMAIN，host 网络，CycloneDDS）" ;;
    exec:*) echo "复用已有容器 ${1:-}" ;;
    native) echo "本机原生 ROS2（distro=${ROS_DISTRO:-?}）—— 与车上 Humble 不同域，慎用" ;;
    *)      echo "不可用（先跑 ./scripts/install_deps.sh 或确认 docker 镜像）" ;;
  esac
}

# 在 ROS 环境里执行一条命令（参数原样透传）
ros_run() {
  local mode; mode=$(ros_mode)
  local rmw="${RMW_IMPLEMENTATION:-rmw_cyclonedds_cpp}"
  case "$mode" in
    docker)
      local tty=(-i)
      if [ -t 0 ] && [ -t 1 ]; then tty=(-it); fi
      docker run --rm "${tty[@]}" \
        --network host --ipc host \
        --user "$(id -u):$(id -g)" \
        -e "ROS_DOMAIN_ID=$ROS_DOMAIN" \
        -e "RMW_IMPLEMENTATION=$rmw" \
        -e "HOME=$HOME" -e "LC_ALL=C.UTF-8" \
        -e "PYTHONUNBUFFERED=1" \
        -v "$HOME:$HOME" \
        -w "$PWD" \
        "$ROS_IMAGE" \
        bash -lc 'source /opt/ros/humble/setup.bash 2>/dev/null || true; exec "$@"' _ "$@"
      ;;
    exec:*)
      docker exec -i "${mode#exec:}" bash -lc \
        'source /opt/ros/humble/setup.bash 2>/dev/null || true; exec "$@"' _ "$@"
      ;;
    native) "$@" ;;
    *)
      echo "[error] 找不到可用的 ROS 环境（期望 docker 镜像 $ROS_IMAGE）" >&2
      exit 1 ;;
  esac
}

# 需要 tty 的场景（长跑的节点）统一走这个别名
ros_run_tty() { ros_run "$@"; }

require_container() {
  local mode; mode=$(ros_mode)
  [ "$mode" = none ] && { c_red "[error] 没有可用的 ROS 环境"; exit 1; }
  echo "$mode"
}
