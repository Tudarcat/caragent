"""杂项工具：car_wait（原地等）/ ask_human（问操作员）。

`ask_human` 是模型"求助"的唯一通道。设计上刻意做成工具而不是提示词技巧：
* 问题与选项进入 UI，操作员点一下就能答
* 超时不算失败，返回"没人回答"，模型应自行保守处理（停车/等待）
"""

from __future__ import annotations

import asyncio
import time

from .content import ToolResult
from .context import ToolContext


class MiscTools:
    def __init__(self, ctx: ToolContext) -> None:
        self.ctx = ctx

    async def car_wait(self, seconds: float, reason: str) -> ToolResult:
        """原地静止等待（等行人、等门开）。等待期间持续发零速度。"""
        ctx = self.ctx
        lim = ctx.tools_cfg.limits
        sec = max(0.1, min(float(seconds), lim.wait_max_s))
        started = time.monotonic()
        interrupted = None
        try:
            end = started + sec
            while time.monotonic() < end:
                if ctx.cancelled():
                    interrupted = "收到急停/取消指令"
                    break
                await ctx.robot.cmd(0.0, 0.0)
                await asyncio.sleep(0.1)
        finally:
            await ctx.robot.estop()
        return ToolResult(
            ok=interrupted is None,
            summary=f"{'被打断' if interrupted else '已等待'} {sec:.1f}s（{reason}）",
            reason=interrupted or "ok",
            detail={
                "seconds": round(sec, 2),
                "requested_s": float(seconds),
                "clipped": float(seconds) > lim.wait_max_s,
                "reason_text": reason,
            },
        )

    async def ask_human(self, question: str, options: list[str] | None = None) -> ToolResult:
        """向操作员提问并等待回答。看不清、拿不定主意时用，问得越具体越好。"""
        opts = [str(o) for o in (options or [])][:6]
        answer, by = await self.ctx.confirm.ask(question, opts)
        ok = bool(answer)
        return ToolResult(
            ok=ok,
            summary=(
                f"操作员回答：{answer}"
                if ok
                else "操作员没有回答（超时）。请保守处理：能停就停，或等待后重试。"
            ),
            reason="answered" if ok else "no_answer",
            detail={"question": question, "options": opts, "answer": answer, "by": by},
        )
