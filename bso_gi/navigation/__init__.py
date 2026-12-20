"""导航模块：高程感知的 2D 网格 + A* 寻路 + 路线 JSON + 朝向换算。

纯 Python + numpy，不读游戏内存、不碰窗口；输入只有导航网格 JSON 和
（视觉模块给的）朝向角。

用法::

    from bso_gi.navigation import NavGrid, SearchOptions, find_route

    grid = NavGrid.load("maps/main_area.json")
    route = find_route(grid, (10, 20), "camp")   # 起点/终点可写格子或路点 id
    if route is not None:
        route.save("logs/route.json")

    from bso_gi.navigation import HeadingConverter, heading_from_pose
    conv = HeadingConverter(map_rotation_deg=0.0)
    h = heading_from_pose(pose)                  # MinimapPose.heading_deg 或 None
    if h is not None:
        step = conv.face_step(h)                 # 最接近的 8 邻域方向

数据格式见 ``bso_gi/navigation/README.md``。
"""
from __future__ import annotations

from .astar import SearchOptions, astar, find_path, find_route
from .grid import GRID_FORMAT, GRID_VERSION, Cell, NavGrid, SpecialPoint, Waypoint
from .heading import (
    DIRECTIONS_8,
    HeadingConverter,
    grid_heading_to_screen_heading,
    heading_from_pose,
    heading_to_step,
    heading_to_vector,
    input_to_grid_heading,
    normalize_deg,
    screen_heading_to_grid_heading,
    shortest_turn,
    step_to_heading,
    vector_to_heading,
)
from .route import ROUTE_FORMAT, ROUTE_VERSION, Route, RouteStep
from .grid_builder import build_grid_from_map
from .worldmap import MapCalibration, WorldMap, WorldPose

__all__ = [
    # 数据模型
    "GRID_FORMAT", "GRID_VERSION", "Cell", "NavGrid", "Waypoint", "SpecialPoint",
    # 路线
    "ROUTE_FORMAT", "ROUTE_VERSION", "Route", "RouteStep",
    # 底图与小地图定位
    "WorldMap", "WorldPose", "MapCalibration", "build_grid_from_map",
    # 寻路
    "SearchOptions", "find_route", "find_path", "astar",
    # 朝向换算
    "DIRECTIONS_8", "HeadingConverter", "heading_from_pose",
    "heading_to_vector", "vector_to_heading", "step_to_heading",
    "heading_to_step", "shortest_turn", "normalize_deg",
    "screen_heading_to_grid_heading", "grid_heading_to_screen_heading",
    "input_to_grid_heading",
]
