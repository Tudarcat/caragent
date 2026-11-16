"""LLM 适配层：provider 可插拔，agent 核心不认识具体厂商。"""

from .base import BaseLLMProvider, LLMHandle, LLMMeta
from .registry import available, create_llm, register

__all__ = ["create_llm", "register", "available", "BaseLLMProvider", "LLMHandle", "LLMMeta"]
