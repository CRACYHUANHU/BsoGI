"""高程感知的 A* 寻路（8 邻域，代价含坡度 / 高差）。

一步的代价
----------
设一步从格子 A 走到格子 B：

- 水平距离 ``h``：正交一步 = ``cell_size``，对角一步 = ``cell_size * √2``。
- 高差 ``dh = elev[B] - elev[A]``，坡度 ``grade = |dh| / h``。
- 坡度超过 ``max_slope_deg`` 的边直接**不可走**（陡坡、悬崖靠特殊点跨越）。
- 平地代价 = ``h``。
- 坡度代价：``h × (1 + factor × grade)``，上坡用 ``uphill_factor``，
  下坡用 ``downhill_factor``（默认上坡贵、下坡略便宜）。
- 地形倍率：乘两端格子 ``terrain_cost`` 的平均值。
- 对角一步默认**不许切角**（两个正交邻格有一个不可走就不能斜穿过去）。

特殊点（跳跃 / 滑索 / 攀爬）
----------------------------
``SpecialPoint`` 带 ``to`` 时产生一条「跨越边」：从起点格直接到目标格，
不看中间格子、不看高差，代价用 ``cost``；没给 ``cost`` 就用
「水平直线距离 × special_factor」。落地步骤的 ``action`` 就是它的 ``kind``。

启发式
------
``h = heuristic_weight × scale × 直线水平距离``。``scale`` 取所有可走格
``terrain_cost`` 的最小值和所有特殊边「代价 / 水平距离」的最小值（再和 1
取小），所以默认 ``heuristic_weight=1`` 时启发式是可采纳的，A* 给出的是
**最优代价**路线。调大 ``heuristic_weight`` 会更快但不保证最优。

用法::

    from bso_gi.navigation import NavGrid, SearchOptions, find_route

    grid = NavGrid.load("maps/main_area.json")
    route = find_route(grid, (10, 20), "camp")          # 格子或路点 id 都行
    route = find_route(grid, "home", "camp", SearchOptions(max_slope_deg=30))
    if route is None:
        ...  # 走不到
"""
from __future__ import annotations

import heapq
import itertools
import math
from dataclasses import dataclass
from typing import Any, Optional

import numpy as np

from .grid import Cell, NavGrid, SpecialPoint
from .route import Route, RouteStep

_EPS = 1e-9

# 邻居顺序固定（先正交后对角），保证同代价路线结果可复现
_ORTHOGONAL: tuple[tuple[int, int], ...] = ((1, 0), (-1, 0), (0, 1), (0, -1))
_DIAGONAL: tuple[tuple[int, int], ...] = ((1, 1), (1, -1), (-1, 1), (-1, -1))


@dataclass
class SearchOptions:
    """A* 的代价与通行规则。

    Attributes:
        allow_diagonal: 是否允许 8 邻域（对角一步）。False = 只走 4 邻域。
        corner_cutting: 对角走时是否允许「贴着障碍角切过去」。
            默认 False：要求两个正交邻格都可走。
        max_slope_deg: 可走的最大坡度（度）。默认 35°；>= 90 视为不限制。
        uphill_factor: 上坡额外代价系数：每 1 单位坡度，代价乘 (1 + 系数×坡度)。
        downhill_factor: 下坡额外代价系数。
        special_factor: 特殊点没写 ``cost`` 时的代价系数（乘以直线水平距离）。
        heuristic_weight: 启发式权重，1.0 = 最优；>1 = 更快但不保证最优。
    """

    allow_diagonal: bool = True
    corner_cutting: bool = False
    max_slope_deg: float = 35.0
    uphill_factor: float = 1.0
    downhill_factor: float = 0.25
    special_factor: float = 0.25
    heuristic_weight: float = 1.0

    @property
    def slope_limit(self) -> float:
        """``max_slope_deg`` 对应的 ``|dh| / h`` 上限（无限大表示不限制）。"""
        if self.max_slope_deg >= 90.0:
            return math.inf
        return math.tan(math.radians(self.max_slope_deg))

    def validate(self) -> None:
        if not (0.0 < self.max_slope_deg <= 90.0):
            raise ValueError(f"max_slope_deg 应在 (0, 90] 内: {self.max_slope_deg!r}")
        for name in ("uphill_factor", "downhill_factor", "special_factor"):
            v = float(getattr(self, name))
            if not math.isfinite(v) or v < 0:
                raise ValueError(f"{name} 必须是非负有限数: {v!r}")
        if not math.isfinite(self.heuristic_weight) or self.heuristic_weight <= 0:
            raise ValueError(f"heuristic_weight 必须为正数: {self.heuristic_weight!r}")


def _horizontal_m(grid: NavGrid, a: Cell, b: Cell) -> float:
    return math.hypot(b[0] - a[0], b[1] - a[1]) * grid.cell_size


def _special_edges(grid: NavGrid, opts: SearchOptions) -> dict[Cell, list[tuple[Cell, float, str, str]]]:
    """把特殊点展开成邻接表：起点格 → [(目标格, 代价, 动作名, 标签)]。

    两端不可走 / 越界 / 目标就是自己的特殊点会被忽略（``grid.validate()`` 能报出来）。
    """
    edges: dict[Cell, list[tuple[Cell, float, str, str]]] = {}
    for sp in grid.specials:
        if sp.to is None:
            continue
        src = sp.cell
        dst = (int(sp.to[0]), int(sp.to[1]))
        if src == dst:
            continue
        if not (grid.is_walkable(*src) and grid.is_walkable(*dst)):
            continue
        horizontal = _horizontal_m(grid, src, dst)
        cost = sp.cost if sp.cost is not None else horizontal * opts.special_factor
        if not math.isfinite(cost) or cost < 0:
            continue
        kind = sp.kind or "special"
        edges.setdefault(src, []).append((dst, float(cost), kind, sp.label))
        if sp.bidirectional:
            edges.setdefault(dst, []).append((src, float(cost), kind, sp.label))
    return edges


def _heuristic_scale(grid: NavGrid, edges: dict[Cell, list[tuple[Cell, float, str, str]]]) -> float:
    """启发式里「每米水平距离的最低代价」——保证可采纳。"""
    scale = 1.0
    walkable = ~grid.blocked
    if bool(np.any(walkable)):
        scale = min(scale, float(np.min(grid.terrain_cost[walkable])))
    for src, outs in edges.items():
        for dst, cost, _kind, _label in outs:
            h = _horizontal_m(grid, src, dst)
            if h > 0:
                scale = min(scale, cost / h)
    return max(0.0, scale)


def _make_route(
    grid: NavGrid,
    cells: list[Cell],
    moves: list[tuple[str, float, str]],
) -> Route:
    """由格子序列 + 每步动作（action, cost, label）拼出路线。"""
    cs = float(grid.cell_size)
    ox, oy = grid.origin
    steps: list[RouteStep] = []
    cumulative = 0.0
    length = 0.0
    prev: Optional[Cell] = None
    for i, cell in enumerate(cells):
        x, y = cell
        if i == 0:
            action, cost, label = "start", 0.0, ""
        else:
            action, cost, label = moves[i - 1]
            cumulative += cost
            assert prev is not None
            length += math.hypot(x - prev[0], y - prev[1]) * cs
        steps.append(RouteStep(
            x=int(x), y=int(y),
            elevation=float(grid.elevation[y, x]),
            world=(ox + x * cs, oy + y * cs),
            action=action,
            cost=float(cost),
            cumulative=float(cumulative),
            label=label,
        ))
        prev = cell
    return Route(
        steps=steps,
        grid=grid.name,
        start=cells[0],
        goal=cells[-1],
        total_cost=float(cumulative),
        length=float(length),
        cell_size=cs,
    )


def find_route(
    grid: NavGrid,
    start: Any,
    goal: Any,
    options: Optional[SearchOptions] = None,
) -> Optional[Route]:
    """A* 找路。

    Args:
        grid: 导航网格。
        start, goal: 起点 / 终点。格子 ``(x, y)``、路点 id（str）或 ``Waypoint``。
        options: 代价与通行规则；None 用默认 ``SearchOptions()``。

    Returns:
        ``Route``；走不到返回 ``None``。

    Raises:
        ValueError: 起点 / 终点越界或踩在障碍上，或 options 参数非法。
        KeyError: 路点 id 不存在。
    """
    opts = options or SearchOptions()
    opts.validate()

    s = grid.resolve(start)
    g = grid.resolve(goal)
    if not grid.is_walkable(*s):
        raise ValueError(f"起点不可走: {s}")
    if not grid.is_walkable(*g):
        raise ValueError(f"终点不可走: {g}")

    if s == g:
        return _make_route(grid, [s], [])

    cs = float(grid.cell_size)
    elevation = grid.elevation
    terrain = grid.terrain_cost
    slope_limit = opts.slope_limit
    edges = _special_edges(grid, opts)
    h_scale = opts.heuristic_weight * _heuristic_scale(grid, edges)
    gx, gy = g

    def heuristic(cell: Cell) -> float:
        return h_scale * math.hypot((cell[0] - gx) * cs, (cell[1] - gy) * cs)

    moves = list(_ORTHOGONAL)
    if opts.allow_diagonal:
        moves += list(_DIAGONAL)

    counter = itertools.count()
    heap: list[tuple[float, int, Cell]] = [(heuristic(s), next(counter), s)]
    best: dict[Cell, float] = {s: 0.0}
    came: dict[Cell, tuple[Cell, str, float, str]] = {}
    done: set[Cell] = set()

    while heap:
        _f, _n, cur = heapq.heappop(heap)
        if cur in done:
            continue
        done.add(cur)
        g_cur = best[cur]

        if cur == g:
            cells: list[Cell] = [cur]
            step_moves: list[tuple[str, float, str]] = []
            node = cur
            while node != s:
                prev, action, cost, label = came[node]
                step_moves.append((action, cost, label))
                cells.append(prev)
                node = prev
            cells.reverse()
            step_moves.reverse()
            return _make_route(grid, cells, step_moves)

        cx, cy = cur
        elev_cur = float(elevation[cy, cx])
        terr_cur = float(terrain[cy, cx])

        # ── 普通移动（8 邻域）────────────────────────────────────────
        for dx, dy in moves:
            nx, ny = cx + dx, cy + dy
            if not grid.is_walkable(nx, ny):
                continue
            if dx and dy:
                if not opts.corner_cutting:
                    if not (grid.is_walkable(cx + dx, cy)
                            and grid.is_walkable(cx, cy + dy)):
                        continue
                horizontal = cs * math.sqrt(2.0)
            else:
                horizontal = cs

            dh = float(elevation[ny, nx]) - elev_cur
            grade = abs(dh) / horizontal
            if grade > slope_limit + 1e-12:
                continue
            if dh > 0:
                factor = 1.0 + opts.uphill_factor * grade
            elif dh < 0:
                factor = 1.0 + opts.downhill_factor * grade
            else:
                factor = 1.0
            terr = 0.5 * (terr_cur + float(terrain[ny, nx]))
            step_cost = horizontal * factor * terr

            ng = g_cur + step_cost
            nb = (nx, ny)
            if ng < best.get(nb, math.inf) - 1e-12:
                best[nb] = ng
                came[nb] = (cur, "walk", step_cost, "")
                heapq.heappush(heap, (ng + heuristic(nb), next(counter), nb))

        # ── 特殊边（跳跃 / 滑索 / 攀爬）──────────────────────────────
        for dst, edge_cost, kind, label in edges.get(cur, ()):
            ng = g_cur + edge_cost
            if ng < best.get(dst, math.inf) - 1e-12:
                best[dst] = ng
                came[dst] = (cur, kind, edge_cost, label)
                heapq.heappush(heap, (ng + heuristic(dst), next(counter), dst))

    return None


def find_path(
    grid: NavGrid,
    start: Any,
    goal: Any,
    options: Optional[SearchOptions] = None,
) -> Optional[list[Cell]]:
    """只要格子坐标列表（含起点、终点）；走不到返回 None。"""
    route = find_route(grid, start, goal, options)
    if route is None:
        return None
    return route.cells


# 别名：适合按「A*」叫它的地方
astar = find_route
