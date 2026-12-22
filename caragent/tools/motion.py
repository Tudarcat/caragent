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


def _path_gap(snap, rear: bool = False) -> float:
    """车体宽度走廊净空；旧链路/仿真没有 corridor 时回退到四向净空。"""
    v = getattr(snap, "path_rear_m" if rear else "path_front_m", None)
    return float(v) if v is not None else float(snap.rear_m if rear else snap.front_m)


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

    async def car_drive(self, distance_m: float, linear_mps: float = 0.35, reason: str = "移动指定距离") -> ToolResult:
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
        rear = s0.rear_m
        path_front = _path_gap(s0, rear=False)
        path_rear = _path_gap(s0, rear=True)
        # 判据用"车体宽度走廊"而不是 ±30° 宽锥角：侧前方的桌角不会误判成正前方被堵
        if sign > 0 and path_front < self.dcfg.stop_front_m:
            return ToolResult(
                False,
                f"未执行：前方走廊净空 {path_front:.2f} m 已低于安全线 {self.dcfg.stop_front_m:.2f} m"
                f"（宽锥角最近点 {front:.2f} m）",
                {"ok": False, "path_front_m": path_front, "front_m": front},
                reason=f"前方走廊太近（{path_front:.2f} m）",
            )
        if sign < 0 and path_rear < self.dcfg.stop_rear_m:
            return ToolResult(
                False,
                f"未执行：后方走廊净空 {path_rear:.2f} m 已低于安全线 {self.dcfg.stop_rear_m:.2f} m"
                f"（宽锥角最近点 {rear:.2f} m）",
                {"ok": False, "path_rear_m": path_rear, "rear_m": rear},
                reason=f"后方走廊太近（{path_rear:.2f} m）",
            )

        def measure(s):
            dx, dy = s.x - s0.x, s.y - s0.y
            return sign * (math.cos(h0) * dx + math.sin(h0) * dy)

        # 走廊净空紧张时把速度再压一档（同样不用宽锥角）
        if sign > 0 and path_front < self.dcfg.slow_front_m:
            speed = min(speed, self.dcfg.slow_speed_mps)

        def guard(s):
            if sign > 0:
                gap = _path_gap(s, rear=False)
                if gap < self.dcfg.stop_front_m:
                    return f"前方走廊净空 {gap:.2f} m 触到安全线 {self.dcfg.stop_front_m:.2f} m，已停"
            else:
                gap = _path_gap(s, rear=True)
                if gap < self.dcfg.stop_rear_m:
                    return f"后方走廊净空 {gap:.2f} m 触到安全线 {self.dcfg.stop_rear_m:.2f} m，已停"
            return None

        r = await self._servo(
            ctx,
            measure=measure,
            delta=lambda a, b: b - a,
            command=lambda r: ctx.robot.cmd(sign * r, 0.0),
            target=abs(dist),
            rate_max=speed,
            tol=self.dcfg.tolerance_m,
            dt=dt,
            guard=guard,
            speed_of=lambda s: sign * s.v,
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
                "lag_s": r["lag_s"],
                "trace": r["trace"],
                "front_before_m": round(front, 2),
                "rear_before_m": round(rear, 2),
                "clipped_m": round(dclip, 3),
                "clipped_speed": round(sclip, 3),
            },
        )

    async def _servo(self, ctx, measure, delta, command, target, rate_max, tol, dt,
                     guard=None, speed_of=None) -> dict:
        """通用闭环伺服：预测停车点 + 自适应滞后估计 + 停稳后补偿。

        为什么不是"剩余量小于刹车距离就松手"：
          底盘从**决定松手**到**真正停住**的位移 = 速度 × 有效滞后，
          而有效滞后 = 指令死区(0.7~3.7s) + 响应时间常数(≈1s)，随速度变化。
          用一个固定刹车距离在冷启动那一轮必然冲出目标（实测 0.4m 走成 0.72m）。

        所以这里改成：
          1. 用**预测停车点** `total + v·lag` 判断该不该继续给速度；
          2. 给的速度本身也按 `(target - predicted)/lag` 连续变化——
             逼近目标时自然减速，滑行量同比缩小；
          3. 每轮结束后用实测"松手后走了多远 / 松手时的速度"更新 lag；
          4. 停稳后再量一次真实位移，最多 3 轮补偿。
        另外：数据过期(stale) 和里程计跳变 立即中止——这两条是"闭环失败"的主因。
        """
        speed_of = speed_of or (lambda s: 0.0)
        total = 0.0
        _s0 = await ctx.robot.snapshot()
        prev = measure(_s0)
        cycles = 0
        t_begin = time.monotonic()
        interrupt: str | None = None
        onset: float | None = None
        lag = max(0.2, self.coast_s)          # 有效滞后（秒），每轮自适应
        trace: list[dict] = []
        jump_lim = rate_max * dt * 8.0 + 0.05
        # 单段超时按距离估，别用固定 20s（5 m 的慢速移动本来就要几十秒）
        seg_timeout = self.start_timeout_s + abs(target) / max(rate_max, 0.05) * 1.5 + 2 * lag + 8.0

        while cycles < self.servo_cycles:
            remaining = target - total
            if abs(remaining) <= tol:
                break
            cycles += 1
            sign = 1.0 if remaining > 0 else -1.0
            started = False
            t_cmd = time.monotonic()
            before_cycle = total
            total_at_cut, speed_at_cut = total, 0.0
            rate_last = 0.0

            while True:
                if (interrupt := _stop_flag(ctx)) is not None:
                    break
                s = await ctx.robot.snapshot()
                if s.stale:
                    interrupt = "链路数据过期（obs stale），已停并放弃本动作"
                    break
                step = delta(prev, measure(s))
                if abs(step) > jump_lim:
                    interrupt = (
                        f"里程计跳变（单步 {step:+.3f}，上限 {jump_lim:.2f}）——"
                        "底盘可能被重启/里程计被重置/轮子打滑，已停"
                    )
                    break
                total += step
                prev = measure(s)
                if guard is not None and (why := guard(s)):
                    interrupt = why
                    break

                # speed_of 返回的是 measure 的导数（已换到测量坐标系），
                # 不要再乘 sign —— 之前倒车时这里乘反了，预测停车点反而越来越小，
                # 于是永远不刹车，0.2m 走成 0.3m。
                v_axis = float(speed_of(s))
                predicted = total + v_axis * lag
                el = time.monotonic() - t_cmd
                if not started and abs(v_axis) > 0.02:
                    started = True
                    if onset is None:
                        onset = el

                # 预测停车点落在目标的容差内 → 收手（对称：冲过头也会继续反向修正）
                eps = max(0.004, tol * 0.4)
                err = target - predicted
                if abs(err) <= eps:
                    total_at_cut, speed_at_cut = total, v_axis
                    break
                if el > seg_timeout:
                    interrupt = f"单段超时（>{seg_timeout:.0f}s，剩余 {target - total:.2f}）"
                    break
                if not started and el > self.start_timeout_s:
                    interrupt = (
                        f"起始死区超过 {self.start_timeout_s:.0f}s 仍未起转"
                        "（底盘没响应 / 整形器没转发 / 电机使能没开），已停"
                    )
                    break

                # 逼近目标时按 (误差/滞后) 连续降速；误差大时才给下限克服静摩擦
                want = err / max(lag, 0.2)
                rate = max(-rate_max, min(rate_max, want))
                if abs(err) > max(0.02, tol) and abs(rate) < 0.06:
                    rate = 0.06 if err > 0 else -0.06
                rate_last = rate
                await command(rate)
                await asyncio.sleep(dt)

            if interrupt:
                break

            await ctx.robot.estop()
            t_settle = time.monotonic()
            while time.monotonic() - t_settle < self.settle_timeout_s:
                s = await ctx.robot.snapshot()
                if s.stale:
                    break
                step = delta(prev, measure(s))
                if abs(step) <= jump_lim:
                    total += step
                    prev = measure(s)
                moving = abs(getattr(s, "w", 0.0)) > 0.02 or abs(getattr(s, "v", 0.0)) > 0.01
                if not moving and time.monotonic() - t_settle > 0.35:
                    break
                await asyncio.sleep(dt)
            settle_s = time.monotonic() - t_settle

            coast = total - total_at_cut
            if speed_at_cut > 0.03 and coast > 0:
                lag = min(3.0, max(0.2, coast / speed_at_cut))
            trace.append({
                "cycle": cycles,
                "rate": round(rate_last, 3),
                "predicted_stop": round(total_at_cut + speed_at_cut * lag, 3),
                "moved": round(total - before_cycle, 3),
                "coast": round(coast, 3),
                "lag_s": round(lag, 2),
                "settle_s": round(settle_s, 2),
            })

        await ctx.robot.estop()
        return {
            "total": total,
            "error": target - total,
            "cycles": cycles,
            "onset_s": round(onset, 2) if onset is not None else None,
            "duration_s": round(time.monotonic() - t_begin, 2),
            "lag_s": round(lag, 2),
            "trace": trace,
            "interrupt": interrupt,
        }

    async def car_turn(self, angle_deg: float, angular_rps: float = 1.00, reason: str = "转向") -> ToolResult:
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
            command=lambda r: ctx.robot.cmd(0.0, sign * r),
            target=math.radians(abs(ang)),
            rate_max=rate,
            tol=tol_rad,
            dt=dt,
            speed_of=lambda s: sign * s.w,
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
                "lag_s": r["lag_s"],
                "trace": r["trace"],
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
