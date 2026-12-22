# 小车 agent

多模态 LLM 看着相机画面、调用工具开小车。**agent 核心与交互界面完全解耦**，
LLM 可插拔（当前 DeepSeek，换厂商只加一个文件）。整个项目**自包含**：车端连接、
桥接、安全层、agent、界面都在这个目录里。

![界面](docs/screenshot.png)

*危险动作的确认弹窗（含"刚刚做了什么"上下文与倒计时，刷新页面也会复原）：*

![确认弹窗](docs/screenshot-confirm.png)

*真车运行（`--zmq`）：相机已去畸变（HUD 显示"已校正 · FOV 87°"），顶栏可切推理强度，活动轨迹记录每次工具调用。*

![真车运行](docs/screenshot-real.png)

```
用户说一句话 ──▶ LangGraph（agent ⇄ tools 循环）──▶ 小车
                      │
                      ├─ 视觉：相机帧 + 雷达俯视图，直接进模型
                      ├─ 工具：走多远、转多少度、看一眼、求助
                      └─ 人在环：超阈值的动作要你点"允许"
```

---

## 快速开始

```bash
cd /path/to/caragent

# Python 解释器默认用系统 python3。依赖若装在虚拟环境里，二选一：
export PY=/path/to/your/venv/bin/python      # 方式一：环境变量
# ./scripts/up.sh --python /path/to/python   # 方式二：启动时传参（与 PY 等价）

# ① 不接车，先用仿真车把界面和提示词调通
./scripts/up.sh --fake          # → http://127.0.0.1:8850

# ② 接实车
./scripts/car.sh check          # 网络 / SSH / 车端 ROS / 容器 / DDS 发现
./scripts/car.sh start          # 在小车上起底盘 + 雷达 + 相机
./scripts/up.sh                 # 桥接 + 整形器 + agent
./scripts/up.sh --car           # 或者一行：车端没起就顺手起了

# ③ 收工
./scripts/down.sh               # 只停本机三件套（车端留着，下次起来快）
./scripts/down.sh --car         # 连车端一起停，并清理 DDS 共享内存
```

> 新机器第一次跑，先 `./scripts/install_deps.sh` 给容器补 pyzmq/numpy。

### 脚本一览

| 脚本 | 干什么 |
|---|---|
| `scripts/car.sh check` | 全面诊断：网络 / SSH / 车端 ROS / 本机容器 / DDS 发现 |
| `scripts/car.sh start` | 在小车上起底盘 + 雷达 + 相机（`chassis`/`lidar`/`camera` 可单独起） |
| `scripts/car.sh stop` | 停车上所有 ROS 节点，并清理 `/dev/shm/fastrtps_*` 残留 |
| `scripts/car.sh topics` / `echo /odom` | 走 Humble 容器看车上话题/内容 |
| `scripts/up.sh` | 桥接 + 整形器 + agent，每步做健康检查 |
| `scripts/down.sh` | 停本机三件套（`--car` 连车端一起停） |
| `scripts/run_bridge.sh` | 单独起 ROS⇄ZMQ 桥接（`ros/ros_bridge.py`） |
| `scripts/run_shaper.sh` | 单独起限幅/雷达急停/看门狗（`ros/cmd_shaper.py`） |
| `scripts/install_deps.sh` | 容器里装 numpy / pyzmq |
| `scripts/camera_calib.sh` | 读 `/camera_info`（内参+畸变）写成 `config/camera.yaml` |
| `scripts/fusion_test.sh` | 相机+雷达融合测试：抓一帧 → 投影 → `docs/fusion-test.jpg` |
| `tools/status.py` | `curl -s localhost:8850/api/status \| python3 tools/status.py` |

日志都在 `~/.cache/caragent/`（`bridge.log` / `shaper.log` / `agent.log`）。

### 目录

```
caragent/
├── caragent/             Python 包（agent 本体）
│   ├── agent/            LangGraph 状态机 + 系统提示词
│   ├── tools/            8 个车控工具（闭环伺服、安全闸门、确认）
│   ├── robot/            连接层：fake 仿真 / zmq 真车 + 雷达渲染 + 相机去畸变 + 融合投影
│   ├── llm/              provider 抽象（deepseek / openai_compatible / fake）
│   └── web/              FastAPI + 前端（static/）
├── ros/
│   ├── ros_bridge.py     ROS2 ⇄ ZMQ（容器内跑，rclpy；转发 image/scan/odom/camera_info）
│   ├── camera_info_dump.py 读取 /camera_info 写 config/camera.yaml
│   ├── fusion_capture.py  一次性抓相机帧/雷达/camera_info/tf_static
│   └── cmd_shaper.py     限幅 + 加速度 + 前后雷达急停 + 看门狗
├── scripts/              car.sh / up.sh / down.sh / run_*.sh / _ros.sh
├── tools/                status.py、robot_cleanup.sh
├── config/
│   ├── caragent.yaml     唯一配置源（话题、端口、限幅、阈值、伺服参数、推理强度）
│   └── camera.yaml       相机标定（由 /camera_info 读出；实时读取失败时兜底）
└── tests/                91 个测试，不联网不花钱不需要车
```

> `ros/` 与 `scripts/` 里的连接/桥接逻辑为本项目自包含实现，只保留 agent 真正用到的部分；
> 实车调试踩过的坑都写在注释里。

| 环境变量 | 作用 |
|---|---|
| `CARAGENT_CONFIG` | 指定别的 yaml |
| `CARAGENT_LLM_PROVIDER` | `deepseek` / `fake` / `openai_compatible` |
| `CARAGENT_MODEL` | 覆盖模型名 |
| `CARAGENT_ROBOT_LINK` | `fake` / `zmq` |
| `PY`（或 `--python`）/ `ROS_IMAGE` / `CONTAINER` | 换 Python、换镜像、复用已有容器 |

---

## 架构：四层，依赖单向向下

```
scripts/ car.sh up.sh down.sh   运维入口（车端 / 容器 / 进程）
ros/     ros_bridge cmd_shaper  ROS⇄ZMQ 桥接 + 安全层（容器内跑）
caragent/web/        FastAPI + 原生 JS —— 只消费事件队列，零 agent 逻辑
caragent/session.py  一个会话：机器人连接 + LLM + 工具 + 对话历史 + 事件广播
caragent/agent/      LangGraph 状态机（agent ⇄ tools）、系统提示词
caragent/tools/      8 个工具 + 动态 JSON Schema
caragent/robot/      连接层：fake 仿真走廊 / zmq（接本地 ros_bridge.py）
caragent/llm/        provider 抽象 + 注册表
```

**为什么这样切**：`session.py` 是唯一的"胶水"，UI、LLM、车三者互不 import。
换成终端 UI、微信机器人或语音接口，只需要重新消费 `Session` 的事件流。

### 数据流

```
浏览器 POST /api/chat
   └─▶ Session.user_say()
         ├─ 附一张当前画面到 HumanMessage（vision.attach_on_user_turn）
         └─▶ graph.ainvoke()
               ├─ agent 节点：LLM 流式输出 → assistant_delta / thinking_delta
               ├─ 有 tool_calls → tools 节点执行
               │     ├─ tool_call 事件（UI 轨迹里出现一行）
               │     ├─ 结果转 ToolMessage（文本 + 图片内容块）
               │     └─ tool_result 事件
               └─ 回到 agent … 直到没有 tool_calls
   每个事件 → Session 广播 → SSE → 前端渲染
```

---

## 工具设计

参数设计四条规则：

1. **单位进名字**：`linear_mps` / `angular_rps` / `duration_s` / `distance_m` / `angle_deg`
2. **方向用符号**：正=前进/左转，负=倒车/右转，不加 `direction` 参数
3. **上限进 JSON Schema**（`schemas.py` 用 `create_model` 从配置生成），代码里再 clamp 一次
4. **每个动作工具都要 `reason`**：显示在 UI 上供复盘

| 工具 | 语义 | 关键参数 | 需要确认 |
|---|---|---|---|
| `car_state` | 读车况（四向净空 + 位姿 + 速度 + 数据年龄，无图） | — | 否 |
| `car_look` | 要画面（front=相机 / lidar=雷达 / **both（默认）=相机+雷达+融合图**） | `what`: front/lidar/both | 否 |
| `car_move` | **开环**：速度×时长（纯直行/纯转向内部转闭环） | `linear_mps`, `angular_rps`, `duration_s` | 超阈值 |
| `car_drive` | **闭环**：走指定距离（odom 反馈 + 净空守卫） | `distance_m`(±), `linear_mps` | 超阈值 |
| `car_turn` | **闭环**：转指定角度 | `angle_deg`(±), `angular_rps` | 超阈值 |
| `car_wait` | 原地等待 | `seconds` | 否 |
| `car_stop` | 立即停 + 打断当前动作 | `reason` | **永不** |
| `ask_human` | 问操作员（可带选项） | `question`, `options` | — |

### 三层安全

| 层 | 机制 |
|---|---|
| Schema | 越界直接被 pydantic 拒，错误转成"改正建议"回给模型 |
| 代码 | `clamp()` 二次夹紧；闭环有起转超时、净空守卫、停稳校验 |
| 执行 | 每个动作 `finally` 里 `estop()`；工具循环检查取消标志；急停后除 `car_stop` 外一律不执行 |

再加一层**整形器**（`ros/cmd_shaper.py`）：限幅、限加速度、**前后雷达急停**、看门狗。
它是独立进程，agent 挂了也不会让车一直跑。

### 相机标定与去畸变（"眼睛"）

`/camera_info`（usb_cam 发布）实测：

| 项 | 值 |
|---|---|
| 分辨率 | 640 × 480 |
| 模型 | `plumb_bob` |
| 内参 K | fx=438.783, fy=437.303, cx=305.593, cy=243.738 |
| 畸变 D | `-0.361976, 0.110510, 0.001014, 0.000505, 0` |

这组 D 的桶形畸变很明显（画面里的直线向边缘弯曲）。处理链：

```
ros/ros_bridge.py 订阅 /camera_info
   └─ obs["camera"] = {K, D, R, P, width, height, distortion_model}
        └─ caragent/robot/camera.py（Undistorter）
              ├─ getOptimalNewCameraMatrix(K, D, (w,h), alpha=0)
              ├─ initUndistortRectifyMap / cv2.remap
              └─ 图像尺寸不变，JPEG 重编码（质量沿用 vision.jpeg_quality）
```

* **alpha=0**：不留黑边；整流后水平/垂直视场约 **87.4° × 64.2°**（比原始略大）。
* 优先用实时 `/camera_info`；没收到时退回 `config/camera.yaml`（`scripts/camera_calib.sh` 生成）。
* 处理失败（坏 JPEG / 尺寸不匹配 / 无 OpenCV）时**原图透传**，并标 `undistorted=false`，
  不让视觉处理把链路搞断。
* UI 的 HUD 顶部显示 `已校正 · FOV 87°`；`car_look` 的标签也带同样的信息。

![相机去畸变对比](docs/camera-undistort.png)

*左：原始图像（直线在边缘弯曲）；右：alpha=0 去畸变后（尺寸不变，FOV 87.4°×64.2°）。*

### 眼睛工具审查：补上的数据

| 项 | 之前 | 现在 |
|---|---|---|
| 用户每轮自动附图 | 只有图片，没有说明 | 文本附带"已去畸变，水平视场 87°，中心=正前方" |
| `car_look` 返回 | 只说"前方净空" | 四向净空 + 相机 FOV/是否去畸变 + `age_s` |
| `car_state` 摘要 | 只报前/后净空 | 前/后/左/右四向 + `age_s`（detail 含 camera 元信息） |
| `car_look`/`car_state` 的 detail | `camera` 缺省 | 带 `camera`（`fov_x_deg`/`fov_y_deg`/`undistorted`/`source`） |
| 工具 schema | 还写着 0.35/0.8、"三向" | 同步为实际值 0.2/0.6、"四向"（由配置生成） |
| 默认速度/转角 | 0.12 / 0.45（与实现不一致） | 0.35 / 1.00 |

> 局限：去畸变只消除镜头畸变，**单目相机仍没有深度**。距离判断必须以雷达净空和
> `car_state` 的米数为准；提示词里明确写了"不要从画面目测距离"。

### 净空怎么算

同一条 `/scan` 现在给出三层信息：

```
/scan (10 Hz)
  ├─► 桥接 _clearance()
  │      1) 四向锥角 net: front±30 / left±35 / right±35 / rear±35
  │         + 最近点方位 *_at_deg（车头=0，左正右负）
  │      2) 12 个 30° 固定扇区 sectors（0°=前，正=左）：{deg,m,at,n}
  │         —— 无盲缝；四向锥角之间有 90° 缝
  │      3) 车体宽度走廊 corridor（半宽默认 0.22 m）：
  │         front_m / rear_m —— 这才是"能不能直着走"的判据
  │      → obs["pose"]["clearance"] → car_state / car_drive 守卫 / 提示词
  ├─► 整形器 on_scan()   前±30°、后±35°：低于 safety_stop_m 且朝该方向 → 强制 0
  └─► BEV 渲染           四向 + PATH 行；点云全 360°
```

要点：

- **`front/left/right/rear` 是宽锥角最近点**，不是"路径是否可通"。侧前方桌角落在
  ±25° 时会把 `front` 压到很小，但车体走廊其实很宽—— `car_drive` 现在用 `path` 判据。
- **`sectors` 无盲缝**：四向锥角之间原本有 90° 未覆盖（+30..+55 / -55..-30 各 25°，
  +125..+145 / -145..-125 各 20°）；找绕行方向时看扇区的最近点 + 点数。
- **方位**：`front_at_deg` 等给出最近点偏离车头的角度，模型可区分"正前" vs "侧前方"。
- 过滤 `nan/inf` 与 `≤0.05 m`（贴脸噪声）；无回波 → `None`；走廊内无回波表示大于量程，可通行。
- **仍存在的噪声**：单点 min 会因细椅腿的稀疏回波抖动（实测 7 秒内 left 1.06↔1.27 m）；
  扇区带 `n`（点数）可帮助模型判断，后续可加连续命中/滞回。
- **倒车这一路是后补的**：早期只有前三向，倒车等于盲开。

### 阈值（都可改 `config/caragent.yaml`）### 阈值（都可改 `config/caragent.yaml`）

| 项 | 当前值 | 说明 |
|---|---|---|
| 前进禁行线 | **0.20 m** | 低于它 `car_drive` 拒绝出发，行驶中触线即停（用 `path.front_m`） |
| 倒车禁行线 | **0.20 m** | 同上，用 `path.rear_m` |
| 走廊半宽 | **0.22 m** | 车体半宽 + 余量；配置 `robot.path_half_width_m` |
| 慢速线 | **0.60 m** → ≤0.30 m/s | 只在贴着人/易碎物时才需要更慢 |
| 速度上限 | 0.50 m/s / 1.40 rad/s | 工具层 clamp；整形器再限到 0.6 / 1.2 |
| 确认阈值 | v>0.45、ω>1.20、距离>3 m、时长>10 s、角度>170° | 超了弹窗，60 s 不点自动拒绝 |
| 雷达急停 | 0.18 m（前后） | 整形器层，独立于 agent |

---

## 闭环控制（`car_drive` / `car_turn`）

这台底盘**不是**理想的伺服：

| 现象 | 实测 |
|---|---|
| 下发 → 真正起转 | 首次 **0.7–3.7 s**（冷态更久） |
| 停指令 → 完全停住 | 约 **1.5 s**，期间还会滑 7–17° |

所以不能用"发命令等固定时间"，也不能用"剩余量小于固定刹车距离就松手"——
后者在冷启动那一轮**必然冲出目标**（实测 0.4 m 走成 0.72 m）。

现在的控制律是**预测停车点**：

```
有效滞后 lag = 指令死区 + 响应时间常数          （初始 0.8s，每轮用实测值更新）
预测停车点   = 已走距离 + 当前速度 × lag
判断收手     = |目标 − 预测停车点| ≤ 容差
给速度       = clamp((目标 − 预测停车点) / lag, ±上限)   # 逼近时自然减速
```

每轮结束后用"**松手后位移 ÷ 松手时速度**"重估 `lag`，所以第二轮的刹车点就准了；
最多 3 轮，每轮都把真实位姿重新量一遍。

### 让闭环"失败"的四种情况（都已处理）

| 症状 | 原因 | 现在 |
|---|---|---|
| 倒车永远不刹车 | 预测停车点用了机器人坐标系速度，倒车时符号反了 | 统一换到"测量坐标系" |
| 冲过头不修正 | 收手判据是单向的，超过目标立刻满足 | 改对称判据，允许倒回来补 |
| 照着假数据继续开 | 里程计被重置/底盘重启，累计量瞬间错掉 | 单步跳变超限 → 立即中止 |
| 盲开 | 链路断了但还在发命令 | `stale` → 立即中止 |

失败时 `detail` 里带 `trace`（每轮的 rate / 预测停车点 / 滑行量 / 滞后估计），
`reason` 写明是哪一类失败，便于事后复盘。

### 实车精度（改完后）

| 动作 | 目标 | 实际 | 误差 |
|---|---|---|---|
| `car_turn` | +20° | +22.6° | +2.6° |
| `car_turn` | −20° | −22.3° | −2.3° |
| `car_turn` | +90° | +86.2° | −3.8° |
| `car_turn` | +10° | +10.4° | **+0.4°** |
| `car_drive` | 0.20 m | 0.169 m | −3.1 cm |
| `car_drive` | −0.30 m（倒车） | −0.30 m | **0.0** |

仿真复现（dead 1.2 s + tau 0.8 s 的"肉"底盘）：0.40 m → 0.418 m（2 轮收敛），
1.00 m → 1.003 m。

---

## 雷达图：俯视散点（BEV）

旧版是"横轴=方位角、纵轴=距离"的条带，**方位角被压成一根柱子、左右空间关系没了**——
人眼也只能看到一条橙色带子。

![旧：极坐标条带](docs/lidar-old-strip.png)

现在是俯视散点：车在正中、尖朝上=车头，1 m 同心圆，0/90/180/270 四条主射线 +
外圈每 30° 刻度，红圈 0.20 m 禁行线、琥珀圈 0.60 m 慢速线。

![新：俯视散点](docs/lidar-bev-stats.png)

两个关键取舍：

1. **30° 射线不画满**：24 条实线会盖住点云，只留 4 条主射线 + 外圈刻度。
2. **数字写进图里**：左下角直接标 `F 1.05 / L 2.00 / R 0.31 / B 3.10`，超阈值自动变色。
   实测表明模型**读文字比量像素可靠**——纯靠图形估距离会偏，读数字不会。

`vision.lidar_style: bev | strip` 可切换，`lidar_range_m` 调量程。

---

## 相机-雷达融合测试

```bash
PY=/home/ydwu/ml/ml_venv_uv/bin/python ./scripts/fusion_test.sh
# 输出 docs/fusion-test.jpg + 统计
```

数据流：

```
ros/fusion_capture.py  抓一帧：/image_raw/compressed + /scan + /camera_info + /tf_static
        └─ caragent/robot/fusion.py
              ├─ lookup_transform(base_footprint → laser / camera_link)
              ├─ 2D 激光点 → base_footprint → camera_link → optical frame
              ├─ getOptimalNewCameraMatrix(alpha=0)（与去畸变后的图同一 K')
              ├─ 投影 + 按距离着色 + 画点
              └─ 车体宽度两条地面线（y=±body_width/2, z=0, x=0..10m）→ 投影成绿色边界
```

当前车外参（来自 `/tf_static`，`base_to_laser` / `base_to_camera`）：

| frame | xyz (m) | yaw |
|---|---|---|
| `base_footprint -> laser` | 0.03163, 0.00009, 0.09292 | 0 |
| `base_footprint -> camera_link` | 0.10709, 0.00032, 0.0767 | 0 |

融合实测（车静止）：474 个有效点，**121 个落在 640×480 画面内**，最近画面内点
**0.87 m @ -36°**。

![相机-雷达融合](docs/fusion-test.jpg)

绿色两条线 = **车体宽度（`robot.body_width_m=0.35 m`）的两条地面边界**（`base_footprint` 的
`z=0` 平面，`y=±0.175 m`，从 `x=0` 延伸到 `x=10 m`）。它们不是手画的斜线：用相机内参
`K'` 和外参 `T_base_camera` 把地面直线投影得到，所以近大远小、消失点都符合相机模型。
如果实际车宽不同，改 `config/caragent.yaml` 的 `robot.body_width_m`（或 `--body-width-m`）。

### 怎么读这张图 / 已知限制

- 激光点**按 2D 雷达扫描平面**投影，因此都会落在一条约水平的线上（雷达高度 ≈ 0.093 m，
  相机高度 ≈ 0.077 m）；这不是投影错，而是 2D 雷达只有一层。
- 绿色边界线落在**地面**上（`z=0`），激光点落在**雷达平面**上（`z≈0.093 m`），所以它们
  在画面中不一定重合；绿色线用来判断"车体宽度是否在通道内"，激光点用来判断障碍距离/方位。
- 激光点颜色只是距离：橙红 <1.5 m、琥珀 1.5–3 m、蓝 >3 m；-36°/0.87 m 落在画面右侧的
  墙面/椅腿附近，用来核对左右方位与距离。
- 相机 FOV 只有 87°（±43.5°），雷达 360°；超出 FOV 的点不会出现在叠加图中，仍可在 BEV 看到。
- 外参来自 `/tf_static` 的 `base_to_laser` / `base_to_camera`（本车 `robot_model.yaml`）。
  换安装位置/重新装相机后需要重新跑这个测试；注意同时存在的 URDF `base_link->camera_link`
  与 `base_footprint->camera_link` 有 6.8 cm 高度差，本次采用 `base_to_camera` 的
  `base_footprint->camera_link`（0.0767 m）。
- **已接入真实工具**：`car_look(what="both")`（默认）现在返回三张图——相机前视、雷达俯视、
  相机-雷达融合图；`front`/`lidar` 仍只返回对应的一张。融合图仅在标定/扫频/TF 都可用时附加，
  否则自动退化为前两张并在摘要注明。

## LLM 解耦：换厂商只加一个文件

```
caragent/llm/
├── base.py                BaseLLMProvider + LLMMeta（能力描述）
├── openai_compatible.py   任意 OpenAI 兼容端点
├── deepseek.py            DeepSeek：视觉判定 + tool 消息带图声明
├── fake.py                离线脚本模型（不花钱，跑通链路/UI）
└── registry.py            @register 注册，create_llm(cfg) 工厂
```

接一个新厂商（例如 Qwen）：

```python
# caragent/llm/qwen.py
from .openai_compatible import OpenAICompatibleProvider

class QwenProvider(OpenAICompatibleProvider):
    name = "qwen"
    vision_models = ("vl", "omni")
```

再在 `registry.py` 里 `register(QwenProvider)`，改 yaml 的 `provider: qwen` 即可。

### 推理强度开关

`llm.reasoning_effort` 支持 `low / medium / high`，**默认 `low`**（`None` 表示不向 API 传这个字段）。
界面顶栏有「推理」下拉框，选择后：

```
POST /api/reasoning {"level": "low|medium|high"}
  └─ Session.set_reasoning_effort()
       ├─ 拒绝：正在执行中 → 409
       ├─ 用新参数重建 LLM（ChatOpenAI(reasoning_effort=...)）
       ├─ 重建无状态 graph（tools/ctx 不变）
       └─ 广播 status 事件，前端立刻显示

```

* 切换只影响**下一轮**，当前这一轮不会被中途改掉。
* DeepSeek 实测接受 `reasoning_effort=low/medium/high`，返回里带 `reasoning_content` 与
  `usage.completion_tokens_details.reasoning_tokens`；值越高思考 token 越多。
* `langchain-openai` 默认**不解析** `reasoning_content`（那是 DeepSeek 的非标准字段），
  且不会在带 tool_calls 的 assistant 消息里回传它。所以项目写了
  `DeepSeekChatOpenAI(ChatOpenAI)`：
  * 流式/非流式都提取 `reasoning_content` → `additional_kwargs` → 现有"推理过程"面板可见；
  * 发请求时把它放回对应 assistant 消息，避免工具调用第二轮被 API 400。
* 其他 OpenAI 兼容端点如果**不接受**这个字段，把 `reasoning_effort` 设为 `null` 即可
  （`openai_compatible.py` 只在非空时传）。

### DeepSeek 实测要点

* 当前多模态模型名 `deepseek-flash`（旧名 `deepseek-v4-flash-vision-exp` 仍兼容）。
* **图片可以放在 tool 消息里**（实测：`car_look` 的图直接进 `ToolMessage`，模型能正确描述）。
* **绝不手工伪造带 `tool_calls` 的 assistant 消息**——推理模型要求回传 `reasoning_content`，
  伪造会 400。永远只用模型自己返回的 `AIMessage` 拼历史。
* 单图最多 1024 tokens；`detail="low"` 让服务端缩到 512×512。

---

## 单轮工具预算与「继续」

`llm.max_rounds`（默认 12）限制的是**单轮**里工具调用的次数——从最后一条人类消息算起，
不是整段会话。用尽后 agent 停下并发 `limit` 事件，界面上出现「继续执行」按钮
（刷新后仍在，因为标记写进了历史消息）。

> 曾经的真实 bug：轮数按整段会话累计，玩到 12 次工具后**每一句话都会被立刻拦下**，
> agent 看起来"死"了。回归测试 `test_round_limit_counts_per_turn_not_whole_session` 守着。

## 人在环（HITL）

危险动作（速度/距离/时长/角度超阈值）走确认闸门：

```
工具 → ConfirmBroker.request()
        ├─ 发 confirm_request 事件 → 弹窗（含"刚做了什么"+ 倒计时条）
        ├─ 点允许 → 继续执行
        └─ 点拒绝/超时 → 不执行，把原因回给模型（模型会改保守方案）
```

实测（阈值还是 0.20 时）：模型请求 0.28 m/s → 弹确认 → 60 s 无人响应自动拒绝 →
**模型自己降到 0.18 m/s 完成**，没有死磕重试。

不用 LangGraph 的 `interrupt()`：单用户 + 长连接，`asyncio.Event` 够用，刷新页面也能继续确认。

---

## 界面：现场操作台

遥测优先，不是聊天产品：左 62% 感知主视窗，右 38% 上中下三段（遥测矩阵 / 活动轨迹 / 指令终端）。

### 结构

```
┌ 铭牌 · 状态 · 链路 · 急停 ─────────────────────────────────────┐
├──────────────────────────────┬──────────────────────────────────┤
│                              │ 遥测矩阵（2×3，等宽数字）          │
│  感知主视窗                   ├──────────────────────────────────┤
│  ┌ 四角 L 标 / LIVE / 时间    │ 活动轨迹（序号·状态点·工具·摘要·耗时）│
│  ├ 速度 前方 左 右 + 净空条   ├──────────────────────────────────┤
│  └ 俯视小地图（最近路径）      │ AGENT 指令终端（默认最近 5 条）    │
└──────────────────────────────┴──────────────────────────────────┘
```

### 落地的规则

| 规则 | 实现 |
|---|---|
| 4px 间距基准 | `8/12/16` 三档为主，栅格 gap 8px |
| 圆角 ≤6px | 面板 5px、控件 2–3px，无胶囊 |
| 面板不用投影 | 层级靠 oklch 明度阶梯 + 1px 发丝线 |
| 唯一强调色 | 冷靛蓝 `oklch(.66 .13 245)`，只用于焦点环与主按钮 |
| 语义色只给安全信号 | 绿=正常 / 琥珀=注意 / 红=危险 |
| 等宽读遥测 | 数字 15–16px / 600 字重 / `tabular-nums` |
| 硬件质感 | 视窗四角 L 标、内高光、极淡网格、急停有内高光+底投影 |

### 三个"把结论锚定到仪表"的联动

1. **字段高亮**：回答里提到"净空/速度/位置/朝向"，对应遥测单元亮 1.8 秒
2. **当时那一帧**：`car_look` 的缩略图是**它当时真看到的那一帧**（后端按 `tool_call_id` 存帧）
3. **确认弹窗带上下文**：本轮已完成的前 3 步 + 待执行参数 + 倒计时条

### 主动放弃/调整的几条

| 建议 | 处理 |
|---|---|
| 对话只保留最近 3–5 条 | 默认 5 条，但提供「更早 N 条」展开 |
| 显示"连接/延迟" | 只显示真实量：实车取观测时效（ms），仿真显示"本地" |
| 短轨迹线画在相机画面上 | 透视画面里画世界坐标轨迹会误导，改成俯视小地图 |
| 指定 Plus Jakarta / Geist 字体 | 本机拉不到（CDN 不通），退回系统无衬线栈（不用 Inter/Roboto） |

---

## 真车实测踩过的坑

> 最近一次"车况断开"事故（usb_cam MJPEG 内存泄漏 OOM）的完整复盘见
> [`docs/fix-report-2026-12-21.md`](docs/fix-report-2026-12-21.md)。

### 1. 图像必须用 CycloneDDS

| RMW | `/image_raw/compressed` | `/image_raw` | `/scan` |
|---|---|---|---|
| FastDDS（默认） | **0.48 Hz** | 完全收不到 | 9.9 Hz |
| CycloneDDS | **30.25 Hz** | 不建议（26 MB/s） | 9.99 Hz |

小车 FastDDS、本机 CycloneDDS，DDS 线协议互通。`scripts/_ros.sh` 默认已切 CycloneDDS。

> 车上的 `usb_cam` 只发 `/image_raw`，而 republish 节点接的是 `/camera/color/image_raw`
> （发布者数为 0）——**压缩流是死的**，要用 `/image_raw/compressed`。
> 相机偶发"进程活着但不在 ROS 图里"，`car.sh stop && car.sh camera` 重来一次即可。

### 2. ZMQ 的 CONFLATE 会 core dump

```
Assertion failed: !_more (src/fq.cpp:80)
```

多帧报文 + `ZMQ_CONFLATE` 踩中 libzmq 队列断言。改成"收到一条后把积压全部倒掉"
+ 独立 `Context`，不再用全局单例。

### 3. 必须用 Humble 容器

本机是 Jazzy（域 0），车是 Humble（域 42）。同域时 Jazzy 广播的
`ParticipantEntitiesInfo` 会让车上的 `wheeltec_robot` / 雷达驱动崩掉。

### 4. 倒车以前完全没保护

早期净空只有前/左/右三路，整形器只拦前进。`car_drive(-x)` 等于盲开。
现在补齐四层（桥接算 `rear`、整形器拦倒车、工具守卫、图上 `B` 读数）。

### 6. usb_cam 0.6.1 的 MJPEG 内存泄漏 → OOM 杀掉相机

**症状**：网页显示"车况断开"；`/api/status` 的 `stale=true`；bridge 日志持续
"图像超时"；但 ping、`/scan`、`/odom` 都正常。

**定位**：

- 车上 `usb_cam_node_exe` 不见了（launch 父进程还在），相机话题无 publisher
- `dmesg`：`Out of memory: Killed process ... usb_cam_node_ex`，`anon-rss: 6201360kB`
- 重启后 RSS 以 **≈2.3 MB/s** 线性上涨（96MB → 6GB，约 45 分钟耗尽 7GB 内存）
- 车上源码 `usb_cam-ros2` 是 **0.6.1**：`MJPEG2RGB::convert()` 每帧
  `av_new_packet()` 后又 `av_packet_from_data()` 覆盖 `data`，且从不 `av_packet_unref()`，
  每帧泄漏一个 packet（上游已由 PR #279 修复）

**修复**：

1. 车上 `usb_cam` 按上游方案改为"每帧新建 AVPacket → 拷贝 → 发送 → `av_packet_free`"。
   补丁保存在 `tools/usb_cam_mjpeg_leak.patch`
2. `colcon build --packages-select usb_cam --symlink-install`（车系统时间是 2000 年，
   老 build 文件时间戳在 2026 年 → make 会跳过重编；这次删掉 `build/usb_cam` 强制重建）
3. 重启相机后 RSS 稳定在 **~96 MB**（45 秒+ 多次采样不变）

**顺带的架构修复**：bridge 以前只要图像超时就**整帧 obs 都不发**，导致相机一挂连
雷达/里程计也一起"失踪"（就是这次看到"车况断开"的直接原因）。现在：

- 只要 `/scan` 还在就继续发 obs；图像过期时 `image_jpeg=null` 并附 `image_age_s`
- agent 的 `car_look` 会说明"相机画面暂不可用"，`car_state` 仍可用
- 即使相机驱动再挂，车况与安全层也不会跟着断（回归测试 `test_ros_bridge.py`）

### 5. 停 agent 曾经必须 `kill -9`

SSE 是长连接，uvicorn 优雅退出会一直等它断。现在收到 SIGTERM 后最多 2 秒硬退。

---

## 测试

```bash
python3 -m pytest tests/ -q      # 91 个用例，不联网、不花钱、不需要车
```

| 文件 | 覆盖 |
|---|---|
| `test_tools.py` | schema 边界、clamp 上报、闭环精度、**倒车守卫**、**滞后底盘收敛**、**里程计跳变中止**、确认闸门、急停取消 |
| `test_llm.py` | provider 注册、缺 key 报错、key 优先级与脱敏、视觉判定、配置校验 |
| `test_graph.py` | 工具循环、事件顺序、**单轮轮数按本轮计**、未知工具/非法参数纠错、急停阻断 |
| `test_web.py` | 全部 HTTP 接口、SSE 首帧带车况、晚连接者不收旧事件、历史回放 |
| `test_frontend_contract.py` | JS 引用的 DOM id 都存在、接口都存在、事件都有处理分支、高亮目标存在 |
| `test_camera.py` | 相机标定读取、FOV 计算、去畸变尺寸/元信息、禁用/坏图兜底 |
| `test_ros_bridge.py` | 相机过期时仍发布雷达/里程计、无雷达时不发、12 扇区/走廊净空 |
| `test_zmq_link.py` | obs→快照：四向净空 + 方位、12 扇区、走廊净空由桥接透传 |
| `test_fusion.py` | 静态外参查找、左右/中心投影符号、车体宽度地面线、叠加图渲染 |
| `test_zmq_link.py` | obs→快照：四向净空、camera_info 去畸变、后备标定文件、关闭去畸变 |

仿真底盘可以调成真车那样"肉"来复现问题：
`config.robot.fake.dead_s`（死区秒）、`tau_s`（一阶响应时间常数）。

---

## 接实车

```bash
./scripts/car.sh check     # 先确认：ping 通 / SSH 通 / 车上话题 >= 8 个
./scripts/car.sh start     # 底盘 + 雷达 + 相机
./scripts/up.sh            # 桥接 + 整形器 + agent
```

链路：`底盘 ⇄ /cmd_vel ⇄ 整形器 ⇄ /cmd_vel_raw ⇄ 桥接 ⇄ ZMQ ⇄ agent`

---

## 已知限制 / 下一步

1. **净空是"扇形最近点"，不是"路径可通"**：一根细柱子在扇形边缘也会让整向报警。
   下一步可以改成"前向走廊"（宽=车宽+余量、长=range）。
2. **忽略车体尺寸与转向半径**：原地转 90° 时车尾扫过的圆弧只靠左右 35° 锥角部分补偿。
3. **没有持久化会话**：重启进程对话历史清空（车况不受影响）。
4. **单用户单车**：`Session` 支持多实例，但没做多车路由。
5. **`fake` 车是解析式走廊**：能验证逻辑与闭环收敛，但没有真实轮子打滑。
