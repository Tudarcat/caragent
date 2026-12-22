"""配置：yaml -> pydantic 模型，外加 API key 的多级解析。

设计要点
--------
* 用 pydantic 校验，yaml 里写错字段名会**直接报错**，而不是悄悄用默认值。
* 环境变量可以覆盖关键项（`CARAGENT_MODEL` / `CARAGENT_ROBOT_LINK` /
  `CARAGENT_WEB_PORT` / `CARAGENT_CONFIG`），方便命令行临时切假车。
* API key 的三级来源见 `resolve_api_key()`；**任何时候都不会打印完整 key**。
"""

from __future__ import annotations

import os
import tomllib
from functools import lru_cache
from pathlib import Path
from typing import Literal

import yaml
from dotenv import load_dotenv
from pydantic import BaseModel, Field

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_PATH = REPO_ROOT / "config" / "caragent.yaml"

# 先从 .env 加载（不覆盖已存在的环境变量），再读配置
load_dotenv(REPO_ROOT / ".env", override=False)


class LLMConfig(BaseModel):
    model_config = {"extra": "forbid"}

    provider: str = "deepseek"
    model: str = "deepseek-flash"
    base_url: str = "https://api.deepseek.com"
    api_key_env: str = "DEEPSEEK_API_KEY"
    api_key_file: str | None = "~/.deepseek/config.toml"
    # None=按模型名自动判断是否支持图片；True/False 强制覆盖
    vision_override: bool | None = None
    temperature: float = 0.2
    max_tokens: int = 2048
    timeout_s: float = 120.0
    max_rounds: int = 12
    # 推理强度：low / medium / high（默认 low，UI 可切）。
    # None 表示不传这个参数（某些 OpenAI 兼容端点可能不接受）。
    reasoning_effort: Literal["low", "medium", "high"] | None = "low"


class ZMQLinkConfig(BaseModel):
    model_config = {"extra": "forbid"}

    obs_endpoint: str = "tcp://127.0.0.1:5541"
    act_endpoint: str = "tcp://127.0.0.1:5542"
    stale_s: float = 1.0


class FakeLinkConfig(BaseModel):
    model_config = {"extra": "forbid"}

    corridor_width_m: float = 1.8
    corridor_length_m: float = 12.0
    latency_ms: float = 60.0
    # 复现真车难度用：指令生效前的死区、一阶响应时间常数（都按秒）
    dead_s: float = 0.0
    tau_s: float = 0.25
    image_width: int = 640
    image_height: int = 480


class RobotConfig(BaseModel):
    model_config = {"extra": "forbid"}

    link: Literal["fake", "zmq"] = "fake"
    linear_max: float = 0.30
    angular_max: float = 0.90
    stop_repeat: int = 3
    # 车体宽度（融合图里画两条地面边界线；按实际车宽改）
    body_width_m: float = 0.35
    # 前向/后向"走廊"净空的半宽（车体半宽 + 余量）；车宽约 0.35m，取 0.22m
    path_half_width_m: float = 0.22
    zmq: ZMQLinkConfig = Field(default_factory=ZMQLinkConfig)
    fake: FakeLinkConfig = Field(default_factory=FakeLinkConfig)


class ConfirmConfig(BaseModel):
    model_config = {"extra": "forbid"}

    enabled: bool = True
    linear_above: float = 0.20
    angular_above: float = 0.60
    duration_above: float = 4.0
    distance_above: float = 1.0
    angle_above: float = 90.0
    timeout_s: float = 60.0


class LimitsConfig(BaseModel):
    model_config = {"extra": "forbid"}

    move_max_duration_s: float = 8.0
    drive_max_distance_m: float = 5.0
    turn_max_angle_deg: float = 180.0
    wait_max_s: float = 15.0


class DriveConfig(BaseModel):
    model_config = {"extra": "forbid"}

    # 真车实测：停指令后约 1.5s 还在动，起始有 0.7~2.6s 死区
    coast_s: float = 0.8
    start_timeout_s: float = 6.0
    settle_timeout_s: float = 4.0
    servo_cycles: int = 3
    tolerance_m: float = 0.06
    # 与系统提示词里的口径一致：<stop 禁止前进，<slow 只能慢速
    # 小车车体很小（约 0.35×0.30 m），之前 0.35 m 的禁行线过于保守：
    # 在狭窄处明明能过却被判"不许动"。现在前后各 0.20 m 才算"贴死"。
    stop_front_m: float = 0.20
    stop_rear_m: float = 0.20
    slow_front_m: float = 0.60
    slow_speed_mps: float = 0.30
    stall_timeout_s: float = 2.5
    stall_eps_m: float = 0.01


class TurnConfig(BaseModel):
    model_config = {"extra": "forbid"}

    tolerance_deg: float = 4.0


class ToolsConfig(BaseModel):
    model_config = {"extra": "forbid"}

    confirm: ConfirmConfig = Field(default_factory=ConfirmConfig)
    limits: LimitsConfig = Field(default_factory=LimitsConfig)
    drive: DriveConfig = Field(default_factory=DriveConfig)
    turn: TurnConfig = Field(default_factory=TurnConfig)
    loop_hz: float = 20.0


class VisionConfig(BaseModel):
    model_config = {"extra": "forbid"}

    attach_on_user_turn: bool = True
    include_lidar: bool = False
    # 雷达图风格：bev=俯视散点（推荐）/ strip=旧的极坐标条带
    lidar_style: str = "bev"
    lidar_range_m: float = 6.0
    # 前视相机去畸变（用 /camera_info 的内参+畸变系数）
    undistort: bool = True
    undistort_alpha: float = 0.0
    # 后备标定文件（/camera_info 没收到时用；相对仓库根）
    camera_config: str = "config/camera.yaml"
    jpeg_quality: int = 80
    max_side: int = 1024


class BridgeConfig(BaseModel):
    model_config = {"extra": "forbid"}

    rate_hz: float = 10.0


class ShaperConfig(BaseModel):
    """速度整形器/安全层的参数（ros/cmd_shaper.py 由 scripts/run_shaper.sh 传进来）。"""

    model_config = {"extra": "forbid"}

    max_linear: float = 0.5
    max_angular: float = 1.2
    max_reverse: float = 0.25
    safety_stop_m: float = 0.25
    watchdog_s: float = 0.5
    rate_hz: float = 20.0
    acc_linear: float = 0.8
    acc_angular: float = 2.0


class RosConfig(BaseModel):
    """ROS 侧的话题/端口。桥接、整形器、诊断脚本都读这一份，避免两处配置漂移。"""

    model_config = {"extra": "forbid"}

    domain_id: int = 42
    image: str = "/image_raw/compressed"
    image_is_compressed: bool = True
    camera_info: str = "/camera_info"
    tf_static: str = "/tf_static"
    lidar: str = "/scan"
    odom: str = "/odom"
    cmd_raw: str = "/cmd_vel_raw"
    cmd_out: str = "/cmd_vel"
    bridge: BridgeConfig = Field(default_factory=BridgeConfig)
    shaper: ShaperConfig = Field(default_factory=ShaperConfig)


class WebConfig(BaseModel):
    model_config = {"extra": "forbid"}

    host: str = "127.0.0.1"
    port: int = 8850
    live_view_hz: float = 2.0


class AppConfig(BaseModel):
    model_config = {"extra": "forbid"}

    ros: RosConfig = Field(default_factory=RosConfig)

    llm: LLMConfig = Field(default_factory=LLMConfig)
    robot: RobotConfig = Field(default_factory=RobotConfig)
    tools: ToolsConfig = Field(default_factory=ToolsConfig)
    vision: VisionConfig = Field(default_factory=VisionConfig)
    web: WebConfig = Field(default_factory=WebConfig)


def _apply_env_overrides(cfg: AppConfig) -> AppConfig:
    """少量关键项支持环境变量覆盖，方便临时切源。"""
    if v := os.environ.get("CARAGENT_LLM_PROVIDER"):
        cfg.llm.provider = v
    if v := os.environ.get("CARAGENT_MODEL"):
        cfg.llm.model = v
    if v := os.environ.get("CARAGENT_ROBOT_LINK"):
        if v not in ("fake", "zmq"):
            raise ValueError(f"CARAGENT_ROBOT_LINK 只能是 fake/zmq，收到 {v!r}")
        cfg.robot.link = v  # type: ignore[assignment]
    if v := os.environ.get("CARAGENT_WEB_PORT"):
        cfg.web.port = int(v)
    if v := os.environ.get("DEEPSEEK_BASE_URL"):
        cfg.llm.base_url = v
    return cfg


_LAST_CONFIG_PATH: str = str(DEFAULT_CONFIG_PATH)


@lru_cache(maxsize=4)
def load_config(path: str | os.PathLike | None = None) -> AppConfig:
    global _LAST_CONFIG_PATH
    p = Path(path or os.environ.get("CARAGENT_CONFIG") or DEFAULT_CONFIG_PATH).expanduser()
    if not p.exists():
        raise FileNotFoundError(f"配置文件不存在：{p}")
    with open(p, "r", encoding="utf-8") as fh:
        raw = yaml.safe_load(fh) or {}
    cfg = AppConfig.model_validate(raw)
    _LAST_CONFIG_PATH = str(p)
    return _apply_env_overrides(cfg)


def config_path() -> str:
    return _LAST_CONFIG_PATH


def _read_toml_key(path: str | Path) -> str | None:
    """从 DeepSeek CLI 的 config.toml 里取 api_key（本机已有）。"""
    p = Path(path).expanduser()
    if not p.exists():
        return None
    try:
        with open(p, "rb") as fh:
            data = tomllib.load(fh)
    except Exception:  # noqa: BLE001
        return None
    for key in ("api_key", "apiKey"):
        val = data.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return None


def resolve_api_key(cfg: LLMConfig | None = None) -> str | None:
    """按 环境变量 -> .env -> toml 的顺序找 key。找不到返回 None。"""
    cfg = cfg or load_config().llm
    env_name = cfg.api_key_env or "DEEPSEEK_API_KEY"
    if v := os.environ.get(env_name):
        return v.strip()
    # load_dotenv 已经把 .env 灌进 os.environ，这里再兜一次（用户在进程启动后写文件）
    dotenv_path = REPO_ROOT / ".env"
    if dotenv_path.exists():
        load_dotenv(dotenv_path, override=True)
        if v := os.environ.get(env_name):
            return v.strip()
    if cfg.api_key_file:
        return _read_toml_key(cfg.api_key_file)
    return None


def mask_key(key: str | None) -> str:
    """日志里只显示前后几位，绝不打印完整 key。"""
    if not key:
        return "<未配置>"
    if len(key) <= 12:
        return "<过短，已隐藏>"
    return f"{key[:6]}…{key[-4:]}（{len(key)} 字符）"
