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
from .wgc import WgcBackend

log = logging.getLogger(__name__)

# 自动选择顺序：WGC 窗口级抓屏优先（只抓目标窗口客户区，不受遮挡/其它窗口影响），
# 不可用或失败时按实测速度排序降级：dxgi 65fps > printwindow 32fps ≈ mss 32fps > bitblt（独显下常全黑）。
AUTO_ORDER: tuple[Type[CaptureBackend], ...] = (
    WgcBackend,
    DxcamBackend,
    PrintWindowBackend,
    MssBackend,
    BitBltBackend,
)

BACKEND_NAMES = {
    "wgc": WgcBackend,
    "bitblt": BitBltBackend,
    "printwindow": PrintWindowBackend,
    "dxgi": DxcamBackend,
    "mss": MssBackend,
}


class ScreenCapture:
    """带自动降级的抓图门面。"""

    #: 连续失败多少次后才尝试重新选一次后端
    FAIL_STREAK_BEFORE_RESELECT = 3
    #: 同一个实例最多重建几次后端（失败重试本身不重建）
    MAX_RESELECTS = 1

    def __init__(self, hwnd: int, backend: str = "auto", debug_dir: str = "logs/frames"):
        self.hwnd = hwnd
        self.backend_name = backend
        self.debug_dir = debug_dir
        self._backend: Optional[CaptureBackend] = None
        self._lock = threading.RLock()
        self._fail_streak = 0
        self._candidates: list[Type[CaptureBackend]] = []
        self.last_error: str = ""
        #: 后端选择失败过：grab 直接报错，不再每次重试都重建后端（外部重新 start 可解）
        self._start_failed = False
        #: 还能重建几次（失败后的重选上限；start 成功后重置）
        self._reselects_left = self.MAX_RESELECTS

    # ── 生命周期 ────────────────────────────────────────────────────────
    def start(self) -> "ScreenCapture":
        with self._lock:
            if self._backend is not None:
                return self
            self._start_failed = False
            if self.backend_name != "auto":
                cls = BACKEND_NAMES.get(self.backend_name)
                if cls is None:
                    raise CaptureError(f"未知抓图后端: {self.backend_name}")
                if not cls.is_available():
                    why = ""
                    reason_fn = getattr(cls, "unavailable_reason", None)
                    if callable(reason_fn):
                        try:
                            why = str(reason_fn() or "")
                        except Exception:  # noqa: BLE001
                            why = ""
                    raise CaptureError(f"后端 {cls.name} 依赖缺失" + (f"（{why}）" if why else ""))
                self._candidates = [cls]
            else:
                self._candidates = [c for c in AUTO_ORDER if c.is_available()]
            try:
                self._try_candidates()
            except CaptureError:
                self._start_failed = True
                raise
            self._reselects_left = self.MAX_RESELECTS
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
                try:
                    be.stop()  # 清掉半初始化的资源（例如已打开的 mss / 摄像头引用）
                except Exception:  # noqa: BLE001
                    pass
                continue
            if not ok:
                errors.append(f"{cls.name}: {why}")
                try:
                    be.stop()
                except Exception:  # noqa: BLE001
                    pass
                continue
            self._backend = be
            self._fail_streak = 0
            log.info("抓图后端已选定: %s", cls.name)
            return
        self.last_error = "; ".join(errors) or "没有可用后端"
        raise CaptureError(f"所有抓图后端都不可用: {self.last_error}")

    def stop(self) -> None:
        with self._lock:
            if self._backend is not None:
                self._backend.stop()
                self._backend = None
            self._fail_streak = 0
            self._start_failed = False
            self._reselects_left = self.MAX_RESELECTS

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
                if self._start_failed:
                    # 后端选过一轮全失败：不每次重试都重建，直接报错（窗口恢复时上层会重绑/重新 start）
                    raise CaptureError(f"抓图后端不可用（等重新 start）: {self.last_error}")
                self.start()
            assert self._backend is not None
            try:
                frame = self._backend.grab()
            except Exception as e:  # noqa: BLE001
                self._fail_streak += 1
                streak = self._fail_streak
                if retry_on_fail and streak >= self.FAIL_STREAK_BEFORE_RESELECT:
                    if self._reselects_left > 0:
                        self._reselects_left -= 1
                        self._fail_streak = 0
                        log.warning("抓图连续失败 %d 次，重新选择后端: %s", streak, e)
                        try:
                            self._backend.stop()
                        except Exception:  # noqa: BLE001
                            pass
                        self._backend = None
                        try:
                            self._try_candidates()
                        except CaptureError:
                            self._start_failed = True
                            raise
                    elif streak == self.FAIL_STREAK_BEFORE_RESELECT:
                        # 本实例已经重建过一轮：后面只报错，不再反复拆建
                        log.warning("抓图连续失败 %d 次（已重建过，不再重建后端）: %s", streak, e)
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
