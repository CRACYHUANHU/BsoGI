"""大世界框架测试：底图标定 / 世界地图 / 网格 / 路线执行 / 闪光暂停 / 检查点 / 传送。

全部用合成画面与假窗口，不接触游戏：

1. MapCalibration 换算与 WorldPose 往返
2. WorldMap 保存 / 加载 / 小地图定位
3. build_grid_from_map + A* 寻路（绕墙）
4. RoutePlan 配置校验 / 版本指纹
5. RouteCheckpoint 保存 / 读取 / 版本校验
6. 闪光奇波检测与双帧确认
7. RouteRunner：走点 → 朝向 → 按键动作 → 截图确认 → 检查点
8. 闪光暂停 → 通知 → 继续 → 回原位 → 续跑
9. 中断 → 检查点 → 恢复；版本不匹配不恢复
10. 传送：地图点击 → 确认 → 世界坐标确认；缺 click 失败
11. WorldRouteTask 注册 / 参数 / 示例配置 / 热键与通知接线

用法::

    python tests/test_world_route.py
"""
from __future__ import annotations

import json
import math
import os
import re
import sys
from types import SimpleNamespace

import cv2
import numpy as np
import yaml

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import tempdir as _td  # noqa: E402  统一清理临时目录

from bso_gi.navigation import (  # noqa: E402
    MapCalibration,
    WorldMap,
    WorldPose,
    build_grid_from_map,
    find_route,
    heading_to_vector,
    shortest_turn,
    vector_to_heading,
)
from bso_gi.tasks.base import Verb  # noqa: E402
from bso_gi.tasks.routes import (  # noqa: E402
    RouteCheckpoint,
    RouteControl,
    RouteError,
    RoutePlan,
    RoutePoint,
    RouteRunner,
    TeleportPoint,
    WorldRouteTask,
    frame_diff,
    request_route_continue,
    route_control,
)
from bso_gi.vision.minimap import MinimapConfig  # noqa: E402
from bso_gi.vision.shiny import (  # noqa: E402
    ShinyConfig,
    ShinyConfirmation,
    ShinyDetector,
    ShinyWatcher,
)

fails = 0
passed = 0


def check(name: str, cond: bool, detail: str = "") -> None:
    global fails, passed
    if cond:
        passed += 1
        print(f"  ok   {name}" + (f"  [{detail}]" if detail else ""))
    else:
        fails += 1
        print(f"  FAIL {name}  {detail}")


def section(title: str) -> None:
    print(f"\n── {title} ──")


# ══════════════════════════════════════════════════════════════════════════
# 合成底图 / 假窗口
# ══════════════════════════════════════════════════════════════════════════
W = 192  # 小地图方块边长（像素）

GOLD_BGR = tuple(
    int(v) for v in cv2.cvtColor(np.uint8([[[25, 160, 255]]]), cv2.COLOR_HSV2BGR)[0, 0]
)


def _rand_color(rng) -> tuple[int, int, int]:
    """随机颜色，刻意避开亮金色（闪光检测的 HSV 区间），免得底图纹理被当成闪光。"""
    h = int(rng.choice([int(rng.integers(0, 11)), int(rng.integers(45, 180))]))
    s = int(rng.integers(60, 256))
    v = int(rng.integers(70, 235))
    bgr = cv2.cvtColor(np.uint8([[[h, s, v]]]), cv2.COLOR_HSV2BGR)[0, 0]
    return int(bgr[0]), int(bgr[1]), int(bgr[2])


def make_textured_map(w: int = 640, h: int = 480, seed: int = 7) -> np.ndarray:
    """随机纹理底图：折线 + 矩形 + 网格 + 噪声，保证 SIFT 有足够特征点。"""
    rng = np.random.default_rng(seed)
    img = np.full((h, w, 3), 30, np.uint8)
    for _ in range(30):
        pts = rng.integers([0, 0], [w, h], [6, 2]).astype(np.int32)
        cv2.polylines(img, [pts], False, _rand_color(rng), int(rng.integers(2, 6)))
    for _ in range(300):
        x, y = [int(v) for v in rng.integers(0, [w, h])]
        cv2.rectangle(img, (x, y), (min(w - 1, x + int(rng.integers(8, 30))),
                                   min(h - 1, y + int(rng.integers(8, 30)))), _rand_color(rng), -1)
    for gx in range(0, w, 24):
        cv2.line(img, (gx, 0), (gx, h), (70, 70, 70), 1)
    for gy in range(0, h, 24):
        cv2.line(img, (0, gy), (w, gy), (70, 70, 70), 1)
    noise = rng.integers(0, 22, (h, w, 3)).astype(np.uint8)
    return cv2.add(img, noise)


def make_world(seed: int = 7):
    """合成 160m x 120m 的世界：1 像素 = 0.25m，原点在左上角。"""
    big = make_textured_map(640, 480, seed=seed)
    cfg = MinimapConfig(region=(24, 24, W, W), inset=0, circular_mask=False,
                        detector="sift", min_inliers=8, rotation_candidates=(0,))
    cal = MapCalibration(origin_x=0.0, origin_y=0.0, meters_per_pixel=0.25)
    wmap = WorldMap("test_area", big, cfg, cal)
    return wmap


class Sim:
    """假游戏：世界坐标（米）、朝向（度，0=北，顺时针）、前进键、鼠标转向。

    每帧渲染 640x360：
    - 左上角 (24,24) 贴 192x192 的小地图切片（按朝向旋转）；
    - 右侧固定区域画「画面状态」块，screen 计数一变颜色就变（供截图确认）；
    - shiny=True 时在 (300,60) 画金色方块（闪光奇波）。
    """

    def __init__(self, wmap: WorldMap, x: float = 60.0, y: float = 55.0,
                 heading: float = 90.0, speed: float = 1.2 / 0.35,
                 px_per_deg: float = 3.0):
        self.wmap = wmap
        self.x = float(x)
        self.y = float(y)
        self.heading = float(heading) % 360.0
        self.speed = float(speed)
        self.px_per_deg = float(px_per_deg)
        self.h, self.w = 360, 640
        self.t = 0.0
        self.pressed: set[int] = set()
        self.keys: list[tuple[int, str]] = []
        self.clicks: list[tuple[int, int]] = []
        self.map_open = False
        self.teleport_world = None
        self.teleport_confirm = None
        self.screen = 0
        self.shiny = False
        self.release_count = 0
        self.move_dx = 0
        self._patch_key = None
        self._patch = None

    # ── 时钟 / 移动 ──────────────────────────────────────────────────
    def clock(self) -> float:
        return self.t

    def sleep(self, sec: float) -> None:
        sec = max(0.0, float(sec))
        if 0x57 in self.pressed:
            vx, vy = heading_to_vector(self.heading)
            self.x += vx * self.speed * sec
            self.y += vy * self.speed * sec
        self.t += sec

    def key_down(self, vk: int) -> None:
        self.pressed.add(int(vk))
        self.keys.append((int(vk), "down"))

    def key_up(self, vk: int) -> None:
        self.pressed.discard(int(vk))
        self.keys.append((int(vk), "up"))

    def move(self, dx: int, dy: int = 0) -> None:
        self.move_dx += int(dx)
        self.heading = (self.heading + int(dx) / self.px_per_deg) % 360.0

    def release_all(self) -> None:
        self.release_count += 1
        self.pressed.clear()

    def tap(self, vk: int) -> None:
        vk = int(vk)
        self.keys.append((vk, "tap"))
        if vk == 0x4D:        # M：打开地图
            self.map_open = True
        elif vk == 0x46:      # F：交互 → 画面状态变一次
            self.screen += 1

    def click(self, x: int, y: int) -> None:
        self.clicks.append((int(x), int(y)))
        if (self.map_open and self.teleport_world is not None
                and (int(x), int(y)) == tuple(self.teleport_confirm or ())):
            self.x, self.y = float(self.teleport_world[0]), float(self.teleport_world[1])
            self.map_open = False
            self.screen += 1

    # ── 渲染 ─────────────────────────────────────────────────────────
    def _minimap_patch(self) -> np.ndarray:
        cal = self.wmap.calibration
        px, py = cal.world_to_pixel(self.x, self.y)
        cx = int(round(px))
        cy = int(round(py))
        x0 = max(0, min(self.wmap.locator.base.shape[1] - W, cx - W // 2))
        y0 = max(0, min(self.wmap.locator.base.shape[0] - W, cy - W // 2))
        key = (x0, y0, round(self.heading % 360.0, 2))
        if key == self._patch_key and self._patch is not None:
            return self._patch
        block = self.wmap.locator.base[y0:y0 + W, x0:x0 + W].copy()
        theta = -float(self.heading % 360.0)
        m = cv2.getRotationMatrix2D((W / 2.0, W / 2.0), theta, 1.0)
        patch = cv2.warpAffine(block, m, (W, W), borderMode=cv2.BORDER_REPLICATE)
        self._patch_key = key
        self._patch = patch
        return patch

    def render(self):
        img = np.full((self.h, self.w, 3), 24, np.uint8)
        img[24:24 + W, 24:24 + W] = self._minimap_patch()
        col = (50 + (self.screen * 67) % 150, 120, 210)
        cv2.rectangle(img, (440, 260), (620, 340), col, -1)
        if self.shiny:
            cv2.rectangle(img, (300, 60), (316, 76), GOLD_BGR, -1)
        return SimpleNamespace(image=img, offset=(0, 0))


class _Log:
    def __init__(self) -> None:
        self.lines: list[tuple[str, str]] = []

    def info(self, msg) -> None:
        self.lines.append(("info", str(msg)))

    def warning(self, msg) -> None:
        self.lines.append(("warning", str(msg)))

    def text(self) -> str:
        return "\n".join(m for _, m in self.lines)


class _Input:
    def __init__(self, sim: Sim) -> None:
        self.sim = sim

    def release_all(self) -> None:
        self.sim.release_all()

    def key_down(self, vk: int) -> None:
        self.sim.key_down(vk)

    def key_up(self, vk: int) -> None:
        self.sim.key_up(vk)

    def move_by(self, dx: int, dy: int = 0) -> None:
        self.sim.move(int(dx), int(dy))


class FakeCtx:
    """RouteRunner 需要的鸭子类型上下文。"""

    def __init__(self, sim: Sim) -> None:
        self.sim = sim
        self.log = _Log()
        self.input = _Input(sim)
        self.stop_flag = False
        self.stop_when = None       # callable(ctx) -> bool
        self.on_sleep = None        # callable(ctx)
        self.grab_count = 0

    def grab(self):
        self.grab_count += 1
        if self.stop_when is not None and self.stop_when(self):
            self.stop_flag = True
        return self.sim.render()

    def key(self, vk: int) -> None:
        self.sim.tap(int(vk))

    def click(self, x: int, y: int, jitter: bool = False, button: str = "left") -> None:
        self.sim.click(int(x), int(y))

    def sleep(self, sec: float) -> None:
        self.sim.sleep(sec)
        if self.on_sleep is not None:
            self.on_sleep(self)

    def should_stop(self) -> bool:
        return self.stop_flag

    def is_paused(self) -> bool:
        return False


def point(d: dict, index: int = 0) -> RoutePoint:
    return RoutePoint.from_dict(d, index)


def make_plan(name: str, points: list[RoutePoint], **kw) -> RoutePlan:
    move = {"tick": 0.05, "key_hold": 0.35, "key_hold": 0.35, "max_seconds": 30.0,
            "turn_max_seconds": 4.0, "return_timeout": 20.0}
    move.update(kw.pop("move", {}))
    return RoutePlan(name=name, map="maps/test_area", points=points, move=move, **kw)


def record_checkpoints():
    """拦截 RouteCheckpoint.save，记录每次保存的快照。"""
    saved: list[dict] = []
    orig = RouteCheckpoint.save

    def rec(self, path):
        saved.append(self.to_dict())
        return orig(self, path)

    RouteCheckpoint.save = rec
    return saved, lambda: setattr(RouteCheckpoint, "save", orig)


# ══════════════════════════════════════════════════════════════════════════
# 1. 标定
# ══════════════════════════════════════════════════════════════════════════
def test_calibration() -> None:
    section("1. MapCalibration / WorldPose")
    cal = MapCalibration(origin_x=10.0, origin_y=20.0, meters_per_pixel=0.5)
    wx, wy = cal.pixel_to_world(4, 6)
    check("平移标定 pixel→world", abs(wx - 12.0) < 1e-9 and abs(wy - 23.0) < 1e-9,
          f"{wx}, {wy}")
    px, py = cal.world_to_pixel(wx, wy)
    check("world→pixel 往返", abs(px - 4.0) < 1e-9 and abs(py - 6.0) < 1e-9)

    calr = MapCalibration(origin_x=-3.0, origin_y=7.0, meters_per_pixel=0.25,
                          rotation_deg=30.0)
    a = calr.pixel_to_world(10, 20)
    b = calr.pixel_to_world(110, 20)
    dist = math.hypot(b[0] - a[0], b[1] - a[1])
    check("旋转标定保持距离", abs(dist - 100 * 0.25) < 1e-6, f"{dist:.4f}")
    ra = calr.world_to_pixel(*a)
    check("旋转标定 world→pixel 往返",
          abs(ra[0] - 10) < 1e-6 and abs(ra[1] - 20) < 1e-6,
          f"{ra[0]:.4f}, {ra[1]:.4f}")

    try:
        MapCalibration(meters_per_pixel=0.0)
        bad = False
    except ValueError:
        bad = True
    check("meters_per_pixel<=0 被拒", bad)

    pose = WorldPose(x=1.5, y=-2.5, heading_deg=45.0, px=3.0, py=4.0,
                     confidence=0.8, inliers=20, scale=1.0)
    check("WorldPose 往返", WorldPose.from_dict(pose.to_dict()) == pose)
    check("向量→朝向/朝向→向量互逆",
          abs(shortest_turn(vector_to_heading(0.0, -1.0), 0.0)) < 1e-6
          and abs(vector_to_heading(1.0, 0.0) - 90.0) < 1e-6
          and abs(shortest_turn(350.0, 10.0) - 20.0) < 1e-6)


# ══════════════════════════════════════════════════════════════════════════
# 2. WorldMap
# ══════════════════════════════════════════════════════════════════════════
def test_worldmap() -> None:
    section("2. WorldMap 保存 / 加载 / 小地图定位")
    wmap = make_world()
    cal = wmap.calibration

    # 小地图切片来自底图 (cx0, cy0) 处 → 世界坐标应为 (cx0+96, cy0+96) 像素
    cx0, cy0 = 200, 140
    frame_img = np.full((360, 640, 3), 20, np.uint8)
    frame_img[24:24 + W, 24:24 + W] = wmap.locator.base[cy0:cy0 + W, cx0:cx0 + W]
    frame = SimpleNamespace(image=frame_img, offset=(0, 0))
    pose = wmap.locate(frame)
    check("小地图定位成功", pose is not None, "" if pose is None else f"{pose}")
    if pose is not None:
        exp_px, exp_py = cx0 + W / 2.0, cy0 + W / 2.0
        exp_w = cal.pixel_to_world(exp_px, exp_py)
        check("定位像素=贴图中心", abs(pose.px - exp_px) <= 2.0 and abs(pose.py - exp_py) <= 2.0,
              f"({pose.px:.1f},{pose.py:.1f}) vs ({exp_px},{exp_py})")
        check("世界坐标=标定换算", abs(pose.x - exp_w[0]) <= 0.6 and abs(pose.y - exp_w[1]) <= 0.6,
              f"({pose.x:.2f},{pose.y:.2f}) vs ({exp_w[0]:.2f},{exp_w[1]:.2f})")
        check("正面贴图朝向≈0°", abs(shortest_turn(pose.heading_deg, 0.0)) <= 12.0,
              f"{pose.heading_deg:.1f}")
        check("置信度与内点数有效", pose.confidence > 0.3 and pose.inliers >= 8,
              f"conf={pose.confidence:.2f} inliers={pose.inliers}")
    blank = SimpleNamespace(image=np.zeros((360, 640, 3), np.uint8), offset=(0, 0))
    check("无关画面定位返回 None", wmap.locate(blank) is None)

    d = os.path.join(_td.tempdir(), "world_test")
    wmap.save(d)
    check("保存 base.npz + map.json",
          os.path.isfile(os.path.join(d, "base.npz"))
          and os.path.isfile(os.path.join(d, "map.json")))
    loaded = WorldMap.load(d)
    check("加载 name / 标定 / 版本",
          loaded.name == "test_area" and loaded.version == wmap.version
          and abs(loaded.calibration.meters_per_pixel - 0.25) < 1e-12)
    pose2 = loaded.locate(frame)
    check("加载后定位一致", pose2 is not None and pose is not None
          and abs(pose2.x - pose.x) < 1e-6 and abs(pose2.y - pose.y) < 1e-6)

    # 旋转后仍能定位，朝向跟着变
    theta = -90.0  # 画面顺时针转 90° → 朝向 90°
    block = wmap.locator.base[cy0:cy0 + W, cx0:cx0 + W]
    m = cv2.getRotationMatrix2D((W / 2.0, W / 2.0), theta, 1.0)
    rot = cv2.warpAffine(block, m, (W, W), borderMode=cv2.BORDER_REPLICATE)
    f2 = np.full((360, 640, 3), 20, np.uint8)
    f2[24:24 + W, 24:24 + W] = rot
    p3 = wmap.locate(SimpleNamespace(image=f2, offset=(0, 0)))
    check("旋转 90° 仍可定位且朝向≈90°",
          p3 is not None and abs(shortest_turn(p3.heading_deg, 90.0)) <= 8.0,
          "" if p3 is None else f"heading={p3.heading_deg:.1f}")


# ══════════════════════════════════════════════════════════════════════════
# 3. 网格 + A*
# ══════════════════════════════════════════════════════════════════════════
def test_grid_and_astar() -> None:
    section("3. build_grid_from_map + A* 寻路")
    wmap = make_world()

    # 第 4 列（像素 x 32..39）整列是墙，只留 y 像素 24..39 的缺口可走
    walk = np.ones((480, 640), dtype=bool)
    walk[:, 32:40] = False
    walk[24:40, 32:40] = True
    grid = build_grid_from_map(wmap, walk, cell_px=8, name="g")
    check("网格尺寸 80x60", grid.width == 80 and grid.height == 60,
          f"{grid.width}x{grid.height}")
    check("cell_size=8px*0.25=2.0m", abs(grid.cell_size - 2.0) < 1e-9)
    check("origin=首格中心 (1,1)",
          abs(grid.origin[0] - 1.0) < 1e-9 and abs(grid.origin[1] - 1.0) < 1e-9,
          f"{grid.origin}")
    check("墙上格子 blocked", grid.is_blocked(4, 0) and grid.is_blocked(4, 5))
    check("缺口格子可走", grid.is_walkable(4, 3) and grid.is_walkable(4, 4))
    check("world→cell 往返", grid.world_to_cell(*grid.cell_to_world(4, 3)) == (4, 3))

    route = find_route(grid, (2, 10), (8, 10))
    check("A* 绕过墙到达", route is not None, "" if route is None else f"{len(route.cells)} 格")
    if route is not None:
        cols = [c[0] for c in route.cells]
        rows = [c[1] for c in route.cells]
        ok_wall = all(not (c[0] == 4 and c[1] not in (3, 4)) for c in route.cells)
        check("路径避开墙且经过缺口", ok_wall and any(c[0] == 4 for c in route.cells),
              f"rows={min(rows)}..{max(rows)} cols={min(cols)}..{max(cols)}")
        check("路径起终点正确", tuple(route.cells[0]) == (2, 10) and tuple(route.cells[-1]) == (8, 10))

    # 封死缺口后不可达
    walk2 = walk.copy()
    walk2[24:40, 32:40] = False
    grid2 = build_grid_from_map(wmap, walk2, cell_px=8, name="g2")
    check("封死缺口后找不到路径", find_route(grid2, (2, 10), (8, 10)) is None)

    gd = os.path.join(_td.tempdir(), "grid.json")
    grid.save(gd)
    g2 = type(grid).load(gd)
    check("NavGrid 保存/加载", g2.width == grid.width
          and bool((g2.blocked == grid.blocked).all())
          and abs(g2.cell_size - grid.cell_size) < 1e-12)


# ══════════════════════════════════════════════════════════════════════════
# 4. RoutePlan 校验
# ══════════════════════════════════════════════════════════════════════════
def test_route_plan() -> None:
    section("4. RoutePlan 加载 / 校验 / 版本")
    p = make_plan("t4", [
        point({"id": "a", "world": [1.0, 2.0], "action": "collect",
               "params": {"vk": "F", "confirm": "change"}}, 0),
        point({"id": "b", "world": [3.0, 4.0], "action": "teleport",
               "params": {"to": "hub"}}, 1),
    ], teleports={"hub": TeleportPoint.from_dict("hub", {"world": [9.0, 9.0],
                                                         "click": [100, 200]})})
    check("默认 move 参数补齐", p.move["forward_vk"] == 87
          and p.move["arrive_tolerance_m"] == 0.8)
    check("默认 flash 参数补齐", p.flash.get("enabled") is True and p.flash.get("poll") == 0.2)
    check("版本指纹为 16 位 hex", len(p.version()) == 16
          and all(c in "0123456789abcdef" for c in p.version()))
    check("内容不变版本稳定", p.version() == p.version())
    p2 = RoutePlan.from_dict(p.to_dict())
    check("同内容同版本", p2.version() == p.version())
    p2.points[0].world = (1.5, 2.0)
    check("改一个坐标版本改变", p2.version() != p.version())

    yml = os.path.join(_td.tempdir(), "route_t4.yaml")
    data = {"name": "t4", "map": "maps/test_area",
            "points": [{"id": "a", "world": [1.0, 2.0]},
                       {"id": "b", "waypoint": "wp1"}]}
    with open(yml, "w", encoding="utf-8") as f:
        yaml.safe_dump(data, f, allow_unicode=True)
    loaded = RoutePlan.load(yml)
    check("YAML 加载 + waypoint 引用", len(loaded.points) == 2
          and loaded.points[1].waypoint == "wp1" and loaded.points[1].world is None)
    check("加载后版本一致", RoutePlan.load(yml).version() == loaded.version())

    bad_cases = {
        "重复 id": {"name": "x", "points": [{"id": "a", "world": [0, 0]}, {"id": "a", "world": [1, 1]}]},
        "未知动作": {"name": "x", "points": [{"id": "a", "world": [0, 0], "action": "fly"}]},
        "缺坐标": {"name": "x", "points": [{"id": "a"}]},
        "world 与 waypoint 同时给": {"name": "x", "points": [{"id": "a", "world": [0, 0], "waypoint": "w"}]},
        "teleport 引用不存在": {"name": "x", "points": [{"id": "a", "world": [0, 0], "action": "teleport",
                                                          "params": {"to": "nope"}}]},
        "空 points": {"name": "x", "points": []},
    }
    for label, raw in bad_cases.items():
        try:
            RoutePlan.from_dict(raw)
            rejected = False
        except RouteError:
            rejected = True
        check(f"非法配置被拒：{label}", rejected)

    tp = p.teleports["hub"]
    check("TeleportPoint 解析", tp.world == (9.0, 9.0) and tp.click == (100.0, 200.0)
          and tp.map_key == 0x4D)


# ══════════════════════════════════════════════════════════════════════════
# 5. 检查点
# ══════════════════════════════════════════════════════════════════════════
def test_checkpoint() -> None:
    section("5. RouteCheckpoint 保存 / 读取")
    path = os.path.join(_td.tempdir(), "ck", "t5.json")
    ck = RouteCheckpoint(route="r", route_version="abcd0123456789ab",
                         map_name="m", map_version="ffff0000ffff0000",
                         point_index=2, phase="action", status="paused_flash",
                         pause_pose={"x": 1.0, "y": 2.0, "heading_deg": 30.0},
                         resume_from={"x": 1.0, "y": 2.0},
                         pending_action=True, message="闪光", updated_at=123.0)
    ck.save(path)
    with open(path, "r", encoding="utf-8") as f:
        raw = json.load(f)
    check("文件 format/version", raw.get("format") == "bso-route-checkpoint"
          and raw.get("version") == 1)
    back = RouteCheckpoint.load(path)
    check("字段往返", back == ck)

    bad = os.path.join(_td.tempdir(), "ck_bad.json")
    with open(bad, "w", encoding="utf-8") as f:
        json.dump({"format": "other", "route": "r"}, f)
    try:
        RouteCheckpoint.load(bad)
        rejected = False
    except RouteError:
        rejected = True
    check("format 不符被拒", rejected)
    try:
        RouteCheckpoint.load(os.path.join(_td.tempdir(), "missing.json"))
        rejected = False
    except Exception:
        rejected = True
    check("文件不存在抛错", rejected)


# ══════════════════════════════════════════════════════════════════════════
# 6. 闪光检测
# ══════════════════════════════════════════════════════════════════════════
def test_shiny() -> None:
    section("6. 闪光奇波检测 / 双帧确认")
    sim = Sim(make_world(), x=60.0, y=55.0)
    det = ShinyDetector(ShinyConfig())
    hit = det.detect(sim.render(), "field")
    check("无闪光 → None", hit is None)
    sim.shiny = True
    frame = sim.render()
    hit = det.detect(frame, "field")
    check("金色块被检出", hit is not None and abs(hit.center[0] - 308) <= 2
          and abs(hit.center[1] - 68) <= 2 and hit.view == "field",
          "" if hit is None else f"center={hit.center} area={hit.area}")
    hm = det.detect(frame, "minimap")
    check("小地图视角不把区域外的视野闪光块当命中",
          hm is None or not (295 <= hm.x <= 325 and 55 <= hm.y <= 85),
          "" if hm is None else f"{hm.describe()}")

    conf = ShinyConfirmation()
    check("第 1 帧未确认（需连续 2 帧）", conf.update("field", hit, 0.0) is False)
    check("第 2 帧确认 → True", conf.update("field", hit, 0.2) is True)
    check("同一次闪光不重复确认", conf.update("field", hit, 0.4) is False)
    check("confirmed 记录", conf.confirmed("field") is True)
    conf.reset("field")
    check("reset 后可再次确认", conf.confirmed() is False
          and conf.update("field", hit, 5.0) is False and conf.update("field", hit, 5.2) is True)

    conf2 = ShinyConfirmation()
    conf2.update("field", hit, 0.0)
    check("间隔超过 span 不确认", conf2.update("field", hit, 1.0) is False)
    far = ShinyDetector(ShinyConfig()).detect(
        SimpleNamespace(image=np.full((360, 640, 3), 24, np.uint8), offset=(0, 0)), "field")
    check("空帧无命中", far is None)

    watcher = ShinyWatcher(ShinyConfig())
    check("Watcher 第 1 帧不返回", watcher.feed(frame, 0.0) is None)
    h = watcher.feed(frame, 0.1)
    check("Watcher 第 2 帧返回命中", h is not None and h.view == "field")
    watcher.reset()
    check("Watcher reset 后重新计数", watcher.feed(frame, 1.0) is None)


# ══════════════════════════════════════════════════════════════════════════
# 7. 路线执行：走点 → 朝向 → 动作 → 截图确认 → 检查点
# ══════════════════════════════════════════════════════════════════════════
def test_runner_walk_action() -> None:
    section("7. RouteRunner 走点 / 朝向 / 动作 / 检查点")
    wmap = make_world()
    sim = Sim(wmap, x=60.0, y=55.0, heading=90.0)
    ctx = FakeCtx(sim)
    pts = [
        point({"id": "p1", "world": [68.4, 55.0], "action": "interact",
               "params": {"vk": "F", "wait": 0.2, "confirm": "change"}}, 0),
        point({"id": "p2", "world": [68.4, 47.4], "heading": 180, "action": "interact",
               "params": {"vk": "F", "wait": 0.2, "confirm": "change"}}, 1),
    ]
    plan = make_plan("t7", pts)
    ck_path = os.path.join(_td.tempdir(), "t7.json")
    runner = RouteRunner(ctx, plan, wmap, checkpoint_path=ck_path, shiny=None,
                         control=RouteControl(), clock=sim.clock)
    saved, restore = record_checkpoints()
    try:
        outcome = runner.run(resume=True)
    finally:
        restore()

    check("结果 done", outcome.status == "done", f"{outcome.status} {outcome.message}")
    check("point_index=2", outcome.point_index == 2)
    m_p1 = re.search(r"到达 p1（距目标 ([0-9.]+)m）", ctx.log.text())
    check("到达 p1 且距目标 ≤ 0.8m", m_p1 is not None and float(m_p1.group(1)) <= 0.8,
          m_p1.group(0) if m_p1 else "")
    check("到达 p2（北移 + 朝向 180）", abs(sim.x - 68.4) <= 0.8 and abs(sim.y - 47.4) <= 0.8
          and abs(shortest_turn(sim.heading, 180.0)) <= 12.0,
          f"({sim.x:.2f},{sim.y:.2f}) heading={sim.heading:.1f}")
    check("按键动作各发送一次", sim.screen == 2)
    check("前进键已抬起", not sim.pressed)
    check("日志含每段前往/到达", "前往 p1" in ctx.log.text() and "到达 p1" in ctx.log.text()
          and "前往 p2" in ctx.log.text() and "到达 p2" in ctx.log.text())
    check("日志含动作确认", "p1 interact" in ctx.log.text() and "p2 interact" in ctx.log.text())
    check("日志含完成", "路线 t7 完成（2 段）" in ctx.log.text())

    ck = RouteCheckpoint.load(ck_path)
    check("最终检查点 done/idx=2", ck.status == "done" and ck.point_index == 2
          and ck.phase == "done")
    check("检查点 route/version/map 字段", ck.route == "t7"
          and ck.route_version == plan.version() and ck.map_name == "test_area"
          and ck.map_version == wmap.version)
    phases = [(s["point_index"], s["phase"], s["status"]) for s in saved]
    check("执行中保存了 moving/action 检查点",
          (0, "moving", "running") in phases and (0, "action", "running") in phases
          and (1, "moving", "running") in phases and (1, "action", "running") in phases
          and (2, "done", "done") in phases, f"{phases}")
    check("动作阶段 pending_action=True",
          any(s["pending_action"] for s in saved if s["phase"] == "action"))

    # 动作确认失败：按键不改变画面 → 重试后 failed
    sim_bad = Sim(wmap, x=60.0, y=55.0, heading=90.0)
    ctx_bad = FakeCtx(sim_bad)
    plan_bad = make_plan("t7b", [
        point({"id": "q1", "world": [61.2, 55.0], "action": "collect",
               "params": {"vk": "G", "wait": 0.05, "retries": 1, "confirm": "change"}}, 0),
    ])
    ck_bad = os.path.join(_td.tempdir(), "t7b.json")
    runner_bad = RouteRunner(ctx_bad, plan_bad, wmap, checkpoint_path=ck_bad,
                             control=RouteControl(), clock=sim_bad.clock)
    out_bad = runner_bad.run(resume=False)
    ck_b = RouteCheckpoint.load(ck_bad)
    check("动作确认失败 → failed", out_bad.status == "failed" and out_bad.point_index == 0,
          f"{out_bad.status} {out_bad.message}")
    check("失败检查点 status=failed", ck_b.status == "failed" and ck_b.phase == "action"
          and ck_b.pending_action is True)
    check("日志记录动作失败", "动作失败" in ctx_bad.log.text())


# ══════════════════════════════════════════════════════════════════════════
# 8. 闪光暂停 → 通知 → 继续 → 回原位 → 续跑
# ══════════════════════════════════════════════════════════════════════════
def test_flash_pause_resume() -> None:
    section("8. 闪光暂停 / 通知 / 继续 / 回原位 / 续跑")
    wmap = make_world()
    sim = Sim(wmap, x=60.0, y=55.0, heading=90.0)
    sim.shiny = True
    ctx = FakeCtx(sim)
    plan = make_plan("t8", [point({"id": "p1", "world": [74.4, 55.0]}, 0)],
                     flash={"enabled": True, "poll": 0.05})
    ck_path = os.path.join(_td.tempdir(), "t8.json")
    control = RouteControl()
    notified: list[tuple] = []

    def notifier(title, msg, **kw):
        notified.append((title, msg, kw))

    runner = RouteRunner(ctx, plan, wmap, checkpoint_path=ck_path, notifier=notifier,
                         shiny=ShinyWatcher(ShinyConfig()), control=control,
                         clock=sim.clock)
    state = {"continued": False, "pause_x": None, "ck_at_pause": None}

    def on_sleep(c):
        if notified and not state["continued"]:
            state["continued"] = True
            state["ck_at_pause"] = RouteCheckpoint.load(ck_path).to_dict()
            control.request_continue()
            request_route_continue()      # 模块级入口也走一遍，run() 开头会 reset
            sim.shiny = False             # 玩家完成星结
            sim.x -= 4.0                  # 玩家回来时偏离了暂停位置
        # 记录暂停时的小地图坐标

    ctx.on_sleep = on_sleep
    outcome = runner.run(resume=True)

    check("最终 done", outcome.status == "done", f"{outcome.status} {outcome.message}")
    check("只通知一次", len(notified) == 1, f"{len(notified)}")
    if notified:
        title, msg, kw = notified[0]
        check("通知标题", "闪光" in title and "暂停" in title, title)
        check("通知事件 shiny_pause / warning",
              kw.get("event") == "shiny_pause" and kw.get("level") == "warning"
              and kw.get("source") == "world_route" and kw.get("task") == "world_route")
        check("通知文案提示星结与继续", "星结" in msg and "继续" in msg, msg[:60])
    ck_pause = state["ck_at_pause"]
    check("暂停时检查点 paused_flash + resume_from",
          ck_pause is not None and ck_pause["status"] == "paused_flash"
          and ck_pause["resume_from"] is not None and ck_pause["pause_pose"] is not None,
          "" if ck_pause is None else f"{ck_pause['status']} idx={ck_pause['point_index']}")
    check("日志：发现闪光→暂停→收到继续→回原位",
          "发现闪光奇波" in ctx.log.text() and "暂停并保存检查点" in ctx.log.text()
          and "收到继续指令" in ctx.log.text() and "已回到暂停位置" in ctx.log.text()
          and "继续路线" in ctx.log.text())
    check("继续后走到终点", abs(sim.x - 74.4) <= 0.8 and abs(sim.y - 55.0) <= 0.8,
          f"({sim.x:.2f},{sim.y:.2f})")
    check("前进键已抬起", not sim.pressed)
    check("最终检查点 done", RouteCheckpoint.load(ck_path).status == "done")


# ══════════════════════════════════════════════════════════════════════════
# 9. 中断 → 检查点 → 恢复；版本不匹配不恢复
# ══════════════════════════════════════════════════════════════════════════
def test_interrupt_and_resume() -> None:
    section("9. 中断 / 检查点恢复 / 版本校验")
    wmap = make_world()
    pts = [
        point({"id": "p1", "world": [70.8, 55.0]}, 0),
        point({"id": "p2", "world": [70.8, 47.4]}, 1),
        point({"id": "p3", "world": [63.6, 47.4]}, 2),
    ]
    plan = make_plan("t9", pts)
    ck_path = os.path.join(_td.tempdir(), "t9.json")

    sim = Sim(wmap, x=60.0, y=55.0, heading=90.0)
    ctx = FakeCtx(sim)
    ctx.stop_when = lambda c: sim.x >= 70.3
    runner = RouteRunner(ctx, plan, wmap, checkpoint_path=ck_path,
                         control=RouteControl(), clock=sim.clock)
    out1 = runner.run(resume=True)
    ck1 = RouteCheckpoint.load(ck_path)
    check("中途中断 → status=interrupted", out1.status == "interrupted"
          and out1.point_index == 1, f"{out1.status} idx={out1.point_index} {out1.message}")
    check("中断检查点 point_index=1 moving interrupted",
          ck1.status == "interrupted" and ck1.point_index == 1 and ck1.phase == "moving",
          f"{ck1.status}/{ck1.point_index}/{ck1.phase}")
    check("中断日志", "中断" in ctx.log.text() and "检查点已保存" in ctx.log.text())
    check("中断后前进键已抬起", not sim.pressed)

    # 版本不匹配：换一条路线但对同一检查点路径 → 不恢复
    plan_other = make_plan("t9", pts + [point({"id": "p4", "world": [60.0, 47.4]}, 3)])
    ctx_other = FakeCtx(Sim(wmap, x=70.8, y=55.0, heading=0.0))
    r_other = RouteRunner(ctx_other, plan_other, wmap, checkpoint_path=ck_path,
                          control=RouteControl(), clock=ctx_other.sim.clock)
    check("路线版本不匹配 → 不恢复", r_other.load_resume() is None
          and "不匹配" in ctx_other.log.text(), ctx_other.log.text()[-60:])

    # 底图版本不匹配 → 不恢复
    ck_map = RouteCheckpoint(route=plan.name, route_version=plan.version(),
                             map_name=wmap.name, map_version="0000000000000000",
                             point_index=1, phase="moving", status="interrupted")
    ck_map.save(ck_path)
    ctx_mv = FakeCtx(Sim(wmap, x=70.8, y=55.0, heading=0.0))
    r_mv = RouteRunner(ctx_mv, plan, wmap, checkpoint_path=ck_path,
                       control=RouteControl(), clock=ctx_mv.sim.clock)
    check("底图版本不匹配 → 不恢复", r_mv.load_resume() is None)

    # 放回真实中断检查点，另起执行器恢复
    ck1.save(ck_path)
    ctx2 = FakeCtx(sim)
    runner2 = RouteRunner(ctx2, plan, wmap, checkpoint_path=ck_path,
                          control=RouteControl(), clock=sim.clock)
    check("load_resume 返回 1", runner2.load_resume() == 1)
    out2 = runner2.run(resume=True)
    check("恢复后续跑完成", out2.status == "done" and out2.point_index == 3,
          f"{out2.status} {out2.message}")
    check("日志从第 2 段恢复", "从检查点恢复：第 2/3 段" in ctx2.log.text())
    check("日志不再执行第 1 段", "前往 p1" not in ctx2.log.text())
    check("终点 p3 到达", abs(sim.x - 63.6) <= 0.8 and abs(sim.y - 47.4) <= 0.8,
          f"({sim.x:.2f},{sim.y:.2f})")
    check("最终检查点 done idx=3",
          RouteCheckpoint.load(ck_path).status == "done"
          and RouteCheckpoint.load(ck_path).point_index == 3)


# ══════════════════════════════════════════════════════════════════════════
# 10. 传送
# ══════════════════════════════════════════════════════════════════════════
def test_teleport() -> None:
    section("10. 传送：地图点击 → 确认 → 世界坐标确认")
    wmap = make_world()
    sim = Sim(wmap, x=60.0, y=55.0, heading=90.0)
    sim.teleport_world = (110.0, 55.0)
    sim.teleport_confirm = (400, 300)
    ctx = FakeCtx(sim)
    plan = make_plan("t10", [
        point({"id": "tp_home", "world": [66.0, 55.0], "action": "teleport",
               "params": {"world": [110.0, 55.0], "click": [300, 200],
                          "confirm": [400, 300], "map_wait": 0.05,
                          "click_wait": 0.05, "wait": 0.2, "confirm_timeout": 1.0}}, 0),
    ])
    ck_path = os.path.join(_td.tempdir(), "t10.json")
    runner = RouteRunner(ctx, plan, wmap, checkpoint_path=ck_path,
                         control=RouteControl(), clock=sim.clock)
    out = runner.run(resume=False)
    check("传送流程 done", out.status == "done", f"{out.status} {out.message}")
    check("先走到传送触发点再传送", abs(sim.x - 110.0) < 1e-9 and abs(sim.y - 55.0) < 1e-9,
          f"({sim.x},{sim.y})")
    check("按 M 打开地图并点了两处", (0x4D, "tap") in sim.keys
          and (300, 200) in sim.clicks and (400, 300) in sim.clicks, f"{sim.clicks}")
    check("传送后地图已关闭", sim.map_open is False)
    check("日志含传送到达确认", "传送到达确认" in ctx.log.text())

    # 缺 click → 动作失败
    sim2 = Sim(wmap, x=60.0, y=55.0, heading=90.0)
    ctx2 = FakeCtx(sim2)
    plan2 = make_plan("t10b", [
        point({"id": "tp_bad", "world": [61.2, 55.0], "action": "teleport",
               "params": {"world": [110.0, 55.0]}}, 0),
    ])
    ck2 = os.path.join(_td.tempdir(), "t10b.json")
    r2 = RouteRunner(ctx2, plan2, wmap, checkpoint_path=ck2,
                     control=RouteControl(), clock=sim2.clock)
    out2 = r2.run(resume=False)
    check("缺 click → failed", out2.status == "failed" and "click" in out2.message,
          f"{out2.status} {out2.message}")


# ══════════════════════════════════════════════════════════════════════════
# 11. 任务 / 配置 / 热键接线
# ══════════════════════════════════════════════════════════════════════════
def test_task_and_wiring() -> None:
    section("11. WorldRouteTask 注册 / 示例配置 / 热键与通知接线")
    from bso_gi import notify as notify_mod
    from bso_gi.config import HotkeyConfig
    from bso_gi.tasks.registry import BUILTIN

    check("registry 内置 world_route", BUILTIN.get("world_route") is WorldRouteTask)
    check("任务中文标签", WorldRouteTask.label == "大世界路线跑图")
    keys = [p.key for p in WorldRouteTask.param_schema]
    check("参数 schema", keys == ["route", "map", "checkpoint", "resume", "flash"], f"{keys}")

    task = WorldRouteTask({})
    ex_path = task._resolve_route_path("example")
    check("默认路线 example 可解析", ex_path.endswith(os.path.join("configs", "routes", "example.yaml"))
          and os.path.isfile(ex_path), ex_path)
    ex = RoutePlan.load(ex_path)
    check("example.yaml 可加载（4 段 + 传送点）", ex.name == "example" and len(ex.points) == 4
          and "home_hub" in ex.teleports,
          f"{len(ex.points)} points, tp={list(ex.teleports)}")

    # 缺底图时 defer 并说明原因
    sim = Sim(make_world())
    ctx = FakeCtx(sim)
    res = WorldRouteTask({}).run(ctx)
    check("缺底图 → defer route_map_missing",
          res.verb == Verb.DEFER and res.reason == "route_map_missing",
          f"{res.verb}/{res.reason}/{res.message[:50]}")

    check("HotkeyConfig.continue_route 默认值", HotkeyConfig().continue_route == "ctrl+alt+f8")
    check("notify 事件类型含 shiny_pause", "shiny_pause" in notify_mod.NOTIFY_EVENT_KINDS)

    with open(os.path.join(ROOT, "configs", "app.yaml"), "r", encoding="utf-8") as f:
        app_raw = yaml.safe_load(f)
    check("app.yaml hotkey.continue_route",
          app_raw.get("hotkey", {}).get("continue_route") == "ctrl+alt+f8")
    check("app.yaml notify.events 含 shiny_pause",
          "shiny_pause" in (app_raw.get("notify", {}).get("events") or []))

    app_src = open(os.path.join(ROOT, "bso_gi", "app.py"), "r", encoding="utf-8").read()
    check("app.py 注册 continue_route 热键", "continue_route" in app_src)
    gui_src = open(os.path.join(ROOT, "tools", "gui_tk.py"), "r", encoding="utf-8").read()
    check("GUI 有继续路线按钮/热键项", "继续路线" in gui_src and "continue_route" in gui_src)
    coord_src = open(os.path.join(ROOT, "bso_gi", "tasks", "coordinator.py"),
                     "r", encoding="utf-8").read()
    check("coordinator 注册 continue_route 处理", '"continue_route"' in coord_src)
    check("route_control 单例可用", route_control() is not None
          and callable(request_route_continue))


def main() -> int:
    test_calibration()
    test_worldmap()
    test_grid_and_astar()
    test_route_plan()
    test_checkpoint()
    test_shiny()
    test_runner_walk_action()
    test_flash_pause_resume()
    test_interrupt_and_resume()
    test_teleport()
    test_task_and_wiring()
    print(f"\nworld_route: {passed} ok, {fails} FAIL")
    return 0 if fails == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
