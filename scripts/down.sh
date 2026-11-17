#!/usr/bin/env bash
# 停掉 agent / 整形器 / 桥接。默认**不动车端**（车上的节点留着，
# 免得每次都要等 15 秒重新起相机）。
#
#   ./scripts/down.sh            只停本机三件套
#   ./scripts/down.sh --car      连车端一起停（并清理 DDS 共享内存）
set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=_ros.sh
source "$SCRIPT_DIR/_ros.sh"

PORT="$(cfg_get web.port)"; PORT="${PORT:-8850}"
WITH_CAR=0
[ "${1:-}" = "--car" ] && WITH_CAR=1

kill_port() {
    local port="$1" name="$2" pid
    pid="$(ss -ltnp 2>/dev/null | grep ":$port " | grep -oP 'pid=\K[0-9]+' | head -1)"
    if [ -n "$pid" ]; then
        c_blu ">>> 停 $name (pid $pid)"
        kill "$pid" 2>/dev/null
        for _ in $(seq 1 30); do sleep 0.2; kill -0 "$pid" 2>/dev/null || break; done
        kill -0 "$pid" 2>/dev/null && kill -9 "$pid" 2>/dev/null
        c_grn "    已停"
    else
        echo "    $name 没在跑"
    fi
}

kill_port "$PORT" "agent"

# 桥接/整形器是 docker run --rm 起的，按镜像停
for c in $(docker ps --format '{{.Names}}\t{{.Image}}' 2>/dev/null | awk -F'\t' '$2 ~ /wheeltec/ {print $1}'); do
    c_blu ">>> 停容器 $c"
    docker rm -f "$c" >/dev/null 2>&1 && c_grn "    已删除"
done

if [ "$WITH_CAR" = "1" ]; then
    "$SCRIPT_DIR/car.sh" stop
fi

c_grn ">>> 完成"
