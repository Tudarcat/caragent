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
        # 真车实测：停指令后约 1.5s 还在滑，起始有 0.7~2.6s 死区
        self.coast_s = float(self.dcfg.coast_s)
        self.start_timeout_s = float(self.dcfg.start_timeout_s)
        self.settle_timeout_s = float(self.dcfg.settle_timeout_s)
        self.servo_cycles = int(self.dcfg.servo_cycles)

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

        # 真车实测：底盘起转有 0.7~3.7s 死区，纯开环定时在 3s 内基本走不动。
        # 所以纯直行/纯转向的 car_move 内部直接走闭环，模型怎么叫都靠谱。
        if abs(w) < 1e-6 and abs(v) > 1e-6:
            r = await self._drive(v * d, abs(v), reason)
            r.detail["via"] = "car_move→car_drive(闭环)"
            return r
        if abs(v) < 1e-6 and abs(w) > 1e-6:
            r = await self._turn(math.degrees(w * d), abs(w), reason)
            r.detail["via"] = "car_move→car_turn(闭环)"
            return r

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

    async def car_drive(self, distance_m: float, linear_mps: float = 0.25, reason: str = "移动指定距离") -> ToolResult:
        """闭环：沿当前朝向走指定距离（odom 反馈）。正=前进，负=倒车。"""
        from ..robot.base import clamp

        ctx, tc = self.ctx, self.tcfg
        dist, dclip = clamp(float(distance_m), -self.lim.drive_max_distance_m, self.lim.drive_max_distance_m)
        speed, sclip = clamp(abs(float(linear_mps)), 0.03, self.max_v)
        sign = 1.0 if dist >= 0 else -1.0
        dt = 1.0 / max(1.0, ctx.tools_cfg.loop_hz)

        deny = await _gate(ctx, "car_drive", {"distance_m": dist, "linear_mps": speed})
        if deny:
            return ToolResult(False, f"未执行：{deny}", {"denied": True}, reason=deny)
        return await self._drive(dist, speed, reason, dclip, sclip)

    async def _drive(self, dist: float, speed: float, reason: str,
                     dclip: float = 0.0, sclip: float = 0.0) -> ToolResult:
        """已过闸门后的执行体。car_move 委托时直接调它，避免二次确认。"""
        ctx = self.ctx
        sign = 1.0 if dist >= 0 else -1.0
        dt = 1.0 / max(1.0, ctx.tools_cfg.loop_hz)

        s0 = await ctx.robot.snapshot()
        h0 = s0.yaw
        front = s0.front_m
        # 只拦"现在就顶在障碍前"的情况；能走多远由行驶中的守卫决定
        if sign > 0 and front < self.dcfg.stop_front_m:
            return ToolResult(
                False,
                f"未执行：前方净空 {front:.2f} m 已低于安全线 {self.dcfg.stop_front_m:.2f} m",
                {"ok": False, "front_m": front},
                reason=f"正前方太近（{front:.2f} m）",
            )

        def measure(s):
            dx, dy = s.x - s0.x, s.y - s0.y
            return sign * (math.cos(h0) * dx + math.sin(h0) * dy)

        # 前方净空紧张时把速度再压一档
        if sign > 0 and front < self.dcfg.slow_front_m:
            speed = min(speed, self.dcfg.slow_speed_mps)

        def guard(s):
            if sign > 0 and s.front_m < self.dcfg.stop_front_m:
                return f"前方净空 {s.front_m:.2f} m 触到安全线 {self.dcfg.stop_front_m:.2f} m，已停"
            return None

        r = await self._servo(
            ctx,
            measure=measure,
            delta=lambda a, b: b - a,
            command=lambda v: ctx.robot.cmd(sign * v, 0.0),
            target=abs(dist),
            rate_max=speed,
            tol=self.dcfg.tolerance_m,
            dt=dt,
            guard=guard,
        )
        got = r["total"]
        arrived = abs(got - abs(dist)) <= self.dcfg.tolerance_m
        note = r["interrupt"] or ("已到位" if arrived else "未到位")
        return ToolResult(
            ok=r["interrupt"] is None and arrived,
            summary=f"目标 {dist:+.2f} m，实际 {sign*got:+.2f} m，误差 {sign*got - dist:+.2f} m（{reason}）",
            reason=note,
            detail={
                "target_m": round(dist, 3),
                "achieved_m": round(sign * got, 3),
                # traveled_m 是带符号位移（倒车为负）；progress_m 是沿指令方向的进度
                "traveled_m": round(sign * got, 3),
                "progress_m": round(got, 3),
                "error_m": round(sign * got - dist, 3),
                "tolerance_m": self.dcfg.tolerance_m,
                "linear_mps": round(speed, 3),
                "arrived": arrived,
                "cycles": r["cycles"],
                "onset_s": r["onset_s"],
                "duration_s": r["duration_s"],
                "front_before_m": round(front, 2),
                "clipped_m": round(dclip, 3),
                "clipped_speed": round(sclip, 3),
            },
        )

    async def _servo(self, ctx, measure, delta, command, target, rate_max, tol, dt, guard=None) -> dict:
        """通用闭环伺服：等起转 -> 提前刹车 -> 等停稳 -> 量误差 -> 补偿。

        真车实测特性：下发到起转有 0.7~2.6s 死区，停指令后滑行约 1.5s。
        所以不能"发命令等固定时间"，必须按滑行量提前刹车，并在停稳后重新测量。
        """
        total = 0.0            # 累计变化量（含滑行）
        _s0 = await ctx.robot.snapshot()
        prev = measure(_s0)
        cycles = 0
        t_begin = time.monotonic()
        interrupt: str | None = None
        onset: float | None = None

        while cycles < self.servo_cycles:
            remaining = target - total
            if abs(remaining) <= tol:
                break
            cycles += 1
            sign = 1.0 if remaining > 0 else -1.0
            # 目标速率：按"滑行时间内正好走完剩余一半"来定，越小越稳
            want = abs(remaining) / max(0.2, 2.0 * self.coast_s)
            rate = min(rate_max, max(0.10, want))
            # 预计刹车后还会滑行这么多；但最多只占剩余量的 45%，
            # 否则小目标会被"一步都不发就判刹车"卡住
            brake = min(rate * self.coast_s, 0.45 * abs(remaining))

            started = False
            t_cmd = time.monotonic()
            while True:
                if (interrupt := _stop_flag(ctx)) is not None:
                    break
                s = await ctx.robot.snapshot()
                total += delta(prev, measure(s))
                # 行驶中持续检查安全线（比"出发前要求整段空间"宽松得多，
                # 但碰到线一定停：能走多远走多远）
                if guard is not None and (why := guard(s)):
                    interrupt = why
                    break
                prev = measure(s)
                el = time.monotonic() - t_cmd
                # 用线速度/角速度的合成判断"动没动"，对旋转和直行都成立
                cur_rate = math.hypot(float(getattr(s, "v", 0.0)), float(getattr(s, "w", 0.0)))
                if not started and cur_rate > 0.02:
                    started = True
                    if onset is None:
                        onset = el
                if target - total <= brake:
                    # 剩余量 ≤ 预计滑行量，该松手了
                    break
                if not started and el > self.start_timeout_s:
                    interrupt = f"起始死区超过 {self.start_timeout_s:.1f}s，底盘没响应"
                    break
                if el > 20.0:
                    interrupt = "单段超时（>20s）"
                    break
                await command(sign * rate)
                await asyncio.sleep(dt)
            if interrupt:
                break
            await ctx.robot.estop()
            # 等停稳，再量最终位置
            t_settle = time.monotonic()
            while time.monotonic() - t_settle < self.settle_timeout_s:
                s = await ctx.robot.snapshot()
                total += delta(prev, measure(s))
                prev = measure(s)
                moving = abs(getattr(s, "w", 0.0)) > 0.02 or abs(getattr(s, "v", 0.0)) > 0.01
                if not moving and time.monotonic() - t_settle > 0.35:
                    break
                await asyncio.sleep(dt)

        await ctx.robot.estop()
        return {
            "total": total,
            "error": target - total,
            "cycles": cycles,
            "onset_s": round(onset, 2) if onset is not None else None,
            "duration_s": round(time.monotonic() - t_begin, 2),
            "interrupt": interrupt,
        }

    async def car_turn(self, angle_deg: float, angular_rps: float = 0.70, reason: str = "转向") -> ToolResult:
        """闭环：原地旋转指定角度。正=左转（逆时针），负=右转。"""
        from ..robot.base import clamp, yaw_delta

        ctx, tc = self.ctx, self.tcfg
        ang, aclip = clamp(float(angle_deg), -self.lim.turn_max_angle_deg, self.lim.turn_max_angle_deg)
        rate, _ = clamp(abs(float(angular_rps)), 0.10, self.max_w)
        sign = 1.0 if ang >= 0 else -1.0
        tol_rad = math.radians(tc.tolerance_deg)
        dt = 1.0 / max(1.0, ctx.tools_cfg.loop_hz)

        deny = await _gate(ctx, "car_turn", {"angle_deg": ang, "angular_rps": rate})
        if deny:
            return ToolResult(False, f"未执行：{deny}", {"denied": True}, reason=deny)
        return await self._turn(ang, rate, reason, aclip)

    async def _turn(self, ang: float, rate: float, reason: str, aclip: float = 0.0) -> ToolResult:
        """已过闸门后的执行体（car_move 委托用）。"""
        from ..robot.base import yaw_delta

        ctx = self.ctx
        tc = self.tcfg
        sign = 1.0 if ang >= 0 else -1.0
        tol_rad = math.radians(tc.tolerance_deg)
        dt = 1.0 / max(1.0, ctx.tools_cfg.loop_hz)

        s0 = await ctx.robot.snapshot()
        r = await self._servo(
            ctx,
            measure=lambda s: sign * s.yaw,
            delta=lambda a, b: yaw_delta(a, b),
            command=lambda w: ctx.robot.cmd(0.0, sign * w),
            target=math.radians(abs(ang)),
            rate_max=rate,
            tol=tol_rad,
            dt=dt,
        )
        got = math.degrees(r["total"])
        arrived = abs(got - abs(ang)) <= tc.tolerance_deg
        note = r["interrupt"] or ("已到位" if arrived else "未到位")
        speed = math.dist((s0.x, s0.y), ((await ctx.robot.snapshot()).x, (await ctx.robot.snapshot()).y))
        return ToolResult(
            ok=r["interrupt"] is None and arrived,
            summary=f"目标 {ang:+.1f}°，实际 {sign*got:+.1f}°，误差 {sign*got - ang:+.1f}°（{reason}）",
            reason=note,
            detail={
                "target_deg": round(ang, 2),
                "achieved_deg": round(sign * got, 2),
                "error_deg": round(sign * got - ang, 2),
                "tolerance_deg": tc.tolerance_deg,
                "rate_rps": round(rate, 3),
                "arrived": arrived,
                "cycles": r["cycles"],
                "onset_s": r["onset_s"],
                "duration_s": r["duration_s"],
                "pose_drift_m": round(speed, 3),
                "clipped_deg": round(aclip, 2),
            },
        )

    async def car_stop(self, reason: str) -> ToolResult:
        """立即停止并清空当前动作。任何时候都不需要确认。"""
        ctx = self.ctx
        ctx.cancel.set()
        await ctx.robot.estop()
        return ToolResult(True, f"已急停（{reason}）", {"reason_text": reason}, reason="stopped")
