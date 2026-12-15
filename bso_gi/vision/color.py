"""颜色识别（自立实现）：ROI + HSV/RGB 范围 + 占比阈值 + 连通域多候选。

与模板匹配互补：用于「亮/灰」「绿/灰开关」「选中高亮」等没有文字/图标不稳定的状态。
返回 `vision.match.Match(kind="color")` 列表，score = 该连通域在 ROI 中的像素占比。
"""
from __future__ import annotations

from typing import Any, Mapping, Optional

import cv2
import numpy as np

from .match import Match


def _to_bgr(frame_or_image: Any) -> tuple[Optional[np.ndarray], int, int]:
    img = getattr(frame_or_image, "image", frame_or_image)
    if img is None:
        return None, 0, 0
    if not isinstance(img, np.ndarray):
        try:
            img = np.asarray(img)
        except Exception:  # noqa: BLE001
            return None, 0, 0
    off = getattr(frame_or_image, "offset", (0, 0))
    return img, int(off[0] if off else 0), int(off[1] if off else 0)


def color_mask(img: np.ndarray, spec: Mapping[str, Any]) -> np.ndarray:
    """按 spec 生成二值 mask（uint8 0/255）。支持 hsv_min/hsv_max 或 rgb_mode+rgb+tolerance。"""
    if img.ndim == 2:
        img = cv2.cvtColor(img, cv2.COLOR_GRAY2BGR)
    mode = str(spec.get("rgb_mode") or "")
    if spec.get("hsv_min") is not None and spec.get("hsv_max") is not None:
        hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
        lo = np.array([int(x) for x in spec["hsv_min"]], dtype=np.uint8)
        hi = np.array([int(x) for x in spec["hsv_max"]], dtype=np.uint8)
        return cv2.inRange(hsv, lo, hi)
    # RGB 模式：rgb 给目标颜色（默认按 BGR 到 RGB 取色），tolerance 允许每通道误差；
    # 也支持 rgb_mode="bright"（高饱和/高亮，亮色标记）与 "green"（绿色勾/开关）。
    rgb = spec.get("rgb")
    tol = int(spec.get("tolerance", 40))
    bgr = img
    if rgb is not None:
        target = np.array([int(rgb[2]), int(rgb[1]), int(rgb[0])], dtype=np.int16)
        diff = np.abs(bgr.astype(np.int16) - target.reshape(1, 1, 3))
        mask = (diff[:, :, 0] <= tol) & (diff[:, :, 1] <= tol) & (diff[:, :, 2] <= tol)
        return (mask.astype(np.uint8) * 255)
    if mode in ("bright", "highlight", "lit"):
        arr = bgr.astype(np.int16)
        mx = arr.max(axis=2)
        mn = arr.min(axis=2)
        mask = (((mx - mn) > 55) & (mx > 130))
        return (mask.astype(np.uint8) * 255)
    if mode == "green":
        hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
        return cv2.inRange(hsv, (35, 70, 90), (95, 255, 255))
    # 默认：非黑/非灰的彩色像素
    arr = bgr.astype(np.int16)
    mx, mn = arr.max(axis=2), arr.min(axis=2)
    return (((mx - mn) > 45).astype(np.uint8) * 255)


def find_color(frame_or_image: Any, spec: Mapping[str, Any],
               max_results: int = 10) -> list[Match]:
    """多候选颜色识别：连通域 → 面积/占比过滤 → 按面积（同面积按位置）排序。"""
    img, off_x, off_y = _to_bgr(frame_or_image)
    if img is None or img.size == 0:
        return []
    h, w = img.shape[:2]
    region = spec.get("region")
    if region is not None:
        rx, ry, rw, rh = [int(v) for v in region]
        rx, ry = max(0, rx - off_x), max(0, ry - off_y)
        rw, rh = max(1, min(rw, w - rx)), max(1, min(rh, h - ry))
        if rx >= w or ry >= h:
            return []
        sub = img[ry:ry + rh, rx:rx + rw]
        off_x, off_y = off_x + rx, off_y + ry
    else:
        sub = img
    mask = color_mask(sub, spec)
    ratio = float(np.count_nonzero(mask)) / float(mask.size) if mask.size else 0.0
    min_ratio = float(spec.get("min_ratio", 0.0) or 0.0)
    if ratio < min_ratio:
        return []
    min_area = max(1, int(spec.get("min_area", 6) or 6))
    kernel = int(spec.get("close_kernel", 0) or 0)
    if kernel > 1:
        mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE,
                                np.ones((kernel, kernel), np.uint8))
    n, labels, stats, centroids = cv2.connectedComponentsWithStats(mask, connectivity=8)
    candidates = []
    total_area = float(mask.size)
    for i in range(1, n):
        x, y, bw, bh, area = [int(v) for v in stats[i]]
        if area < min_area:
            continue
        comp_ratio = area / total_area if total_area else 0.0
        if comp_ratio < min_ratio:
            continue
        candidates.append((area, comp_ratio, x, y, bw, bh))
    # 面积大的优先；同面积按 y 再按 x（从左到右/从上到下稳定）
    candidates.sort(key=lambda t: (-t[0], t[3], t[2]))
    out: list[Match] = []
    for area, comp_ratio, x, y, bw, bh in candidates[:max(1, int(max_results))]:
        out.append(Match(name=str(spec.get("name") or "color"), x=x + off_x, y=y + off_y,
                         w=bw, h=bh, score=float(comp_ratio), kind="color"))
    return out
