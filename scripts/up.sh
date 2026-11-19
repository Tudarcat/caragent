#!/usr/bin/env bash
# 一键拉起：桥接 + 整形器 + agent（浏览器自己开 http://127.0.0.1:8850）
#
#   ./scripts/up.sh                  全套（假设车端已经 ./scripts/car.sh start 过）
#   ./scripts/up.sh --fake           不接车，用仿真车（写代码/调提示词时用）
#   ./scripts/up.sh --car            先起车端（chassis+lidar+camera）再起全套
#   ./scripts/up.sh --python PATH    指定 Python 解释器（等价环境变量 PY=PATH）
#   PY=PATH ./scripts/up.sh          通过环境变量指定 Python 解释器
#
# 会检查每一步是否真的起来了，失败就明确告诉你差哪一环。
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=_ros.sh
source "$SCRIPT_DIR/_ros.sh"

# Python 解释器优先级：--python/-p 传参 > 环境变量 PY > 系统 python3
PY="${PY:-python3}"
MODE="real"
args=("$@")
i=0
while [ "$i" -lt "$#" ]; do
    arg="${args[$i]}"
    case "$arg" in
        --fake) MODE="fake" ;;
        --car)  MODE="car" ;;
        --python|-p)
            i=$((i + 1))
            if [ "$i" -ge "$#" ] || [ -z "${args[$i]:-}" ]; then
                echo "[error] --python 后面需要跟一个 Python 解释器路径" >&2
                exit 1
            fi
            PY="${args[$i]}" ;;
        -h|--help) sed -n '2,10p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; exit 0 ;;
        *) echo "[error] 未知参数: $arg（用 --help 看用法）" >&2; exit 1 ;;
    esac
    i=$((i + 1))
done

if ! command -v "$PY" >/dev/null 2>&1; then
    c_red "[error] 找不到 Python 解释器: $PY"
    echo "  用 PY=/path/to/python ./scripts/up.sh 或 ./scripts/up.sh --python /path/to/python 指定"
    exit 1
fi

PORT="$(cfg_get web.port)"; PORT="${PORT:-8850}"
LOG_DIR="${CARAGENT_LOG_DIR:-$HOME/.cache/caragent}"
mkdir -p "$LOG_DIR"

port_busy() { ss -ltn 2>/dev/null | grep -q ":$1 "; }

# ---------------------------------------------------------------- 1. 车端
if [ "$MODE" = "car" ]; then
    "$SCRIPT_DIR/car.sh" start
fi

# ---------------------------------------------------------------- 2. 桥接 / 整形器
if [ "$MODE" = "fake" ]; then
    c_ylw ">>> --fake：跳过桥接与整形器，用仿真车"
    LINK="fake"
else
    LINK="zmq"
    OBS_PORT="$(ep_port "$(cfg_get robot.zmq.obs_endpoint)")"
    if [ -n "${CONTAINER:-}" ] || [ "$(ros_mode)" != none ]; then
        if port_busy "$OBS_PORT"; then
            c_ylw ">>> 桥接已在运行（:$OBS_PORT 被占用），跳过"
        else
            c_blu ">>> 启动桥接（日志 $LOG_DIR/bridge.log）"
            nohup "$SCRIPT_DIR/run_bridge.sh" > "$LOG_DIR/bridge.log" 2>&1 &
            sleep 14
            port_busy "$OBS_PORT" || { c_red "[error] 桥接没起来，看 $LOG_DIR/bridge.log"; tail -12 "$LOG_DIR/bridge.log"; exit 1; }
        fi
        if docker ps --format '{{.Names}}' | while read -r c; do docker logs --tail 50 "$c" 2>&1 | grep -q r550_cmd_shaper && echo x && break; done | grep -q x; then
            c_ylw ">>> 整形器已在运行，跳过"
        else
            c_blu ">>> 启动整形器（日志 $LOG_DIR/shaper.log）"
            nohup "$SCRIPT_DIR/run_shaper.sh" > "$LOG_DIR/shaper.log" 2>&1 &
            sleep 12
        fi
    else
        c_red "[error] 没有可用的 ROS 容器，无法启动桥接。先跑 ./scripts/install_deps.sh"
        exit 1
    fi
fi

# ---------------------------------------------------------------- 3. agent
if port_busy "$PORT"; then
    c_ylw ">>> agent 已在运行（:$PORT），跳过"
else
    c_blu ">>> 启动 agent（日志 $LOG_DIR/agent.log）"
    CARAGENT_ROBOT_LINK="$LINK" nohup "$PY" -m caragent.cli --port "$PORT" \
        > "$LOG_DIR/agent.log" 2>&1 &
    for _ in $(seq 1 40); do
        sleep 1
        if timeout 3 curl -sf "http://127.0.0.1:$PORT/api/status" >/dev/null 2>&1; then break; fi
    done
fi

# ---------------------------------------------------------------- 4. 自检
echo
if ! timeout 8 curl -sS "http://127.0.0.1:$PORT/api/status" | "$PY" "$REPO_ROOT/tools/status.py"; then
    c_red "agent 没响应，看 $LOG_DIR/agent.log"
    tail -12 "$LOG_DIR/agent.log" 2>/dev/null
fi

echo
c_grn ">>> 打开 http://127.0.0.1:$PORT"
c_ylw ">>> 停止：./scripts/down.sh    日志：$LOG_DIR/"
