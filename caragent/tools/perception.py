"""感知类工具：car_state（数值，最省 token）/ car_look（画面）。

一张图最多 1024 tokens，而 car_state 只要几十个。所以把"看"和"读"分开：
模型需要精确定位时用 car_state，需要理解场景时用 car_look。
"""

from __future__ import annotations

import math

from .content import ToolResult
from .context import ToolContext

DEG = 180.0 / math.pi


class PerceptionTools:
    def __init__(self, ctx: ToolContext) -> None:
        self.ctx = ctx

    async def car_state(self) -> ToolResult:
        """读取车况：位置、朝向、速度、正前/左/右净空。不含图像。"""
        snap = await self.ctx.robot.snapshot()
        if snap.stale:
            return ToolResult(
                False,
                "读不到车况：链路数据过期或小车未连接（先别动，检查连接）。",
                {"stale": True, **snap.extra},
                reason="stale",
            )
        d = snap.describe()
        front = snap.front_m
        rear = snap.rear_m
        dcfg = self.ctx.tools_cfg.drive
        if math.isfinite(front):
            front_txt = f"{front:.2f} m"
            if front < dcfg.stop_front_m:
                d["warning"] = f"正前方 <{dcfg.stop_front_m:g}m，不要前进，考虑转向或倒车"
            elif front < dcfg.slow_front_m:
                d["warning"] = f"正前方 <{dcfg.slow_front_m:g}m，若前进请用 ≤{dcfg.slow_speed_mps:g} m/s"
        else:
            front_txt = "未知"
        if math.isfinite(rear) and rear < dcfg.stop_rear_m:
            prev = d.get("warning")
            d["warning"] = (prev + "；" if prev else "") + f"正后方 <{dcfg.stop_rear_m:g}m，不要倒车"
        rear_txt = f"{rear:.2f} m" if math.isfinite(rear) else "未知"
        left_txt = f"{snap.left_m:.2f} m" if math.isfinite(snap.left_m) else "未知"
        right_txt = f"{snap.right_m:.2f} m" if math.isfinite(snap.right_m) else "未知"
        d["age_s"] = (snap.extra or {}).get("age_s")
        summary = (
            f"位置({snap.x:+.2f},{snap.y:+.2f})m 朝向{snap.yaw * DEG:+.0f}° "
            f"线速度{snap.v:+.2f}m/s 角速度{snap.w:+.2f}rad/s "
            f"净空 前{front_txt} 后{rear_txt} 左{left_txt} 右{right_txt}"
        )
        return ToolResult(True, summary, d, reason="ok")

    async def car_look(self, what: str = "both", reason: str = "") -> ToolResult:
        """看一眼画面（front=相机 / lidar=雷达俯视图 / both=两张，默认 both）。"""
        snap = await self.ctx.robot.snapshot()
        if snap.stale:
            return ToolResult(
                False,
                "取不到画面：链路数据过期或小车未连接。",
                {"stale": True, **snap.extra},
                reason="stale",
            )

        want = (what or "front").lower().strip()
        images: list[bytes] = []
        tags: list[str] = []
        cam = (snap.extra or {}).get("camera") or {}
        if want in ("front", "both", "camera", "rgb") and snap.image_jpeg:
            images.append(snap.image_jpeg)
            fov = cam.get("fov_x_deg")
            if cam.get("undistorted"):
                tags.append(
                    f"相机前视（已去畸变，水平视场 {fov:.0f}°，垂直 {cam.get('fov_y_deg'):.0f}°）"
                    if fov else "相机前视（已去畸变）"
                )
            else:
                tags.append("相机前视")
            self.ctx.last_image_jpeg = snap.image_jpeg
        if want in ("lidar", "both", "scan") and snap.lidar_jpeg:
            images.append(snap.lidar_jpeg)
            tags.append("雷达俯视图（车在中心、上=前、左=左；左下角标了 F/L/R/B 四向米数）")

        if not images:
            return ToolResult(
                False,
                f"没有拿到 {what} 画面（链路数据过期或相机驱动未运行）。",
                {"requested": what, "stale": snap.stale, "age_s": (snap.extra or {}).get("age_s")},
                reason="no_image",
            )
        missing = []
        if want in ("front", "both", "camera", "rgb") and not snap.image_jpeg:
            missing.append("相机")
        if want in ("lidar", "both", "scan") and not snap.lidar_jpeg:
            missing.append("雷达")

        def _m(x: float) -> str:
            return f"{x:.2f} m" if math.isfinite(x) else "未知"

        clr_txt = (
            f"净空 前{_m(snap.front_m)} 后{_m(snap.rear_m)} "
            f"左{_m(snap.left_m)} 右{_m(snap.right_m)}"
        )
        detail = {
            "attached": tags,
            "pose_m": snap.describe().get("pose_m"),
            "clearance_m": {
                "front": round(snap.front_m, 2) if math.isfinite(snap.front_m) else None,
                "rear": round(snap.rear_m, 2) if math.isfinite(snap.rear_m) else None,
                "left": round(snap.left_m, 2) if math.isfinite(snap.left_m) else None,
                "right": round(snap.right_m, 2) if math.isfinite(snap.right_m) else None,
            },
            "camera": cam,
            "age_s": (snap.extra or {}).get("age_s"),
            "reason": reason,
        }
        note = f"（{'/'.join(missing)}画面暂不可用）" if missing else ""
        return ToolResult(
            True,
            f"已附上 {'、'.join(tags)}（{len(images)} 张）。{clr_txt}。{note}",
            detail,
            reason="ok",
            images=images,
        )
