"""底图世界坐标标定 + WorldMap：小地图定位 → 世界坐标（米）+ 朝向。

底图（小地图拼图）是像素坐标系；世界坐标是米，供 NavGrid / 路线使用。
``MapCalibration`` 描述两者的换算（原点、比例、旋转）：:

    world = origin + R(rotation) · pixel · meters_per_pixel

``WorldMap`` 把底图、标定、定位器、可选导航网格绑在一起，支持
``save(dir)`` / ``load(path)``（``base.npz`` + ``map.json`` + 可选 ``grid.json``）。

用法::

    wmap = WorldMap.load("maps/main_area")
    pose = wmap.locate(frame)          # WorldPose 或 None
    cell = wmap.cell_of(pose)          # 对应的 NavGrid 格子
"""
from __future__ import annotations

import hashlib
import json
import math
import os
from dataclasses import dataclass, field
from typing import Any, Mapping, Optional

import numpy as np

from ..vision.minimap import MinimapConfig, MiniMapLocator
from .grid import NavGrid
from .heading import normalize_deg

WORLD_MAP_VERSION = 1
META_NAME = "map.json"
BASE_NAME = "base.npz"
GRID_NAME = "grid.json"


def _finite(v: Any, name: str) -> float:
    try:
        f = float(v)
    except (TypeError, ValueError):
        raise ValueError(f"{name} 必须是数字: {v!r}") from None
    if not math.isfinite(f):
        raise ValueError(f"{name} 必须是有限数: {v!r}")
    return f


@dataclass
class MapCalibration:
    """底图像素 ↔ 世界（米）的换算。

    Args:
        origin_x, origin_y: 底图像素 (0, 0) 对应的世界坐标。
        meters_per_pixel: 底图 1 像素 = 多少米（> 0）。
        rotation_deg: 底图坐标轴相对世界坐标轴的旋转（顺时针为正，度）。
    """

    origin_x: float = 0.0
    origin_y: float = 0.0
    meters_per_pixel: float = 1.0
    rotation_deg: float = 0.0

    def __post_init__(self) -> None:
        self.origin_x = _finite(self.origin_x, "origin_x")
        self.origin_y = _finite(self.origin_y, "origin_y")
        self.meters_per_pixel = _finite(self.meters_per_pixel, "meters_per_pixel")
        if self.meters_per_pixel <= 0:
            raise ValueError(f"meters_per_pixel 必须为正: {self.meters_per_pixel!r}")
        self.rotation_deg = _finite(self.rotation_deg, "rotation_deg")

    def pixel_to_world(self, px: float, py: float) -> tuple[float, float]:
        dx = (float(px) - 0.0) * self.meters_per_pixel
        dy = (float(py) - 0.0) * self.meters_per_pixel
        r = math.radians(self.rotation_deg)
        c, s = math.cos(r), math.sin(r)
        return (self.origin_x + dx * c - dy * s,
                self.origin_y + dx * s + dy * c)

    def world_to_pixel(self, wx: float, wy: float) -> tuple[float, float]:
        dx = float(wx) - self.origin_x
        dy = float(wy) - self.origin_y
        r = math.radians(self.rotation_deg)
        c, s = math.cos(r), math.sin(r)
        px = (dx * c + dy * s) / self.meters_per_pixel
        py = (-dx * s + dy * c) / self.meters_per_pixel
        return (px, py)

    def to_dict(self) -> dict[str, float]:
        return {"origin_x": self.origin_x, "origin_y": self.origin_y,
                "meters_per_pixel": self.meters_per_pixel,
                "rotation_deg": self.rotation_deg}

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "MapCalibration":
        if not isinstance(data, Mapping):
            raise ValueError("标定数据必须是对象")
        return cls(origin_x=data.get("origin_x", 0.0),
                   origin_y=data.get("origin_y", 0.0),
                   meters_per_pixel=data.get("meters_per_pixel", 1.0),
                   rotation_deg=data.get("rotation_deg", 0.0))


@dataclass
class WorldPose:
    """小地图定位得到的世界位姿（米 / 度）。"""

    x: float
    y: float
    heading_deg: float = 0.0
    px: float = 0.0
    py: float = 0.0
    confidence: float = 0.0
    inliers: int = 0
    scale: float = 1.0

    def describe(self) -> str:
        return (f"世界 ({self.x:.1f}, {self.y:.1f})m 朝向 {self.heading_deg:.1f}° "
                f"像素 ({self.px:.0f}, {self.py:.0f}) 置信 {self.confidence:.2f} "
                f"inliers={self.inliers}")

    def to_dict(self) -> dict[str, Any]:
        return {"x": self.x, "y": self.y, "heading_deg": self.heading_deg,
                "px": self.px, "py": self.py, "confidence": self.confidence,
                "inliers": self.inliers, "scale": self.scale}

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "WorldPose":
        return cls(x=float(data["x"]), y=float(data["y"]),
                   heading_deg=float(data.get("heading_deg", 0.0)),
                   px=float(data.get("px", 0.0)), py=float(data.get("py", 0.0)),
                   confidence=float(data.get("confidence", 0.0)),
                   inliers=int(data.get("inliers", 0)), scale=float(data.get("scale", 1.0)))


def image_version(image: np.ndarray) -> str:
    """底图内容指纹（前 16 位十六进制）。"""
    arr = np.ascontiguousarray(image)
    return hashlib.sha256(arr.tobytes()).hexdigest()[:16]


class WorldMap:
    """底图 + 标定 + 小地图定位器 + 可选导航网格。"""

    def __init__(self, name: str, image: np.ndarray,
                 cfg: Optional[MinimapConfig] = None,
                 calibration: Optional[MapCalibration] = None,
                 grid: Optional[NavGrid] = None,
                 grid_file: str = ""):
        if image is None or getattr(image, "ndim", 0) != 3:
            raise ValueError("WorldMap 需要一张 BGR 底图")
        self.name = str(name or "map")
        self.image = image
        self.cfg = cfg or MinimapConfig()
        self.calibration = calibration or MapCalibration()
        self.grid = grid
        self.grid_file = str(grid_file or "")
        self.version = image_version(image)
        self.locator = MiniMapLocator(image, self.cfg)

    # ── 定位 ────────────────────────────────────────────────────────────
    def locate(self, frame) -> Optional[WorldPose]:
        pose = self.locator.locate(frame)
        if pose is None:
            return None
        wx, wy = self.calibration.pixel_to_world(pose.x, pose.y)
        heading = normalize_deg(pose.heading_deg + self.calibration.rotation_deg)
        return WorldPose(x=float(wx), y=float(wy), heading_deg=float(heading),
                         px=float(pose.x), py=float(pose.y),
                         confidence=float(pose.confidence),
                         inliers=int(pose.inliers), scale=float(pose.scale))

    def cell_of(self, pose: Any) -> Optional[tuple[int, int]]:
        if self.grid is None or pose is None:
            return None
        return self.grid.world_to_cell(float(pose.x), float(pose.y))

    # ── 存取 ────────────────────────────────────────────────────────────
    def save(self, out_dir: str) -> str:
        """保存到目录：base.npz + map.json（+ grid.json）。返回目录。"""
        os.makedirs(out_dir, exist_ok=True)
        base_path = os.path.join(out_dir, BASE_NAME)
        self.locator.save(base_path)
        grid_name = ""
        if self.grid is not None:
            grid_name = GRID_NAME
            self.grid.save(os.path.join(out_dir, grid_name))
        meta = {
            "format": "bso-world-map",
            "version": WORLD_MAP_VERSION,
            "name": self.name,
            "base_version": self.version,
            "image_size": [int(self.image.shape[1]), int(self.image.shape[0])],
            "calibration": self.calibration.to_dict(),
            "grid": grid_name,
        }
        with open(os.path.join(out_dir, META_NAME), "w", encoding="utf-8") as fh:
            json.dump(meta, fh, ensure_ascii=False, indent=2)
        return out_dir

    @classmethod
    def load(cls, path: str) -> "WorldMap":
        """从目录（或 base.npz 路径）加载。"""
        if os.path.isdir(path):
            base = os.path.join(path, BASE_NAME)
            meta_path = os.path.join(path, META_NAME)
            folder = path
        else:
            base = path
            stem, _ext = os.path.splitext(path)
            meta_path = stem + ".json"
            if not os.path.exists(meta_path) and os.path.basename(base) == BASE_NAME:
                meta_path = os.path.join(os.path.dirname(path), META_NAME)
            folder = os.path.dirname(path)
        meta: dict[str, Any] = {}
        if os.path.exists(meta_path):
            with open(meta_path, "r", encoding="utf-8") as fh:
                meta = json.load(fh)
        locator = MiniMapLocator.load(base)
        cal = MapCalibration.from_dict(meta.get("calibration") or {})
        grid = None
        grid_file = str(meta.get("grid") or "")
        if grid_file:
            gp = grid_file if os.path.isabs(grid_file) else os.path.join(folder, grid_file)
            if os.path.exists(gp):
                grid = NavGrid.load(gp)
        name = str(meta.get("name") or os.path.splitext(os.path.basename(base))[0])
        return cls(name=name, image=locator.base, cfg=locator.cfg, calibration=cal,
                   grid=grid, grid_file=grid_file)
