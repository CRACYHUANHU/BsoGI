"""识别参考画布：把 1920×1080 参考坐标换算到当前窗口客户区的实际像素。

为什么需要
----------
模板图、OCR 搜索区、点击坐标都是照着 1920×1080 的截图采的。游戏窗口换成
1600×900、1280×720，或系统带 DPI 缩放，这些坐标就不能直接用了；按比例
折算到当前帧才是同一块 UI。这个模块只做坐标换算与裁切（纯 numpy，
不 import cv2），给模板匹配 / OCR / 点击提供统一的「参考区域 → 实际区域」。

换算公式
--------
最基本的比例换算（``anchor="stretch"``，横竖各自按比例缩）::

    x' = x × 帧宽 / 参考宽        w' = w × 帧宽 / 参考宽
    y' = y × 帧高 / 参考高        h' = h × 帧高 / 参考高

锚定模式（``"auto"`` / ``"top-left"`` / ``"top-right"`` / ``"bottom-left"`` /
``"bottom-right"`` / ``"center"``）先按**等比**缩放
``s = min(帧宽 / 参考宽, 帧高 / 参考高)`` 把整张参考画布缩到帧里放得下，
再按锚点贴到帧的对应边 / 角（余量留在另一侧）::

    x' = x × s + offset_x
    offset_x = 0                        （贴左）
             = (帧宽 - 参考宽 × s) / 2  （居中）
             = 帧宽 - 参考宽 × s        （贴右）

``y'`` 同理（上 / 中 / 下）。这与很多游戏 UI 的响应式布局一致：贴左的
元素在宽屏上仍贴左，贴右的仍贴右，居中的仍居中。

``auto`` 按参考包围盒（或点）**中心**落在 0.4 / 0.6 分区里的位置自动选边：
中心 < 0.4 → 贴左 / 上；> 0.6 → 贴右 / 下；[0.4, 0.6] → 居中。宽高比
一样时（1920×1080 → 1600×900、3840×2160）锚定与 stretch 结果完全一致。

搜索区扩展
----------
``expand``：换算后在实际像素上四周扩展，写 1 个数（四边）/
2 个数（左右、上下）/ 4 个数（左、上、右、下）。
``expand_percent``：按**当前帧**宽高算的比例（左右乘帧宽、上下乘帧高），
写法同上；给了它就忽略 ``expand``（写 0 表示不扩展）。
``expand`` / ``expand_percent`` 都不接受负数（会抛 ValueError）；要缩小
请直接对 Region 做运算。

（锚定与扩展的写法参考了同类开源助手「参考画布 + 搜索选项」的思路；
本模块是独立实现的纯坐标换算，不依赖任何外部库。）

边界
----
``to_actual_region(..., clamp=True)``（默认）把区域钳到帧内
``[0, 帧宽] × [0, 帧高]``（交集语义），完全在帧外时得到宽或高为 0 的
空区域；``crop()`` 遇到空区域返回 ``None``。

DPI
---
``Canvas`` 的 ``width`` / ``height`` 是**捕获帧的像素尺寸**（已经含 DPI 的
物理像素）。如果手上只有窗口客户区的逻辑尺寸（DPI 未感知进程读到的值），
用 ``Canvas.from_client_size(逻辑宽, 逻辑高, dpi_scale=...)`` 乘上缩放比
换成物理像素；``dpi_scale_for_window(hwnd)`` 可查窗口所在显示器的缩放
（1.0 / 1.25 / 1.5 …，查不到返回 1.0）。进程已经 Per-Monitor V2 DPI 感知
时 client 尺寸就是物理像素，dpi_scale 传 1.0 即可。

用法::

    from bso_gi.vision.canvas import Canvas

    canvas = Canvas.from_frame(frame)          # 当前帧的像素尺寸
    region = canvas.to_actual_region((760, 940, 400, 80), anchor="auto", expand=10)
    x, y, w, h = region.to_pixel_rect()        # 给 cv2.matchTemplate / OCR 的搜索区
    patch = canvas.crop(frame, (760, 940, 400, 80), anchor="auto", expand=10)

    # 或者不建 Canvas，直接对帧算：
    from bso_gi.vision.canvas import crop_reference_region
    patch = crop_reference_region(frame, (760, 940, 400, 80), anchor="auto", expand=10)
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from enum import Enum
from typing import Any, Optional

import numpy as np

#: 识别素材的参考画布尺寸（模板、搜索区、点击坐标都按这个采）
REFERENCE_WIDTH = 1920
REFERENCE_HEIGHT = 1080
REFERENCE_SIZE = (REFERENCE_WIDTH, REFERENCE_HEIGHT)

#: auto 锚定：中心归一化坐标低于 0.4 贴左/上，高于 0.6 贴右/下，中间居中
AUTO_LEFT_BAND = 0.4
AUTO_RIGHT_BAND = 0.6


class AnchorMode(str, Enum):
    """参考画布贴到当前帧的方式（值可直接写字符串）。"""

    STRETCH = "stretch"          # 横竖各自按比例缩（默认；等价于 参考坐标 × 实际/参考）
    AUTO = "auto"                # 按区域中心在 0.4/0.6 分区自动选边
    TOP_LEFT = "top-left"        # 贴左上
    TOP_RIGHT = "top-right"      # 贴右上
    BOTTOM_LEFT = "bottom-left"  # 贴左下
    BOTTOM_RIGHT = "bottom-right"  # 贴右下
    CENTER = "center"            # 居中


_ANCHOR_ALIASES: dict[str, AnchorMode] = {
    "stretch": AnchorMode.STRETCH,
    "full": AnchorMode.STRETCH,
    "fill": AnchorMode.STRETCH,
    "auto": AnchorMode.AUTO,
    "top-left": AnchorMode.TOP_LEFT,
    "topleft": AnchorMode.TOP_LEFT,
    "top-right": AnchorMode.TOP_RIGHT,
    "topright": AnchorMode.TOP_RIGHT,
    "bottom-left": AnchorMode.BOTTOM_LEFT,
    "bottomleft": AnchorMode.BOTTOM_LEFT,
    "bottom-right": AnchorMode.BOTTOM_RIGHT,
    "bottomright": AnchorMode.BOTTOM_RIGHT,
    "center": AnchorMode.CENTER,
    "centre": AnchorMode.CENTER,
    "middle": AnchorMode.CENTER,
}

_FIXED_AXES: dict[AnchorMode, tuple[str, str]] = {
    AnchorMode.TOP_LEFT: ("left", "top"),
    AnchorMode.TOP_RIGHT: ("right", "top"),
    AnchorMode.BOTTOM_LEFT: ("left", "bottom"),
    AnchorMode.BOTTOM_RIGHT: ("right", "bottom"),
    AnchorMode.CENTER: ("center", "center"),
}

_AUTO_AXES: tuple[tuple[str, str], ...] = tuple(
    (h, v) for h in ("left", "center", "right") for v in ("top", "center", "bottom")
)


def normalize_anchor(anchor: Any) -> AnchorMode:
    """把字符串 / ``AnchorMode`` 统一成 ``AnchorMode``；不认识的值抛 ValueError。"""
    if isinstance(anchor, AnchorMode):
        return anchor
    key = str(anchor).strip().lower().replace("_", "-").replace(" ", "-")
    if key in _ANCHOR_ALIASES:
        return _ANCHOR_ALIASES[key]
    compact = key.replace("-", "")
    if compact in _ANCHOR_ALIASES:
        return _ANCHOR_ALIASES[compact]
    raise ValueError(
        f"未知锚定模式: {anchor!r}（可选 {', '.join(m.value for m in AnchorMode)}）")


def _auto_axes(rx: float, ry: float) -> tuple[str, str]:
    """按归一化中心 (rx, ry) 落在 0.4/0.6 哪个分区，选水平 / 垂直锚。"""
    if rx < AUTO_LEFT_BAND:
        h = "left"
    elif rx > AUTO_RIGHT_BAND:
        h = "right"
    else:
        h = "center"
    if ry < AUTO_LEFT_BAND:
        v = "top"
    elif ry > AUTO_RIGHT_BAND:
        v = "bottom"
    else:
        v = "center"
    return (h, v)


def _finite(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{name} 应为数字，实际 {type(value).__name__}")
    v = float(value)
    if not math.isfinite(v):
        raise ValueError(f"{name} 应为有限数，实际 {value!r}")
    return v


def _non_negative(value: Any, name: str) -> float:
    v = _finite(value, name)
    if v < 0:
        raise ValueError(f"{name} 应为非负数，实际 {value!r}")
    return v


def _four_sides(value: Any, name: str) -> tuple[float, float, float, float]:
    """把 1 / 2 / 4 个数的写法统一成 ``(左, 上, 右, 下)``。

    1 个数：四边相同；2 个数：``(左右, 上下)``；4 个数：``(左, 上, 右, 下)``。
    """
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        v = _non_negative(value, name)
        return (v, v, v, v)
    if isinstance(value, (tuple, list)):
        if len(value) == 1:
            v = _non_negative(value[0], name)
            return (v, v, v, v)
        if len(value) == 2:
            h = _non_negative(value[0], name)
            v = _non_negative(value[1], name)
            return (h, v, h, v)
        if len(value) == 4:
            left, top, right, bottom = (_non_negative(x, name) for x in value)
            return (left, top, right, bottom)
        raise ValueError(f"{name} 应为 1 / 2 / 4 个非负数，实际 {value!r}")
    raise TypeError(f"{name} 应为数字或数字序列，实际 {type(value).__name__}")


# ════════════════════════════════════════════════════════════════════════
# 几何类型
# ════════════════════════════════════════════════════════════════════════
@dataclass(frozen=True)
class Point:
    """一个坐标点（参考画布坐标或实际帧像素坐标，看它从哪来）。"""

    x: float
    y: float

    def __post_init__(self) -> None:
        object.__setattr__(self, "x", _finite(self.x, "Point.x"))
        object.__setattr__(self, "y", _finite(self.y, "Point.y"))

    def offset(self, dx: float, dy: float) -> "Point":
        return Point(self.x + dx, self.y + dy)

    def to_pixel(self) -> tuple[int, int]:
        """四舍五入到整数像素坐标。"""
        return (int(round(self.x)), int(round(self.y)))

    def as_tuple(self) -> tuple[float, float]:
        return (self.x, self.y)


@dataclass(frozen=True)
class Region:
    """矩形区域 ``(x, y, w, h)``；宽或高为 0 表示空区域。"""

    x: float
    y: float
    w: float
    h: float

    def __post_init__(self) -> None:
        object.__setattr__(self, "x", _finite(self.x, "Region.x"))
        object.__setattr__(self, "y", _finite(self.y, "Region.y"))
        object.__setattr__(self, "w", _finite(self.w, "Region.w"))
        object.__setattr__(self, "h", _finite(self.h, "Region.h"))

    # ── 基本量 ──────────────────────────────────────────────────────────
    @property
    def left(self) -> float:
        return self.x

    @property
    def top(self) -> float:
        return self.y

    @property
    def right(self) -> float:
        return self.x + self.w

    @property
    def bottom(self) -> float:
        return self.y + self.h

    @property
    def center(self) -> Point:
        return Point(self.x + self.w / 2.0, self.y + self.h / 2.0)

    @property
    def is_empty(self) -> bool:
        return self.w <= 0.0 or self.h <= 0.0

    @property
    def area(self) -> float:
        return max(0.0, self.w) * max(0.0, self.h)

    def as_tuple(self) -> tuple[float, float, float, float]:
        return (self.x, self.y, self.w, self.h)

    def to_xyxy(self) -> tuple[float, float, float, float]:
        return (self.x, self.y, self.x + self.w, self.y + self.h)

    @classmethod
    def from_xyxy(cls, x1: float, y1: float, x2: float, y2: float) -> "Region":
        """``(左, 上, 右, 下)`` → Region（端点顺序颠倒也能处理）。"""
        left, right = (x1, x2) if x1 <= x2 else (x2, x1)
        top, bottom = (y1, y2) if y1 <= y2 else (y2, y1)
        return cls(left, top, right - left, bottom - top)

    def contains(self, point: Any) -> bool:
        """点是否落在区域内（左闭右开 / 上闭下开；空区域不含任何点）。"""
        p = as_point(point)
        return (not self.is_empty
                and self.x <= p.x < self.x + self.w
                and self.y <= p.y < self.y + self.h)

    # ── 变换 ────────────────────────────────────────────────────────────
    def offset(self, dx: float, dy: float) -> "Region":
        return Region(self.x + dx, self.y + dy, self.w, self.h)

    def expand(self, left: float = 0.0, top: float = 0.0,
               right: float = 0.0, bottom: float = 0.0) -> "Region":
        """四周扩展（负数 = 收缩）。"""
        return Region(self.x - left, self.y - top,
                      self.w + left + right, self.h + top + bottom)

    def intersect(self, other: "Region") -> "Region":
        """与另一个区域的交集；没有交集时返回空区域。"""
        x1 = max(self.x, other.x)
        y1 = max(self.y, other.y)
        x2 = min(self.x + self.w, other.x + other.w)
        y2 = min(self.y + self.h, other.y + other.h)
        if x2 <= x1 or y2 <= y1:
            return Region(x1, y1, 0.0, 0.0)
        return Region(x1, y1, x2 - x1, y2 - y1)

    def clamp(self, width: float, height: float) -> "Region":
        """钳到 ``[0, width] × [0, height]``（交集语义）；完全在外返回空区域。"""
        w = _finite(width, "width")
        h = _finite(height, "height")
        x1 = min(max(self.x, 0.0), w)
        y1 = min(max(self.y, 0.0), h)
        x2 = min(max(self.x + self.w, 0.0), w)
        y2 = min(max(self.y + self.h, 0.0), h)
        if x2 < x1:
            x2 = x1
        if y2 < y1:
            y2 = y1
        return Region(x1, y1, x2 - x1, y2 - y1)

    # ── 像素 ────────────────────────────────────────────────────────────
    def to_pixel_rect(self) -> tuple[int, int, int, int]:
        """四舍五入成整数像素矩形 ``(x, y, w, h)``（先舍入两条边，再算宽高）。"""
        x0 = int(round(self.x))
        y0 = int(round(self.y))
        x1 = int(round(self.x + self.w))
        y1 = int(round(self.y + self.h))
        return (x0, y0, max(0, x1 - x0), max(0, y1 - y0))


def as_point(value: Any) -> Point:
    """``Point`` 或 ``(x, y)`` → ``Point``；格式不对抛 TypeError。"""
    if isinstance(value, Point):
        return value
    if isinstance(value, (tuple, list)) and len(value) == 2:
        return Point(value[0], value[1])
    raise TypeError(f"点应为 Point 或 (x, y)，实际 {value!r}")


def as_region(value: Any) -> Region:
    """``Region`` 或 ``(x, y, w, h)`` → ``Region``；格式不对抛 TypeError。"""
    if isinstance(value, Region):
        return value
    if isinstance(value, (tuple, list)) and len(value) == 4:
        return Region(value[0], value[1], value[2], value[3])
    raise TypeError(f"区域应为 Region 或 (x, y, w, h)，实际 {value!r}")


def _frame_size(frame: Any) -> tuple[int, int]:
    """numpy 帧（或任何有 ``.shape`` 的图）→ ``(宽, 高)``。"""
    shape = getattr(frame, "shape", None)
    if shape is None or len(shape) < 2:
        raise TypeError("frame 应为 numpy 数组（至少 2 维：高 × 宽）")
    h, w = int(shape[0]), int(shape[1])
    if w <= 0 or h <= 0:
        raise ValueError(f"frame 尺寸不合法: {w}x{h}")
    return (w, h)


# ════════════════════════════════════════════════════════════════════════
# 画布换算
# ════════════════════════════════════════════════════════════════════════
@dataclass(frozen=True)
class Canvas:
    """参考画布（默认 1920×1080）↔ 当前帧像素尺寸的换算器。

    Args:
        width, height: 当前捕获帧的像素尺寸。
        ref_width, ref_height: 参考画布尺寸（默认 1920×1080）。
        dpi_scale: 画布来源的 DPI 缩放（仅记录，换算只用 width/height）。
    """

    width: int
    height: int
    ref_width: int = REFERENCE_WIDTH
    ref_height: int = REFERENCE_HEIGHT
    dpi_scale: float = 1.0

    def __post_init__(self) -> None:
        for name in ("width", "height", "ref_width", "ref_height"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise TypeError(f"Canvas.{name} 应为整数，实际 {type(value).__name__}")
            iv = int(value)
            if iv <= 0 or iv != value:
                raise ValueError(f"Canvas.{name} 应为正整数，实际 {value!r}")
            object.__setattr__(self, name, iv)
        dpi = _finite(self.dpi_scale, "Canvas.dpi_scale")
        if dpi <= 0:
            raise ValueError(f"Canvas.dpi_scale 应为正数，实际 {self.dpi_scale!r}")
        object.__setattr__(self, "dpi_scale", dpi)

    # ── 构造 ────────────────────────────────────────────────────────────
    @classmethod
    def from_frame(
        cls,
        frame: Any,
        *,
        ref_width: int = REFERENCE_WIDTH,
        ref_height: int = REFERENCE_HEIGHT,
    ) -> "Canvas":
        """按 numpy 帧的像素尺寸（``frame.shape[:2]``）建画布。"""
        w, h = _frame_size(frame)
        return cls(w, h, ref_width, ref_height)

    @classmethod
    def from_client_size(
        cls,
        client_width: float,
        client_height: float,
        *,
        dpi_scale: float = 1.0,
        ref_width: int = REFERENCE_WIDTH,
        ref_height: int = REFERENCE_HEIGHT,
    ) -> "Canvas":
        """窗口客户区尺寸 + DPI 缩放 → 实际像素画布。

        ``client_width`` / ``client_height`` 是**逻辑尺寸**（DPI 虚拟化后的值）
        时传 ``dpi_scale``（见 ``dpi_scale_for_window``）；如果拿到的已经是
        捕获帧物理像素，直接 ``Canvas(width, height)`` 或 ``from_frame``。
        """
        cw = _finite(client_width, "client_width")
        ch = _finite(client_height, "client_height")
        dpi = _finite(dpi_scale, "dpi_scale")
        if cw <= 0 or ch <= 0:
            raise ValueError(f"客户区尺寸应为正数，实际 {client_width!r}x{client_height!r}")
        if dpi <= 0:
            raise ValueError(f"dpi_scale 应为正数，实际 {dpi_scale!r}")
        return cls(int(round(cw * dpi)), int(round(ch * dpi)),
                   ref_width, ref_height, dpi_scale=dpi)

    # ── 比例 ────────────────────────────────────────────────────────────
    @property
    def scale_x(self) -> float:
        return self.width / self.ref_width

    @property
    def scale_y(self) -> float:
        return self.height / self.ref_height

    @property
    def contain_scale(self) -> float:
        """锚定模式下整张参考画布的等比缩放（保证缩完放得下）。"""
        return min(self.scale_x, self.scale_y)

    def scaled_reference_size(self) -> tuple[float, float]:
        """锚定模式下缩放后的参考画布尺寸（``(宽, 高)``，可能小于帧）。"""
        s = self.contain_scale
        return (self.ref_width * s, self.ref_height * s)

    # ── 内部：锚点偏移 ──────────────────────────────────────────────────
    def _axes_for(self, mode: AnchorMode, rx: float, ry: float) -> tuple[str, str]:
        if mode is AnchorMode.AUTO:
            return _auto_axes(rx, ry)
        return _FIXED_AXES[mode]

    def _offset(self, h_anchor: str, v_anchor: str) -> tuple[float, float]:
        sw, sh = self.scaled_reference_size()
        if h_anchor == "left":
            ox = 0.0
        elif h_anchor == "right":
            ox = self.width - sw
        else:
            ox = (self.width - sw) / 2.0
        if v_anchor == "top":
            oy = 0.0
        elif v_anchor == "bottom":
            oy = self.height - sh
        else:
            oy = (self.height - sh) / 2.0
        return (ox, oy)

    # ── 正向：参考坐标 → 实际帧坐标 ────────────────────────────────────
    def to_actual_point(self, point: Any, *, anchor: Any = AnchorMode.STRETCH) -> Point:
        """参考坐标点 → 实际帧像素坐标点。"""
        p = as_point(point)
        mode = normalize_anchor(anchor)
        if mode is AnchorMode.STRETCH:
            return Point(p.x * self.scale_x, p.y * self.scale_y)
        s = self.contain_scale
        h_a, v_a = self._axes_for(mode, p.x / self.ref_width, p.y / self.ref_height)
        ox, oy = self._offset(h_a, v_a)
        return Point(p.x * s + ox, p.y * s + oy)

    def to_actual_region(
        self,
        region: Any,
        *,
        anchor: Any = AnchorMode.STRETCH,
        expand: Any = 0,
        expand_percent: Any = None,
        clamp: bool = True,
    ) -> Region:
        """参考区域 → 实际帧区域（可扩展、可钳到帧边界）。

        Args:
            region: 参考坐标下的 ``Region`` 或 ``(x, y, w, h)``。
            anchor: 锚定模式；``"stretch"`` 是纯比例换算，其余见模块文档。
            expand: 换算后在实际像素上四周扩展（1 / 2 / 4 个数）。
            expand_percent: 按当前帧宽高算的扩展比例（1 / 2 / 4 个数）；
                给了它就忽略 ``expand``（写 0 表示不扩展）。
            clamp: 是否钳到帧内（默认 True）。
        """
        r = as_region(region)
        mode = normalize_anchor(anchor)
        if mode is AnchorMode.STRETCH:
            out = Region(r.x * self.scale_x, r.y * self.scale_y,
                         r.w * self.scale_x, r.h * self.scale_y)
        else:
            s = self.contain_scale
            c = r.center
            h_a, v_a = self._axes_for(mode, c.x / self.ref_width, c.y / self.ref_height)
            ox, oy = self._offset(h_a, v_a)
            out = Region(r.x * s + ox, r.y * s + oy, r.w * s, r.h * s)

        if expand_percent is not None:
            pl, pt, pr, pb = _four_sides(expand_percent, "expand_percent")
            left, top = pl * self.width, pt * self.height
            right, bottom = pr * self.width, pb * self.height
        else:
            left, top, right, bottom = _four_sides(expand, "expand")
        if left or top or right or bottom:
            out = Region(out.x - left, out.y - top,
                         out.w + left + right, out.h + top + bottom)
        if clamp:
            out = out.clamp(self.width, self.height)
        return out

    # ── 反向：实际帧坐标 → 参考坐标 ────────────────────────────────────
    def to_reference_point(self, point: Any, *, anchor: Any = AnchorMode.STRETCH) -> Point:
        """实际帧像素坐标点 → 参考坐标点（``to_actual_point`` 的逆）。

        注意：逆变换假设点没被扩展 / 裁剪过；``auto`` 模式下会试 9 种
        锚点组合找自洽解，找不到（比如点落在参考画布外的余量里）则按
        点在帧里的相对位置近似选边。
        """
        p = as_point(point)
        mode = normalize_anchor(anchor)
        if mode is AnchorMode.STRETCH:
            return Point(p.x / self.scale_x, p.y / self.scale_y)
        s = self.contain_scale
        if mode is AnchorMode.AUTO:
            for h_a, v_a in _AUTO_AXES:
                ox, oy = self._offset(h_a, v_a)
                cand = Point((p.x - ox) / s, (p.y - oy) / s)
                if _auto_axes(cand.x / self.ref_width, cand.y / self.ref_height) == (h_a, v_a):
                    return cand
            h_a, v_a = _auto_axes(p.x / self.width, p.y / self.height)
        else:
            h_a, v_a = _FIXED_AXES[mode]
        ox, oy = self._offset(h_a, v_a)
        return Point((p.x - ox) / s, (p.y - oy) / s)

    def to_reference_region(self, region: Any, *, anchor: Any = AnchorMode.STRETCH) -> Region:
        """实际帧区域 → 参考区域（``to_actual_region`` 的逆，不含扩展 / 裁剪）。

        ``auto`` 模式下按区域中心试 9 种锚点组合找自洽解；都被裁过、找不到
        时按区域中心在帧里的相对位置近似选边。
        """
        r = as_region(region)
        mode = normalize_anchor(anchor)
        if mode is AnchorMode.STRETCH:
            return Region(r.x / self.scale_x, r.y / self.scale_y,
                          r.w / self.scale_x, r.h / self.scale_y)
        s = self.contain_scale
        if mode is AnchorMode.AUTO:
            for h_a, v_a in _AUTO_AXES:
                ox, oy = self._offset(h_a, v_a)
                cand = Region((r.x - ox) / s, (r.y - oy) / s, r.w / s, r.h / s)
                c = cand.center
                if _auto_axes(c.x / self.ref_width, c.y / self.ref_height) == (h_a, v_a):
                    return cand
            h_a, v_a = _auto_axes(r.center.x / self.width, r.center.y / self.height)
        else:
            h_a, v_a = _FIXED_AXES[mode]
        ox, oy = self._offset(h_a, v_a)
        return Region((r.x - ox) / s, (r.y - oy) / s, r.w / s, r.h / s)

    # ── 帧裁切 ──────────────────────────────────────────────────────────
    def _check_frame(self, frame: Any) -> None:
        w, h = _frame_size(frame)
        if (w, h) != (self.width, self.height):
            raise ValueError(
                f"帧尺寸 {w}x{h} 与画布 {self.width}x{self.height} 不一致"
                "（窗口改大小了？重新 Canvas.from_frame）")

    def crop(
        self,
        frame: Any,
        region: Any,
        *,
        anchor: Any = AnchorMode.STRETCH,
        expand: Any = 0,
        expand_percent: Any = None,
    ) -> Optional[np.ndarray]:
        """按参考区域裁出帧里的那块（模板匹配 / OCR 的搜索区）；空区域返回 None。

        总是钳到帧内（不会越界切片）；帧尺寸必须和画布一致。
        """
        self._check_frame(frame)
        actual = self.to_actual_region(
            region, anchor=anchor, expand=expand,
            expand_percent=expand_percent, clamp=True)
        x, y, w, h = actual.to_pixel_rect()
        if w <= 0 or h <= 0:
            return None
        return frame[y:y + h, x:x + w]


# ════════════════════════════════════════════════════════════════════════
# 帧辅助函数（不想建 Canvas 时的快捷入口）
# ════════════════════════════════════════════════════════════════════════
def reference_point_to_frame(
    frame: Any,
    point: Any,
    *,
    anchor: Any = AnchorMode.STRETCH,
    ref_width: int = REFERENCE_WIDTH,
    ref_height: int = REFERENCE_HEIGHT,
) -> Point:
    """参考坐标点 → 当前帧像素点（按帧尺寸自动建画布）。"""
    canvas = Canvas.from_frame(frame, ref_width=ref_width, ref_height=ref_height)
    return canvas.to_actual_point(point, anchor=anchor)


def reference_region_to_frame(
    frame: Any,
    region: Any,
    *,
    anchor: Any = AnchorMode.STRETCH,
    expand: Any = 0,
    expand_percent: Any = None,
    clamp: bool = True,
    ref_width: int = REFERENCE_WIDTH,
    ref_height: int = REFERENCE_HEIGHT,
) -> Region:
    """参考区域 → 当前帧的实际区域（按帧尺寸自动建画布）。"""
    canvas = Canvas.from_frame(frame, ref_width=ref_width, ref_height=ref_height)
    return canvas.to_actual_region(
        region, anchor=anchor, expand=expand,
        expand_percent=expand_percent, clamp=clamp)


def crop_reference_region(
    frame: Any,
    region: Any,
    *,
    anchor: Any = AnchorMode.STRETCH,
    expand: Any = 0,
    expand_percent: Any = None,
    ref_width: int = REFERENCE_WIDTH,
    ref_height: int = REFERENCE_HEIGHT,
) -> Optional[np.ndarray]:
    """参考区域 → 当前帧的实际区域并裁出来；区域在帧外 / 为空返回 None。"""
    canvas = Canvas.from_frame(frame, ref_width=ref_width, ref_height=ref_height)
    return canvas.crop(frame, region, anchor=anchor, expand=expand,
                       expand_percent=expand_percent)


def dpi_scale_for_window(hwnd: int = 0) -> float:
    """窗口所在显示器的 DPI 缩放（1.0 / 1.25 / 1.5 …）；查不到返回 1.0。

    复用 ``bso_gi.input.coords.get_dpi_scale``（进程已 Per-Monitor V2 感知时
    为 1.0）；非 Windows / 依赖不可用时退回 1.0，不抛异常。
    """
    try:
        from ..input.coords import get_dpi_scale

        scale = float(get_dpi_scale(int(hwnd or 0)))
        if math.isfinite(scale) and scale > 0:
            return scale
    except Exception:  # noqa: BLE001 - 查 DPI 失败不该影响识别
        pass
    return 1.0
