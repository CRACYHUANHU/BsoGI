"""从底图 + 可走掩码构建 NavGrid。

底图是像素分辨率；网格每格覆盖 ``cell_px × cell_px`` 像素：

- 可走格：格内可走像素占比 ≥ 0.5；
- 高程：格内高程像素均值（米）；
- 地形代价：格内代价像素均值（默认 1.0）；
- 世界坐标：格子中心经 ``WorldMap.calibration`` 换成米。

要求底图标定旋转为 0（网格轴与世界轴对齐）；旋转的底图先转正再建网格。
"""
from __future__ import annotations

from typing import Any, Iterable, Optional

import numpy as np

from .grid import NavGrid


def build_grid_from_map(wmap: Any, walkable: Any, *,
                        elevation: Any = None,
                        cell_px: int = 8,
                        terrain_cost: Any = None,
                        name: str = "",
                        waypoints: Optional[Iterable[Any]] = None,
                        specials: Optional[Iterable[Any]] = None) -> NavGrid:
    """把 ``WorldMap`` 的底图与可走掩码压成 ``NavGrid``。"""
    cal = wmap.calibration
    if abs(float(cal.rotation_deg)) > 1e-6:
        raise ValueError("build_grid_from_map 要求标定 rotation_deg=0（先转正底图）")
    cell_px = int(cell_px)
    if cell_px <= 0:
        raise ValueError(f"cell_px 必须为正: {cell_px}")
    img = wmap.image
    h, w = int(img.shape[0]), int(img.shape[1])
    walk = np.asarray(walkable, dtype=bool)
    if walk.shape != (h, w):
        raise ValueError(f"walkable 形状应为 ({h}, {w})，实际 {walk.shape}")
    cw, ch = w // cell_px, h // cell_px
    if cw <= 0 or ch <= 0:
        raise ValueError(f"底图过小: {w}x{h} 放不下 {cell_px}px 的格子")
    hh, ww = ch * cell_px, cw * cell_px

    frac = walk[:hh, :ww].reshape(ch, cell_px, cw, cell_px).mean(axis=(1, 3))
    blocked = frac < 0.5

    if elevation is None:
        elev = np.zeros((ch, cw), dtype=np.float64)
    else:
        e = np.asarray(elevation, dtype=np.float64)
        if e.shape != (h, w):
            raise ValueError(f"elevation 形状应为 ({h}, {w})，实际 {e.shape}")
        elev = e[:hh, :ww].reshape(ch, cell_px, cw, cell_px).mean(axis=(1, 3))

    terrain = None
    if terrain_cost is not None:
        t = np.asarray(terrain_cost, dtype=np.float64)
        if t.shape != (h, w):
            raise ValueError(f"terrain_cost 形状应为 ({h}, {w})，实际 {t.shape}")
        terrain = t[:hh, :ww].reshape(ch, cell_px, cw, cell_px).mean(axis=(1, 3))

    ox, oy = cal.pixel_to_world(cell_px / 2.0, cell_px / 2.0)
    return NavGrid(
        cw, ch, elev, blocked=blocked, terrain_cost=terrain,
        name=str(name or wmap.name),
        cell_size=float(cell_px) * float(cal.meters_per_pixel),
        origin=(float(ox), float(oy)),
        waypoints=list(waypoints) if waypoints else None,
        specials=list(specials) if specials else None,
    )
