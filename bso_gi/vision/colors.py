"""颜色识别：血条、进度条、可点击高亮、稀有度框。

很多"状态"用模板不好判，用颜色区域稳得多，比如：
- 体力条 / 生命条还剩多少 → 找特定 HSV 的连续色块的宽高比
- 某个按钮是否可点（高亮态一般带发光色）
- 奇波稀有度框（异色/星彩/珍迹各有一套配色）
"""
from __future__ import annotations

from typing import Optional

import cv2
import numpy as np

from ..capture.frame import Frame

# 常用色域（HSV，OpenCV 取值：H 0-180, S 0-255, V 0-255）
HSV_RED_LOW = ((0, 120, 80), (10, 255, 255))
HSV_RED_HIGH = ((170, 120, 80), (180, 255, 255))
HSV_ORANGE = ((10, 120, 120), (25, 255, 255))
HSV_YELLOW = ((25, 120, 140), (35, 255, 255))
HSV_GREEN = ((40, 90, 80), (85, 255, 255))
HSV_BLUE = ((95, 110, 80), (130, 255, 255))
HSV_PURPLE = ((130, 90, 80), (165, 255, 255))
HSV_WHITE = ((0, 0, 200), (180, 30, 255))
HSV_GOLD = ((18, 90, 140), (32, 255, 255))


def _as_frame_region(frame: Frame, region: Optional[tuple[int, int, int, int]]):
    img = frame.image
    off_x, off_y = frame.offset
    if region is not None:
        rx, ry, rw, rh = region
        rx, ry = max(0, rx - off_x), max(0, ry - off_y)
        img = img[ry:ry + rh, rx:rx + rw]
        off_x, off_y = off_x + rx, off_y + ry
    return img, off_x, off_y


def find_color_blobs(
    frame: Frame,
    hsv_low: tuple[int, int, int],
    hsv_high: tuple[int, int, int],
    *,
    min_area: int = 40,
    max_area: int = 0,
    region: Optional[tuple[int, int, int, int]] = None,
    morph: int = 3,
) -> list[tuple[int, int, int, int, float]]:
    """按 HSV 找色块。返回 [(x, y, w, h, fill_ratio)]，客户区坐标。"""
    img, off_x, off_y = _as_frame_region(frame, region)
    if img.size == 0:
        return []
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    mask = cv2.inRange(hsv, np.array(hsv_low, np.uint8), np.array(hsv_high, np.uint8))
    if morph > 0:
        k = np.ones((morph, morph), np.uint8)
        mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, k)
        mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, k)
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    out: list[tuple[int, int, int, int, float]] = []
    for c in contours:
        area = cv2.contourArea(c)
        if area < min_area:
            continue
        if max_area and area > max_area:
            continue
        x, y, w, h = cv2.boundingRect(c)
        if w <= 0 or h <= 0:
            continue
        out.append((x + off_x, y + off_y, w, h, float(area) / (w * h)))
    out.sort(key=lambda t: t[2] * t[3], reverse=True)
    return out


def color_present(
    frame: Frame,
    hsv_low: tuple[int, int, int],
    hsv_high: tuple[int, int, int],
    *,
    region: Optional[tuple[int, int, int, int]] = None,
    min_ratio: float = 0.002,
) -> bool:
    """区域内该颜色占比是否超过阈值（用于判断"按钮亮没亮"）。"""
    img, _, _ = _as_frame_region(frame, region)
    if img.size == 0:
        return False
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    mask = cv2.inRange(hsv, np.array(hsv_low, np.uint8), np.array(hsv_high, np.uint8))
    ratio = float(np.count_nonzero(mask)) / mask.size
    return ratio >= min_ratio


def average_color(frame: Frame, region: tuple[int, int, int, int]) -> tuple[int, int, int]:
    """取一块区域的平均 BGR。"""
    img, _, _ = _as_frame_region(frame, region)
    if img.size == 0:
        return (0, 0, 0)
    b, g, r = img.reshape(-1, 3).mean(axis=0)
    return int(b), int(g), int(r)


def ratio_of_color(
    frame: Frame,
    region: tuple[int, int, int, int],
    hsv_low: tuple[int, int, int],
    hsv_high: tuple[int, int, int],
) -> float:
    """区域内某种颜色的占比，0~1。用来估血条/体力条剩余量。"""
    img, _, _ = _as_frame_region(frame, region)
    if img.size == 0:
        return 0.0
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    mask = cv2.inRange(hsv, np.array(hsv_low, np.uint8), np.array(hsv_high, np.uint8))
    return float(np.count_nonzero(mask)) / mask.size


def bar_fill_ratio(
    frame: Frame,
    region: tuple[int, int, int, int],
    hsv_low: tuple[int, int, int] = HSV_GREEN[0],
    hsv_high: tuple[int, int, int] = HSV_GREEN[1],
    *,
    vertical: bool = False,
) -> float:
    """条状区域（血条/体力条）的填充比例。

    做法：按行（或列）统计有颜色的像素，取最长连续段占整体的比例，
    比直接算面积占比更稳（能忽略两端的装饰描边）。
    """
    img, _, _ = _as_frame_region(frame, region)
    if img.size == 0:
        return 0.0
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    mask = cv2.inRange(hsv, np.array(hsv_low, np.uint8), np.array(hsv_high, np.uint8))
    proj = mask.sum(axis=0 if vertical else 1)
    thresh = 255 * (mask.shape[0] if not vertical else mask.shape[1]) * 0.15
    hit = proj > thresh
    if not hit.any():
        return 0.0
    idx = np.flatnonzero(hit)
    return float(idx[-1] - idx[0] + 1) / float(len(hit))
