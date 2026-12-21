# 小车 Agent 修复报告（2026-12-21）

- 项目：`/home/ydwu/桌面/ml/caragent`
- 对象：WheelTec R550 教育机器人（ROS 2 Humble，域 42）+ 小车 agent
- 关联提交：`55791ef`（相机标定/视觉工具/推理强度）、`26ee2bc`（连接中断修复）
- 结论：**“车况断开”的直接原因是车端 `usb_cam 0.6.1` 的 MJPEG 内存泄漏，约 45 分钟把 7 GB 内存打满后被 OOM killer 杀掉；相机停掉后 bridge 又因“图像超时”停止发布全部车况，放大了问题。现在两处都已修复并验证。**

---

## 一、事故：车况断开

### 1. 现象

- 网页上相机画面停住，遥测不再更新，车况显示为断开（`stale: true`）。
- 本机 `ping 192.168.0.100` 正常；agent / bridge / shaper 进程都在运行。
- bridge 日志持续输出 `图像超时`：
  ```
  [WARN] [r550_ros_bridge]: 图像超时
  [WARN] [r550_ros_bridge]: 图像超时
  ```
- `/api/status`：`ready=True, link=zmq, snapshot.stale=true`，位姿停在旧值。

### 2. 排查过程

1. 容器/端口检查：agent（8850）、bridge（5541/5542）、shaper 均在；不是本机服务退出。
2. 车端 ROS 检查：
   - `/scan`：**10.0 Hz**，正常
   - `/odom`：**20.0 Hz**，正常
   - `/image_raw/compressed`：**无数据**
   - `/camera_info`：**无数据**
3. 车端节点/进程：
   - 只有 `wheeltec_camera.launch.py` 父进程和两个 `republish` 节点还在；
   - **`usb_cam_node_exe` 不见了**，`ros2 node list` 里没有 `/usb_cam`。
4. 车端内核日志：
   ```
   curl invoked oom-killer: ...
   oom-kill: ... task=usb_cam_node_ex,pid=...,uid=1001
   Out of memory: Killed process ... (usb_cam_node_ex)
   anon-rss: 6201360kB
   ```
   `usb_cam` 被 OOM killer 以 exit code `-9` 杀掉。
5. 重启相机后监测内存：
   | 采样 | 时间 | RSS |
   |---|---|---|
   | 1 | 09:09:16 | 230,220 kB |
   | 2 | 09:09:21 | 241,836 kB |
   | 3 | 09:09:26 | 253,716 kB |
   | 4 | 09:09:31 | 265,332 kB |
   | 5 | 09:09:36 | 276,948 kB |
   | 6 | 09:09:41 | 288,564 kB |

   约 **+2.3 MB/s** 线性增长；车总内存 7080 MB、无 swap，约 45 分钟耗尽。

### 3. 根因

车上的 `usb_cam` 源码版本是 **0.6.1**（`wheeltec_ros2/src/usb_cam-ros2`）。
`MJPEG2RGB::convert()`（像素格式 `mjpeg2rgb`）每帧：

```cpp
av_new_packet(m_avpacket, bytes_used);          // 分配 buffer
av_packet_from_data(m_avpacket, src, bytes_used); // 覆盖 data 指针
m_result = avcodec_send_packet(m_avcodec_context, m_avpacket);
// 从不解包，只在析构里 unref/free
```

每帧泄漏一个 packet buffer，正好对应约 2.3 MB/s 的 RSS 增长。
上游 `ros-drivers/usb_cam` 的 PR #279（*Fix mjpeg invalid ptr and mjpeg memory leak*）有相同修复。

### 4. 修复

#### 车端（根因）

- 按 upstream 方案修改 `include/usb_cam/formats/mjpeg.hpp`：
  - 每帧新建 `AVPacket`，`av_new_packet` + `memcpy` 源数据；
  - `avcodec_send_packet` 后立即 `av_packet_free`；
  - 删除成员 `m_avpacket` 及其构造/析构处理。
- 补丁保存在 [`tools/usb_cam_mjpeg_leak.patch`](../tools/usb_cam_mjpeg_leak.patch)。
- 车上 `rm -rf build/usb_cam` 后 `colcon build --packages-select usb_cam --symlink-install` 强制重建
  （车系统时间是 **2000-01-01**，原 build 产物时间戳在未来，make 会跳过重编）。
- 重启相机，RSS 稳定在 **96,404 kB**（连续 7 分钟以上采样无变化）；`/image_raw/compressed` 回到 **30 Hz**。

#### 桥接（防止“相机挂了连车况一起断”）

原 `ros_bridge._tick_publish()`：

```python
if self.img_bytes is None or self.scan is None: return
if now - self.img_t > stale: return       # 连 obs 都不发了
```

现改为：

- 只要 `/scan` 还在就继续发 obs；
- 图像过期时 `image_jpeg=None`，附 `image_age_s`，继续发雷达/里程计/位姿；
- 没有雷达仍不发布（安全数据优先）；
- `car_look` 请求了相机但无画面时，会在结果中提示“相机画面暂不可用”。

新增回归测试 `tests/test_ros_bridge.py`（3 例）。

### 5. 验证结果

修复后：

```
agent   就绪=True  链路=zmq  模型=deepseek-flash  stale=False
图像    30.0 Hz
雷达    10.0 Hz
odom    20.0 Hz
usb_cam RSS 96404 kB（7 分钟+稳定）
相机    640x480  FOV 87.4°  已去畸变
```

---

## 二、相机标定与去畸变（同期完成）

- 读取 `/camera_info`：640×480、`plumb_bob`、`fx=438.783 fy=437.303 cx=305.593 cy=243.738`，
  `D=[-0.361976, 0.110510, 0.001014, 0.000505, 0]`。
- bridge 订阅 `/camera_info` 并随 obs 转发；`scripts/camera_calib.sh` 可写入 `config/camera.yaml` 作为后备。
- `caragent/robot/camera.py`：`getOptimalNewCameraMatrix(alpha=0)` + `cv2.initUndistortRectifyMap/remap`；
  图像尺寸不变，整流后视场 **87.4° × 64.2°**。
- 去畸变失败时原图透传并标记 `undistorted=false`，避免视觉处理拖垮链路。
- UI HUD 显示 `已校正 · FOV 87°`；`car_look` 结果文本带 FOV 与去畸变状态。
- 对比图：[`docs/camera-undistort.png`](camera-undistort.png)。

## 三、视觉工具审查（“眼睛”）

- 用户每轮自动附图：文本附带「已去畸变，水平视场 87°，中心=正前方」。
- `car_look`：结果摘要给出四向净空 + FOV/去畸变状态 + `age_s`；detail 带 `camera` 元信息。
- `car_state`：摘要改为前/后/左/右四向净空 + `age_s`，不再只报前后。
- 工具 schema / 描述中过期的 `0.35/0.8`、`三向`、默认速度 `0.12/0.45` 已同步为当前配置与
  `0.35/1.00`。
- 提示词明确：FOV 可用于估方位，**距离以雷达净空和 `car_state` 的米数为准**。

## 四、推理强度开关（默认 low）

- `llm.reasoning_effort`：`low / medium / high`，默认 `low`；yaml 可配置，`null` 表示不传该字段。
- 顶栏新增 **「推理 低/中/高」** 下拉框，调用 `POST /api/reasoning`；运行中切换会重建 LLM 与
  无状态 graph，执行中返回 409，不会改当前回合。
- 新增 `DeepSeekChatOpenAI(ChatOpenAI)`：
  - 提取 DeepSeek 的非标准 `reasoning_content`（流式/非流式），让“推理过程”面板可见；
  - 在带 `tool_calls` 的 assistant 消息回传 `reasoning_content`，避免工具调用第二轮被 API 400。
  （`langchain-openai` 默认不解析/不回传该字段。）

## 五、`car_look` 默认值调整

- `car_look(what=...)` 默认值由 `front` 改为 **`both`**（相机 + 雷达俯视图）。
- 同步修改了方法签名、JSON Schema 默认值/描述、`TOOL_DESCRIPTIONS` 和测试：
  不传 `what` 时返回 2 张图。
- 需要节省 token 时可显式传 `what="front"`（只要相机）或 `what="lidar"`（只要雷达）。

---

## 六、测试与交付

- **80 个测试全过**：
  ```bash
  python3 -m pytest tests/ -q
  ```
- 新增/更新的测试：
  - `test_camera.py`：标定读取、FOV、去畸变、禁用/坏图兜底
  - `test_zmq_link.py`：live `camera_info` 去畸变、后备标定、关闭去畸变
  - `test_ros_bridge.py`：相机过期仍发车况、无雷达不发
  - `test_tools.py`：`car_look` 默认 `both` 返回两张图
  - `test_llm.py` / `test_web.py`：`reasoning_effort` 传递与切换接口
- 运行方式（`up.sh` 默认 `python3`，使用虚拟环境时需显式指定）：
  ```bash
  PY=/home/ydwu/ml/ml_venv_uv/bin/python ./scripts/up.sh
  ```
- 文档更新：`README.md`、本报告、相机去畸变对比图、BEV 示例图。

## 七、遗留风险与后续建议

1. 车上系统时间停在 **2000-01-01**，会造成 `colcon build` 时钟偏移警告（本次重编时已遇到）；
   建议同步 NTP，至少避免未来再次 build 时被 make 跳过。
2. 车端 `usb_cam` 是厂商预装的 0.6.1，本次补丁只改了源码/本地 build；若以后重刷系统或重新安装
   该包，需要重新应用 `tools/usb_cam_mjpeg_leak.patch`。建议把补丁纳入车端部署清单。
3. 车端无 swap；建议加内存监控/相机看门狗（如 RSS > 1.5 GB 时重启相机），避免单进程异常拖垮整车。
4. 相机目前仍是单路前视；单目无深度，距离判断依赖雷达，不能只靠图像。
