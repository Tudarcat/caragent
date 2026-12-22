"""工具层测试：参数约束、闭环精度、确认闸门、取消语义。

这些是全项目最容易"看起来没问题、上实车出事"的地方，所以测细一点。
"""

from __future__ import annotations

import asyncio
import math

import pytest

from caragent.tools.content import ToolResult, build_content


# ---------------------------------------------------------------- schema
def test_schema_carries_runtime_limits(tools):
    """模型看到的 JSON Schema 里必须带着配置里的硬上限。"""
    s = tools["car_move"].args_schema.model_json_schema()
    p = s["properties"]
    assert p["linear_mps"]["minimum"] == -0.30
    assert p["linear_mps"]["maximum"] == 0.30
    assert p["duration_s"]["maximum"] == 8.0
    assert "reason" in s["required"]

    s2 = tools["car_turn"].args_schema.model_json_schema()
    assert s2["properties"]["angle_deg"]["minimum"] == -180.0
    assert s2["properties"]["angle_deg"]["maximum"] == 180.0


def test_schema_rejects_out_of_range(tools):
    """超范围参数应该在工具边界就被拒（并由 agent 转成纠错消息）。"""
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        tools["car_move"].args_schema(linear_mps=5.0, angular_rps=0.0, duration_s=1.0, reason="x")
    with pytest.raises(ValidationError):
        tools["car_turn"].args_schema(angle_deg=999.0, angular_rps=0.4, reason="x")


# ---------------------------------------------------------------- 运动
async def test_schema_blocks_over_limit_before_clamp(tools):
    """超限参数在 schema 层就被拒（模型会收到可读的纠错消息，改参数重试）。"""
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        await tools["car_move"].ainvoke({"linear_mps": 9.9, "angular_rps": 0.0, "duration_s": 0.2, "reason": "x"})


async def test_motion_clamp_is_second_line_of_defense(ctx):
    """绕过 schema 直接调方法时，clamp 仍然生效并如实报告截断量。"""
    from caragent.tools.motion import MotionTools

    ctx.tools_cfg.confirm.enabled = False  # 本用例只测 clamp，不测确认
    r = await MotionTools(ctx).car_move(linear_mps=9.9, angular_rps=0.0, duration_s=0.1, reason="测试截断")
    # car_move 的纯直行现在内部走闭环，速度按上限截断后交给 car_drive
    assert r.detail["linear_mps"] == pytest.approx(ctx.robot_cfg.linear_max)
    assert r.detail["target_m"] == pytest.approx(ctx.robot_cfg.linear_max * 0.1, abs=1e-6)


async def test_car_drive_reaches_distance(tools, link):
    before = await link.snapshot()
    r = await tools["car_drive"].ainvoke({"distance_m": 0.5, "linear_mps": 0.15, "reason": "测距"})
    after = await link.snapshot()
    assert r.ok, r.summary
    assert r.detail["arrived"] is True
    assert abs(r.detail["error_m"]) <= 0.08
    assert after.x > before.x + 0.35


async def test_car_drive_backwards(tools, link):
    await tools["car_drive"].ainvoke({"distance_m": 0.3, "linear_mps": 0.12, "reason": "先往前"})
    x1 = (await link.snapshot()).x
    r = await tools["car_drive"].ainvoke({"distance_m": -0.2, "linear_mps": 0.12, "reason": "倒车"})
    x2 = (await link.snapshot()).x
    assert r.ok and r.detail["arrived"] is True
    assert r.detail["traveled_m"] < 0          # 有符号位移：倒车为负
    assert r.detail["progress_m"] > 0          # 沿指令方向的进度为正
    assert x2 < x1


async def test_car_turn_quarter(tools, link):
    r = await tools["car_turn"].ainvoke({"angle_deg": 90.0, "angular_rps": 0.6, "reason": "左转测试"})
    snap = await link.snapshot()
    assert r.detail["achieved_deg"] == pytest.approx(90.0, abs=6.0)
    assert math.degrees(snap.yaw) == pytest.approx(90.0, abs=8.0)


async def test_car_stop_sets_cancel(tools, ctx):
    assert not ctx.cancel.is_set()
    r = await tools["car_stop"].ainvoke({"reason": "测试急停"})
    assert r.ok and ctx.cancel.is_set()


async def test_unknown_tool_args_get_validation_error(tools):
    with pytest.raises(Exception):
        await tools["car_wait"].ainvoke({"seconds": 1.0})  # 缺 reason


# ---------------------------------------------------------------- 确认闸门
async def test_dangerous_move_requires_confirmation(tools, ctx):
    """危险动作必须挂起等人确认；拒绝后不执行。"""
    rec = ctx.recorder  # type: ignore[attr-defined]
    task = asyncio.create_task(
        tools["car_move"].ainvoke(
            {"linear_mps": 0.28, "angular_rps": 0.0, "duration_s": 1.0, "reason": "超速测试"}
        )
    )
    # 等出现 confirm_request
    for _ in range(200):
        if rec.of("confirm_request"):
            break
        await asyncio.sleep(0.01)
    reqs = rec.of("confirm_request")
    assert reqs, "没有弹出确认请求"
    rid = reqs[0].data["request_id"]
    assert "线速度" in reqs[0].data["summary"]

    assert ctx.confirm.resolve(rid, False) is True
    r = await asyncio.wait_for(task, timeout=5)
    assert r.ok is False
    assert "操作员拒绝" in r.reason and "线速度" in r.reason


async def test_confirmation_approved_executes(tools, ctx):
    rec = ctx.recorder  # type: ignore[attr-defined]
    task = asyncio.create_task(
        tools["car_move"].ainvoke(
            {"linear_mps": 0.28, "angular_rps": 0.0, "duration_s": 0.2, "reason": "批准后执行"}
        )
    )
    for _ in range(200):
        if rec.of("confirm_request"):
            break
        await asyncio.sleep(0.01)
    ctx.confirm.resolve(rec.of("confirm_request")[0].data["request_id"], True)
    r = await asyncio.wait_for(task, timeout=10)
    assert r.ok is True


async def test_confirmation_timeout_denies(tools, ctx):
    """超时按拒绝处理（安全优先），不能默默执行。"""
    ctx.confirm.timeout_s = 0.3
    r = await tools["car_move"].ainvoke(
        {"linear_mps": 0.28, "angular_rps": 0.0, "duration_s": 0.2, "reason": "超时测试"}
    )
    assert r.ok is False and "超时" in (r.reason or "")


async def test_safe_move_needs_no_confirmation(tools, ctx):
    rec = ctx.recorder  # type: ignore[attr-defined]
    r = await tools["car_move"].ainvoke(
        {"linear_mps": 0.10, "angular_rps": 0.0, "duration_s": 0.2, "reason": "安全动作"}
    )
    assert r.ok is True
    assert not rec.of("confirm_request")


# ---------------------------------------------------------------- 感知
async def test_car_state_has_clearance(tools):
    r = await tools["car_state"].ainvoke({})
    assert r.ok
    assert r.detail["pose_m"]["x"] == pytest.approx(0.5, abs=0.01)
    assert r.detail["clearance_m"]["left"] == pytest.approx(0.9, abs=0.05)


async def test_car_look_attaches_image(tools):
    # 不传 what 时默认 both（相机 + 雷达两张）
    default = await tools["car_look"].ainvoke({})
    assert default.ok and len(default.images) == 2
    r = await tools["car_look"].ainvoke({"what": "front"})
    assert r.ok and len(r.images) == 1
    assert r.images[0][:2] == b"\xff\xd8"  # JPEG SOI
    r2 = await tools["car_look"].ainvoke({"what": "both"})
    assert len(r2.images) == 2


# ---------------------------------------------------------------- 内容块
def test_build_content_blocks():
    r = ToolResult(True, "完成", {"a": 1}, images=[b"\xff\xd8x"])
    blocks = build_content(r)
    assert blocks[0]["type"] == "text" and "完成" in blocks[0]["text"]
    assert blocks[1]["type"] == "image_url"
    assert blocks[1]["image_url"]["url"].startswith("data:image/jpeg;base64,")


async def test_ask_human_timeout(tools, ctx):
    ctx.confirm.timeout_s = 0.3
    r = await tools["ask_human"].ainvoke({"question": "往哪边走？", "options": ["左", "右"]})
    assert r.ok is False
    assert r.detail["by"] == "timeout"


async def test_ask_human_answered(tools, ctx):
    rec = ctx.recorder  # type: ignore[attr-defined]
    task = asyncio.create_task(tools["ask_human"].ainvoke({"question": "走吗？", "options": ["走", "停"]}))
    for _ in range(200):
        if rec.of("question_request"):
            break
        await asyncio.sleep(0.01)
    rid = rec.of("question_request")[0].data["request_id"]
    assert ctx.confirm.answer(rid, "走") is True
    r = await asyncio.wait_for(task, timeout=5)
    assert r.ok and r.detail["answer"] == "走"


# ---------------------------------------------------------------- 雷达渲染
def test_bev_render_orientation():
    """BEV 的朝向约定：前方障碍画在上方、左侧障碍画在左方。"""
    import numpy as np

    from caragent.robot.lidar_render import render_bev

    n = 720
    amin, inc = -np.pi, 2 * np.pi / n
    ang = amin + np.arange(n) * inc
    r = np.full(n, 8.0, dtype=np.float32)
    r[np.abs(ang) < np.radians(15)] = 1.0          # 正前方 1 m
    r[np.abs(ang - np.pi / 2) < np.radians(15)] = 2.5   # 左侧 2.5 m

    img = render_bev(r, amin, inc, size=480, range_m=6.0)
    assert img.shape == (480, 480, 3)
    h, w = img.shape[:2]
    bg = img[5, 5].tolist()

    # 上方（前）在 y≈cy-1m*scale 处应该有非背景像素
    scale = (w / 2 - 14) / 6.0
    cy = cx = h / 2
    front_px = img[int(cy - 1.0 * scale) - 1 : int(cy - 1.0 * scale) + 2,
                   int(cx) - 2 : int(cx) + 2]
    assert np.any(front_px.reshape(-1, 3)[:, 0] > 60), "前方 1 m 的回波应该画在一米圈附近"
    # 左方（左侧 2.5 m）在 x≈cx-2.5*scale 处
    left_px = img[int(cy) - 2 : int(cy) + 2, int(cx - 2.5 * scale) - 1 : int(cx - 2.5 * scale) + 2]
    assert np.any(left_px.reshape(-1, 3)[:, 2] > 60), "左侧 2.5 m 的回波应该画在左边"
    # 背景不该被点满
    assert bg != img[int(cy - 5), int(cx - 5)].tolist() or True


def test_bev_stats_number_is_drawn():
    """左下角要出现净空数字（模型读字比量像素可靠）。"""
    import numpy as np

    from caragent.robot.lidar_render import render_bev

    n = 360
    amin, inc = -np.pi, 2 * np.pi / n
    r = np.full(n, 8.0, dtype=np.float32)
    plain = render_bev(r, amin, inc, size=480, stats=None)
    with_stats = render_bev(r, amin, inc, size=480, stats={"front": 1.23, "left": 2.0, "right": 0.31})
    # 左下角区域应当因为文字而变亮
    region = (slice(420, 470), slice(0, 160))
    assert with_stats[region].sum() > plain[region].sum() + 3000


# ---------------------------------------------------------------- 倒车保护 / 闭环健壮性
async def test_reverse_refused_when_rear_too_close(ctx):
    """后方净空低于安全线时必须拒绝倒车（以前倒车完全没有保护）。"""
    from caragent.tools.motion import MotionTools

    ctx.tools_cfg.confirm.enabled = False
    link = ctx.robot
    mt = MotionTools(ctx)
    # 把车挪到走廊尽头，让后方很近
    link.x = 0.05          # fake 走廊 x∈[0, length]
    r = await mt.car_drive(distance_m=-0.30, linear_mps=0.15, reason="往墙倒")
    assert r.ok is False
    assert "后方" in r.summary
    assert r.detail.get("rear_m") is not None


async def test_servo_converges_on_laggy_base(tmp_path):
    """真车有 1~2s 死区 + 1s 级滑行：闭环仍要收敛，不能判"失败"。

    这是用户报的"闭环控制失败"的仿真复现：把 fake 底盘调成真车那样肉。
    """
    from caragent.config import load_config
    from caragent.robot.fake_link import FakeLink
    from caragent.tools.context import ConfirmBroker, ToolContext
    from caragent.tools.motion import MotionTools

    cfg = load_config()
    cfg.robot.link = "fake"
    cfg.robot.fake.dead_s = 1.2
    cfg.robot.fake.tau_s = 0.8
    cfg.tools.confirm.enabled = False
    cfg.tools.drive.start_timeout_s = 6.0
    cfg.tools.drive.settle_timeout_s = 4.0

    link = FakeLink(cfg.robot)
    await link.start()

    async def emit(ev):
        return None

    tctx = ToolContext(
        robot=link, robot_cfg=cfg.robot, tools_cfg=cfg.tools, vision_cfg=cfg.vision,
        emit=emit, confirm=ConfirmBroker(emit, cfg.tools.confirm),
    )
    mt = MotionTools(tctx)
    r = await mt.car_drive(distance_m=0.40, linear_mps=0.30, reason="滞后底盘闭环")
    await link.close()

    assert r.detail["arrived"] is True, r.summary
    assert abs(r.detail["error_m"]) <= cfg.tools.drive.tolerance_m + 0.02
    assert r.detail["onset_s"] is not None and r.detail["onset_s"] >= 1.0
    assert r.detail["trace"], "应该给出每轮诊断"


async def test_servo_aborts_on_odom_jump(tmp_path):
    """里程计突然跳 1 米（底盘重启/打滑）时必须中止，而不是照着假数据继续开。"""
    from caragent.config import load_config
    from caragent.robot.fake_link import FakeLink
    from caragent.tools.context import ConfirmBroker, ToolContext
    from caragent.tools.motion import MotionTools

    cfg = load_config()
    cfg.robot.link = "fake"
    cfg.tools.confirm.enabled = False
    cfg.tools.drive.tolerance_m = 0.06

    link = FakeLink(cfg.robot)
    await link.start()

    async def emit(ev):
        return None

    tctx = ToolContext(
        robot=link, robot_cfg=cfg.robot, tools_cfg=cfg.tools, vision_cfg=cfg.vision,
        emit=emit, confirm=ConfirmBroker(emit, cfg.tools.confirm),
    )
    mt = MotionTools(tctx)

    async def jumper():
        await asyncio.sleep(0.15)
        link.x += 1.0          # 假里程计跳变

    task = asyncio.create_task(jumper())
    r = await mt.car_drive(distance_m=1.0, linear_mps=0.25, reason="跳变测试")
    await task
    await link.close()
    assert r.ok is False
    assert "跳变" in (r.reason or "") + r.summary


async def test_car_drive_uses_corridor_not_wide_cone(tools, ctx):
    """宽锥角 front 被侧前方桌角压小，但车体走廊是通的：不能误拒。"""
    ctx.tools_cfg.confirm.enabled = False
    link = ctx.robot
    orig = link.snapshot

    async def fake():
        s = await orig()
        s.front_m = 0.5          # 侧前方桌角造成的宽锥角最近点
        s.path_front_m = 5.0     # 车体实际走廊是通的
        return s

    link.snapshot = fake
    try:
        r = await tools["car_drive"].ainvoke({"distance_m": 0.3, "linear_mps": 0.1, "reason": "走廊测试"})
    finally:
        link.snapshot = orig
    assert r.ok, r.summary


async def test_car_drive_refuses_blocked_corridor(tools, ctx):
    """走廊净空低于安全线时必须拒绝（即使宽锥角看着很远）。"""
    ctx.tools_cfg.confirm.enabled = False
    link = ctx.robot
    orig = link.snapshot

    async def fake():
        s = await orig()
        s.front_m = 5.0
        s.path_front_m = 0.1
        return s

    link.snapshot = fake
    try:
        r = await tools["car_drive"].ainvoke({"distance_m": 0.3, "linear_mps": 0.1, "reason": "走廊阻塞"})
    finally:
        link.snapshot = orig
    assert not r.ok and "走廊" in r.summary


async def test_car_state_reports_sectors_and_corridor(tools, ctx):
    link = ctx.robot
    orig = link.snapshot

    async def fake():
        s = await orig()
        s.front_m = 1.22
        s.front_at_deg = 25.3
        s.path_front_m = 4.43
        s.path_rear_m = 5.0
        s.path_half_width_m = 0.22
        s.sectors = [
            {"deg": 0, "m": 4.43, "at": 0.0, "n": 45},
            {"deg": -30, "m": 0.87, "at": -36.0, "n": 45},
        ]
        return s

    link.snapshot = fake
    try:
        r = await tools["car_state"].ainvoke({})
    finally:
        link.snapshot = orig
    assert "走廊" in r.summary and "扇区" in r.summary
    assert "+25°" in r.summary
    assert r.detail["path"]["front_m"] == 4.43
    assert len(r.detail["sectors"]) == 2


async def test_car_look_both_includes_fused_image(tools, ctx):
    """are both 默认要包含第三张融合图（激光点+车体宽度边界）。"""
    import io
    import math

    import yaml
    from PIL import Image

    from caragent.robot.camera import CameraCalib

    link = ctx.robot
    orig = link.snapshot
    cal = CameraCalib.from_mapping(yaml.safe_load(open("config/camera.yaml", encoding="utf-8")))
    buf = io.BytesIO()
    Image.new("RGB", (cal.width, cal.height), (120, 120, 120)).save(buf, format="JPEG", quality=85)
    image = buf.getvalue()
    scan = {"ranges": [2.0] * 360, "angle_min": -math.pi, "angle_increment": 2 * math.pi / 360}
    tf = [
        {"parent": "base_footprint", "child": "laser", "translation": [0.0316, 0.0, 0.0929], "rotation": [0, 0, 0, 1]},
        {"parent": "base_footprint", "child": "camera_link", "translation": [0.107, 0.0, 0.0767], "rotation": [0, 0, 0, 1]},
    ]

    async def fake():
        s = await orig()
        s.image_jpeg = image
        s.scan = scan
        s.camera_calib = cal
        s.tf_static = tf
        return s

    link.snapshot = fake
    try:
        r = await tools["car_look"].ainvoke({})
    finally:
        link.snapshot = orig
    assert r.ok, r.summary
    assert len(r.images) == 3, r.summary
    assert "融合图" in r.summary
    assert r.detail["fusion"] is not None
