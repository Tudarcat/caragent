"""LLM 适配层的抽象。

目标：**agent 核心不认识任何具体厂商**。
核心只依赖 `BaseChatModel`（langchain 的统一接口）以及本模块的元信息类
`LLMMeta`。换模型 = 新增一个 provider 文件 + 在 registry 里注册，不改 agent。

为什么要多一层 `LLMMeta`
------------------------
不同厂商在多模态上的差异很大（能不能收图、图放哪几种消息里、单图 token 上限、
是否支持 tool 消息里带图）。这些差异必须显式建模，否则 agent 会在某个模型上
悄悄降级（比如把图片当没看见）。
"""

from __future__ import annotations

from dataclasses import dataclass, field

from langchain_core.language_models import BaseChatModel


@dataclass(frozen=True)
class LLMMeta:
    """一个模型实例的能力描述。agent 用它来决定"能不能直接把图喂过去"。"""

    provider: str
    model: str
    supports_vision: bool
    # 是否允许图片出现在 tool 消息里（DeepSeek 支持；有些厂商只允许 user 消息）
    vision_in_tool_message: bool = False
    # 单张图的最大 token 数（用于预算/日志，不影响正确性）
    max_image_tokens: int | None = None
    # 该模型是否支持函数调用（几乎都支持，留作兜底）
    supports_tool_calling: bool = True
    # 额外说明，会显示在 UI 的"模型"一栏
    notes: str = ""
    extras: dict[str, str] = field(default_factory=dict)

    def describe(self) -> dict:
        return {
            "provider": self.provider,
            "model": self.model,
            "supports_vision": self.supports_vision,
            "vision_in_tool_message": self.vision_in_tool_message,
            "max_image_tokens": self.max_image_tokens,
            "supports_tool_calling": self.supports_tool_calling,
            "notes": self.notes,
        }


@dataclass
class LLMHandle:
    """provider 造出来的东西：一个 langchain chat model + 它的能力描述。"""

    chat: BaseChatModel
    meta: LLMMeta


class BaseLLMProvider:
    """所有 provider 的基类。

    子类只需要实现 `build()`：返回一个已经配置好的 langchain `BaseChatModel`。
    """

    name: str = "base"

    def __init__(self, cfg) -> None:  # cfg: caragent.config.LLMConfig
        self.cfg = cfg

    def build(self) -> LLMHandle:  # pragma: no cover - 抽象方法
        raise NotImplementedError

    def _meta(self, *, supports_vision: bool, **kw) -> LLMMeta:
        return LLMMeta(
            provider=self.name,
            model=self.cfg.model,
            supports_vision=supports_vision,
            **kw,
        )
