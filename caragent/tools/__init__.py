"""工具工厂：一个会话一套工具实例（闭包捕获上下文，无全局状态）。

清单
----
| 名字       | 作用                            | 需要人工确认 |
|------------|---------------------------------|--------------|
| car_state  | 读车况（数值，最省 token）       | 否           |
| car_look   | 要画面（相机 / 雷达俯视图）      | 否           |
| car_move   | 开环：按速度和时长走一小步        | 超阈值时     |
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
        "读取当前车况：位置(x,y)、朝向、线速度、角速度、正前/左/右三向净空（米）。"
        "**不含图像**，最省 token。每次行动前后都建议调用一次来确认状态。"
    ),
    "car_look": (
        "看一眼画面。what=front 取相机前视；lidar 取雷达俯视图（车在中心、上=前、左=左，左下角有 F/L/R/B 米数）；"
        "both 两张都要（更贵）。移动之后想确认结果时调用。"
    ),
    "car_move": (
        "**开环**移动：按给定线速度/角速度持续指定时长。适合'往前挪一点点看看'这类不需要精确距离的动作。"
        "时长越短越好（1~3 秒），走完再调用 car_state / car_look 观察。"
    ),
    "car_drive": (
        "**闭环**移动：沿当前车头方向行驶指定距离（米），靠里程计反馈自动停在目标附近。"
        "负值表示倒车。需要'再前进 0.5 米''退出 0.3 米'这种精确距离时用它，比 car_move 准。"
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
