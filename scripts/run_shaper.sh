#!/usr/bin/env bash
# 速度整形器 / 安全层：/cmd_vel_raw -> /cmd_vel
#
# 它做三件事，缺一不可：
#   1) 限幅 + 加速度限制（底盘对阶跃响应很粗，实测有秒级死区）
#   2) 雷达前方锥角保底：距离 < safety_stop_m 时禁止前进
#   3) 看门狗：超过 watchdog_s 没收到新指令就发 0（agent 崩了车不会一直跑）
#
# 倒车默认**开着**（--allow-reverse），但单独限速：实测发现早期版本这里
# `v = max(v, 0)` 会把倒车指令全吃掉，表现为"发了倒车但车不动"。
source "$(dirname "${BASH_SOURCE[0]}")/_ros.sh"

IN_TOPIC="${IN_TOPIC:-$(cfg_get ros.cmd_raw)}"
OUT_TOPIC="${OUT_TOPIC:-$(cfg_get ros.cmd_out)}"
[ -n "$OUT_TOPIC" ] || OUT_TOPIC=/cmd_vel

echo "ROS 环境: $(ros_describe)"
echo "整形器: $IN_TOPIC -> $OUT_TOPIC"
echo "        前进<$(cfg_get ros.shaper.max_linear) 倒车<$(cfg_get ros.shaper.max_reverse) " \
     "转向<$(cfg_get ros.shaper.max_angular)  雷达急停=$(cfg_get ros.shaper.safety_stop_m)m"

ros_run_tty python3 "$REPO_ROOT/ros/cmd_shaper.py" \
  --input "$IN_TOPIC" --output "$OUT_TOPIC" \
  --scan "$(cfg_get ros.lidar)" \
  --max-linear "$(cfg_get ros.shaper.max_linear)" \
  --max-angular "$(cfg_get ros.shaper.max_angular)" \
  --max-reverse "$(cfg_get ros.shaper.max_reverse)" \
  --allow-reverse \
  --acc-linear "$(cfg_get ros.shaper.acc_linear)" \
  --acc-angular "$(cfg_get ros.shaper.acc_angular)" \
  --safety-stop-m "$(cfg_get ros.shaper.safety_stop_m)" \
  --watchdog "$(cfg_get ros.shaper.watchdog_s)" \
  --rate "$(cfg_get ros.shaper.rate_hz)"
