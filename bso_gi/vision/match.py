"""模板匹配核心。

按"能跑、能调、能查"三层设计：
- 能跑：单倍率、多倍率、限定区域、掩码、多结果去重；
- 能调：阈值、缩放范围、NMS 抑制半径都可传；
- 能查：每个结果带分数和原始框，出错时可存图返回。

坐标约定：输入的 ``Frame`` 自带 offset，结果 Match 一律转成客户区坐标，
上层拿到就能直接点。
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Iterable, Optional, Sequence

import cv2
import numpy as np

from ..capture.frame import Frame


@dataclass(frozen=True)
class Match:
    """一次识别结果。坐标是**客户区坐标**。"""

    name: str
    x: int
    y: int
    w: int
    h: int
    score: float
    kind: str = "template"  # template / color / ocr

    @property
    def center(self) -> tuple[int, int]:
        return self.x + self.w // 2, self.y + self.h // 2

    @property
    def box(self) -> tuple[int, int, int, int]:
        return self.x, self.y, self.w, self.h

    @property
    def area(self) -> int:
        return self.w * self.h

    def describe(self) -> str:
        cx, cy = self.center
        return f"{self.name}#{self.kind} score={self.score:.3f} center=({cx},{cy})"


@dataclass
class TemplateSpec:
    """一份模板定义：图片 + 允许的缩放范围 + 匹配阈值。"""

    name: str
    path: str
    scales: tuple[float, ...] = (1.0,)
    threshold: float = 0.85
    # 只在这个区域里找（客户区坐标），None 表示全图；用于提速与防误匹配
    region: Optional[tuple[int, int, int, int]] = None
    _image: Optional[np.ndarray] = field(default=None, repr=False)

    def image(self) -> np.ndarray:
        if self._image is None:
            if not self.path:
                raise FileNotFoundError(f"模板 {self.name} 既没有 path 也没有内存图")
            if not os.path.exists(self.path):
                # 先判存在再 imread，避免 OpenCV 往 stderr 刷一堆 WARN
                raise FileNotFoundError(f"模板图读不到: {self.path}")
            img = cv2.imread(self.path, cv2.IMREAD_COLOR)
            if img is None:
                raise FileNotFoundError(f"模板图读不到: {self.path}")
            self._image = img
        return self._image

    @classmethod
    def from_array(cls, name: str, image: np.ndarray, **kw) -> "TemplateSpec":
        spec = cls(name=name, path="", **kw)
        spec._image = image
        return spec


def make_scale_range(lo: float, hi: float, steps: int = 5) -> tuple[float, ...]:
    """生成等比缩放序列，含 1.0。"""
    if steps <= 1:
        return (1.0,)
    vals = np.linspace(lo, hi, steps)
    out = sorted({round(float(v), 3) for v in vals} | {1.0})
    return tuple(out)


def _non_max_suppress(
    boxes: list[tuple[float, int, int, int, int]], iou_thr: float = 0.35
) -> list[tuple[float, int, int, int, int]]:
    """简单 NMS：分数高的留下，与它重叠度过高的丢掉。"""
    boxes = sorted(boxes, key=lambda b: b[0], reverse=True)
    kept: list[tuple[float, int, int, int, int]] = []
    for b in boxes:
        _, x, y, w, h = b
        redundant = False
        for k in kept:
            _, kx, ky, kw, kh = k
            ix = max(0, min(x + w, kx + kw) - max(x, kx))
            iy = max(0, min(y + h, ky + kh) - max(y, ky))
            inter = ix * iy
            union = w * h + kw * kh - inter
            if union > 0 and inter / union > iou_thr:
                redundant = True
                break
        if not redundant:
            kept.append(b)
    return kept


def match_template(
    frame: Frame,
    template: np.ndarray,
    *,
    scales: Sequence[float] = (1.0,),
    threshold: float = 0.85,
    region: Optional[tuple[int, int, int, int]] = None,
    max_results: int = 1,
    mask: Optional[np.ndarray] = None,
) -> list[Match]:
    """多倍率模板匹配。

    Args:
        frame: 画面
        template: 模板图（BGR）
        scales: 缩放倍数；逐一尝试，取全部候选中分数最高的
        threshold: 匹配阈值
        region: 限定搜索区域（客户区坐标）
        max_results: 返回多少个候选（NMS 去重后，按分数降序）
        mask: 可选掩码（只匹配掩码非零处）

    Returns:
        Match 列表，坐标已换算成客户区坐标
    """
    img = frame.image
    off_x, off_y = frame.offset
    # 灰度模板匹配：UI 模板对亮度/颜色压缩更稳（实测 harvest_popup_close 彩色 0.77 拒识，
    # 灰度 0.94 命中；与离线回放器/模板体检保持同一口径）。保留 mask 支持的灰度转换。
    if isinstance(img, np.ndarray) and img.ndim == 3:
        img = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    if isinstance(template, np.ndarray) and template.ndim == 3:
        template = cv2.cvtColor(template, cv2.COLOR_BGR2GRAY)
    if isinstance(mask, np.ndarray) and mask.ndim == 3:
        mask = cv2.cvtColor(mask, cv2.COLOR_BGR2GRAY)

    if region is not None:
        rx, ry, rw, rh = region
        rx = max(0, rx - off_x)
        ry = max(0, ry - off_y)
        sub = img[ry:ry + rh, rx:rx + rw]
        if sub.size == 0:
            return []
        off_x, off_y = off_x + rx, off_y + ry
        img = sub

    ih, iw = img.shape[:2]
    if ih < 8 or iw < 8:
        return []

    pool: list[tuple[float, int, int, int, int]] = []
    want = max(1, max_results)

    for s in sorted(set(float(x) for x in scales if x > 0)):
        tw = max(1, int(round(template.shape[1] * s)))
        th = max(1, int(round(template.shape[0] * s)))
        if tw > iw or th > ih or tw < 4 or th < 4:
            continue
        if s == 1.0:
            tpl = template
        else:
            tpl = cv2.resize(template, (tw, th), interpolation=cv2.INTER_AREA)
        m = mask
        if m is not None and s != 1.0:
            m = cv2.resize(m, (tw, th), interpolation=cv2.INTER_NEAREST)
        try:
            res = cv2.matchTemplate(img, tpl, cv2.TM_CCOEFF_NORMED, mask=m)
        except cv2.error:
            res = cv2.matchTemplate(img, tpl, cv2.TM_CCOEFF_NORMED)
        res = np.nan_to_num(res, nan=-1.0, posinf=-1.0, neginf=-1.0)

        # 局部极大值
        tmp = res.copy()
        for _ in range(want * 2):
            _, max_val, _, max_loc = cv2.minMaxLoc(tmp)
            if max_val < threshold:
                break
            x, y = max_loc
            pool.append((float(max_val), x, y, tw, th))
            # 邻域抑制，避免同一个点被重复计入
            x0, y0 = max(0, x - tw // 2), max(0, y - th // 2)
            x1, y1 = min(tmp.shape[1], x + tw // 2), min(tmp.shape[0], y + th // 2)
            tmp[y0:y1, x0:x1] = -1.0

    if not pool:
        return []

    kept = _non_max_suppress(pool)[:want]
    return [
        Match(name="", x=x + off_x, y=y + off_y, w=w, h=h, score=score)
        for score, x, y, w, h in kept
    ]


def find_one(frame: Frame, spec: TemplateSpec) -> Optional[Match]:
    """找第一个匹配，找不到返回 None。"""
    res = match_template(
        frame, spec.image(), scales=spec.scales, threshold=spec.threshold, region=spec.region
    )
    if not res:
        return None
    m = res[0]
    return Match(name=spec.name, x=m.x, y=m.y, w=m.w, h=m.h, score=m.score, kind="template")


def find_all(frame: Frame, spec: TemplateSpec, limit: int = 10,
             max_results: Optional[int] = None) -> list[Match]:
    """找出所有匹配位置（NMS 去重，按分数降序）。max_results 为 limit 的别名。"""
    if max_results is not None:
        limit = max_results
    res = match_template(
        frame, spec.image(), scales=spec.scales, threshold=spec.threshold,
        region=spec.region, max_results=limit,
    )
    return [
        Match(name=spec.name, x=m.x, y=m.y, w=m.w, h=m.h, score=m.score, kind="template")
        for m in res
    ]


def wait_for(
    spec: TemplateSpec,
    grab,
    *,
    timeout: float = 10.0,
    interval: float = 0.15,
) -> Optional[Match]:
    """轮询直到出现，或超时。``grab`` 是无参函数，返回 Frame 或 None。"""
    import time

    deadline = time.time() + timeout
    while time.time() < deadline:
        f = grab()
        if f is not None:
            m = find_one(f, spec)
            if m is not None:
                return m
        time.sleep(interval)
    return None


def save_debug(frame: Frame, matches: Iterable[Match], path: str) -> str:
    """把匹配结果画在截图上存盘，方便肉眼核对。"""
    img = frame.image.copy()
    for m in matches:
        x, y = m.x - frame.offset[0], m.y - frame.offset[1]
        cv2.rectangle(img, (x, y), (x + m.w, y + m.h), (0, 255, 0), 2)
        cv2.putText(img, f"{m.name} {m.score:.2f}", (x, max(12, y - 4)),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 255, 0), 1, cv2.LINE_AA)
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    cv2.imwrite(path, img)
    return path
