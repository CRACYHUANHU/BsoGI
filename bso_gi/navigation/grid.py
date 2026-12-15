"""带高程的 2D 导航网格（纯数据模型，不读游戏、不碰内存）。

为什么要有高程
--------------
只按平面找路，遇到悬崖、台阶、坡道就会算出「直线最短但根本走不过去」的
路线。真实游戏里能不能从 A 走到 B 取决于两点之间的**高差 / 坡度**：
上坡更费时间，超过一定坡度就上不去。所以每个格子除了可走/障碍，还带一个
高程；A* 走边的时候按两端高差和水平距离算坡度（见 astar.py）。

坐标系
------
- 网格坐标 ``(x, y)``：x 向右（东）增大，y 向下（南 / 画面下方）增大，
  和屏幕、图像的行列一致。
- 世界坐标 ``(wx, wy)``：``wx = origin[0] + x * cell_size``，
  ``wy = origin[1] + y * cell_size``。``origin`` 是格子 ``(0, 0)`` **中心**
  的世界坐标，``cell_size`` 是格子边长（米）。世界坐标只用来和视觉模块
  的定位结果对接，寻路本身全在网格坐标里做。
- 高程 ``elevation[y][x]``：单位米。JSON 里的二维数组同样是**行 = y、列 = x**。

一个格子能带的东西
------------------
- ``blocked``：障碍（不可走）
- ``elevation``：高程
- ``terrain_cost``：地形代价倍率（≥ 0，默认 1.0）。越大越不想走，比如
  沼泽 2.5、草丛 1.2。A* 走一步时取两端格子的**平均值**乘进代价。

JSON 格式见 ``bso_gi/navigation/README.md``。
"""
from __future__ import annotations

import json
import math
import os
from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping, Optional

import numpy as np

GRID_FORMAT = "bso-nav-grid"
GRID_VERSION = 1

Cell = tuple[int, int]


def as_cell(value: Any) -> Cell:
    """把 ``(x, y)`` / ``[x, y]`` 规范成整数元组；格式不对抛 ValueError。"""
    if isinstance(value, (tuple, list)) and len(value) == 2:
        x, y = value
        if (isinstance(x, bool) or isinstance(y, bool)
                or not isinstance(x, (int, np.integer))
                or not isinstance(y, (int, np.integer))):
            raise ValueError(f"格子坐标必须是整数: {value!r}")
        return (int(x), int(y))
    raise ValueError(f"格子坐标格式应为 (x, y) 或 [x, y]: {value!r}")


@dataclass
class Waypoint:
    """路点：给格子起个名字，寻路时可以直接用 id 当起点/终点。"""

    id: str
    x: int
    y: int
    name: str = ""
    tags: list[str] = field(default_factory=list)

    @property
    def cell(self) -> Cell:
        return (int(self.x), int(self.y))

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {"id": self.id, "x": int(self.x), "y": int(self.y)}
        if self.name:
            d["name"] = self.name
        if self.tags:
            d["tags"] = list(self.tags)
        return d

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "Waypoint":
        for key in ("id", "x", "y"):
            if key not in data:
                raise ValueError(f"路点缺少字段 {key}: {data!r}")
        return cls(
            id=str(data["id"]),
            x=int(data["x"]),
            y=int(data["y"]),
            name=str(data.get("name", "")),
            tags=[str(t) for t in (data.get("tags") or [])],
        )


@dataclass
class SpecialPoint:
    """特殊通行点：跳跃 / 滑索 / 攀爬。

    - ``to`` 为空：只是一个标记，不产生额外边（A* 把它当普通格子走）。
    - ``to`` 给了 ``(x2, y2)``：从本格可以**直接跨越**到目标格。跨过去
      不检查中间的格子、也不检查高差（跳崖 / 滑索本来就是干这个的），
      但两端格子本身必须可走，否则这条边会被 A* 忽略（``validate()`` 会报）。
    - ``cost`` 为空时，边代价 = 两格直线水平距离 × ``SearchOptions.special_factor``。
    - ``bidirectional`` 默认 True，即目标格也能跨回本格。
    - ``kind`` 写进路线 JSON 的 ``action``（如 ``"jump"`` / ``"zipline"``），
      下游据此决定按什么键、播什么动画。
    """

    x: int
    y: int
    kind: str = "jump"
    to: Optional[Cell] = None
    bidirectional: bool = True
    cost: Optional[float] = None
    label: str = ""

    @property
    def cell(self) -> Cell:
        return (int(self.x), int(self.y))

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {
            "x": int(self.x),
            "y": int(self.y),
            "kind": self.kind or "jump",
        }
        if self.to is not None:
            d["to"] = [int(self.to[0]), int(self.to[1])]
            d["bidirectional"] = bool(self.bidirectional)
            if self.cost is not None:
                d["cost"] = float(self.cost)
        if self.label:
            d["label"] = self.label
        return d

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "SpecialPoint":
        for key in ("x", "y"):
            if key not in data:
                raise ValueError(f"特殊点缺少字段 {key}: {data!r}")
        to_raw = data.get("to")
        to = as_cell(to_raw) if to_raw is not None else None
        cost_raw = data.get("cost")
        return cls(
            x=int(data["x"]),
            y=int(data["y"]),
            kind=str(data.get("kind") or "jump"),
            to=to,
            bidirectional=bool(data.get("bidirectional", True)),
            cost=None if cost_raw is None else float(cost_raw),
            label=str(data.get("label", "")),
        )


class NavGrid:
    """带高程的 2D 导航网格。

    Args:
        width, height: 网格宽高（格数）。
        elevation: 形状 ``(height, width)`` 的高程数组（米）。
        blocked: 形状 ``(height, width)`` 的障碍掩码；True = 不可走。
            ``None`` 表示全部可走。
        terrain_cost: 形状 ``(height, width)`` 的地形代价倍率（> 0）；
            ``None`` 表示全部 1.0。
        name: 地图名（路线 JSON 里会记下来）。
        cell_size: 格子边长（米）。
        origin: 格子 ``(0, 0)`` 中心的世界坐标。
        waypoints: 路点（``Waypoint`` 列表 / id→Waypoint 字典 / dict 列表）。
        specials: 特殊点（``SpecialPoint`` 列表 / dict 列表）。
    """

    def __init__(
        self,
        width: int,
        height: int,
        elevation: Any,
        blocked: Any = None,
        terrain_cost: Any = None,
        *,
        name: str = "",
        cell_size: float = 1.0,
        origin: tuple[float, float] = (0.0, 0.0),
        waypoints: Optional[Any] = None,
        specials: Optional[Iterable[Any]] = None,
    ):
        width = int(width)
        height = int(height)
        if width <= 0 or height <= 0:
            raise ValueError(f"网格宽高必须为正: {width}x{height}")

        elev = np.asarray(elevation, dtype=np.float64)
        if elev.shape != (height, width):
            raise ValueError(
                f"elevation 形状应为 (height, width)=({height}, {width})，"
                f"实际 {elev.shape}")
        if not np.all(np.isfinite(elev)):
            raise ValueError("elevation 里有 NaN / inf")

        if blocked is None:
            blk = np.zeros((height, width), dtype=bool)
        else:
            blk = np.asarray(blocked, dtype=bool)
            if blk.shape != (height, width):
                raise ValueError(
                    f"blocked 形状应为 ({height}, {width})，实际 {blk.shape}")

        if terrain_cost is None:
            terr = np.ones((height, width), dtype=np.float64)
        else:
            terr = np.asarray(terrain_cost, dtype=np.float64)
            if terr.shape != (height, width):
                raise ValueError(
                    f"terrain_cost 形状应为 ({height}, {width})，实际 {terr.shape}")
            if not np.all(np.isfinite(terr)) or np.any(terr <= 0):
                raise ValueError("terrain_cost 必须全为有限正数")

        cs = float(cell_size)
        if not math.isfinite(cs) or cs <= 0:
            raise ValueError(f"cell_size 必须为正数: {cell_size!r}")
        try:
            ox, oy = origin
        except (TypeError, ValueError):
            raise ValueError(f"origin 应为 (x, y): {origin!r}") from None
        ox, oy = float(ox), float(oy)
        if not (math.isfinite(ox) and math.isfinite(oy)):
            raise ValueError(f"origin 必须是有限数: {origin!r}")

        self.width = width
        self.height = height
        self.elevation = elev
        self.blocked = blk
        self.terrain_cost = terr
        self.name = str(name)
        self.cell_size = cs
        self.origin = (ox, oy)

        self.waypoints: dict[str, Waypoint] = {}
        if waypoints is not None:
            items = waypoints.values() if isinstance(waypoints, Mapping) else waypoints
            for item in items:
                wp = item if isinstance(item, Waypoint) else Waypoint.from_dict(item)
                self.add_waypoint(wp)

        self.specials: list[SpecialPoint] = []
        if specials is not None:
            for item in specials:
                sp = item if isinstance(item, SpecialPoint) else SpecialPoint.from_dict(item)
                self.specials.append(sp)

    # ── 基本查询 ────────────────────────────────────────────────────────
    @property
    def shape(self) -> tuple[int, int]:
        """``(height, width)``，和 numpy 一致。"""
        return (self.height, self.width)

    def in_bounds(self, x: int, y: int) -> bool:
        return 0 <= x < self.width and 0 <= y < self.height

    def is_blocked(self, x: int, y: int) -> bool:
        """越界也算障碍。"""
        if not self.in_bounds(x, y):
            return True
        return bool(self.blocked[y, x])

    def is_walkable(self, x: int, y: int) -> bool:
        """在界内且不是障碍。"""
        return self.in_bounds(x, y) and not bool(self.blocked[y, x])

    def elevation_at(self, x: int, y: int) -> float:
        if not self.in_bounds(x, y):
            raise IndexError(f"格子越界: ({x}, {y})")
        return float(self.elevation[y, x])

    def terrain_at(self, x: int, y: int) -> float:
        if not self.in_bounds(x, y):
            raise IndexError(f"格子越界: ({x}, {y})")
        return float(self.terrain_cost[y, x])

    def cell_to_world(self, x: int, y: int) -> tuple[float, float]:
        """网格坐标 → 世界坐标（格子中心）。"""
        return (self.origin[0] + int(x) * self.cell_size,
                self.origin[1] + int(y) * self.cell_size)

    def world_to_cell(self, wx: float, wy: float) -> Cell:
        """世界坐标 → 离它最近的格子的网格坐标。"""
        x = int(math.floor((float(wx) - self.origin[0]) / self.cell_size + 0.5))
        y = int(math.floor((float(wy) - self.origin[1]) / self.cell_size + 0.5))
        return (x, y)

    # ── 路点 / 特殊点 ──────────────────────────────────────────────────
    def add_waypoint(self, wp: Waypoint) -> None:
        """加路点；同 id 覆盖。"""
        if not wp.id:
            raise ValueError("路点 id 不能为空")
        self.waypoints[wp.id] = wp

    def add_special(self, sp: SpecialPoint) -> None:
        self.specials.append(sp)

    def resolve(self, ref: Any) -> Cell:
        """把「起点/终点引用」解析成格子坐标。

        支持三种写法：格子 ``(x, y)``、路点 id（str）、``Waypoint`` 对象。
        """
        if isinstance(ref, Waypoint):
            return ref.cell
        if isinstance(ref, str):
            if ref not in self.waypoints:
                raise KeyError(f"未知路点 id: {ref!r}")
            return self.waypoints[ref].cell
        return as_cell(ref)

    def validate(self) -> list[str]:
        """检查路点 / 特殊点是否落在可走格子上，返回问题列表（空 = 没问题）。"""
        problems: list[str] = []
        for wp in self.waypoints.values():
            if not self.in_bounds(*wp.cell):
                problems.append(f"路点 {wp.id!r} 越界: {wp.cell}")
            elif self.is_blocked(*wp.cell):
                problems.append(f"路点 {wp.id!r} 在障碍上: {wp.cell}")
        for i, sp in enumerate(self.specials):
            tag = f"specials[{i}] {sp.kind or 'jump'}@({sp.x}, {sp.y})"
            if not self.in_bounds(*sp.cell):
                problems.append(f"{tag} 起点越界")
            elif self.is_blocked(*sp.cell):
                problems.append(f"{tag} 起点是障碍")
            if sp.to is not None:
                if not self.in_bounds(*sp.to):
                    problems.append(f"{tag} 目标越界: {sp.to}")
                elif self.is_blocked(*sp.to):
                    problems.append(f"{tag} 目标是障碍: {sp.to}")
                elif sp.to == sp.cell:
                    problems.append(f"{tag} 目标就是自己")
            if sp.cost is not None and (not math.isfinite(sp.cost) or sp.cost < 0):
                problems.append(f"{tag} cost 非法: {sp.cost!r}")
        return problems

    # ── JSON 读写 ───────────────────────────────────────────────────────
    def to_dict(self) -> dict[str, Any]:
        """转成可 JSON 序列化的字典。``terrain_cost`` 全 1 时不写（省体积）。"""
        d: dict[str, Any] = {
            "format": GRID_FORMAT,
            "version": GRID_VERSION,
            "name": self.name,
            "cell_size": self.cell_size,
            "origin": [self.origin[0], self.origin[1]],
            "width": int(self.width),
            "height": int(self.height),
            "elevation": [[float(v) for v in row] for row in self.elevation],
            "blocked": [[bool(v) for v in row] for row in self.blocked],
        }
        if np.any(self.terrain_cost != 1.0):
            d["terrain_cost"] = [[float(v) for v in row] for row in self.terrain_cost]
        d["waypoints"] = [wp.to_dict() for wp in self.waypoints.values()]
        d["specials"] = [sp.to_dict() for sp in self.specials]
        return d

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "NavGrid":
        if not isinstance(data, Mapping):
            raise ValueError("导航网格 JSON 顶层必须是对象")
        fmt = data.get("format")
        if fmt is not None and fmt != GRID_FORMAT:
            raise ValueError(
                f"不是导航网格: format={fmt!r}（期望 {GRID_FORMAT!r}）")
        for key in ("width", "height", "elevation"):
            if key not in data:
                raise ValueError(f"导航网格缺少字段: {key}")

        width = int(data["width"])
        height = int(data["height"])
        elevation = np.asarray(data["elevation"], dtype=np.float64)

        if "blocked" in data:
            blocked = np.asarray(data["blocked"], dtype=bool)
        elif "walkable" in data:
            # 兼容另一种写法：walkable=true 表示可走
            blocked = ~np.asarray(data["walkable"], dtype=bool)
        else:
            blocked = None

        terrain_raw = data.get("terrain_cost")
        terrain_cost = None if terrain_raw is None else np.asarray(terrain_raw, dtype=np.float64)

        waypoints = [Waypoint.from_dict(w) for w in (data.get("waypoints") or [])]
        specials = [SpecialPoint.from_dict(s) for s in (data.get("specials") or [])]
        origin = data.get("origin", (0.0, 0.0))
        if not isinstance(origin, (list, tuple)) or len(origin) != 2:
            raise ValueError(f"origin 应为 [x, y]: {origin!r}")

        return cls(
            width=width,
            height=height,
            elevation=elevation,
            blocked=blocked,
            terrain_cost=terrain_cost,
            name=str(data.get("name", "")),
            cell_size=float(data.get("cell_size", 1.0)),
            origin=(float(origin[0]), float(origin[1])),
            waypoints=waypoints,
            specials=specials,
        )

    def save(self, path: str) -> str:
        """写 JSON 文件（UTF-8，自动建目录），返回实际路径。"""
        path = os.fspath(path)
        parent = os.path.dirname(os.path.abspath(path))
        os.makedirs(parent, exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            json.dump(self.to_dict(), f, ensure_ascii=False, indent=2)
            f.write("\n")
        return path

    @classmethod
    def load(cls, path: str) -> "NavGrid":
        with open(path, "r", encoding="utf-8") as f:
            return cls.from_dict(json.load(f))
