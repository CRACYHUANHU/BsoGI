"""朝向 / 方向换算：把视觉模块的「屏幕朝向角」换成网格方向。

约定
----
**视觉模块给的角度**（``bso_gi.vision.minimap.MinimapPose.heading_deg``）：
``0° = 屏幕正上方``，顺时针为正（90° = 右，180° = 下，270° = 左）。

**网格方向**（见 grid.py）：``+x = 右（东）``，``+y = 下（南）``，所以北 = ``(0, -1)``。
``heading_to_vector(0) == (0, -1)``。

小地图可能被旋转（游戏里「锁定方向」模式时地图会跟着角色转）。用
``map_rotation_deg`` 表示**小地图图像的上方对应网格的哪个朝向**：
北朝上 = 0°；小地图上方 = 网格东 = 90°。于是::

    网格朝向 = 屏幕朝向 + map_rotation_deg   (mod 360)

反向：``网格朝向 → 屏幕朝向`` 减去 ``map_rotation_deg``。

「屏幕方向」还有另一种含义：**按 W/A/S/D 往哪走**。以角色（小地图箭头）
朝向为基准，``input_deg``：0 = 前进（W，屏幕上方），90 = 右（D），
180 = 后退（S），270 = 左（A）。于是::

    网格朝向 = 角色屏幕朝向 + input_deg + map_rotation_deg

这些就是本模块提供的「屏幕方向 → 网格方向」接口。视觉模块的朝向角
可以直接用 ``heading_from_pose(pose)`` 取出来（duck-typing，不 import
视觉模块，也不依赖 cv2）。

用法::

    from bso_gi.navigation.heading import HeadingConverter, heading_from_pose

    conv = HeadingConverter(map_rotation_deg=0.0)
    h = heading_from_pose(pose)             # MinimapPose.heading_deg，取不到为 None
    if h is not None:
        dx, dy = conv.face_vector(h)        # 面朝哪个网格方向（单位向量）
        step = conv.face_step(h)            # 最接近的 8 邻域格子方向，给 A* 用
        turn = conv.turn_to_step(0.0, 1, 0) # 要往网格东走，屏幕朝向要转 +90°
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Mapping, Optional

Cell = tuple[int, int]

#: 8 邻域方向，按朝向角每 45° 一个：北 → 东北 → 东 → …（顺时针）
DIRECTIONS_8: tuple[Cell, ...] = (
    (0, -1),   # 0°   北（屏幕上方）
    (1, -1),   # 45°  东北
    (1, 0),    # 90°  东
    (1, 1),    # 135° 东南
    (0, 1),    # 180° 南（屏幕下方）
    (-1, 1),   # 225° 西南
    (-1, 0),   # 270° 西
    (-1, -1),  # 315° 西北
)


def normalize_deg(angle_deg: float) -> float:
    """把角度归一化到 ``[0, 360)``。"""
    return float(angle_deg) % 360.0


def heading_to_vector(heading_deg: float) -> tuple[float, float]:
    """朝向角 → 网格方向单位向量（0° = 北 = ``(0, -1)``，顺时针）。"""
    r = math.radians(float(heading_deg))
    return (math.sin(r), -math.cos(r))


def vector_to_heading(dx: float, dy: float) -> float:
    """网格方向向量 → 朝向角（度，``[0, 360)``）。零向量抛 ValueError。"""
    dx = float(dx)
    dy = float(dy)
    if abs(dx) < 1e-12 and abs(dy) < 1e-12:
        raise ValueError("零向量没有朝向")
    return math.degrees(math.atan2(dx, -dy)) % 360.0


def step_to_heading(dx: float, dy: float) -> float:
    """一格的方向（如 ``(1, 0)``）→ 朝向角。等价于 ``vector_to_heading``。"""
    return vector_to_heading(dx, dy)


def heading_to_step(heading_deg: float) -> Cell:
    """朝向角 → 最接近的 8 邻域格子方向（用来把朝向量化成一步）。"""
    k = int(math.floor(normalize_deg(heading_deg) / 45.0 + 0.5)) % 8
    return DIRECTIONS_8[k]


def shortest_turn(current_deg: float, target_deg: float) -> float:
    """从当前朝向转到目标朝向的最短转角（度），顺时针为正，范围 (-180, 180]。"""
    d = (float(target_deg) - float(current_deg)) % 360.0
    if d > 180.0:
        d -= 360.0
    return d


def screen_heading_to_grid_heading(heading_deg: float, map_rotation_deg: float = 0.0) -> float:
    """视觉模块的屏幕朝向角 → 网格朝向角。"""
    return (float(heading_deg) + float(map_rotation_deg)) % 360.0


def grid_heading_to_screen_heading(grid_heading_deg: float, map_rotation_deg: float = 0.0) -> float:
    """网格朝向角 → 屏幕朝向角（反向换算）。"""
    return (float(grid_heading_deg) - float(map_rotation_deg)) % 360.0


def input_to_grid_heading(input_deg: float, facing_deg: float, map_rotation_deg: float = 0.0) -> float:
    """按 W/A/S/D 的屏幕方向 → 网格朝向角。

    Args:
        input_deg: 相对角色朝向的输入方向。0 = 前进（W），90 = 右（D），
            180 = 后退（S），270 = 左（A）。
        facing_deg: 视觉模块给的角色屏幕朝向角。
        map_rotation_deg: 小地图上方对应的网格朝向。

    Returns:
        网格朝向角（``[0, 360)``）。
    """
    return (float(input_deg) + float(facing_deg) + float(map_rotation_deg)) % 360.0


def heading_from_pose(pose: Any) -> Optional[float]:
    """从视觉模块的定位结果里取朝向角（拿不到返回 None）。

    支持带 ``heading_deg`` 属性的对象（如 ``MinimapPose``）或带同名键的
    dict。这里只做 duck-typing，不 import ``bso_gi.vision``，所以导航模块
    不依赖 cv2 / 视觉代码。
    """
    if pose is None:
        return None
    value = getattr(pose, "heading_deg", None)
    if value is None and isinstance(pose, Mapping):
        value = pose.get("heading_deg")
    if value is None:
        return None
    try:
        return normalize_deg(float(value))
    except (TypeError, ValueError):
        return None


@dataclass
class HeadingConverter:
    """屏幕朝向与网格方向之间的换算器（只差一个小地图旋转角）。

    Args:
        map_rotation_deg: 小地图图像「上方」对应的网格朝向（度）。
            地图北朝上时为 0；小地图上方 = 网格东时为 90。
    """

    map_rotation_deg: float = 0.0

    def to_grid_heading(self, screen_heading_deg: float) -> float:
        """角色屏幕朝向 → 网格朝向。"""
        return screen_heading_to_grid_heading(screen_heading_deg, self.map_rotation_deg)

    def to_screen_heading(self, grid_heading_deg: float) -> float:
        """网格朝向 → 角色屏幕朝向。"""
        return grid_heading_to_screen_heading(grid_heading_deg, self.map_rotation_deg)

    def face_vector(self, screen_heading_deg: float) -> tuple[float, float]:
        """角色屏幕朝向 → 网格单位向量（如 ``(1, 0)`` 表示朝网格东）。"""
        return heading_to_vector(self.to_grid_heading(screen_heading_deg))

    def face_step(self, screen_heading_deg: float) -> Cell:
        """角色屏幕朝向 → 最接近的 8 邻域格子方向。"""
        return heading_to_step(self.to_grid_heading(screen_heading_deg))

    def move_heading(self, input_deg: float, screen_heading_deg: float) -> float:
        """按屏幕方向键（相对朝向）→ 网格朝向角（角色会往哪走）。"""
        return input_to_grid_heading(input_deg, screen_heading_deg, self.map_rotation_deg)

    def move_vector(self, input_deg: float, screen_heading_deg: float) -> tuple[float, float]:
        """按屏幕方向键 → 网格单位向量（角色会往哪走）。"""
        return heading_to_vector(self.move_heading(input_deg, screen_heading_deg))

    def turn_to_step(
        self,
        current_screen_heading_deg: float,
        dx: float,
        dy: float,
    ) -> float:
        """要沿网格方向 ``(dx, dy)`` 走，当前屏幕朝向需要转多少度。

        顺时针为正，范围 (-180, 180]。比如当前位置朝北（0°）、下一步要
        往网格东走，返回 +90°：右转即可。
        """
        target_screen = self.to_screen_heading(step_to_heading(dx, dy))
        return shortest_turn(current_screen_heading_deg, target_screen)
