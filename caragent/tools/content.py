"""工具返回值 + 内容块构造。

工具**不直接产生消息**，只返回 `ToolResult`。由 agent 的工具节点负责：
* 发事件（`tool_result`）
* 构造 `ToolMessage`（文本 + 图像内容块）

这样工具本身零副作用、可单测；换 UI 或换 orchestrator 都不用改工具。
"""

from __future__ import annotations

import base64
import json
from dataclasses import dataclass, field

MAX_PREVIEW_CHARS = 1800


@dataclass
class ToolResult:
    ok: bool
    summary: str
    detail: dict = field(default_factory=dict)
    reason: str = ""
    # 图像（JPEG 字节）。会作为 image_url 内容块塞进 ToolMessage。
    images: list[bytes] = field(default_factory=list)

    def public(self) -> dict:
        """给 UI/日志用：不含图像本体，只报数量。"""
        return {
            "ok": self.ok,
            "summary": self.summary,
            "reason": self.reason,
            "detail": self.detail,
            "images": len(self.images),
        }


def _data_url(jpeg: bytes) -> str:
    return "data:image/jpeg;base64," + base64.b64encode(jpeg).decode("ascii")


def build_content(result: ToolResult, detail_level: str = "low") -> list[dict]:
    """把 ToolResult 变成 LangChain 内容块（text + image_url）。

    `detail_level="low"` 让服务端把图缩到 512×512 处理：更快更省 token。
    DeepSeek 允许图像出现在 tool 消息里（已实测），所以不需要伪造 user 消息。
    """
    text = result.summary
    if result.detail:
        try:
            packed = json.dumps(result.detail, ensure_ascii=False, separators=(",", ":"))
        except Exception:  # noqa: BLE001
            packed = str(result.detail)
        if len(packed) > MAX_PREVIEW_CHARS:
            packed = packed[:MAX_PREVIEW_CHARS] + "…（已截断）"
        text = f"{text}\n{packed}"

    blocks: list[dict] = [{"type": "text", "text": text}]
    for img in result.images:
        if img:
            blocks.append({"type": "image_url", "image_url": {"url": _data_url(img), "detail": detail_level}})
    return blocks
