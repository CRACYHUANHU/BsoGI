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

# 自动选择顺序（最好 → 最差）：
#   WGC         窗口级抓屏，只抓目标窗口客户区、不受遮挡/其它窗口影响，最干净
#   DXGI        DesktopDuplication，实测稳（65fps）
#   mss         桌面抓屏兜底（窗口要可见/前台）
#   PrintWindow 走 GDI 渲染，对 D3D 窗口常黑
#   BitBlt      最差（独显下常全黑）
# 前一个不可用/启动失败/校验失败/运行中连续抓帧失败都会逐级降级到下一个。
AUTO_ORDER: tuple[Type[CaptureBackend], ...] = (
    WgcBackend,
    DxcamBackend,
    MssBackend,
    PrintWindowBackend,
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
    """带自动降级的抓图门面。

    候选顺序 = AUTO_ORDER（auto）或显式指定的单个后端。启动/校验失败、或运行中
    连续抓帧失败，都会降级到候选里的下一个后端；失败过的后端不会再被重选回去；
    候选都试完就停在后端不可用状态（等上层重新 start）。
    """

    #: 运行中连续抓帧失败多少次后降级到下一个后端
    FAIL_STREAK_BEFORE_DEGRADE = 3

    def __init__(self, hwnd: int, backend: str = "auto", debug_dir: str = "logs/frames"):
        self.hwnd = hwnd
        self.backend_name = backend
        self.debug_dir = debug_dir
        self._backend: Optional[CaptureBackend] = None
        self._lock = threading.RLock()
        self._fail_streak = 0
        self._candidates: list[Type[CaptureBackend]] = []
        self._candidate_index = -1
        self.last_error: str = ""
        #: 本轮 start 以来降级过的后端及原因（全失败时报错要把每一级都列出来）
        self._degrade_notes: list[str] = []
        #: 后端全部不可用：grab 直接报错，不反复重建（外部重新 start 可解）
        self._start_failed = False

    # ── 生命周期 ────────────────────────────────────────────────────────
    def start(self) -> "ScreenCapture":
        with self._lock:
            if self._backend is not None:
                return self
            self._start_failed = False
            self._fail_streak = 0
            self._candidate_index = -1
            self._degrade_notes = []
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
                self._try_candidates(0)
            except CaptureError:
                self._start_failed = True
                raise
            return self

    def _try_candidates(self, start: int = 0, prefix: str = "") -> None:
        """从第 start 个候选往后逐个 start+validate；全失败抛 CaptureError（列出各后端原因）。"""
        errors: list[str] = [prefix] if prefix else []
        for i in range(max(0, int(start)), len(self._candidates)):
            cls = self._candidates[i]
            be = cls(self.hwnd)
            try:
                be.start()
                ok, why = be.validate()
            except Exception as e:  # noqa: BLE001
                errors.append(f"{cls.name}: start 失败 {e}")
                log.info("抓图后端 %s 启动失败: %s（试下一个）", cls.name, e)
                try:
                    be.stop()  # 清掉半初始化的资源（例如已打开的 mss / 摄像头引用）
                except Exception:  # noqa: BLE001
                    pass
                continue
            if not ok:
                errors.append(f"{cls.name}: {why}")
                log.info("抓图后端 %s 校验失败: %s（试下一个）", cls.name, why)
                try:
                    be.stop()
                except Exception:  # noqa: BLE001
                    pass
                continue
            self._backend = be
            self._candidate_index = i
            self._fail_streak = 0
            self.last_error = ""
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
            self._candidate_index = -1
            self._degrade_notes = []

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
                if retry_on_fail and streak >= self.FAIL_STREAK_BEFORE_DEGRADE:
                    self._degrade(streak, e)
                raise CaptureError(f"抓帧失败: {e}") from e
            self._fail_streak = 0
            return frame

    def _degrade(self, streak: int, err: Exception) -> None:
        """当前后端连续失败：停掉它，降级到候选里的下一个（不会重选回已失败的）。"""
        old = self._backend
        old_name = old.name if old is not None else "?"
        try:
            if old is not None:
                old.stop()
        except Exception:  # noqa: BLE001
            pass
        self._backend = None
        self._fail_streak = 0
        self._degrade_notes.append(f"{old_name}: 连续失败 {streak} 次: {err}")
        next_index = self._candidate_index + 1
        if next_index >= len(self._candidates):
            self._start_failed = True
            self.last_error = "; ".join(self._degrade_notes) + "（后面没有可降级的后端）"
            log.warning("抓图连续失败 %d 次，%s 失败（%s），后面没有可降级的后端了",
                        streak, old_name, err)
            raise CaptureError(f"抓图后端不可用（等重新 start）: {self.last_error}")
        next_name = self._candidates[next_index].name
        log.warning("抓图连续失败 %d 次，%s 失败 → 降级 %s: %s", streak, old_name, next_name, err)
        try:
            self._try_candidates(next_index, prefix="; ".join(self._degrade_notes))
        except CaptureError:
            self._start_failed = True
            raise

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
