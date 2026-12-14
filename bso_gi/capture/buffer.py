"""公共组件：带重试的抓图、后台常驻抓图线程、帧缓存。

解决的问题：
- `capture.grab()` 偶尔失败（dxcam 静止画面、窗口最小化）—— 需要重试
- 任务里频繁抓图，每次都走一遍后端调用—— 需要缓存 + 后台预取
- 多任务共享同一窗口，不应各抓各的—— 一个 `FrameBuffer` 全体共享

用法::

    buf = FrameBuffer(capture, max_age=0.15, background=True)
    buf.start()
    frame = buf.get()          # 新鲜度够就直接返回缓存的
    frame = buf.get(force=True) # 强制抓新的一帧
    buf.stop()
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Optional

from ..capture.base import CaptureError
from ..capture.frame import Frame

log = logging.getLogger(__name__)


class FrameBuffer:
    """后台持续抓帧，取用时返回最新的一帧。

    Args:
        capture: ``ScreenCapture`` 实例
        max_age: 缓存可接受的"年龄"（秒），超过就重抓
        background: 是否起后台线程主动预取
        interval: 后台抓帧间隔
    """

    def __init__(self, capture, max_age: float = 0.15, background: bool = True,
                 interval: float = 0.05):
        self._capture = capture
        self.max_age = max_age
        self.interval = interval
        self.background = background
        self._frame: Optional[Frame] = None
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._errors = 0
        self._last_ok = 0.0

    # ── 生命周期 ────────────────────────────────────────────────────────
    def start(self) -> "FrameBuffer":
        if self.background and self._thread is None:
            self._stop.clear()
            self._thread = threading.Thread(target=self._loop, daemon=True,
                                            name="frame-buffer")
            self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None

    def __enter__(self) -> "FrameBuffer":
        return self.start()

    def __exit__(self, *exc) -> None:
        self.stop()

    # ── 取帧 ────────────────────────────────────────────────────────────
    def _loop(self) -> None:
        while not self._stop.is_set():
            self._grab_once()
            self._stop.wait(self.interval)

    def _grab_once(self) -> Optional[Frame]:
        try:
            f = self._capture.grab()
        except CaptureError as e:
            self._errors += 1
            if self._errors % 20 == 1:
                log.debug("抓帧失败 %d 次: %s", self._errors, e)
            return None
        with self._lock:
            self._frame = f
            self._last_ok = time.time()
        self._errors = 0
        return f

    def get(self, force: bool = False) -> Optional[Frame]:
        """取一帧。缓存够新就直接给，否则抓新的。"""
        with self._lock:
            if not force and self._frame is not None:
                age = time.time() - self._last_ok
                if age <= self.max_age:
                    return self._frame
        return self._grab_once() or self.latest

    @property
    def latest(self) -> Optional[Frame]:
        with self._lock:
            return self._frame

    @property
    def age(self) -> float:
        with self._lock:
            return time.time() - self._last_ok if self._last_ok else float("inf")

    @property
    def error_count(self) -> int:
        return self._errors

    # ── 便捷 ────────────────────────────────────────────────────────────
    def wait_fresh(self, timeout: float = 2.0, max_age: float = 0.2) -> Optional[Frame]:
        """等到有一帧足够新的画面。"""
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self.age <= max_age and self.latest is not None:
                return self.latest
            time.sleep(0.02)
        return self.latest


def grab_with_retry(capture, retries: int = 3, delay: float = 0.05) -> Optional[Frame]:
    """抓一帧，失败重试。窗口最小化这类瞬时问题靠它兜住。"""
    for i in range(retries):
        try:
            return capture.grab()
        except CaptureError as e:
            if i == retries - 1:
                log.debug("抓帧最终失败: %s", e)
                break
            time.sleep(delay * (i + 1))
    return None


class FrameDiff:
    """记录上一次的画面，用来判断"画面有没有变化"。

    比"两帧直接相减"稳一点：会先转灰度 + 降采样，避免压缩噪声导致误判。
    """

    def __init__(self, downsample: int = 4):
        self.downsample = max(1, downsample)
        self._prev = None

    def update(self, frame: Frame) -> float:
        """喂一帧，返回它与上一帧的平均差异（0~255）。首帧返回 0。"""
        import cv2
        import numpy as np

        g = cv2.cvtColor(frame.image, cv2.COLOR_BGR2GRAY)
        if self.downsample > 1:
            g = cv2.resize(g, (max(1, g.shape[1] // self.downsample),
                               max(1, g.shape[0] // self.downsample)),
                           interpolation=cv2.INTER_AREA)
        prev = self._prev
        self._prev = g.copy()
        if prev is None or prev.shape != g.shape:
            return 0.0
        return float(np.abs(g.astype(np.int16) - prev.astype(np.int16)).mean())

    def changed(self, frame: Frame, threshold: float = 1.0) -> bool:
        return self.update(frame) >= threshold

    def reset(self) -> None:
        self._prev = None
