"""provider 注册表：按名字创建，新增厂商只需 `@register`。

用法：
    handle = create_llm(cfg.llm)          # cfg.llm.provider 决定用哪个
    chat, meta = handle.chat, handle.meta
"""

from __future__ import annotations

from ..config import LLMConfig
from .base import BaseLLMProvider, LLMHandle
from .deepseek import DeepSeekProvider
from .fake import FakeProvider
from .openai_compatible import LLMConfigError, OpenAICompatibleProvider

_REGISTRY: dict[str, type[BaseLLMProvider]] = {}


def register(cls: type[BaseLLMProvider]) -> type[BaseLLMProvider]:
    _REGISTRY[cls.name] = cls
    return cls


def available() -> list[str]:
    return sorted(_REGISTRY)


# 内建 provider 在导入时就注册，`available()` 才能立刻列出它们
for _cls in (DeepSeekProvider, OpenAICompatibleProvider, FakeProvider):
    register(_cls)


def create_llm(cfg: LLMConfig) -> LLMHandle:
    cls = _REGISTRY.get(cfg.provider)
    if cls is None:
        raise LLMConfigError(
            f"未知的 provider: {cfg.provider!r}。可选：{', '.join(available())}。"
            f"新增厂商请照着 caragent/llm/deepseek.py 写一个并用 @register 注册。"
        )
    return cls(cfg).build()


__all__ = [
    "create_llm",
    "register",
    "available",
    "LLMConfigError",
    "BaseLLMProvider",
    "LLMHandle",
]
