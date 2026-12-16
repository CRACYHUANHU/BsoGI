"""屏幕级抓图：DXGI Desktop Duplication（dxcam）与 mss 兜底。

这两个拿的是整屏，需要按窗口客户区位置裁剪，并处理多显示器 / DPI 缩放。
"""
from __future__ import annotations

import atexit
import threading
import time

import numpy as np

from ..win32 import api
from .base import CaptureBackend, CaptureError
from .frame import Frame

# dxcam 摄像头进程内只保留一份：dxcam.create() 自己按 (device, output) 缓存实例，
# 重复 create 会打 "DXCamera instance already exists" 并返回同一个对象；旧对象没释放时
# 更会反复重配 DXGI DesktopDuplication。所以这里全局复用，重建前先 release + del。
_CAMERA_LOCK = threading.RLock()
_shared_camera = None


def _client_screen_rect(hwnd: int) -> tuple[int, int, int, int]:
    """客户区在屏幕坐标系里的 (left, top, right, bottom)。"""
    rect = api.get_client_rect(hwnd)
    left, top = api.client_to_screen(hwnd, 0, 0)
    return left, top, left + rect.width, top + rect.height


def _dxcam_create():
    """创建 dxcam 摄像头（单测替换这里，计数 / 注入假摄像头）。"""
    import dxcam

    return dxcam.create(output_color="BGR")


def _drop_shared_camera_locked() -> None:
    """release + del 当前共享摄像头（调用方须持 _CAMERA_LOCK）。"""
    global _shared_camera
    cam = _shared_camera
    _shared_camera = None
    if cam is None:
        return
    try:
        cam.release()
    except Exception:  # noqa: BLE001
        pass
    del cam


def shared_camera():
    """进程内共享的 dxcam 摄像头：复用同一个实例，已释放/没有才新建。

    新建前先把已释放的旧对象 release + del 掉（避免 dxcam 报 already exists）。
    """
    global _shared_camera
    with _CAMERA_LOCK:
        cam = _shared_camera
        if cam is not None and getattr(cam, "is_released", False):
            _drop_shared_camera_locked()
            cam = None
        if cam is None:
            cam = _dxcam_create()
            if cam is None:
                return None
            _shared_camera = cam
        return cam


def release_shared_camera() -> None:
    """释放并丢掉共享摄像头（退出 / 单测清理 / 需要彻底重建时用）。"""
    with _CAMERA_LOCK:
        _drop_shared_camera_locked()


atexit.register(release_shared_camera)


class MssBackend(CaptureBackend):
    """mss（底层 GDI/DXGI 双后端），稳但必须窗口可见、未被遮挡。"""

    name = "mss"
    requires_foreground = True

    def __init__(self, hwnd: int):
        super().__init__(hwnd)
        self._sct = None
        self._box = None

    @classmethod
    def is_available(cls) -> bool:
        try:
            import mss  # noqa: F401
        except ImportError:
            return False
        return True

    def start(self) -> None:
        import mss

        self._sct = mss.mss()
        self._refresh_box()

    def _refresh_box(self) -> None:
        l, t, r, b = _client_screen_rect(self.hwnd)
        self._box = {"left": l, "top": t, "width": max(1, r - l), "height": max(1, b - t)}

    def grab(self) -> Frame:
        if self._sct is None:
            raise CaptureError("后端未 start()")
        # 窗口移动/改尺寸后要重算，否则会截到别的区域
        self._refresh_box()
        raw = self._sct.grab(self._box)
        arr = np.asarray(raw, dtype=np.uint8)
        return Frame(image=arr[:, :, :3].copy(), source=self.name)

    def stop(self) -> None:
        if self._sct is not None:
            try:
                self._sct.close()
            except Exception:  # noqa: BLE001
                pass
            self._sct = None


class DxcamBackend(CaptureBackend):
    """dxcam / DXGI Desktop Duplication：后台可用，不走 GDI。"""

    name = "dxgi"
    requires_foreground = False

    def __init__(self, hwnd: int):
        super().__init__(hwnd)
        self._output = None
        self._region = None
        self._last = None

    @classmethod
    def is_available(cls) -> bool:
        try:
            import dxcam  # noqa: F401
        except ImportError:
            return False
        return True

    def start(self) -> None:
        # 已启动且共享摄像头还能用 → 直接复用（不调用 dxcam.create）
        if self._output is not None and not getattr(self._output, "is_released", False):
            return
        # 先校验客户区：无效窗口直接失败，不碰 dxcam（不会建出没人管的摄像头）
        _client_screen_rect(self.hwnd)
        # dxcam.create() 要在屏幕坐标里给 region，且必须落在某个输出（显示器）内。
        # 目标窗口可能部分在屏幕外，先把区域夹到输出范围内。
        cam = shared_camera()
        if cam is None:
            raise CaptureError("dxcam.create 失败（可能被其它独占捕获占用）")
        self._output = cam
        self._region = self._clamped_region()
        self._last = None
        for _ in range(3):
            img = self._output.grab(region=self._region)
            if img is not None:
                self._last = img
                return
            time.sleep(0.05)

    def _output_bounds(self) -> tuple[int, int, int, int]:
        """当前输出的 (left, top, right, bottom)。"""
        try:
            dev = self._output.device  # type: ignore[attr-defined]
            out = self._output.output  # type: ignore[attr-defined]
            left, top, right, bottom = dev.outputs[out].desc.DesktopCoordinates
            return int(left), int(top), int(right), int(bottom)
        except Exception:  # noqa: BLE001
            w = api.user32.GetSystemMetrics(0)
            h = api.user32.GetSystemMetrics(1)
            return 0, 0, w, h

    def _clamped_region(self) -> tuple[int, int, int, int]:
        l, t, r, b = _client_screen_rect(self.hwnd)
        ol, ot, orr, ob = self._output_bounds()
        cl, ct = max(l, ol), max(t, ot)
        cr, cb = min(r, orr), min(b, ob)
        if cr - cl < 8 or cb - ct < 8:
            # 完全在别的显示器上：退回整个客户区，让 dxcam 自己报错去降级
            return l, t, r, b
        return cl, ct, cr, cb

    def grab(self) -> Frame:
        if self._output is None:
            raise CaptureError("后端未 start()")
        l, t, r, b = _client_screen_rect(self.hwnd)
        want = self._clamped_region()
        if want != self._region:
            self._region = want
        img = self._output.grab(region=self._region)
        if img is None:
            # 画面静止时 DXGI 不出新帧；退上次成功的帧，而不是报错
            if self._last is not None:
                return Frame(image=self._last, source=f"{self.name}(cached)")
            for _ in range(6):
                time.sleep(0.03)
                img = self._output.grab(region=self._region)
                if img is not None:
                    break
            if img is None:
                raise CaptureError("dxcam 拿不到帧（画面静止且无缓存）")
        self._last = img
        frame = Frame(image=np.ascontiguousarray(img), source=self.name)
        # 如果区域被夹过，帧和图窗左上角有偏移，这里补上
        dl = l - self._region[0]
        dt_ = t - self._region[1]
        return Frame(image=frame.image, offset=(-dl, -dt_), source=self.name)

    def stop(self) -> None:
        # 共享摄像头全局只一份，这里只解除本后端的引用，不 release（别的后端/线程可能还在用）；
        # 下次 start() 继续复用同一个实例。真要重建走 shared_camera() 的 release+del 路径。
        self._output = None
        self._region = None
        self._last = None
