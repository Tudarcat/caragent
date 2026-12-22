"""感知类工具：car_state（数值，最省 token）/ car_look（画面）。

一张图最多 1024 tokens，而 car_state 只要几十个。所以把"看"和"读"分开：
模型需要精确定位时用 car_state，需要理解场景时用 car_look。
"""

from __future__ import annotations

import math

from ..robot.fusion import lookup_transform, render_fusion
from .content import ToolResult
from .context import ToolContext

DEG = 180.0 / math.pi


def _fmt_gap(v: float | None) -> str:
    if v is None:
        return "—"
    if not math.isfinite(v):
        return "无回波"
    return f"{v:.2f} m"


def _bearing(a: float | None) -> str:
    return "" if a is None else f"@{a:+.0f}°"


def _clearance_text(snap) -> str:
    """把四向净空（带方位）+ 走廊净空 + 12 扇区压成一两行给模型。"""
    parts = [
        f"净空 前{_fmt_gap(snap.front_m)}{_bearing(snap.front_at_deg)}",
        f"后{_fmt_gap(snap.rear_m)}{_bearing(snap.rear_at_deg)}",
        f"左{_fmt_gap(snap.left_m)}{_bearing(snap.left_at_deg)}",
        f"右{_fmt_gap(snap.right_m)}{_bearing(snap.right_at_deg)}",
    ]
    if snap.path_front_m is not None or snap.path_rear_m is not None:
        pf = snap.path_front_m if snap.path_front_m is not None else math.inf
        pr = snap.path_rear_m if snap.path_rear_m is not None else math.inf
        parts.append(
            f"走廊(半宽{snap.path_half_width_m:.2f}m) 前{_fmt_gap(pf)} 后{_fmt_gap(pr)}"
        )
    if snap.sectors:
        secs = " ".join(
            f"{int(sec.get('deg', 0)):+d}°:{_fmt_gap(sec.get('m'))}"
            for sec in snap.sectors
        )
        parts.append(f"扇区(30°,0°=前,左正) {secs}")
    return "；".join(parts)


def _path_gap(snap, rear: bool = False) -> float:
    v = getattr(snap, "path_rear_m" if rear else "path_front_m", None)
    return float(v) if v is not None else float(snap.rear_m if rear else snap.front_m)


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
        dcfg = self.ctx.tools_cfg.drive
        path_front = _path_gap(snap, rear=False)
        path_rear = _path_gap(snap, rear=True)
        # 安全提示看走廊净空（±30° 宽锥角可能是侧前方桌角，会误报）
        if path_front < dcfg.stop_front_m:
            d["warning"] = (
                f"前向走廊净空 <{dcfg.stop_front_m:g}m，不要前进，考虑转向或倒车"
                f"（宽锥角 front={_fmt_gap(snap.front_m)}{_bearing(snap.front_at_deg)}）"
            )
        elif path_front < dcfg.slow_front_m:
            d["warning"] = f"前向走廊净空 <{dcfg.slow_front_m:g}m，若前进请用 ≤{dcfg.slow_speed_mps:g} m/s"
        if path_rear < dcfg.stop_rear_m:
            prev = d.get("warning")
            d["warning"] = (prev + "；" if prev else "") + f"后向走廊净空 <{dcfg.stop_rear_m:g}m，不要倒车"
        d["age_s"] = (snap.extra or {}).get("age_s")
        summary = (
            f"位置({snap.x:+.2f},{snap.y:+.2f})m 朝向{snap.yaw * DEG:+.0f}° "
            f"线速度{snap.v:+.2f}m/s 角速度{snap.w:+.2f}rad/s "
            f"{_clearance_text(snap)}"
        )
        return ToolResult(True, summary, d, reason="ok")

    def _fused_image(self, snap):
        """相机+雷达融合图（相机图 + 激光点 + 车体宽度地面线）。不可用时返回 None。"""
        if not snap.image_jpeg or not snap.scan or snap.camera_calib is None or not snap.tf_static:
            return None
        try:
            T_l = lookup_transform(snap.tf_static, "base_footprint", "laser")
            cam_frame = getattr(snap.camera_calib, "frame_id", "") or "camera"
            try:
                T_c = lookup_transform(snap.tf_static, "base_footprint", cam_frame)
            except LookupError:
                T_c = lookup_transform(snap.tf_static, "base_footprint", "camera_link")
            half = float(getattr(self.ctx.robot_cfg, "body_width_m", 0.35)) / 2.0
            return render_fusion(
                snap.image_jpeg,
                snap.scan,
                snap.camera_calib,
                T_l,
                T_c,
                input_undistorted=True,
                max_range=float(getattr(self.ctx.vision_cfg, "lidar_range_m", 6.0)),
                body_half_width_m=half,
            )
        except Exception:  # noqa: BLE001
            return None

    async def car_look(self, what: str = "both", reason: str = "") -> ToolResult:
        """看一眼画面（front=相机 / lidar=雷达俯视图 / both=相机+雷达+融合图，默认 both）。"""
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
        fused_stats = None
        if want == "both":
            fused = self._fused_image(snap)
            if fused is not None:
                fused_jpeg, fused_stats = fused
                images.append(fused_jpeg)
                tags.append("相机-雷达融合图（激光点按距离着色；绿色两条线=车体宽度在地面的边界）")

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
        if want == "both" and fused_stats is None:
            missing.append("融合图")

        clr_txt = _clearance_text(snap)
        desc = snap.describe()
        detail = {
            "attached": tags,
            "pose_m": desc.get("pose_m"),
            "clearance_m": {
                "front": round(snap.front_m, 2) if math.isfinite(snap.front_m) else None,
                "rear": round(snap.rear_m, 2) if math.isfinite(snap.rear_m) else None,
                "left": round(snap.left_m, 2) if math.isfinite(snap.left_m) else None,
                "right": round(snap.right_m, 2) if math.isfinite(snap.right_m) else None,
            },
            "clearance_at_deg": desc.get("clearance_at_deg"),
            "path": desc.get("path"),
            "sectors": snap.sectors,
            "camera": cam,
            "fusion": fused_stats,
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
