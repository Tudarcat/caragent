"""运动类工具：car_move（开环）/ car_drive（闭环走距离）/ car_turn（闭环转角）/ car_stop。

安全设计（三层）
---------------
1. **Schema 层**：参数上限写进 JSON Schema（`schemas.py` 动态生成），模型看得见框。
2. **代码层**：`clamp()` 再夹一次，被截断的量**如实写进返回值**，不静默。
3. **执行层**：每个动作 `finally` 里都 `estop()`；循环里检查取消标志；
   闭环动作还有超时与卡死检测。异常绝不会让车保持旧速度继续跑。

闭环为什么用 odom 投影
--------------------
`distance_m` 是"沿**当前车头方向**走多远"。转弯时欧氏距离会偏小，
所以用 `project_travel()`（把位移投到起始朝向上）。
转角则累加 `yaw_delta()`，避免 ±π 处跳变。
"""

from __future__ import annotations

import asyncio
import math
import time

from .content import ToolResult
from .context import ToolContext

DEG = 180.0 / math.pi


def _danger(ctx: ToolContext, **kw) -> str | None:
    """命中"危险动作"阈值就返回原因说明，否则 None。"""
    c = ctx.tools_cfg.confirm
    if not c.enabled:
        return None
    why: list[str] = []
    if (v := kw.get("linear_mps")) is not None and abs(v) > c.linear_above:
        why.append(f"线速度 {v:+.2f} m/s > {c.linear_above:.2f}")
    if (w := kw.get("angular_rps")) is not None and abs(w) > c.angular_above:
        why.append(f"角速度 {w:+.2f} rad/s > {c.angular_above:.2f}")
    if (d := kw.get("duration_s")) is not None and d > c.duration_above:
        why.append(f"持续 {d:.1f}s > {c.duration_above:.1f}s")
    if (m := kw.get("distance_m")) is not None and abs(m) > c.distance_above:
        why.append(f"距离 {m:+.2f}m > {c.distance_above:.2f}m")
    if (a := kw.get("angle_deg")) is not None and abs(a) > c.angle_above:
        why.append(f"转角 {a:+.0f}° > {c.angle_above:.0f}°")
    return "；".join(why) if why else None


async def _gate(ctx: ToolContext, name: str, args: dict) -> str | None:
    """需要确认时走闸门；返回 None 表示放行，否则返回拒绝理由（可直接给模型看）。"""
    why = _danger(ctx, **args)
    if why is None:
        return None
    approved, by = await ctx.confirm.request(name, args, why)
    if approved:
        return None
    # 用 broker 自己的超时值显示，避免和配置里的默认值不一致
    if by == "timeout":
        return f"确认超时（{ctx.confirm.timeout_s:g}s）自动拒绝：{why}"
    return f"操作员拒绝：{why}"


def _stop_flag(ctx: ToolContext) -> str | None:
    return "收到急停/取消指令" if ctx.cancelled() else None


async def _hold(ctx: ToolContext, v: float, w: float, duration_s: float) -> tuple[float, str | None]:
    """按控制频率持续下发同一速度，返回 (实际持续秒数, 中断原因)。"""
    dt = 1.0 / max(1.0, ctx.tools_cfg.loop_hz)
    t0 = time.monotonic()
    stopped = None
    try:
        while True:
            if (stopped := _stop_flag(ctx)) is not None:
                break
            if time.monotonic() - t0 >= duration_s:
                break
            await ctx.robot.cmd(v, w)
            await asyncio.sleep(dt)
    finally:
        await ctx.robot.estop()
    return time.monotonic() - t0, stopped


class MotionTools:
    def __init__(self, ctx: ToolContext) -> None:
        self.ctx = ctx
        self.max_v = ctx.robot_cfg.linear_max
        self.max_w = ctx.robot_cfg.angular_max
        self.lim = ctx.tools_cfg.limits
        self.dcfg = ctx.tools_cfg.drive
        self.tcfg = ctx.tools_cfg.turn

    async def car_move(self, linear_mps: float, angular_rps: float, duration_s: float, reason: str) -> ToolResult:
        """开环：按固定速度持续指定时长，适合"往前挪一点看看"。"""
        from ..robot.base import clamp

        ctx = self.ctx
        v, dv = clamp(float(linear_mps), -self.max_v, self.max_v)
        w, dw = clamp(float(angular_rps), -self.max_w, self.max_w)
        d, dd = clamp(float(duration_s), 0.05, self.lim.move_max_duration_s)

        deny = await _gate(ctx, "car_move", {"linear_mps": v, "angular_rps": w, "duration_s": d})
        if deny:
            return ToolResult(False, f"未执行：{deny}", {"denied": True}, reason=deny)

        elapsed, stopped = await _hold(ctx, v, w, d)
        clamped = any(abs(x) > 1e-9 for x in (dv, dw, dd))
        return ToolResult(
            ok=stopped is None,
            summary=(
                f"{'已完成' if stopped is None else '被打断'}：v={v:+.2f} m/s，ω={w:+.2f} rad/s，"
                f"持续时间 {elapsed:.2f}s。"
            ),
            reason=stopped or ("参数被截断" if clamped else "ok"),
            detail={
                "reason_text": reason,
                "applied": {"linear_mps": round(v, 3), "angular_rps": round(w, 3), "duration_s": round(elapsed, 2)},
                "clipped": {"linear": round(dv, 3), "angular": round(dw, 3), "duration": round(dd, 2)},
            },
        )

    async def car_drive(self, distance_m: float, linear_mps: float = 0.12, reason: str = "移动指定距离") -> ToolResult:
        """闭环：沿当前车头方向行驶指定距离（负值=倒车），到位自动停。"""
        from ..robot.base import clamp, project_travel

        ctx, dc = self.ctx, self.dcfg
        dist, dclip = clamp(float(distance_m), -self.lim.drive_max_distance_m, self.lim.drive_max_distance_m)
        speed, _ = clamp(abs(float(linear_mps)), 0.03, self.max_v)
        sign = 1.0 if dist >= 0 else -1.0
        target = abs(dist)

        deny = await _gate(ctx, "car_drive", {"distance_m": dist, "linear_mps": speed})
        if deny:
            return ToolResult(False, f"未执行：{deny}", {"denied": True}, reason=deny)

        snap0 = await ctx.robot.snapshot()
        p0, yaw0 = (snap0.x, snap0.y), snap0.yaw
        dt = 1.0 / max(1.0, ctx.tools_cfg.loop_hz)
        timeout = max(3.0, target / max(speed, 0.03) + 2.0)

        t0 = time.monotonic()
        signed = 0.0   # 沿初始朝向的有符号位移（倒车为负）
        progress = 0.0  # 沿"指令方向"的进度（永远为正，用于判断到没到）
        last_val, last_t = 0.0, t0
        stalled = False
        interrupted: str | None = None
        try:
            while True:
                if (interrupted := _stop_flag(ctx)) is not None:
                    break
                if time.monotonic() - t0 > timeout:
                    interrupted = f"超时（>{timeout:.1f}s）"
                    break
                snap = await ctx.robot.snapshot()
                signed = project_travel(p0, yaw0, (snap.x, snap.y))
                progress = sign * signed
                if progress >= target - dc.tolerance_m:
                    break
                if abs(progress - last_val) > dc.stall_eps_m:
                    last_val, last_t = progress, time.monotonic()
                elif time.monotonic() - last_t > dc.stall_timeout_s:
                    stalled = True
                    interrupted = "车被卡住（位移长时间不变，可能撞墙/受阻）"
                    break
                await ctx.robot.cmd(sign * speed, 0.0)
                await asyncio.sleep(dt)
        finally:
            await ctx.robot.estop()

        arrived = abs(progress - target) <= max(dc.tolerance_m, 0.02)
        return ToolResult(
            ok=interrupted is None and arrived,
            summary=(
                f"目标 {dist:+.2f} m，实际 {signed:+.2f} m，误差 {signed - dist:+.2f} m（{reason}）"
            ),
            reason=interrupted or ("已到位" if arrived else "未到位"),
            detail={
                "target_m": round(dist, 3),
                "traveled_m": round(signed, 3),
                "progress_m": round(progress, 3),
                "error_m": round(signed - dist, 3),
                "tolerance_m": dc.tolerance_m,
                "speed_mps": round(speed, 3),
                "arrived": arrived,
                "stalled": stalled,
                "duration_s": round(time.monotonic() - t0, 2),
                "clipped_m": round(dclip, 3),
            },
        )

    async def car_turn(self, angle_deg: float, angular_rps: float = 0.45, reason: str = "转向") -> ToolResult:
        """闭环：原地旋转指定角度。正=左转（逆时针），负=右转。"""
        from ..robot.base import clamp, yaw_delta

        ctx, tc = self.ctx, self.tcfg
        ang, aclip = clamp(float(angle_deg), -self.lim.turn_max_angle_deg, self.lim.turn_max_angle_deg)
        rate, _ = clamp(abs(float(angular_rps)), 0.10, self.max_w)
        sign = 1.0 if ang >= 0 else -1.0
        target_rad = math.radians(abs(ang))
        tol_rad = math.radians(tc.tolerance_deg)

        deny = await _gate(ctx, "car_turn", {"angle_deg": ang, "angular_rps": rate})
        if deny:
            return ToolResult(False, f"未执行：{deny}", {"denied": True}, reason=deny)

        snap0 = await ctx.robot.snapshot()
        prev_yaw = snap0.yaw
        accum = 0.0
        dt = 1.0 / max(1.0, ctx.tools_cfg.loop_hz)
        timeout = max(3.0, target_rad / rate + 2.0)
        t0 = time.monotonic()
        interrupted: str | None = None
        try:
            while True:
                if (interrupted := _stop_flag(ctx)) is not None:
                    break
                if time.monotonic() - t0 > timeout:
                    interrupted = f"超时（>{timeout:.1f}s）"
                    break
                snap = await ctx.robot.snapshot()
                accum += yaw_delta(prev_yaw, snap.yaw)
                prev_yaw = snap.yaw
                if abs(accum) >= target_rad - tol_rad:
                    break
                await ctx.robot.cmd(0.0, sign * rate)
                await asyncio.sleep(dt)
        finally:
            await ctx.robot.estop()

        got = math.degrees(sign * accum)
        arrived = abs(abs(accum) - target_rad) <= max(tol_rad, math.radians(2.0))
        return ToolResult(
            ok=interrupted is None and arrived,
            summary=f"目标 {ang:+.1f}°，实际 {got:+.1f}°，误差 {got - ang:+.1f}°（{reason}）",
            reason=interrupted or ("已到位" if arrived else "未到位"),
            detail={
                "target_deg": round(ang, 2),
                "achieved_deg": round(got, 2),
                "error_deg": round(got - ang, 2),
                "tolerance_deg": tc.tolerance_deg,
                "rate_rps": round(rate, 3),
                "arrived": arrived,
                "duration_s": round(time.monotonic() - t0, 2),
                "clipped_deg": round(aclip, 2),
            },
        )

    async def car_stop(self, reason: str) -> ToolResult:
        """立即停止并清空当前动作。任何时候都不需要确认。"""
        ctx = self.ctx
        ctx.cancel.set()
        await ctx.robot.estop()
        return ToolResult(True, f"已急停（{reason}）", {"reason_text": reason}, reason="stopped")
