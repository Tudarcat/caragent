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

from langchain_openai import ChatOpenAI

from .base import LLMHandle, LLMMeta
from .openai_compatible import OpenAICompatibleProvider


class DeepSeekChatOpenAI(ChatOpenAI):
    """ChatOpenAI 的 DeepSeek 适配：把非标准的 `reasoning_content` 保留下来。

    langchain-openai 的通用实现明确不解析 `reasoning_content`（仅 OpenAI 官方字段），
    但 DeepSeek 的思考模式要求：
      1. 我们要把它显示在界面的"推理过程"里；
      2. 带 tool_calls 的 assistant 消息回传时必须带上 reasoning_content，
         否则 API 可能 400（The reasoning_content in the thinking mode must be passed back）。
    """

    def _create_chat_result(self, response, generation_info=None):  # noqa: ANN001
        result = super()._create_chat_result(response, generation_info)
        try:
            if isinstance(response, dict):
                choices = response.get("choices") or []
                msg = choices[0].get("message") if choices else None
            else:
                choices = getattr(response, "choices", None) or []
                msg = getattr(choices[0], "message", None) if choices else None
            rc = msg.get("reasoning_content") if isinstance(msg, dict) else getattr(msg, "reasoning_content", None)
            if rc and result.generations:
                result.generations[0].message.additional_kwargs["reasoning_content"] = str(rc)
        except Exception:  # noqa: BLE001
            pass
        return result

    def _convert_chunk_to_generation_chunk(self, chunk, default_chunk_class, base_generation_info):  # noqa: ANN001
        gen = super()._convert_chunk_to_generation_chunk(chunk, default_chunk_class, base_generation_info)
        if gen is not None:
            try:
                choices = chunk.get("choices") or chunk.get("chunk", {}).get("choices") or []
                if choices:
                    delta = choices[0].get("delta") or {}
                    rc = delta.get("reasoning_content")
                    if rc:
                        gen.message.additional_kwargs["reasoning_content"] = str(rc)
            except Exception:  # noqa: BLE001
                pass
        return gen

    def _get_request_payload(self, input_, *, stop=None, **kwargs):  # noqa: ANN001
        payload = super()._get_request_payload(input_, stop=stop, **kwargs)
        try:
            messages = self._convert_input(input_).to_messages()
            api_msgs = payload.get("messages")
            if isinstance(api_msgs, list) and len(api_msgs) == len(messages):
                for m, am in zip(messages, api_msgs):
                    rc = (getattr(m, "additional_kwargs", None) or {}).get("reasoning_content")
                    if rc and isinstance(am, dict):
                        am["reasoning_content"] = rc
        except Exception:  # noqa: BLE001
            pass
        return payload


class DeepSeekProvider(OpenAICompatibleProvider):
    name = "deepseek"

    # 名字里带这些 tag 的模型支持图片输入
    vision_models = ("flash", "vision", "vl")
    # DeepSeek 返回非标准的 reasoning_content，用专门的 ChatOpenAI 子类保留它
    chat_model_cls = DeepSeekChatOpenAI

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
