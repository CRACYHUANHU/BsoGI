"""抓图调度器：自动选后端 + 失败降级 + 线程安全的帧缓存。

用法::

    with ScreenCapture(hwnd) as cap:
        frame = cap.grab()
        cap.save_debug("hello.png")
"""
from __future__ import annotations

import logging
import os
import threading
import time
from typing import Optional, Type

from .base import CaptureBackend, CaptureError
from .frame import Frame
from .gdi import BitBltBackend, PrintWindowBackend
from .screen import DxcamBackend, MssBackend

log = logging.getLogger(__name__)

# 自动选择顺序：实测速度排序（2026-12-14，在这台机器 1600x1027 窗口上）
#   dxgi 65fps > mss 32fps ≈ printwindow 32fps > bitblt（独显下常全黑）
# DXGI 走显卡复制，不经过 GDI，也不受 DWM 合成影响，所以排第一。
AUTO_ORDER: tuple[Type[CaptureBackend], ...] = (
    DxcamBackend,
    PrintWindowBackend,
    MssBackend,
    BitBltBackend,
)

BACKEND_NAMES = {
    "bitblt": BitBltBackend,
    "printwindow": PrintWindowBackend,
    "dxgi": DxcamBackend,
    "mss": MssBackend,
}


class ScreenCapture:
    """带自动降级的抓图门面。"""

    def __init__(self, hwnd: int, backend: str = "auto", debug_dir: str = "logs/frames"):
        self.hwnd = hwnd
        self.backend_name = backend
        self.debug_dir = debug_dir
        self._backend: Optional[CaptureBackend] = None
        self._lock = threading.RLock()
        self._fail_streak = 0
        self._candidates: list[Type[CaptureBackend]] = []
        self.last_error: str = ""

    # ── 生命周期 ────────────────────────────────────────────────────────
    def start(self) -> "ScreenCapture":
        with self._lock:
            if self._backend is not None:
                return self
            if self.backend_name != "auto":
                cls = BACKEND_NAMES.get(self.backend_name)
                if cls is None:
                    raise CaptureError(f"未知抓图后端: {self.backend_name}")
                if not cls.is_available():
                    raise CaptureError(f"后端 {cls.name} 依赖缺失")
                self._candidates = [cls]
            else:
                self._candidates = [c for c in AUTO_ORDER if c.is_available()]
            self._try_candidates()
            return self

    def _try_candidates(self) -> None:
        errors: list[str] = []
        for cls in self._candidates:
            be = cls(self.hwnd)
            try:
                be.start()
                ok, why = be.validate()
            except Exception as e:  # noqa: BLE001
                errors.append(f"{cls.name}: start 失败 {e}")
                continue
            if not ok:
                errors.append(f"{cls.name}: {why}")
                be.stop()
                continue
            self._backend = be
            log.info("抓图后端已选定: %s", cls.name)
            return
        self.last_error = "; ".join(errors) or "没有可用后端"
        raise CaptureError(f"所有抓图后端都不可用: {self.last_error}")

    def stop(self) -> None:
        with self._lock:
            if self._backend is not None:
                self._backend.stop()
                self._backend = None

    def __enter__(self) -> "ScreenCapture":
        return self.start()

    def __exit__(self, *exc) -> None:
        self.stop()

    @property
    def backend(self) -> Optional[CaptureBackend]:
        return self._backend

    # ── 抓帧 ────────────────────────────────────────────────────────────
    def grab(self, retry_on_fail: bool = True) -> Frame:
        with self._lock:
            if self._backend is None:
                self.start()
            assert self._backend is not None
            try:
                frame = self._backend.grab()
            except Exception as e:  # noqa: BLE001
                self._fail_streak += 1
                if retry_on_fail and self._fail_streak >= 3:
                    log.warning("抓图连续失败 %d 次，重新选择后端: %s", self._fail_streak, e)
                    self._fail_streak = 0
                    self._backend.stop()
                    self._backend = None
                    self._try_candidates()
                raise CaptureError(f"抓帧失败: {e}") from e
            self._fail_streak = 0
            return frame

    def grab_or_none(self) -> Optional[Frame]:
        try:
            return self.grab()
        except CaptureError:
            return None

    # ── 调试 ────────────────────────────────────────────────────────────
    def save_debug(self, filename: str, frame: Optional[Frame] = None) -> str:
        import cv2

        os.makedirs(self.debug_dir, exist_ok=True)
        f = frame or self.grab()
        path = os.path.join(self.debug_dir, filename)
        cv2.imwrite(path, f.image)
        return path

    def measure_fps(self, seconds: float = 1.0, min_interval: float = 0.008) -> float:
        """测真实吞吐。每次抓帧后小睡，避免后端缓存命中导致虚高（dxcam 会缓存帧）。"""
        n = 0
        t0 = time.perf_counter()
        while time.perf_counter() - t0 < seconds:
            try:
                self.grab()
                n += 1
            except CaptureError:
                break
            if min_interval:
                time.sleep(min_interval)
        dt = time.perf_counter() - t0
        return n / dt if dt > 0 else 0.0
