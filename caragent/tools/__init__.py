"""工具工厂：一个会话一套工具实例（闭包捕获上下文，无全局状态）。

清单
----
| 名字       | 作用                            | 需要人工确认 |
|------------|---------------------------------|--------------|
| car_state  | 读车况（数值，最省 token）       | 否           |
| car_look   | 要画面（相机 / 雷达俯视图）      | 否           |
| car_move   | 按速度×时长（纯直行/转向内部闭环） | 超阈值时     |
| car_drive  | 闭环：走指定距离（odom 反馈）     | 超阈值时     |
| car_turn   | 闭环：转指定角度（odom 反馈）     | 超阈值时     |
| car_wait   | 原地等待                        | 否           |
| car_stop   | 立即停止                        | 否（永不需要）|
| ask_human  | 向操作员提问                    | —            |

工具通过 `StructuredTool.from_function(args_schema=...)` 绑定**动态生成的 schema**，
所以配置里的速度/距离/时长上限会原样出现在模型看到的 JSON Schema 里。
"""

from __future__ import annotations

from langchain_core.tools import BaseTool, StructuredTool

from .context import ConfirmBroker, ToolContext
from .content import ToolResult, build_content
from .misc import MiscTools
from .motion import MotionTools
from .perception import PerceptionTools
from .schemas import build_schemas

__all__ = [
    "ToolContext",
    "ToolResult",
    "ConfirmBroker",
    "build_content",
    "build_schemas",
    "make_tools",
    "TOOL_NAMES",
    "TOOL_DESCRIPTIONS",
]

TOOL_NAMES = [
    "car_state",
    "car_look",
    "car_move",
    "car_drive",
    "car_turn",
    "car_wait",
    "car_stop",
    "ask_human",
]

TOOL_DESCRIPTIONS: dict[str, str] = {
    "car_state": (
        "读取当前车况：位置(x,y)、朝向、线速度、角速度、四向净空（带方位）、"
        "前/后走廊净空（按车体宽度）、12 个 30° 扇区距离、数据年龄。"
        "**不含图像**，最省 token。需要精确数值/找方向时调用。"
    ),
    "car_look": (
        "看一眼画面。默认 what=both：返回相机前视（已标定去畸变，含视场角）+ 雷达俯视图 + "
        "相机-雷达融合图（激光点按距离着色，绿线=车体宽度在地面的两条边界）。"
        "front 只要相机，lidar 只要雷达。结果文本里同时附带四向净空（带方位）、走廊净空、12 扇区距离。"
        "移动之后想确认结果时调用。"
    ),
    "car_move": (
        "按给定线速度/角速度持续指定时长。纯直行/纯转向会自动按闭环执行；精确距离用 car_drive。"
        "适合'往前挪一点点看看'这类不需要精确距离的动作。"
    ),
    "car_drive": (
        "**闭环**移动：沿当前车头方向行驶指定距离（米），靠里程计反馈自动停在目标附近。"
        "负值表示倒车。行驶安全判据是车体走廊净空（path），不是宽锥角 front。"
        "需要'再前进 1 米''退出 0.3 米'这种精确距离时用它。"
    ),
    "car_turn": (
        "**闭环**转向：旋转指定角度（度）。正=左转（逆时针），负=右转。"
        "靠里程计反馈判断到位，精度约 ±4°。"
    ),
    "car_wait": "原地静止等待若干秒（等行人通过、等门打开等），期间保持零速度。",
    "car_stop": "立即停止并打断当前动作。任何时候都可以调用，不需要人工确认。",
    "ask_human": (
        "向操作员提问并等待回答。看不清画面、方向不确定、或有安全风险时用。"
        "问题要具体，尽量给 options 让操作员一键回答。"
    ),
}


def make_tools(ctx: ToolContext) -> list[BaseTool]:
    schemas = build_schemas(
        ctx.robot_cfg,
        ctx.tools_cfg.limits,
        tol_m=ctx.tools_cfg.drive.tolerance_m,
        tol_deg=ctx.tools_cfg.turn.tolerance_deg,
        stop_m=ctx.tools_cfg.drive.stop_front_m,
        slow_m=ctx.tools_cfg.drive.slow_front_m,
    )
    p, m, x = PerceptionTools(ctx), MotionTools(ctx), MiscTools(ctx)

    def mk(name: str, fn, schema: bool = True) -> BaseTool:
        kwargs = {}
        if schema:
            kwargs["args_schema"] = schemas[name]
        return StructuredTool.from_function(
            coroutine=fn, name=name, description=TOOL_DESCRIPTIONS[name], **kwargs
        )

    return [
        mk("car_state", p.car_state, schema=False),
        mk("car_look", p.car_look),
        mk("car_move", m.car_move),
        mk("car_drive", m.car_drive),
        mk("car_turn", m.car_turn),
        mk("car_wait", x.car_wait),
        mk("car_stop", m.car_stop),
        mk("ask_human", x.ask_human),
    ]
