"""路线（寻路结果）的数据结构与 JSON 读写。

一条路线就是**从起点到终点的一串格子**，每个格子记着：
高程、世界坐标、进入这个格子做了什么（``walk`` / ``jump`` / ``zipline`` ...）、
这一步的代价、以及从起点到这里的累计代价。下游（任务脚本 / 输入模块）拿
``steps`` 逐格走；``action`` 不是 ``walk`` 的格子说明要按键跳 / 坐滑索。

JSON 结构见 ``bso_gi/navigation/README.md``。
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from typing import Any, Mapping

from .grid import as_cell

ROUTE_FORMAT = "bso-nav-route"
ROUTE_VERSION = 1


@dataclass
class RouteStep:
    """路线里的一步（一个格子）。

    Attributes:
        x, y: 格子坐标。
        elevation: 该格高程（米）。
        world: 该格中心的世界坐标 ``(wx, wy)``。
        action: 进入这一步的动作。起点是 ``"start"``，普通移动是
            ``"walk"``，其余来自特殊点的 ``kind``（如 ``"jump"``、``"zipline"``）。
        cost: 进入这一步的代价（起点为 0）。
        cumulative: 从起点到这一步的累计代价。
        label: 特殊点附带的名字（普通步为空串）。
    """

    x: int
    y: int
    elevation: float = 0.0
    world: tuple[float, float] = (0.0, 0.0)
    action: str = "walk"
    cost: float = 0.0
    cumulative: float = 0.0
    label: str = ""

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {
            "x": int(self.x),
            "y": int(self.y),
            "world": [float(self.world[0]), float(self.world[1])],
            "elevation": float(self.elevation),
            "action": self.action,
            "cost": float(self.cost),
            "cumulative": float(self.cumulative),
        }
        if self.label:
            d["label"] = self.label
        return d

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "RouteStep":
        if not isinstance(data, Mapping):
            raise ValueError("路线步骤必须是对象")
        for key in ("x", "y"):
            if key not in data:
                raise ValueError(f"路线步骤缺少字段 {key}: {data!r}")
        world_raw = data.get("world", (0.0, 0.0))
        if not isinstance(world_raw, (list, tuple)) or len(world_raw) != 2:
            raise ValueError(f"路线步骤 world 应为 [wx, wy]: {world_raw!r}")
        return cls(
            x=int(data["x"]),
            y=int(data["y"]),
            elevation=float(data.get("elevation", 0.0)),
            world=(float(world_raw[0]), float(world_raw[1])),
            action=str(data.get("action", "walk")),
            cost=float(data.get("cost", 0.0)),
            cumulative=float(data.get("cumulative", 0.0)),
            label=str(data.get("label", "")),
        )


@dataclass
class Route:
    """从起点到终点的一条路线。"""

    steps: list[RouteStep] = field(default_factory=list)
    grid: str = ""
    start: tuple[int, int] = (0, 0)
    goal: tuple[int, int] = (0, 0)
    total_cost: float = 0.0
    length: float = 0.0
    cell_size: float = 1.0

    @property
    def cells(self) -> list[tuple[int, int]]:
        """路线的格子坐标列表（含起点）。"""
        return [(s.x, s.y) for s in self.steps]

    @property
    def special_steps(self) -> list[RouteStep]:
        """需要特殊动作（非 walk / start）的步骤。"""
        return [s for s in self.steps if s.action not in ("walk", "start")]

    def __len__(self) -> int:
        return len(self.steps)

    def describe(self) -> str:
        """一行中文摘要（打日志用）。"""
        if not self.steps:
            return f"空路线（{self.grid}）"
        acts: dict[str, int] = {}
        for s in self.steps[1:]:
            if s.action != "walk":
                acts[s.action] = acts.get(s.action, 0) + 1
        extra = ("，特殊动作 " + "、".join(f"{k}×{v}" for k, v in acts.items())) if acts else ""
        return (f"路线 {self.start} → {self.goal}（{self.grid}）："
                f"{len(self.steps) - 1} 步，代价 {self.total_cost:.2f}，"
                f"水平距离 {self.length:.2f} 米{extra}")

    def to_dict(self) -> dict[str, Any]:
        return {
            "format": ROUTE_FORMAT,
            "version": ROUTE_VERSION,
            "grid": self.grid,
            "cell_size": float(self.cell_size),
            "start": [int(self.start[0]), int(self.start[1])],
            "goal": [int(self.goal[0]), int(self.goal[1])],
            "total_cost": float(self.total_cost),
            "length": float(self.length),
            "steps": [s.to_dict() for s in self.steps],
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "Route":
        if not isinstance(data, Mapping):
            raise ValueError("路线 JSON 顶层必须是对象")
        fmt = data.get("format")
        if fmt is not None and fmt != ROUTE_FORMAT:
            raise ValueError(
                f"不是路线: format={fmt!r}（期望 {ROUTE_FORMAT!r}）")
        raw_steps = data.get("steps")
        if raw_steps is None:
            raise ValueError("路线 JSON 缺少字段: steps")
        steps = [RouteStep.from_dict(s) for s in raw_steps]

        if "start" in data:
            start = as_cell(data["start"])
        elif steps:
            start = (steps[0].x, steps[0].y)
        else:
            start = (0, 0)
        if "goal" in data:
            goal = as_cell(data["goal"])
        elif steps:
            goal = (steps[-1].x, steps[-1].y)
        else:
            goal = (0, 0)

        total_cost = data.get("total_cost")
        if total_cost is None:
            total_cost = steps[-1].cumulative if steps else 0.0
        length = data.get("length")
        if length is None:
            length = 0.0
        return cls(
            steps=steps,
            grid=str(data.get("grid", "")),
            start=start,
            goal=goal,
            total_cost=float(total_cost),
            length=float(length),
            cell_size=float(data.get("cell_size", 1.0)),
        )

    def save(self, path: str) -> str:
        """写路线 JSON（UTF-8，自动建目录），返回实际路径。"""
        path = os.fspath(path)
        parent = os.path.dirname(os.path.abspath(path))
        os.makedirs(parent, exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            json.dump(self.to_dict(), f, ensure_ascii=False, indent=2)
            f.write("\n")
        return path

    @classmethod
    def load(cls, path: str) -> "Route":
        with open(path, "r", encoding="utf-8") as f:
            return cls.from_dict(json.load(f))
