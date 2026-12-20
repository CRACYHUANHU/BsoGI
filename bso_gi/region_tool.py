"""区域标定小工具（纯逻辑）：把拖选的起止点归一化成 x,y,w,h。"""
from __future__ import annotations

from typing import Iterable


def normalize_region(x0: int, y0: int, x1: int, y1: int) -> tuple[int, int, int, int]:
    """任意方向的起止点 → (x, y, w, h)，保证 x/y 为左上角且宽高 >= 0。"""
    x = min(int(x0), int(x1))
    y = min(int(y0), int(y1))
    w = abs(int(x1) - int(x0))
    h = abs(int(y1) - int(y0))
    return x, y, w, h


def format_region(x0: int, y0: int, x1: int, y1: int) -> str:
    x, y, w, h = normalize_region(x0, y0, x1, y1)
    return f"{x},{y},{w},{h}"


def clamp_region(x: int, y: int, w: int, h: int, width: int, height: int) -> tuple[int, int, int, int]:
    """把区域裁进 (width, height) 画布内。"""
    x0 = max(0, min(int(x), int(width)))
    y0 = max(0, min(int(y), int(height)))
    x1 = max(x0, min(int(x) + max(0, int(w)), int(width)))
    y1 = max(y0, min(int(y) + max(0, int(h)), int(height)))
    return x0, y0, x1 - x0, y1 - y0


def region_from_points(points: Iterable[tuple[int, int]]) -> tuple[int, int, int, int]:
    pts = list(points)
    if not pts:
        return 0, 0, 0, 0
    xs = [int(p[0]) for p in pts]
    ys = [int(p[1]) for p in pts]
    return min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys)
