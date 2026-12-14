"""BitBlt 抓图：直接向窗口 DC 拷位图，速度最快。

局限：DWM 合成后的窗口（独显全屏 / 某些 Unity 配置）常常只能拿到黑帧。
所以调用方必须用 CaptureBackend.validate() 校验，黑了就换后端。
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
from typing import Optional

import numpy as np

from ..win32 import api
from ..win32.defines import BI_RGB, DIB_RGB_COLORS, SRCCOPY, BITMAPINFO, BITMAPINFOHEADER
from .base import CaptureBackend, CaptureError
from .frame import Frame

gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
gdi32.CreateCompatibleDC.argtypes = [wt.HDC]
gdi32.CreateCompatibleDC.restype = wt.HDC
gdi32.CreateDIBSection.argtypes = [
    wt.HDC, ctypes.POINTER(BITMAPINFO), wt.UINT, ctypes.POINTER(ctypes.c_void_p), wt.HANDLE, wt.DWORD
]
gdi32.CreateDIBSection.restype = wt.HBITMAP
gdi32.SelectObject.argtypes = [wt.HDC, wt.HGDIOBJ]
gdi32.SelectObject.restype = wt.HGDIOBJ
gdi32.DeleteObject.argtypes = [wt.HGDIOBJ]
gdi32.DeleteObject.restype = wt.BOOL
gdi32.DeleteDC.argtypes = [wt.HDC]
gdi32.DeleteDC.restype = wt.BOOL
gdi32.BitBlt.argtypes = [wt.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wt.HDC, ctypes.c_int, ctypes.c_int, wt.DWORD]
gdi32.BitBlt.restype = wt.BOOL
gdi32.GdiFlush.argtypes = []
gdi32.GdiFlush.restype = wt.BOOL


class BitBltBackend(CaptureBackend):
    name = "bitblt"
    requires_foreground = False

    def __init__(self, hwnd: int):
        super().__init__(hwnd)
        self._src_dc = None
        self._mem_dc = None
        self._bmp = None
        self._bits = None
        self._old = None
        self._w = 0
        self._h = 0

    @classmethod
    def is_available(cls) -> bool:
        return True

    def start(self) -> None:
        rect = api.get_client_rect(self.hwnd)
        self._w, self._h = rect.width, rect.height
        if self._w <= 0 or self._h <= 0:
            raise CaptureError(f"客户区尺寸非法 {self._w}x{self._h}")

        self._src_dc = api.user32.GetDC(self.hwnd)
        if not self._src_dc:
            raise CaptureError("GetDC 失败")
        self._mem_dc = gdi32.CreateCompatibleDC(self._src_dc)
        if not self._mem_dc:
            raise CaptureError("CreateCompatibleDC 失败")

        bmi = BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = self._w
        bmi.bmiHeader.biHeight = -self._h  # 负数 = 自顶向下
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = BI_RGB

        bits = ctypes.c_void_p()
        self._bmp = gdi32.CreateDIBSection(
            self._mem_dc, ctypes.byref(bmi), DIB_RGB_COLORS, ctypes.byref(bits), None, 0
        )
        if not self._bmp or not bits:
            raise CaptureError("CreateDIBSection 失败")
        self._bits = bits
        self._old = gdi32.SelectObject(self._mem_dc, self._bmp)

    def grab(self) -> Frame:
        if not self._mem_dc:
            raise CaptureError("后端未 start()")
        ok = gdi32.BitBlt(self._mem_dc, 0, 0, self._w, self._h, self._src_dc, 0, 0, SRCCOPY)
        gdi32.GdiFlush()
        if not ok:
            raise CaptureError("BitBlt 调用失败")
        buf = ctypes.string_at(self._bits, self._w * self._h * 4)
        arr = np.frombuffer(buf, dtype=np.uint8).reshape(self._h, self._w, 4)
        return Frame(image=arr[:, :, :3].copy(), source=self.name)

    @property
    def size(self) -> tuple[int, int]:
        return self._w, self._h

    def stop(self) -> None:
        try:
            if self._mem_dc and self._old:
                gdi32.SelectObject(self._mem_dc, self._old)
            if self._bmp:
                gdi32.DeleteObject(self._bmp)
            if self._mem_dc:
                gdi32.DeleteDC(self._mem_dc)
            if self._src_dc:
                api.user32.ReleaseDC(self.hwnd, self._src_dc)
        finally:
            self._src_dc = self._mem_dc = self._bmp = self._bits = self._old = None


# PrintWindow 在 user32 里
api.user32.PrintWindow.argtypes = [wt.HWND, wt.HDC, wt.UINT]
api.user32.PrintWindow.restype = wt.BOOL


class PrintWindowBackend(CaptureBackend):
    """让窗口自己画一份到我们给的 DC，能绕开 DWM 合成的黑屏。

    PW_RENDERFULLCONTENT(0x2) 对 DirectComposition / 硬件加速窗口有效。
    """

    name = "printwindow"
    requires_foreground = False

    def __init__(self, hwnd: int, flags: int = 0x00000002):
        super().__init__(hwnd)
        self.flags = flags
        self._mem_dc = None
        self._bmp = None
        self._bits = None
        self._old = None
        self._w = 0
        self._h = 0

    @classmethod
    def is_available(cls) -> bool:
        return True

    def start(self) -> None:
        rect = api.get_client_rect(self.hwnd)
        self._w, self._h = rect.width, rect.height
        if self._w <= 0 or self._h <= 0:
            raise CaptureError(f"客户区尺寸非法 {self._w}x{self._h}")
        screen_dc = api.user32.GetDC(0)
        try:
            self._mem_dc = gdi32.CreateCompatibleDC(screen_dc)
        finally:
            api.user32.ReleaseDC(0, screen_dc)
        if not self._mem_dc:
            raise CaptureError("CreateCompatibleDC 失败")

        bmi = BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = self._w
        bmi.bmiHeader.biHeight = -self._h
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = BI_RGB
        bits = ctypes.c_void_p()
        self._bmp = gdi32.CreateDIBSection(
            self._mem_dc, ctypes.byref(bmi), DIB_RGB_COLORS, ctypes.byref(bits), None, 0
        )
        if not self._bmp or not bits:
            raise CaptureError("CreateDIBSection 失败")
        self._bits = bits
        self._old = gdi32.SelectObject(self._mem_dc, self._bmp)

    def grab(self) -> Frame:
        if not self._mem_dc:
            raise CaptureError("后端未 start()")
        ok = api.user32.PrintWindow(self.hwnd, self._mem_dc, self.flags)
        gdi32.GdiFlush()
        if not ok:
            raise CaptureError("PrintWindow 返回失败")
        buf = ctypes.string_at(self._bits, self._w * self._h * 4)
        arr = np.frombuffer(buf, dtype=np.uint8).reshape(self._h, self._w, 4)
        return Frame(image=arr[:, :, :3].copy(), source=self.name)

    def stop(self) -> None:
        try:
            if self._mem_dc and self._old:
                gdi32.SelectObject(self._mem_dc, self._old)
            if self._bmp:
                gdi32.DeleteObject(self._bmp)
            if self._mem_dc:
                gdi32.DeleteDC(self._mem_dc)
        finally:
            self._mem_dc = self._bmp = self._bits = self._old = None
