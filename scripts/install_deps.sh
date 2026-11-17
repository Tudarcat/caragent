#!/usr/bin/env bash
# 往 Humble 容器里补 pyzmq（容器是 --rm 的，但会挂载 $HOME，
# 所以装在 $HOME/.local 里就能持久化，下次新容器还在）。
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=_ros.sh
source "$SCRIPT_DIR/_ros.sh"

echo "ROS 环境: $(ros_describe)"

if ! docker image inspect "$ROS_IMAGE" >/dev/null 2>&1 && [ -z "${CONTAINER:-}" ]; then
    c_red "找不到镜像 $ROS_IMAGE"
    echo "  请先用 ~/桌面/ROS/setup_humble_docker.sh 构建，或设置 ROS_IMAGE=<镜像名>"
    exit 1
fi

c_blu ">>> 检查并安装 numpy / pyzmq"
ros_run bash -lc 'set -x; python3 -c "import numpy, zmq" 2>/dev/null || python3 -m pip install --user --quiet "numpy<2" pyzmq; python3 -c "import numpy, zmq; print(\"numpy\", numpy.__version__, \"pyzmq\", zmq.__version__)"'
c_grn ">>> 完成"
