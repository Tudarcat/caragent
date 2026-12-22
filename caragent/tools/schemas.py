"""工具参数模型：**动态生成**，把配置里的限制直接写进 JSON Schema。

为什么动态生成
--------------
模型看到的就是 JSON Schema。如果 schema 里写着 `duration_s: 最长 8 秒`，
模型自然很少越界；如果只是代码里 clamp，模型会反复发出 30 秒的请求，
然后拿到一个"被截断"的结果，浪费一轮往返。

所以：**限制写在描述里 + 写在 ge/le 里 + 代码里再 clamp 一次**，三层都有。

命名约定（很重要，直接影响模型理解）
----------------------------------
* 单位一律进名字：`_mps`(m/s) / `_rps`(rad/s) / `_s`(秒) / `_m`(米) / `_deg`(度)
* 方向用符号表达，不另设 `direction` 参数（少一个维度就少一类错误）
* 每个动作工具都要求 `reason`：既方便操作员复盘，也实测能提高模型的自洽性
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, create_model

from ..config import LimitsConfig, RobotConfig


def _move_args(robot: RobotConfig, lim: LimitsConfig) -> type[BaseModel]:
    return create_model(
        "CarMoveArgs",
        linear_mps=(
            float,
            Field(
                ...,
                ge=-robot.linear_max,
                le=robot.linear_max,
                description=(
                    f"线速度，单位 m/s。正=前进，负=倒车。硬上限 ±{robot.linear_max:.2f}。"
                    "空旷处建议 0.2~0.4；接近障碍时 ≤0.2。"
                ),
            ),
        ),
        angular_rps=(
            float,
            Field(
                ...,
                ge=-robot.angular_max,
                le=robot.angular_max,
                description=(
                    f"角速度，单位 rad/s。正=左转（逆时针），负=右转。硬上限 ±{robot.angular_max:.2f}。"
                    "直行填 0；走廊微调 0.2~0.5；原地转向 0.6~1.2。"
                ),
            ),
        ),
        duration_s=(
            float,
            Field(
                ...,
                gt=0,
                le=lim.move_max_duration_s,
                description=(
                    f"本动作持续秒数，上限 {lim.move_max_duration_s:g}。"
                    "推荐 1~2 秒。纯直行/纯转向会自动走闭环；精确距离用 car_drive。"
                ),
            ),
        ),
        reason=(
            str,
            Field(..., min_length=2, max_length=80, description="为什么这样动，一句话。会显示在界面上供操作员判断。"),
        ),
    )


def _drive_args(robot: RobotConfig, lim: LimitsConfig, tol_m: float) -> type[BaseModel]:
    return create_model(
        "CarDriveArgs",
        distance_m=(
            float,
            Field(
                ...,
                gt=-lim.drive_max_distance_m,
                lt=lim.drive_max_distance_m,
                description=(
                    f"沿**当前车头方向**要行驶的距离，单位米。正=前进，负=倒车。"
                    f"单次建议 ≤3.0，上限 ±{lim.drive_max_distance_m:g}。"
                    f"闭环控制，到位精度约 ±{tol_m * 100:.0f}cm；行驶中按车体走廊净空(path)检查前后。"
                ),
            ),
        ),
        linear_mps=(
            float,
            Field(
                0.35,
                gt=0,
                le=robot.linear_max,
                description=f"行驶速度的**绝对值**（方向由 distance_m 的符号决定），建议 0.2~0.4，上限 {robot.linear_max:.2f}。",
            ),
        ),
        reason=(
            str,
            Field(..., min_length=2, max_length=80, description="为什么走这段距离（例如：走到路口）。"),
        ),
    )


def _turn_args(robot: RobotConfig, lim: LimitsConfig, tol_deg: float) -> type[BaseModel]:
    return create_model(
        "CarTurnArgs",
        angle_deg=(
            float,
            Field(
                ...,
                ge=-lim.turn_max_angle_deg,
                le=lim.turn_max_angle_deg,
                description=(
                    f"要转的角度，单位度。正=左转（逆时针），负=右转。范围 ±{lim.turn_max_angle_deg:g}，"
                    f"到位精度约 ±{tol_deg:.0f}°。90 度转弯请分两次发也可以。"
                ),
            ),
        ),
        angular_rps=(
            float,
            Field(
                1.00,
                gt=0,
                le=robot.angular_max,
                description=f"转动角速度的绝对值，建议 0.6~1.2，上限 {robot.angular_max:.2f}。",
            ),
        ),
        reason=(str, Field(..., min_length=2, max_length=80, description="为什么要转（例如：对准左边走廊）。")),
    )


def _look_args(stop_m: float = 0.2, slow_m: float = 0.6) -> type[BaseModel]:
    return create_model(
        "CarLookArgs",
        what=(
            Literal["front", "lidar", "both"],
            Field(
                "both",
                description=(
                    "看什么（默认 both=相机+雷达两张）："
                    "front=只要相机前视（已去畸变，返回文本给出水平/垂直视场角）；"
                    f"lidar=只要雷达俯视图（车在中心、上=前、左=左，同心圆每 1 m，"
                    f"红圈 {stop_m:g} m 禁行线、琥珀圈 {slow_m:g} m 慢速线，"
                    "左下角用文字标了 F/L/R/B 四向净空米数）；"
                    "both=三张都要（默认：相机 + 雷达俯视 + 相机-雷达融合图，融合图带车体宽度地面线与激光距离点）。"
                ),
            ),
        ),
        reason=(str, Field("", max_length=80, description="为什么现在要看（可选）。")),
    )


def _wait_args(lim: LimitsConfig) -> type[BaseModel]:
    return create_model(
        "CarWaitArgs",
        seconds=(
            float,
            Field(..., gt=0, le=lim.wait_max_s, description=f"原地静止等待的秒数，上限 {lim.wait_max_s:g}。"),
        ),
        reason=(str, Field(..., min_length=2, max_length=80, description="为什么等。")),
    )


def _stop_args() -> type[BaseModel]:
    return create_model(
        "CarStopArgs",
        reason=(str, Field(..., min_length=2, max_length=120, description="为什么要停。")),
    )


def _ask_args() -> type[BaseModel]:
    return create_model(
        "AskHumanArgs",
        question=(
            str,
            Field(..., min_length=2, max_length=200, description="要问操作员的问题，尽量具体、可一句话回答。"),
        ),
        options=(
            list[str],
            Field(
                default_factory=list,
                max_length=6,
                description="可选的几个答案（最多 6 个）。留空表示自由回答。",
            ),
        ),
    )


def build_schemas(
    robot: RobotConfig,
    lim: LimitsConfig,
    tol_m: float = 0.06,
    tol_deg: float = 4.0,
    stop_m: float = 0.2,
    slow_m: float = 0.6,
) -> dict[str, type[BaseModel]]:
    """一次性建好所有工具的 args_schema。"""
    return {
        "car_move": _move_args(robot, lim),
        "car_drive": _drive_args(robot, lim, tol_m),
        "car_turn": _turn_args(robot, lim, tol_deg),
        "car_look": _look_args(stop_m, slow_m),
        "car_wait": _wait_args(lim),
        "car_stop": _stop_args(),
        "ask_human": _ask_args(),
    }
