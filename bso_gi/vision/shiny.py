"""闪光奇波检测（经典 CV：亮金色星芒/光点）与双视角确认。

YOLO 权重还没有，这里先用颜色 + 连通域：视野和小地图两个视角各自检测，
同一视角连续多帧命中且位置不跳变，才算「确认」——单帧反光不算数。
两个视角共用一套阈值，但确认历史互相独立。

用法::

    watcher = ShinyWatcher(ShinyConfig(minimap_region=(24, 24, 200, 200)))
    hit = watcher.feed(frame, time.monotonic())   # 确认返回 ShinyHit，否则 None
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Optional

import cv2
import numpy as np

#: 两个视角：小地图（图标）和主视野（画面里的星芒）
VIEWS: tuple[str, ...] = ("minimap", "field")


@dataclass(frozen=True)
class ShinyHit:
    """一次闪光候选/确认结果。坐标是客户区像素。"""

    view: str = "field"
    x: float = 0.0
    y: float = 0.0
    w: int = 0
    h: int = 0
    area: int = 0
    score: float = 0.0

    @property
    def center(self) -> tuple[float, float]:
        return (self.x + self.w / 2.0, self.y + self.h / 2.0)

    def describe(self) -> str:
        return (f"[{self.view}] ({self.x:.0f},{self.y:.0f}) {self.w}x{self.h} "
                f"面积 {self.area} 分 {self.score:.2f}")


@dataclass
class ShinyConfig:
    """颜色与区域参数（HSV 是 OpenCV 的 0-179 / 0-255 / 0-255 标度）。"""

    #: 亮金色（星芒/金色图标）
    hsv_lo: tuple[int, int, int] = (15, 70, 190)
    hsv_hi: tuple[int, int, int] = (40, 255, 255)
    min_area: int = 12
    max_area: int = 4000
    #: 小地图客户区坐标 x,y,w,h（field 视角会把这四块从画面里剔掉）
    minimap_region: tuple[int, int, int, int] = (24, 24, 200, 200)


@dataclass
class ShinyConfirmConfig:
    """多帧确认：同一视角、时间窗内、位置不跳变。"""

    span: float = 0.65
    frames_required: int = 2
    history: int = 3
    max_shift_field: float = 48.0
    max_shift_minimap: float = 16.0

    def max_shift(self, view: str) -> float:
        return self.max_shift_minimap if view == "minimap" else self.max_shift_field


class ShinyDetector:
    """单帧检测：HSV 亮金色 → 连通域 → 取最大的合格块。"""

    def __init__(self, cfg: Optional[ShinyConfig] = None):
        self.cfg = cfg or ShinyConfig()

    def _mask(self, img: np.ndarray, view: str) -> Optional[tuple[np.ndarray, int, int]]:
        h, w = img.shape[:2]
        hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
        m = cv2.inRange(hsv, np.array(self.cfg.hsv_lo, np.uint8),
                        np.array(self.cfg.hsv_hi, np.uint8))
        rx, ry, rw, rh = (int(v) for v in self.cfg.minimap_region)
        if view == "minimap":
            x0, y0 = max(0, rx), max(0, ry)
            x1, y1 = min(w, rx + rw), min(h, ry + rh)
            if x1 - x0 < 8 or y1 - y0 < 8:
                return None
            out = np.zeros_like(m)
            out[y0:y1, x0:x1] = m[y0:y1, x0:x1]
            m = out
            ox, oy = 0, 0
        else:
            x0, y0 = max(0, rx), max(0, ry)
            x1, y1 = min(w, rx + rw), min(h, ry + rh)
            if x1 > x0 and y1 > y0:
                m[y0:y1, x0:x1] = 0
            ox, oy = 0, 0
        kernel = np.ones((3, 3), np.uint8)
        m = cv2.morphologyEx(m, cv2.MORPH_OPEN, kernel)
        return m, ox, oy

    def detect(self, frame, view: str = "field") -> Optional[ShinyHit]:
        img = getattr(frame, "image", frame)
        if img is None or getattr(img, "ndim", 0) != 3:
            return None
        offset = getattr(frame, "offset", (0, 0)) or (0, 0)
        got = self._mask(img, view)
        if got is None:
            return None
        mask, _, _ = got
        n, _labels, stats, _cents = cv2.connectedComponentsWithStats(mask, connectivity=8)
        best = None
        best_area = 0
        for i in range(1, n):
            area = int(stats[i, cv2.CC_STAT_AREA])
            if area < self.cfg.min_area or area > self.cfg.max_area:
                continue
            if area > best_area:
                best_area = area
                best = i
        if best is None:
            return None
        x = int(stats[best, cv2.CC_STAT_LEFT]) + int(offset[0])
        y = int(stats[best, cv2.CC_STAT_TOP]) + int(offset[1])
        bw = int(stats[best, cv2.CC_STAT_WIDTH])
        bh = int(stats[best, cv2.CC_STAT_HEIGHT])
        score = float(min(1.0, best_area / max(1.0, float(self.cfg.min_area * 4))))
        return ShinyHit(view=view, x=float(x), y=float(y), w=bw, h=bh,
                        area=best_area, score=score)


class ShinyConfirmation:
    """同一视角多帧确认；确认一次后该视角进入「已上报」直到 reset()。"""

    def __init__(self, cfg: Optional[ShinyConfirmConfig] = None):
        self.cfg = cfg or ShinyConfirmConfig()
        self._hist: dict[str, list[tuple[float, float, float]]] = {v: [] for v in VIEWS}
        self._reported: dict[str, bool] = {v: False for v in VIEWS}
        self._confirm_at: dict[str, float] = {}

    def update(self, view: str, hit: Optional[ShinyHit], now: float) -> bool:
        """喂一帧的检测结果；确认当帧返回 True（同一段闪光只返回一次）。"""
        hist = self._hist.setdefault(view, [])
        keep = [e for e in hist if now - e[0] <= self.cfg.span + 1e-9]
        hist[:] = keep[-(self.cfg.history - 1):] if self.cfg.history > 1 else []
        if hit is None:
            return False
        cx, cy = hit.center
        hist.append((float(now), float(cx), float(cy)))
        if len(hist) > self.cfg.history:
            del hist[:len(hist) - self.cfg.history]
        if self._reported.get(view):
            return False
        limit = self.cfg.max_shift(view)
        hits = [e for e in hist
                if now - e[0] <= self.cfg.span + 1e-9
                and math.hypot(e[1] - cx, e[2] - cy) <= limit]
        if len(hits) >= max(1, self.cfg.frames_required):
            self._reported[view] = True
            self._confirm_at[view] = float(now)
            return True
        return False

    def confirmed(self, view: Optional[str] = None) -> bool:
        if view is not None:
            return bool(self._reported.get(view))
        return any(self._reported.values())

    def reset(self, view: Optional[str] = None) -> None:
        """清历史；view 为空 = 两个视角都清（继续路线 / 到点后调用）。"""
        for v in (VIEWS if view is None else (view,)):
            self._hist[v] = []
            self._reported[v] = False
            self._confirm_at.pop(v, None)


class ShinyWatcher:
    """检测 + 确认的组合入口：每次喂一帧，两个视角都看。"""

    def __init__(self, cfg: Optional[ShinyConfig] = None,
                 confirm: Optional[ShinyConfirmation] = None,
                 detector: Optional[ShinyDetector] = None):
        self.cfg = cfg or ShinyConfig()
        self.detector = detector or ShinyDetector(self.cfg)
        self.confirm = confirm or ShinyConfirmation()

    def feed(self, frame, now: float) -> Optional[ShinyHit]:
        for view in VIEWS:
            hit = self.detector.detect(frame, view=view)
            if self.confirm.update(view, hit, now):
                return hit
        return None

    def reset(self, view: Optional[str] = None) -> None:
        self.confirm.reset(view)
