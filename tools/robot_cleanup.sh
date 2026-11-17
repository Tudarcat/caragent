#!/bin/bash
#===============================================================================
# 彻底停掉小车上所有 ROS 进程, 并清理 Fast DDS 的共享内存残留。
#
# 为什么需要它:
#   1. `pkill -f turn_on_wheeltec_robot` 只会杀掉 ros2 launch 父进程, 被它启动
#      的子节点(static_transform_publisher 等)会被 init 收养继续运行, 于是
#      重启几次后会堆积出好几代重复进程。
#   2. Fast DDS 用 /dev/shm/fastrtps_portXXXXX 做同机共享内存通信, 这些锁文件
#      在进程被强杀后不会自动删除。积累多了以后, 新起的节点会报
#         Failed init_port fastrtps_portXXXXX: open_and_lock_file failed
#      结果就是「进程活着、话题也在, 但一帧数据都收不到」。相机的 usb_cam
#      就是这个症状。
#===============================================================================
export LC_ALL=C

kill_pattern() {
    pkill -f "$1" 2>/dev/null
}

echo ">>> 停止 ROS 进程 ..."
for pat in \
    'ros2 launch' \
    'turn_on_wheeltec' \
    'wheeltec_robot_node' \
    'lslidar' \
    'ekf_node' \
    'robot_state_publisher' \
    'joint_state_publisher' \
    'static_transform_publisher' \
    'usb_cam' \
    'image_transport/republish' \
    'ros2cli.daemon' \
    'wheeltec_mic' \
    'rviz' \
; do
    kill_pattern "$pat"
done

sleep 3

echo ">>> 强杀残留 ..."
for pat in 'turn_on_wheeltec' 'usb_cam' 'lslidar' 'wheeltec_robot_node'; do
    pkill -9 -f "$pat" 2>/dev/null
done
sleep 1

echo ">>> 清理 Fast DDS 共享内存 ..."
before=$(ls /dev/shm/ 2>/dev/null | grep -c fastrtps)
rm -f /dev/shm/fastrtps_* /dev/shm/sem.fastrtps_* 2>/dev/null
rm -f /dev/shm/fastrtps_port* 2>/dev/null
after=$(ls /dev/shm/ 2>/dev/null | grep -c fastrtps)

echo "    清理前 $before 个, 清理后 $after 个"
echo "    剩余 ROS 进程: $(pgrep -c -f 'ros2|_node' 2>/dev/null || echo 0)"
echo "CLEANUP_DONE"
