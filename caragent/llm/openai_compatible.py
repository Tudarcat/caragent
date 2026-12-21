"""通用 OpenAI 兼容 provider。

绝大多数国内厂商（DeepSeek / 通义 / Kimi / 智谱 / vLLM / Ollama 的 openai 兼容层）
都提供 OpenAI 兼容的 `/chat/completions`，所以这一层能覆盖 80% 的接入需求：
换厂商通常只要改 `base_url + model + api_key`。

真正特殊的厂商（例如需要自定义 tool-call 格式的）再单独写 provider。
"""

from __future__ import annotations

import logging

from langchain_openai import ChatOpenAI

from ..config import resolve_api_key
from .base import BaseLLMProvider, LLMHandle, LLMMeta

log = logging.getLogger(__name__)


class LLMConfigError(RuntimeError):
    """缺 key / 参数不对，属于"配置问题"，要在启动时就明确告诉用户。"""


def explain_api_error(exc: Exception, provider: str, base_url: str) -> str:
    """把常见的 HTTP 错误翻译成能直接照做的中文提示。"""
    text = str(exc)
    low = text.lower()
    if "401" in low or "unauthorized" in low or "invalid api key" in low:
        return f"{provider} 拒绝了这个 API key（401）。检查 key 是否有效/是否过期。"
    if "402" in low or "insufficient" in low or "balance" in low:
        return f"{provider} 账户余额不足（402），去平台充值后再试。"
    if "429" in low or "rate limit" in low:
        return f"{provider} 触发限流（429），稍等或降低请求频率。"
    if "404" in low or "not found" in low:
        return (
            f"{provider} 返回 404：模型名或 base_url 可能不对。"
            f"base_url={base_url}（注意：OpenAI 兼容地址通常以 /v1 结尾，"
            f"但 DeepSeek 用 https://api.deepseek.com 也可以）"
        )
    if "timeout" in low or "timed out" in low:
        return f"请求 {provider} 超时。可以把 llm.timeout_s 调大，或检查网络。"
    return f"{provider} 调用失败：{text[:400]}"


class OpenAICompatibleProvider(BaseLLMProvider):
    """用 ChatOpenAI 指向任意 OpenAI 兼容端点。"""

    name = "openai_compatible"
    # 子类覆盖：判断某个模型名是否支持图片输入
    vision_models: tuple[str, ...] = ()
    # 子类可替换成自己的 ChatOpenAI 子类（例如 DeepSeek 要保留 reasoning_content）
    chat_model_cls = ChatOpenAI

    def supports_vision(self, model: str) -> bool:
        if self.cfg.vision_override is not None:
            return bool(self.cfg.vision_override)
        m = model.lower()
        return any(tag in m for tag in self.vision_models)

    def build(self) -> LLMHandle:
        key = resolve_api_key(self.cfg)
        if not key:
            raise LLMConfigError(
                f"找不到 {self.cfg.api_key_env}。三种配置方式：\n"
                f"  1) export {self.cfg.api_key_env}=sk-...\n"
                f"  2) 在 {self.cfg.api_key_file or '.env'} 里放 {self.cfg.api_key_env}=sk-...\n"
                f"  3) 写进项目根的 .env（已 gitignore）"
            )

        kwargs = dict(
            model=self.cfg.model,
            api_key=key,  # type: ignore[arg-type]
            base_url=self.cfg.base_url,
            temperature=self.cfg.temperature,
            max_tokens=self.cfg.max_tokens,
            timeout=self.cfg.timeout_s,
            max_retries=1,
            streaming=True,
        )
        # 推理强度：low / medium / high。None 时不传（某些兼容端点不认识这个字段）。
        effort = getattr(self.cfg, "reasoning_effort", None)
        if effort:
            kwargs["reasoning_effort"] = effort
        chat = self.chat_model_cls(**kwargs)
        meta = self._meta(
            supports_vision=self.supports_vision(self.cfg.model),
            vision_in_tool_message=self.supports_vision(self.cfg.model),
            notes="OpenAI 兼容端点",
        )
        log.info("LLM 就绪：provider=%s model=%s vision=%s", self.name, self.cfg.model, meta.supports_vision)
        return LLMHandle(chat=chat, meta=meta)

    # 便捷方法：子类可用来生成更准确的 meta
    def make_meta(self) -> LLMMeta:  # pragma: no cover
        return self._meta(supports_vision=self.supports_vision(self.cfg.model))
