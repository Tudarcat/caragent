"""DeepSeek 适配。

官方文档要点（2026-11 核实）：
* 端点 `https://api.deepseek.com`，OpenAI 兼容 `/chat/completions`。
* 多模态模型当前名 `deepseek-flash`；旧名 `deepseek-v4-flash-vision-exp` 仍兼容，
  但已由最新 Flash 模型承接。
* 图片三种给法：base64 data URL / 外部 URL / Files API file_id。
* **图片可以出现在 user、system、tool 消息里**，assistant 消息里会 400。
  这一点很关键——我们的 `car_look` / `car_state` 工具会把图放在 tool 结果里。
* 每张图最多 1024 tokens（按尺寸折算），请求体积上限 48 MiB。
"""

from __future__ import annotations

from .base import LLMHandle, LLMMeta
from .openai_compatible import OpenAICompatibleProvider


class DeepSeekProvider(OpenAICompatibleProvider):
    name = "deepseek"

    # 名字里带这些 tag 的模型支持图片输入
    vision_models = ("flash", "vision", "vl")

    def build(self) -> LLMHandle:
        handle = super().build()
        vision = handle.meta.supports_vision
        meta = LLMMeta(
            provider=self.name,
            model=self.cfg.model,
            supports_vision=vision,
            # DeepSeek 明确支持 tool 消息带图
            vision_in_tool_message=vision,
            max_image_tokens=1024 if vision else None,
            notes="DeepSeek 官方 · tool 消息可带图 · 单图 ≤1024 tokens",
        )
        return LLMHandle(chat=handle.chat, meta=meta)
