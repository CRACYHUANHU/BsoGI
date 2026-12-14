"""OCR 检测的裁剪与限速：让全屏 OCR 从 1.2s 降到 100ms 级。

问题：PP-OCR 的 det 是整图跑的，1600x1027 全屏要 1.2 秒。
游戏自动化的节奏是 5~10Hz，这个速度根本跟不上。

办法有两层：
1. **只 OCR 关心的区域**（限速 + 限片）：调用方给 region，不要整图
2. **限制 det 输入尺寸**：det 最长边从 960 降到 640，小字仍能检出

这个模块提供第一层的工具：`RegionOcr`，它维护一组命名区域，
按需批量 OCR，带 TTL 缓存（同一帧不重复识别）。
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Optional

from .ocr import Ocr, TextResult

log = logging.getLogger(__name__)


@dataclass
class OcrRegion:
    """一个命名区域（客户区坐标）。"""

    name: str
    box: tuple[int, int, int, int]
    keywords: tuple[str, ...] = ()
    min_conf: float = 0.4


@dataclass
class RegionSnapshot:
    """一次区域 OCR 的结果快照。"""

    name: str
    text: str
    confidence: float
    results: list[TextResult] = field(default_factory=list)
    at: float = field(default_factory=time.time)

    @property
    def empty(self) -> bool:
        return not self.text

    def as_number(self, default: float = 0.0) -> float:
        return TextResult(self.text, self.confidence, 0, 0, 0, 0).as_number(default)


class RegionOcr:
    """对一组命名区域做 OCR，带缓存与限速。"""

    def __init__(self, ocr: Ocr, regions: list[OcrRegion] | None = None,
                 ttl: float = 0.5, max_per_second: float = 5.0):
        self.ocr = ocr
        self.regions: dict[str, OcrRegion] = {r.name: r for r in (regions or [])}
        self.ttl = ttl
        self.min_interval = 1.0 / max(0.1, max_per_second)
        self._cache: dict[str, RegionSnapshot] = {}
        self._last_call = 0.0

    def add(self, name: str, box: tuple[int, int, int, int], **kw) -> None:
        self.regions[name] = OcrRegion(name=name, box=box, **kw)

    def _throttle(self) -> None:
        dt = time.time() - self._last_call
        if dt < self.min_interval:
            time.sleep(self.min_interval - dt)
        self._last_call = time.time()

    def read(self, frame, name: str, force: bool = False) -> Optional[RegionSnapshot]:
        region = self.regions.get(name)
        if region is None or not self.ocr.available:
            return None
        snap = self._cache.get(name)
        if snap and not force and (time.time() - snap.at) < self.ttl:
            return snap

        self._throttle()
        results = self.ocr.read(frame, region.box, min_conf=region.min_conf)
        text = " ".join(r.text for r in results)
        conf = (sum(r.confidence for r in results) / len(results)) if results else 0.0
        snap = RegionSnapshot(name=name, text=text, confidence=conf, results=results)
        self._cache[name] = snap
        return snap

    def read_all(self, frame, force: bool = False) -> dict[str, RegionSnapshot]:
        out = {}
        for name in self.regions:
            s = self.read(frame, name, force=force)
            if s is not None:
                out[name] = s
        return out

    def number(self, frame, name: str, default: float = 0.0) -> float:
        s = self.read(frame, name)
        if s is None or s.empty:
            return default
        return s.as_number(default)

    def hit(self, frame, name: str) -> Optional[str]:
        """区域文本里是否出现该区域登记的关键字之一。"""
        region = self.regions.get(name)
        snap = self.read(frame, name)
        if region is None or snap is None or not snap.text:
            return None
        t = snap.text.replace(" ", "")
        for k in region.keywords:
            if k and k.replace(" ", "") in t:
                return k
        return None

    def invalidate(self) -> None:
        self._cache.clear()


# ── 常用的"体力 / 次数"读取封装 ─────────────────────────────────────────
class ResourceReader:
    """读体力、钻石、次数这类"数字条"。区域在配置里给，没有就跳过。"""

    def __init__(self, ocr: Ocr, regions: dict[str, tuple[int, int, int, int]] | None = None):
        self.region_ocr = RegionOcr(ocr)
        for name, box in (regions or {}).items():
            self.region_ocr.add(name, box)

    def stamina(self, frame, default: float = -1.0) -> float:
        return self.region_ocr.number(frame, "stamina", default)

    def attempts(self, frame, default: float = -1.0) -> float:
        return self.region_ocr.number(frame, "attempts", default)

    def has_insufficient_tip(self, frame) -> bool:
        name = "tip"
        if name not in self.region_ocr.regions:
            return False
        snap = self.region_ocr.read(frame, name)
        if snap is None or snap.empty:
            return False
        return any(k in snap.text for k in ("体力不足", "不足", "已用完", "不够"))
