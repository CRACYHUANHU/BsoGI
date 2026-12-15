"""测试：高程感知的导航模块（网格 / A* / 路线 JSON / 朝向换算）。

全用合成数据，不碰游戏：
1. 数据模型 + 网格 JSON 往返
2. 平地最短路径（8 邻域 / 4 邻域 / 起点=终点 / 单位换算 / 路点寻路）
3. 绕障（墙 + 缺口、封死、禁止切角、地形代价）
4. 坡道 / 高差（上坡更贵、下坡便宜、陡坡不可走、绕开陡坡）
5. 特殊点（滑索跨坑、跳跃跨崖、单向 / 双向、默认代价、非法端点）
6. 不可达与参数校验
7. 路线 JSON 往返
8. 屏幕朝向 <-> 网格方向

用法::

    python tests/test_navigation.py
"""
from __future__ import annotations

import json
import math
import os
import sys
from types import SimpleNamespace

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))

import numpy as np  # noqa: E402

import tempdir as _td  # noqa: E402  统一清理临时目录

from bso_gi.navigation import (  # noqa: E402
    DIRECTIONS_8,
    GRID_FORMAT,
    ROUTE_FORMAT,
    HeadingConverter,
    NavGrid,
    Route,
    SearchOptions,
    SpecialPoint,
    Waypoint,
    astar,
    find_path,
    find_route,
    heading_from_pose,
    heading_to_step,
    heading_to_vector,
    shortest_turn,
    step_to_heading,
    vector_to_heading,
)

fails = 0


def check(name, cond, detail=""):
    global fails
    if cond:
        print(f"  ok    {name}")
    else:
        fails += 1
        print(f"  FAIL  {name}  {detail}")


def close(a, b, tol=1e-6):
    return abs(float(a) - float(b)) <= tol


def flat_grid(w, h, **kw):
    return NavGrid(width=w, height=h, elevation=np.zeros((h, w), dtype=float), **kw)


def grid_with_blocked(w, h, cells, **kw):
    blocked = np.zeros((h, w), dtype=bool)
    for x, y in cells:
        blocked[y, x] = True
    elevation = kw.pop("elevation", None)
    if elevation is None:
        elevation = np.zeros((h, w), dtype=float)
    return NavGrid(width=w, height=h, elevation=elevation, blocked=blocked, **kw)


def raises(exc, fn, *args, **kwargs):
    try:
        fn(*args, **kwargs)
    except exc:
        return True
    except Exception:  # noqa: BLE001
        return False
    return False


# ════════════════════════════════════════════════════════════════════════
print("数据模型 / 网格 JSON")
print("-" * 56)

elev = np.array([[0.0, 0.5, 1.0],
                 [0.0, 0.5, 1.0]])
blocked = np.array([[0, 0, 1],
                    [0, 1, 0]], dtype=bool)
terrain = np.array([[1.0, 1.0, 1.0],
                    [1.0, 1.0, 2.5]])
specials = [
    SpecialPoint(x=2, y=1, kind="zipline", to=(0, 0), bidirectional=False,
                 cost=1.5, label="测试滑索"),
    SpecialPoint(x=0, y=1, kind="jump"),
]
grid = NavGrid(
    3, 2, elev, blocked, terrain,
    name="demo", cell_size=2.0, origin=(10.0, 20.0),
    waypoints=[Waypoint("home", 0, 0, "家园", ["据点"]), Waypoint("camp", 2, 1, "营地")],
    specials=specials,
)

check("宽高 / shape", grid.width == 3 and grid.height == 2 and grid.shape == (2, 3))
check("可走 / 障碍判定",
      grid.is_walkable(0, 0) and not grid.is_walkable(2, 0) and not grid.is_walkable(1, 1))
check("越界按障碍处理",
      not grid.is_walkable(-1, 0) and not grid.is_walkable(9, 9) and grid.is_blocked(3, 0))
check("高程读取", close(grid.elevation_at(2, 0), 1.0))
check("地形代价读取", close(grid.terrain_at(2, 1), 2.5))
check("格 → 世界（origin + 格 × cell_size）", grid.cell_to_world(1, 1) == (12.0, 22.0))
check("世界 → 格（最近格）",
      grid.world_to_cell(12.9, 21.9) == (1, 1) and grid.world_to_cell(10.9, 22.6) == (0, 1))
check("路点 resolve（id / 对象 / 格子）",
      grid.resolve("home") == (0, 0) and grid.resolve(grid.waypoints["camp"]) == (2, 1)
      and grid.resolve([1, 0]) == (1, 0))
check("未知路点抛 KeyError", raises(KeyError, grid.resolve, "nope"))
check("合法网格 validate 无问题", grid.validate() == [], str(grid.validate()))

bad_grid = NavGrid(
    2, 1, np.zeros((1, 2)),
    waypoints=[Waypoint("out", 5, 0)],
    specials=[SpecialPoint(0, 0, to=(1, 0)), SpecialPoint(1, 0, to=(9, 9))],
)
bad_problems = bad_grid.validate()
check("validate 报出越界路点 / 特殊点",
      len(bad_problems) >= 2 and any("路点" in p for p in bad_problems)
      and any("越界" in p for p in bad_problems), str(bad_problems))

# 网格 JSON 往返（dict + 文件）
d = grid.to_dict()
check("网格 format / version", d.get("format") == GRID_FORMAT and d.get("version") == 1)
grid2 = NavGrid.from_dict(json.loads(json.dumps(d, ensure_ascii=False)))
check("网格 JSON 往返：高程", np.allclose(grid2.elevation, grid.elevation))
check("网格 JSON 往返：障碍", np.array_equal(grid2.blocked, grid.blocked))
check("网格 JSON 往返：地形代价", np.allclose(grid2.terrain_cost, grid.terrain_cost))
check("网格 JSON 往返：尺寸 / 名字 / 单位 / 原点",
      (grid2.width, grid2.height, grid2.name, grid2.cell_size, grid2.origin)
      == (3, 2, "demo", 2.0, (10.0, 20.0)))
check("网格 JSON 往返：路点",
      grid2.waypoints["home"].name == "家园" and grid2.waypoints["home"].tags == ["据点"]
      and grid2.waypoints["camp"].cell == (2, 1))
sp_zip = [s for s in grid2.specials if s.kind == "zipline"][0]
check("网格 JSON 往返：特殊点",
      sp_zip.to == (0, 0) and sp_zip.bidirectional is False and close(sp_zip.cost, 1.5)
      and sp_zip.label == "测试滑索")
check("网格 JSON 往返：标记型特殊点",
      any(s.kind == "jump" and s.to is None for s in grid2.specials))
check("网格 JSON 往返：to_dict 完全一致", grid2.to_dict() == d)

tmp = _td.tempdir()
grid_path = os.path.join(tmp, "maps", "demo.json")
grid.save(grid_path)
check("网格 save 自动建目录", os.path.exists(grid_path))
grid3 = NavGrid.load(grid_path)
check("网格 save / load 往返", grid3.to_dict() == grid.to_dict())
with open(grid_path, "r", encoding="utf-8") as f:
    grid_raw = json.load(f)
check("网格文件带 format", grid_raw["format"] == GRID_FORMAT)

minimal = NavGrid.from_dict(
    {"format": GRID_FORMAT, "width": 2, "height": 1, "elevation": [[0.0, 0.0]]})
check("最小 JSON：缺省全可走、地形全 1",
      not minimal.blocked.any() and np.allclose(minimal.terrain_cost, 1.0))
check("最小 JSON：缺省 waypoints / specials 为空",
      minimal.waypoints == {} and minimal.specials == [])
walkable_grid = NavGrid.from_dict(
    {"width": 2, "height": 1, "elevation": [[0, 0]], "walkable": [[1, 0]]})
check("兼容 walkable 写法",
      walkable_grid.is_walkable(0, 0) and not walkable_grid.is_walkable(1, 0))
check("错误 format 被拒绝",
      raises(ValueError, NavGrid.from_dict,
             {"format": "other", "width": 2, "height": 1, "elevation": [[0, 0]]}))
check("elevation 形状不对抛 ValueError", raises(ValueError, NavGrid, 2, 2, np.zeros((3, 2))))
check("越界高程读取抛 IndexError", raises(IndexError, grid.elevation_at, 9, 0))

# ════════════════════════════════════════════════════════════════════════
print()
print("平地最短路径")
print("-" * 56)

flat = flat_grid(5, 5, name="flat")
r = find_route(flat, (0, 0), (4, 4))
check("平地可达", r is not None)
if r is not None:
    check("8 邻域最短代价 = 4√2", close(r.total_cost, 4 * math.sqrt(2), 1e-9),
          f"{r.total_cost}")
    check("步数 = 5（起点 + 4 步）", len(r.steps) == 5, f"{len(r.steps)}")
    diag = all(abs(r.steps[i + 1].x - r.steps[i].x) == 1
               and abs(r.steps[i + 1].y - r.steps[i].y) == 1 for i in range(4))
    check("每一步都是对角", diag, str(r.cells))
    check("路线起终点正确",
          r.start == (0, 0) and r.goal == (4, 4)
          and r.cells[0] == (0, 0) and r.cells[-1] == (4, 4))
    check("起点 action=start，其余 walk",
          r.steps[0].action == "start" and all(s.action == "walk" for s in r.steps[1:]))
    check("起点 cost / cumulative 为 0",
          r.steps[0].cost == 0.0 and r.steps[0].cumulative == 0.0)
    check("累计代价单调递增且末值 = 总代价",
          all(r.steps[i].cumulative < r.steps[i + 1].cumulative for i in range(4))
          and close(r.steps[-1].cumulative, r.total_cost, 1e-12))
    check("平地水平长度 = 总代价", close(r.length, r.total_cost, 1e-9))
    check("高程全 0", all(s.elevation == 0.0 for s in r.steps))
    check("世界坐标 = 格坐标（origin 0、cell_size 1）",
          all(s.world == (float(s.x), float(s.y)) for s in r.steps))
    check("describe 是一行摘要", isinstance(r.describe(), str) and "flat" in r.describe())
    check("special_steps 为空", r.special_steps == [])
    check("find_path 与路线格子一致", find_path(flat, (0, 0), (4, 4)) == r.cells)

r4 = find_route(flat, (0, 0), (4, 4), SearchOptions(allow_diagonal=False))
check("4 邻域代价 = 8", r4 is not None and close(r4.total_cost, 8.0, 1e-9),
      "" if r4 is None else f"{r4.total_cost}")
check("4 邻域 9 格", r4 is not None and len(r4.steps) == 9)
check("4 邻域只走正交",
      r4 is not None and all(abs(r4.steps[i + 1].x - r4.steps[i].x)
                             + abs(r4.steps[i + 1].y - r4.steps[i].y) == 1
                             for i in range(8)))

same = find_route(flat, (2, 2), (2, 2))
check("起点 = 终点：单格路线、代价 0",
      same is not None and len(same.steps) == 1 and same.total_cost == 0.0
      and same.steps[0].action == "start" and same.length == 0.0)

big = NavGrid(5, 5, np.zeros((5, 5)), name="big", cell_size=2.0, origin=(100.0, 200.0))
rb = find_route(big, (0, 0), (4, 4))
check("cell_size=2 时代价按米算 = 8√2",
      rb is not None and close(rb.total_cost, 8 * math.sqrt(2), 1e-9),
      "" if rb is None else f"{rb.total_cost}")
if rb is not None:
    check("cell_size / origin 写进路线",
          rb.cell_size == 2.0 and rb.steps[-1].world == (108.0, 208.0),
          str(rb.steps[-1].world))

wp_grid = flat_grid(5, 5, name="wp",
                    waypoints=[Waypoint("home", 0, 0), Waypoint("camp", 4, 4)])
rw = find_route(wp_grid, "home", "camp")
check("路点 id 当起终点",
      rw is not None and rw.start == (0, 0) and rw.goal == (4, 4)
      and close(rw.total_cost, 4 * math.sqrt(2), 1e-9))
check("astar 是 find_route 的别名", astar is find_route)

# ════════════════════════════════════════════════════════════════════════
print()
print("绕障")
print("-" * 56)

# 7×5，x=3 一列是墙，只留 (3,2) 一个缺口
wall_cells = {(3, y) for y in range(5) if y != 2}
wall = grid_with_blocked(7, 5, wall_cells, name="wall")
ra = find_route(wall, (0, 2), (6, 2))
check("墙有缺口：可达", ra is not None)
if ra is not None:
    check("穿过缺口 (3,2)", (3, 2) in ra.cells, str(ra.cells))
    check("不踩障碍", all(wall.is_walkable(*c) for c in ra.cells))
    check("代价 = 直线 6", close(ra.total_cost, 6.0, 1e-9), f"{ra.total_cost}")

rb2 = find_route(wall, (0, 0), (6, 4))
check("角落绕障：可达、不踩障碍、只从缺口过墙",
      rb2 is not None and all(wall.is_walkable(*c) for c in rb2.cells)
      and all(c[0] != 3 or c == (3, 2) for c in rb2.cells),
      "" if rb2 is None else str(rb2.cells))
if rb2 is not None:
    check("角落绕障代价 = 4√2 + 2", close(rb2.total_cost, 4 * math.sqrt(2) + 2, 1e-9),
          f"{rb2.total_cost} {rb2.cells}")

closed_wall = grid_with_blocked(7, 5, {(3, y) for y in range(5)}, name="closed")
check("墙封死：不可达 → None", find_route(closed_wall, (0, 0), (6, 0)) is None)

corner = grid_with_blocked(2, 2, [(1, 0), (0, 1)], name="corner")
check("默认禁止切角：斜着过不去 → None", find_route(corner, (0, 0), (1, 1)) is None)
rc = find_route(corner, (0, 0), (1, 1), SearchOptions(corner_cutting=True))
check("允许切角：可达且代价 √2",
      rc is not None and close(rc.total_cost, math.sqrt(2), 1e-9),
      "" if rc is None else f"{rc.total_cost}")
check("起点在障碍上抛 ValueError", raises(ValueError, find_route, corner, (0, 1), (1, 0)))
check("终点在障碍上抛 ValueError", raises(ValueError, find_route, corner, (0, 0), (1, 0)))

# 地形代价：中间一格是沼泽（倍率 5），单行只能硬穿 → 两端均值 3 + 3
marsh = NavGrid(3, 1, np.zeros((1, 3)), terrain_cost=np.array([[1.0, 5.0, 1.0]]), name="marsh")
rm = find_route(marsh, (0, 0), (2, 0))
check("地形倍率生效：代价 = 3 + 3 = 6",
      rm is not None and close(rm.total_cost, 6.0, 1e-9),
      "" if rm is None else f"{rm.total_cost}")

# ════════════════════════════════════════════════════════════════════════
print()
print("坡道 / 高差")
print("-" * 56)

ramp = NavGrid(6, 1, np.array([[0.0, 0.2, 0.4, 0.6, 0.8, 1.0]]), name="ramp")
ru = find_route(ramp, (0, 0), (5, 0))
check("坡道可达", ru is not None)
if ru is not None:
    check("上坡代价 = 5 × 1.2 = 6.0", close(ru.total_cost, 6.0, 1e-9), f"{ru.total_cost}")
    check("高程逐步上升",
          [round(s.elevation, 6) for s in ru.steps] == [0.0, 0.2, 0.4, 0.6, 0.8, 1.0],
          str([s.elevation for s in ru.steps]))
    check("上坡比同距离平地贵", ru.total_cost > ru.length)
    check("水平距离 = 5", close(ru.length, 5.0, 1e-9))
rd = find_route(ramp, (5, 0), (0, 0))
check("下坡更便宜（factor 0.25 → 5.25）",
      rd is not None and close(rd.total_cost, 5.25, 1e-9),
      "" if rd is None else f"{rd.total_cost}")
check("下坡比上坡便宜", rd is not None and ru is not None and rd.total_cost < ru.total_cost)
r_steep = find_route(ramp, (0, 0), (5, 0), SearchOptions(uphill_factor=3.0))
check("uphill_factor 生效（5 × 1.6 = 8.0）",
      r_steep is not None and close(r_steep.total_cost, 8.0, 1e-9),
      "" if r_steep is None else f"{r_steep.total_cost}")

cliff = NavGrid(2, 1, np.array([[0.0, 5.0]]), name="cliff")
check("5 米落差（≈79°）默认不可走 → None", find_route(cliff, (0, 0), (1, 0)) is None)
r_free = find_route(cliff, (0, 0), (1, 0), SearchOptions(max_slope_deg=90))
check("max_slope_deg=90 不限制：代价 1 × (1 + 5) = 6",
      r_free is not None and close(r_free.total_cost, 6.0, 1e-9),
      "" if r_free is None else f"{r_free.total_cost}")

g_05 = NavGrid(2, 1, np.array([[0.0, 0.5]]))
r_05 = find_route(g_05, (0, 0), (1, 0))
check("0.5 米落差（26.6°）默认可走，代价 1.5",
      r_05 is not None and close(r_05.total_cost, 1.5, 1e-9),
      "" if r_05 is None else f"{r_05.total_cost}")
g_08 = NavGrid(2, 1, np.array([[0.0, 0.8]]))
check("0.8 米落差（38.7°）默认（35°）不可走", find_route(g_08, (0, 0), (1, 0)) is None)
r_08 = find_route(g_08, (0, 0), (1, 0), SearchOptions(max_slope_deg=45))
check("放宽到 45° 后可走，代价 1.8",
      r_08 is not None and close(r_08.total_cost, 1.8, 1e-9),
      "" if r_08 is None else f"{r_08.total_cost}")

# 中间一格是 3 米高的陡坡（直接过不去），只能绕
steep = NavGrid(3, 2, np.array([[0.0, 3.0, 0.0],
                                [0.0, 0.0, 0.0]]), name="steep")
rs = find_route(steep, (0, 0), (2, 0))
check("陡坡挡路：绕行可达", rs is not None)
if rs is not None:
    check("绕行不经过 (1,0)", (1, 0) not in rs.cells, str(rs.cells))
    check("绕行代价 = 2√2", close(rs.total_cost, 2 * math.sqrt(2), 1e-9),
          f"{rs.total_cost} {rs.cells}")

# ════════════════════════════════════════════════════════════════════════
print()
print("特殊点（跳跃 / 滑索）")
print("-" * 56)

pit_cells = [(1, 0), (2, 0)]
pit = grid_with_blocked(5, 1, pit_cells, name="pit")
check("坑挡路：无特殊点不可达", find_route(pit, (0, 0), (4, 0)) is None)

zip_grid = grid_with_blocked(
    5, 1, pit_cells, name="pit_zip",
    specials=[SpecialPoint(x=0, y=0, kind="zipline", to=(4, 0), cost=2.5, label="测试滑索")])
rz = find_route(zip_grid, (0, 0), (4, 0))
check("滑索跨坑：可达", rz is not None)
if rz is not None:
    check("路线 = 起点 + 滑索落点", rz.cells == [(0, 0), (4, 0)], str(rz.cells))
    check("落点 action=zipline、带 label",
          rz.steps[1].action == "zipline" and rz.steps[1].label == "测试滑索")
    check("总代价 / 单步代价 = 滑索 cost 2.5",
          close(rz.total_cost, 2.5, 1e-9) and close(rz.steps[1].cost, 2.5, 1e-9))
    check("special_steps 含 1 步", len(rz.special_steps) == 1)
    check("水平长度 = 4（跨坑直线）", close(rz.length, 4.0, 1e-9))

rz_back = find_route(zip_grid, (4, 0), (0, 0))
check("默认双向：能滑回来",
      rz_back is not None and rz_back.cells == [(4, 0), (0, 0)]
      and close(rz_back.total_cost, 2.5, 1e-9))

one_way = grid_with_blocked(
    5, 1, pit_cells, name="pit_oneway",
    specials=[SpecialPoint(x=0, y=0, kind="zipline", to=(4, 0),
                           bidirectional=False, cost=2.5)])
check("单向滑索：正向可达", find_route(one_way, (0, 0), (4, 0)) is not None)
check("单向滑索：反向不可达", find_route(one_way, (4, 0), (0, 0)) is None)

# 默认代价 = 水平距离 × special_factor(0.25)；跳跃不理会高差
jump_grid = NavGrid(
    4, 1, np.array([[0.0, 0.0, 0.0, 5.0]]), blocked=[[0, 1, 1, 0]],
    name="jump", specials=[SpecialPoint(x=0, y=0, kind="jump", to=(3, 0), label="跳崖")])
rj = find_route(jump_grid, (0, 0), (3, 0))
check("跳跃跨崖（高差 5 米）可达",
      rj is not None and rj.cells == [(0, 0), (3, 0)], "" if rj is None else str(rj.cells))
if rj is not None:
    check("跳跃默认代价 = 3 × 0.25 = 0.75",
          close(rj.total_cost, 0.75, 1e-9), f"{rj.total_cost}")
    check("落点 action=jump、label 保留",
          rj.steps[1].action == "jump" and rj.steps[1].label == "跳崖")
    check("落点高程 = 5.0", close(rj.steps[1].elevation, 5.0))

# 特殊点目标落在障碍上：这条边被忽略
special_bad = grid_with_blocked(
    5, 1, [(1, 0), (2, 0), (3, 0)], name="special_bad",
    specials=[SpecialPoint(x=0, y=0, kind="jump", to=(2, 0))])
check("特殊点落到障碍：边被忽略 → None",
      find_route(special_bad, (0, 0), (4, 0)) is None)
check("validate 报出特殊点目标是障碍",
      any("目标是障碍" in p for p in special_bad.validate()),
      str(special_bad.validate()))

# 跳跃/滑索也能当「便宜的捷径」：直线走 4 步代价 4，滑索代价更小
shortcut = grid_with_blocked(
    5, 1, [], name="shortcut",
    specials=[SpecialPoint(x=0, y=0, kind="zipline", to=(4, 0), cost=0.5)])
rsc = find_route(shortcut, (0, 0), (4, 0))
check("滑索比走路便宜时选滑索",
      rsc is not None and rsc.cells == [(0, 0), (4, 0)]
      and close(rsc.total_cost, 0.5, 1e-9), "" if rsc is None else str(rsc.cells))

# ════════════════════════════════════════════════════════════════════════
print()
print("不可达 / 参数校验")
print("-" * 56)

boxed = grid_with_blocked(3, 3, [(1, 0), (0, 1), (1, 2), (2, 1)], name="boxed")
check("被围住的格子不可达 → None", find_route(boxed, (0, 0), (1, 1)) is None)
check("终点越界抛 ValueError", raises(ValueError, find_route, flat, (0, 0), (5, 0)))
check("起点越界抛 ValueError", raises(ValueError, find_route, flat, (-1, 0), (2, 2)))

bad_opts_ok = True
for bad_opts in (SearchOptions(max_slope_deg=0), SearchOptions(max_slope_deg=95),
                 SearchOptions(uphill_factor=-1), SearchOptions(heuristic_weight=0)):
    if not raises(ValueError, find_route, flat, (0, 0), (1, 1), bad_opts):
        bad_opts_ok = False
check("非法 SearchOptions 抛 ValueError", bad_opts_ok)

# 加权启发式仍应找到一条合法路径（不保证最短）
weighted = find_route(flat, (0, 0), (4, 4), SearchOptions(heuristic_weight=2.0))
check("heuristic_weight=2 仍可达且走满 4 步",
      weighted is not None and weighted.cells[0] == (0, 0) and weighted.cells[-1] == (4, 4)
      and len(weighted.steps) == 5, "" if weighted is None else str(weighted.cells))

# ════════════════════════════════════════════════════════════════════════
print()
print("路线 JSON 往返")
print("-" * 56)

route_grid = NavGrid(
    5, 2,
    np.array([[0.0, 0.2, 0.4, 0.4, 1.0],
              [0.0, 0.2, 0.4, 0.4, 1.0]]),
    blocked=[[0, 0, 0, 1, 0],
             [0, 0, 0, 1, 0]],
    name="route_demo",
    specials=[SpecialPoint(x=2, y=0, kind="zipline", to=(4, 1),
                           cost=1.25, label="山腰滑索")],
)
rdemo = find_route(route_grid, (0, 0), (4, 1))
check("复合路线可达且以滑索收尾",
      rdemo is not None and rdemo.steps[-1].action == "zipline"
      and rdemo.cells[-1] == (4, 1), "" if rdemo is None else str(rdemo.cells))
if rdemo is not None:
    check("复合路线代价 = 1.2 + 1.2 + 1.25 = 3.65",
          close(rdemo.total_cost, 3.65, 1e-9),
          f"{rdemo.total_cost} {rdemo.cells}")
    rd = rdemo.to_dict()
    check("路线 format / version",
          rd.get("format") == ROUTE_FORMAT and rd.get("version") == 1)
    check("路线字段齐全",
          all(k in rd for k in ("grid", "cell_size", "start", "goal",
                                "total_cost", "length", "steps")))
    check("路线 steps 数量一致", len(rd["steps"]) == len(rdemo.steps) and len(rd["steps"]) >= 3)
    check("步骤字段齐全",
          all(k in rd["steps"][0] for k in ("x", "y", "world", "elevation",
                                            "action", "cost", "cumulative")))
    r_loaded = Route.from_dict(json.loads(json.dumps(rd, ensure_ascii=False)))
    check("路线 JSON 往返：to_dict 完全一致", r_loaded.to_dict() == rd)
    check("路线 JSON 往返：动作 / 标签保留",
          r_loaded.steps[-1].action == "zipline" and r_loaded.steps[-1].label == "山腰滑索")
    check("路线 JSON 往返：摘要字段",
          r_loaded.grid == "route_demo" and r_loaded.start == (0, 0)
          and r_loaded.goal == (4, 1) and close(r_loaded.total_cost, rdemo.total_cost, 1e-12)
          and close(r_loaded.length, rdemo.length, 1e-12))
    check("special_steps 只含滑索步",
          len(r_loaded.special_steps) == 1 and r_loaded.special_steps[0].action == "zipline")
    check("cells 与 steps 对应", r_loaded.cells == [(s.x, s.y) for s in r_loaded.steps])
    check("describe 提到滑索", "zipline" in r_loaded.describe(), r_loaded.describe())

    rpath = os.path.join(tmp, "routes", "demo_route.json")
    rdemo.save(rpath)
    check("路线 save 自动建目录", os.path.exists(rpath))
    with open(rpath, "r", encoding="utf-8") as f:
        raw_route = json.load(f)
    check("路线文件带 format", raw_route["format"] == ROUTE_FORMAT)
    check("路线 save / load 往返", Route.load(rpath).to_dict() == rd)

plain = find_route(flat, (0, 0), (1, 1))
if plain is not None:
    check("普通步骤不带 label 字段",
          "label" not in plain.to_dict()["steps"][1])
    check("普通路线 actions 全是 walk / start",
          all(s.action in ("walk", "start") for s in plain.steps))

mini_route = Route.from_dict(
    {"steps": [{"x": 0, "y": 0},
               {"x": 1, "y": 0, "action": "walk", "cost": 1.0, "cumulative": 1.0}]})
check("路线 from_dict 可省字段",
      mini_route.start == (0, 0) and mini_route.goal == (1, 0)
      and close(mini_route.total_cost, 1.0))
check("错误 format 的路线被拒绝",
      raises(ValueError, Route.from_dict, {"format": "other", "steps": []}))

# ════════════════════════════════════════════════════════════════════════
print()
print("朝向换算（屏幕 → 网格）")
print("-" * 56)


def vec_close(a, b, tol=1e-6):
    return close(a[0], b[0], tol) and close(a[1], b[1], tol)


check("0° = 北 = (0,-1)", vec_close(heading_to_vector(0), (0.0, -1.0)))
check("90° = 东 = (1,0)", vec_close(heading_to_vector(90), (1.0, 0.0)))
check("180° = 南 = (0,1)", vec_close(heading_to_vector(180), (0.0, 1.0)))
check("270° = 西 = (-1,0)", vec_close(heading_to_vector(270), (-1.0, 0.0)))
s2 = math.sqrt(0.5)
check("45° = 东北", vec_close(heading_to_vector(45), (s2, -s2)))

rt_ok = True
for ang in (0.0, 30.0, 45.0, 90.0, 135.0, 180.0, 225.0, 270.0, 315.0, 359.0):
    vx, vy = heading_to_vector(ang)
    if abs(vector_to_heading(vx, vy) - ang % 360.0) > 1e-6:
        rt_ok = False
check("heading → vector → heading 往返", rt_ok)
check("零向量抛 ValueError", raises(ValueError, vector_to_heading, 0.0, 0.0))

expect_steps = {0: (0, -1), 22: (0, -1), 23: (1, -1), 45: (1, -1), 90: (1, 0),
                135: (1, 1), 180: (0, 1), 225: (-1, 1), 270: (-1, 0),
                315: (-1, -1), 359: (0, -1), 350: (0, -1)}
check("heading_to_step 量化到 8 邻域",
      all(heading_to_step(a) == v for a, v in expect_steps.items()),
      str({a: heading_to_step(a) for a in expect_steps}))
check("step_to_heading 反向一致",
      close(step_to_heading(0, -1), 0.0) and close(step_to_heading(1, 0), 90.0)
      and close(step_to_heading(1, 1), 135.0) and close(step_to_heading(-1, 0), 270.0))
check("DIRECTIONS_8 按 45° 顺时针排列",
      [tuple(int(round(v)) for v in heading_to_vector(k * 45)) for k in range(8)]
      == list(DIRECTIONS_8))
check("shortest_turn 跨 0° 取最短",
      close(shortest_turn(350, 10), 20.0) and close(shortest_turn(10, 350), -20.0))
check("shortest_turn 180° 取 +180", close(shortest_turn(0, 180), 180.0))

conv0 = HeadingConverter()
check("默认不旋转：屏幕 0° → 网格北",
      close(conv0.to_grid_heading(0), 0.0) and conv0.face_step(0) == (0, -1))
conv90 = HeadingConverter(map_rotation_deg=90.0)
check("小地图转 90°：屏幕 0° → 网格东",
      close(conv90.to_grid_heading(0), 90.0)
      and vec_close(conv90.face_vector(0), (1.0, 0.0)))
check("反向换算：网格东 → 屏幕 0°", close(conv90.to_screen_heading(90), 0.0))
conv_rt_ok = True
for ang in (0, 37, 90, 200, 359):
    if abs(conv90.to_grid_heading(conv90.to_screen_heading(ang)) - ang) > 1e-9:
        conv_rt_ok = False
check("带旋转的 heading <-> grid 往返", conv_rt_ok)
check("按 W / D（面朝东）→ 网格东 / 南",
      close(conv0.move_heading(0, 90), 90.0) and close(conv0.move_heading(90, 90), 180.0)
      and vec_close(conv0.move_vector(90, 90), (0.0, 1.0)))
check("带旋转的移动输入",
      close(conv90.move_heading(0, 0), 90.0) and close(conv90.move_heading(270, 0), 0.0))
check("turn_to_step：朝北、往东走 = 右转 90°", close(conv0.turn_to_step(0, 1, 0), 90.0))
check("turn_to_step：朝东、往北走 = 左转 -90°", close(conv0.turn_to_step(90, 0, -1), -90.0))
check("turn_to_step 带地图旋转（朝 0° 即网格东 → 不用转）",
      close(conv90.turn_to_step(0, 1, 0), 0.0))

check("heading_from_pose 读属性", heading_from_pose(SimpleNamespace(heading_deg=123.0)) == 123.0)
check("heading_from_pose 读 dict 并归一化",
      close(heading_from_pose({"heading_deg": -30.0}), 330.0))
check("heading_from_pose 取不到返回 None",
      heading_from_pose(None) is None and heading_from_pose(SimpleNamespace()) is None
      and heading_from_pose({"heading_deg": "abc"}) is None)

# 整条链路：视觉朝向 90°（朝东）→ 按 W → 网格东 → 最接近的格子方向
h_vision = heading_from_pose(SimpleNamespace(heading_deg=90.0))
h_grid = conv0.move_heading(0, h_vision)
check("视觉朝向 + 按 W → 网格方向 (1,0)",
      close(h_grid, 90.0) and heading_to_step(h_grid) == (1, 0))

print("-" * 56)
print("全部通过" if fails == 0 else f"{fails} 个失败")
sys.exit(0 if fails == 0 else 1)
