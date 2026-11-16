# 小车 agent

多模态 LLM 看着相机画面、调用工具开小车。**agent 核心与交互界面完全解耦**，
LLM 可插拔（当前 DeepSeek，换厂商只加一个文件）。

![界面](docs/screenshot.png)

*上面是主界面；下面是危险动作的确认弹窗（含"刚刚做了什么"上下文与倒计时，刷新页面也会复原）：*

![确认弹窗](docs/screenshot-confirm.png)

*真车运行（`--zmq`）：上方是 R550 的实时画面与遥测，活动轨迹里 `car_drive` 的 2.84s 是它真的走完 0.15 m 用的时间。*

![真车运行](docs/screenshot-real.png)

```
用户说一句话 ──▶ LangGraph（agent ⇄ tools 循环）──▶ 小车
                      │
                      ├─ 视觉：相机帧 + 雷达极坐标图，直接进模型
                      ├─ 工具：走多远、转多少度、看一眼、求助
                      └─ 人在环：超阈值的动作要你点"允许"
```

---

## 快速开始

```bash
cd /home/ydwu/桌面/ml/caragent
export PY=/home/ydwu/ml/ml_venv_uv/bin/python

# 1) 自检：配置 / key / 模型能力 / 链路 / 工具
$PY -m caragent.cli --fake --check

# 2) 起界面（仿真车 + 假模型，不花钱）
CARAGENT_LLM_PROVIDER=fake $PY -m caragent.cli --fake
#   打开 http://127.0.0.1:8848

# 3) 接真实 DeepSeek（用 ~/.deepseek/config.toml 里的 key）
$PY -m caragent.cli --fake          # 先用仿真车试真实模型

# 4) 接实车（需要先按 smolvla 项目启动 ros_bridge + cmd_shaper）
$PY -m caragent.cli --zmq

# 5) 不开浏览器，终端里跑一轮
$PY -m caragent.cli --chat "往前走半米，然后告诉我你看到了什么"
```

| 环境变量 | 作用 |
|---|---|
| `CARAGENT_CONFIG` | 指定别的 yaml |
| `CARAGENT_LLM_PROVIDER` | `deepseek` / `fake` / `openai_compatible` |
| `CARAGENT_MODEL` | 覆盖模型名 |
| `CARAGENT_ROBOT_LINK` | `fake` / `zmq` |
| `CARAGENT_WEB_PORT` | 换端口 |

---

## 架构：四层，依赖单向向下

```
caragent/web/        FastAPI + 原生 JS —— 只消费事件队列，零 agent 逻辑
caragent/session.py  一个会话：机器人连接 + LLM + 工具 + 对话历史 + 事件广播
caragent/agent/      LangGraph 状态机（agent ⇄ tools）、系统提示词
caragent/tools/      8 个工具 + 动态 JSON Schema
caragent/robot/      连接层：fake（本地仿真走廊）/ zmq（接 smolvla 的 ros_bridge）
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
               ├─ agent 节点：LLM 流式输出 → assistant_delta / thinking_delta 事件
               ├─ 有 tool_calls → tools 节点执行
               │     ├─ tool_call 事件（UI 时间线里出现一行）
               │     ├─ 结果转成 ToolMessage（文本 + **图片内容块**）
               │     └─ tool_result 事件
               └─ 回到 agent … 直到没有 tool_calls
   每个事件 → Session 广播 → SSE → 前端渲染
```

---

## 工具设计（重点）

参数设计的四条规则：

1. **单位进名字**：`linear_mps` / `angular_rps` / `duration_s` / `distance_m` / `angle_deg`。
   模型不会把 `speed` 猜成度每秒。
2. **方向用符号，不加 `direction` 参数**：正=前进/左转，负=倒车/右转。少一个维度就少一类错误。
3. **上限写进 JSON Schema**（`schemas.py` 用 `create_model` 动态生成，值来自 yaml）。
   模型看到 `maximum: 0.3` 就不会反复请求 5 m/s。代码里再 `clamp` 一次，截断量**如实返回**。
4. **每个动作工具都要求 `reason`**：显示在 UI 上供操作员复盘，也实测能提高模型自洽性。

| 工具 | 语义 | 关键参数 | 需要确认 |
|---|---|---|---|
| `car_state` | 读车况（不含图，最省 token） | — | 否 |
| `car_look` | 要画面 | `what`: front/lidar/both | 否 |
| `car_move` | **开环**：按速度+时长走一小步 | `linear_mps`, `angular_rps`, `duration_s` | 超阈值 |
| `car_drive` | **闭环**：走指定距离（odom 反馈） | `distance_m`(±), `linear_mps` | 超阈值 |
| `car_turn` | **闭环**：转指定角度（odom 反馈） | `angle_deg`(±), `angular_rps` | 超阈值 |
| `car_wait` | 原地等待 | `seconds` | 否 |
| `car_stop` | 立即停 + 打断当前动作 | `reason` | **永不** |
| `ask_human` | 问操作员（可带选项） | `question`, `options` | — |

### 三层安全

| 层 | 机制 |
|---|---|
| Schema | 参数越界直接被 pydantic 拒，agent 把错误转成"改正建议"回给模型 |
| 代码 | `clamp()` 二次夹紧；闭环动作有超时 + 卡死检测（位移 2.5s 不变即中止） |
| 执行 | 每个动作 `finally` 里 `estop()`；工具循环检查取消标志；急停后除 `car_stop` 外一律不执行 |

另外 `cmd_shaper`（smolvla 项目里）还有一层：限幅、限加速度、雷达急停、看门狗。

---

## LLM 解耦：换厂商只加一个文件

```
caragent/llm/
├── base.py                BaseLLMProvider + LLMMeta（能力描述）
├── openai_compatible.py   任意 OpenAI 兼容端点（覆盖大多数国内厂商）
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
`LLMMeta` 显式描述"能不能收图 / 图能不能放在 tool 消息里"，agent 据此决定是否附图和提示词。

### DeepSeek 实测要点

* 当前多模态模型名 `deepseek-flash`（旧名 `deepseek-v4-flash-vision-exp` 仍兼容）。
* **图片可以放在 tool 消息里**（已实测：`car_look` 的图直接进 `ToolMessage`，模型能正确描述画面）。
* **绝不手工伪造带 `tool_calls` 的 assistant 消息**——推理模型要求回传 `reasoning_content`，
  伪造会 400。永远只用模型自己返回的 `AIMessage` 拼历史。
* 单图最多 1024 tokens；`detail="low"` 让服务端缩到 512×512。

---

## 单轮工具预算与「继续」

`llm.max_rounds`（默认 12）限制的是**单轮**里工具调用的次数——从最后一条人类消息算起，
不是整段会话。用尽后 agent 会停下并发一条 `limit` 事件，界面上出现「继续执行」按钮
（刷新页面后仍在，因为标记写进了历史消息）。

> 曾经的真实 bug：轮数按整个会话累计，于是玩到 12 次工具后**每一句话都会被立刻拦下**，
> agent 看起来"死"了。现在有回归测试 `test_round_limit_counts_per_turn_not_whole_session` 守着。

## 人在环（HITL）

危险动作（速度/距离/时长/角度超阈值）走确认闸门：

```
工具 → ConfirmBroker.request()
        ├─ 发 confirm_request 事件 → 弹窗（含"刚做了什么"上下文 + 倒计时条）
        ├─ 点允许 → 继续执行
        └─ 点拒绝/超时 → 不执行，把原因回给模型（模型会改保守方案）
```

`ask_human` 复用同一套闸门，只是返回自由文本/选项而不是布尔。

为什么不用 LangGraph 的 `interrupt()`：本项目是单用户 + 长连接，
`asyncio.Event` 已经够用，而且刷新页面也能继续确认，不需要 checkpointer。

---

## 界面：现场操作台

不是聊天产品，是**遥测优先的操作台**：左边 62% 是感知主视窗，右边 38% 上中下三段
（遥测矩阵 / 活动轨迹 / 指令终端）。对话只是其中一块，不占视觉重心。

![确认弹窗](docs/screenshot-confirm.png)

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
| 4px 间距基准 | `8/12/16` 三档为主，栅格 gap 8px，面板内边距 10–16px |
| 圆角 ≤6px | 面板 5px、控件 2–3px，无胶囊 |
| 面板不用投影 | 层级靠表面明度阶梯（oklch 三段）+ 1px 发丝线 |
| 唯一强调色 | 冷靛蓝 `oklch(.66 .13 245)`，只用于焦点环与主按钮 |
| 语义色只给安全信号 | 绿=正常 / 琥珀=注意 / 红=危险，只出现在状态点、阈值数字、净空条、急停 |
| 等宽读遥测 | 数字 15–16px / 600 字重 / `tabular-nums`；标签 9px 大写低对比 |
| 硬件质感 | 视窗四角 L 标、顶部内高光、极淡网格纹理、急停有内高光+底投影 |
| 无 emoji / 无手绘插画 | 图标全部 12–13px 线性 SVG，1.5px 描边 |

### 三个"把结论锚定到仪表"的联动

1. **字段高亮**：agent 的回答里提到"净空/速度/位置/朝向"，对应遥测单元亮 1.8 秒
   （`FIELD_RULES` 做关键词 → cell 映射，契约测试会校验目标 id 都存在）。
2. **当时那一帧**：`car_look` 的结果带缩略图，且是**它当时真看到的那一帧**——
   后端按 `tool_call_id` 存帧，不是拿"现在"的画面冒充。
3. **确认弹窗带上下文**：显示"本轮已完成的前 3 步"+"待执行参数"+"倒计时条"。

### 我主动放弃/调整的几条

| 建议 | 我的处理 |
|---|---|
| 对话只保留最近 3–5 条 | 默认 5 条，但提供「更早 N 条」展开；操作员需要回溯决策 |
| 显示"连接/延迟" | 只显示真实量：实车取观测时效（ms），仿真显示"本地"，不编数字 |
| 短轨迹线画在相机画面上 | 透视画面里画世界坐标轨迹会误导，改成视窗角落的俯视小地图 |
| 指定 Plus Jakarta / Geist 字体 | 本机拉不到字体（CDN 与 GitHub 均不通），退回系统无衬线栈（不用 Inter/Roboto），字体栈里预留了这两个名字 |

## 测试

```bash
$PY -m pytest tests/ -q          # 56 个用例，不联网、不花钱、不需要车
```

| 文件 | 覆盖 |
|---|---|
| `test_tools.py` | schema 边界、clamp 上报、闭环精度（0.5m/±6cm、90°/±6°）、反向行驶符号、确认闸门、超时拒绝、急停取消 |
| `test_llm.py` | provider 注册、缺 key 报错、key 优先级与脱敏、视觉判定、配置校验 |
| `test_graph.py` | 工具循环、事件顺序、轮数上限、未知工具/非法参数的纠错消息、急停阻断 |
| `test_web.py` | 全部 HTTP 接口、SSE 首帧带车况、晚连接者不收到旧事件、历史回放带工具文本 |
| `test_frontend_contract.py` | JS 引用的 DOM id 都存在、调用的接口都存在、事件类型都有处理分支 |

---

## 接实车

需要 smolvla 项目里的桥接与安全层（详见那里的 `docs/04_部署.md`）：

```bash
# 终端 1（容器）：ROS <-> ZMQ
cd /home/ydwu/桌面/ml/smolvla && ./scripts/run_bridge.sh
# 终端 2（容器）：限幅 + 雷达急停 + 看门狗
./scripts/run_shaper.sh
# 终端 3：agent
$PY -m caragent.cli --zmq
```

`ros_bridge.py` 已扩展出 `pose` 与三向净空，闭环工具靠它做反馈。

---

## 已知限制 / 下一步

1. **没有做 plan-and-execute 预览**：复杂任务目前靠提示词里的"小步循环"约束。
2. **没有持久化会话**：重启进程对话历史清空（车况不受影响）。
3. **单用户单车**：`Session` 支持多实例，但没有做多车路由。
4. **多标签页会共享同一个 Session**：两个页面都能看到事件，但急停是全局的。
5. **`fake` 车是解析式走廊**，不是物理仿真，只能验证逻辑不能验证动力学。
