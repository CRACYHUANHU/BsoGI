"""点击动效层：在游戏窗口上方叠一个透明、点击穿透的窗口，点击位置闪一个扩散圈。

给用户「点了有没有生效」的视觉反馈：任务每次 click/click_match 时由
bso_gi.feedback.click_feedback(x, y) 触发（x,y 是游戏窗口客户区坐标）。
线程安全：任务线程只往队列里塞坐标，Tk 线程每 50ms 取出来画。
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import threading
import tkinter as tk

GWL_EXSTYLE = -20
WS_EX_LAYERED = 0x00080000
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_NOACTIVATE = 0x08000000
WS_EX_TOPMOST = 0x00000008

u = ctypes.windll.user32
try:
    u.SetProcessDPIAware()
except Exception:  # noqa: BLE001
    pass


def _client_rect_screen(hwnd: int):
    rc = wt.RECT()
    u.GetClientRect(hwnd, ctypes.byref(rc))
    pt = wt.POINT(0, 0)
    u.ClientToScreen(hwnd, ctypes.byref(pt))
    return pt.x, pt.y, rc.right - rc.left, rc.bottom - rc.top


class ClickFX:
    def __init__(self, root: tk.Tk, game_hwnd: int):
        self.root = root
        self.hwnd = int(game_hwnd)
        self._lock = threading.Lock()
        self._pending: list[tuple[int, int]] = []
        self._win: tk.Toplevel | None = None
        self._canvas: tk.Canvas | None = None
        self._started = False

    def flash(self, x: int, y: int) -> None:
        with self._lock:
            if len(self._pending) < 50:
                self._pending.append((int(x), int(y)))
        if not self._started:
            self._started = True
            try:
                self.root.after(30, self._poll)
            except Exception:  # noqa: BLE001
                self._started = False

    def _ensure(self) -> None:
        if self._win is not None:
            return
        w = tk.Toplevel(self.root)
        w.overrideredirect(True)
        w.attributes("-topmost", True)
        bg = "#010101"
        w.configure(bg=bg)
        try:
            w.attributes("-transparentcolor", bg)
        except tk.TclError:
            pass
        w.update_idletasks()
        hwnd = w.winfo_id()
        try:
            parent = u.GetParent(hwnd)
            if parent:
                hwnd = parent
        except Exception:  # noqa: BLE001
            pass
        ex = u.GetWindowLongW(hwnd, GWL_EXSTYLE)
        try:
            u.SetWindowDisplayAffinity(hwnd, 0x00000011)
        except Exception:  # noqa: BLE001
            pass
        u.SetWindowLongW(hwnd, GWL_EXSTYLE,
                         ex | WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW
                         | WS_EX_NOACTIVATE | WS_EX_TOPMOST)
        self._win = w
        self._canvas = tk.Canvas(w, bg=bg, highlightthickness=0, bd=0)
        self._canvas.pack(fill="both", expand=True)

    def _poll(self) -> None:
        items: list[tuple[int, int]] = []
        try:
            with self._lock:
                if self._pending:
                    items = self._pending[:]
                    self._pending.clear()
            if items:
                self._ensure()
                gx, gy, gw, gh = _client_rect_screen(self.hwnd)
                if gw > 0 and gh > 0:
                    self._win.geometry(f"{gw}x{gh}+{gx}+{gy}")
                    for x, y in items:
                        if 0 <= x < gw and 0 <= y < gh:
                            self._ripple(x, y)
        except Exception:  # noqa: BLE001
            pass
        try:
            self.root.after(40, self._poll)
        except Exception:  # noqa: BLE001
            self._started = False

    def _ripple(self, x: int, y: int) -> None:
        c = self._canvas
        if c is None:
            return
        for i, col in enumerate(("#00e5ff", "#7df9ff", "#ffffff")):
            r = 10 + i * 9
            try:
                item = c.create_oval(x - r, y - r, x + r, y + r, outline=col, width=3)
                self.root.after(90 + i * 70, lambda it=item: self._safe_delete(it))
            except Exception:  # noqa: BLE001
                break

    def _safe_delete(self, item) -> None:
        try:
            if self._canvas is not None:
                self._canvas.delete(item)
        except Exception:  # noqa: BLE001
            pass

    def close(self) -> None:
        try:
            if self._win is not None:
                self._win.destroy()
        except Exception:  # noqa: BLE001
            pass
        self._win = None
        self._canvas = None
