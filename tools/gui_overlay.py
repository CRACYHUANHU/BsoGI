"""透明叠加层（游戏窗口上的 HUD）。

在游戏窗口上叠一个**透明、置顶、点击穿透**的浮窗，
显示状态、当前任务和热键。点击穿透 = 不挡鼠标，游戏照常操作。

关键点：
    WS_EX_LAYERED      → 透明
    WS_EX_TRANSPARENT  → 点击穿透（鼠标消息直接穿透到游戏）
    WS_EX_TOOLWINDOW   → 不在任务栏出现
    WS_EX_NOACTIVATE   → 不抢焦点
    WS_EX_TOPMOST      → 置顶

位置跟随游戏窗口（WM_MOVE/WM_SIZE 时用 SetWindowPos 同步）。
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import tkinter as tk

# 扩展窗口样式
GWL_EXSTYLE = -20
WS_EX_LAYERED = 0x00080000
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_NOACTIVATE = 0x08000000
WS_EX_TOPMOST = 0x00000008
GWL_STYLE = -16
WS_POPUP = 0x80000000
WS_VISIBLE = 0x10000000

SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010

u = ctypes.windll.user32


class Overlay:
    """游戏窗口上的透明 HUD。"""

    def __init__(self, root: tk.Tk, game_hwnd: int,
                 lines: list[str] | None = None):
        self.root = root
        self.game_hwnd = int(game_hwnd)
        self._lines = list(lines or ["BsoGI · 就绪"])
        self._win: tk.Toplevel | None = None
        self._jobs: list[str] = []
        self._visible = True
        self._create()

    # ── 创建 ────────────────────────────────────────────────────────────
    def _create(self):
        w = tk.Toplevel(self.root)
        w.overrideredirect(True)          # 无边框
        w.configure(bg="#000000")         # 稍后整体透明
        w.attributes("-topmost", True)
        try:
            w.attributes("-alpha", 0.85)  # 半透明（原来设 0.0 后面没人改回来 → 永远看不见）
        except tk.TclError:
            pass
        self._win = w

        # 文字：左对齐，带一点阴影才有可读性
        self._label = tk.Label(
            w, text="", bg="#000000", fg="#ffffff",
            font=("Microsoft YaHei UI", 9), justify="left", anchor="w",
            padx=10, pady=8)
        self._label.pack(fill="both", expand=True)

        # 设置穿透 / 置顶 / 不进任务栏
        w.update_idletasks()
        # overrideredirect 的 Toplevel：Tk 自己的 hwnd 就是顶层窗口
        hwnd = w.winfo_id()
        try:
            parent = u.GetParent(hwnd)
            if parent:
                hwnd = parent
        except Exception:  # noqa: BLE001
            pass
        ex = u.GetWindowLongW(hwnd, GWL_EXSTYLE)
        u.SetWindowLongW(hwnd, GWL_EXSTYLE,
                         ex | WS_EX_LAYERED | WS_EX_TRANSPARENT
                         | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE | WS_EX_TOPMOST)
        self._hwnd = hwnd

        # 一开始的几行：热键 / 启动信息（默认显示）
        self.set_lines(self._lines)
        self._follow()

    # ── 内容 ────────────────────────────────────────────────────────────
    def set_lines(self, lines: list[str]):
        self._lines = list(lines)
        if self._win is None:
            return
        self._label.configure(text="\n".join(self._lines))
        self._win.update_idletasks()
        self._resize()

    def append_line(self, line: str):
        self.set_lines(self._lines + [line])

    def set_text(self, text: str):
        self.set_lines(text.splitlines() or [""])

    # ── 尺寸/位置 ───────────────────────────────────────────────────────
    def _resize(self):
        if self._win is None:
            return
        try:
            w = max(240, self._label.winfo_reqwidth() + 4)
            h = self._label.winfo_reqheight() + 4
            self._win.geometry(f"{w}x{h}+0+0")
        except tk.TclError:
            pass

    def _follow(self):
        """跟着游戏窗口走：每 300ms 同步位置（便宜，也别太频繁）。"""
        if self._win is None or not self._win.winfo_exists():
            return
        try:
            if not u.IsWindow(self.game_hwnd) or not u.IsWindowVisible(self.game_hwnd):
                self._win.withdraw()
            else:
                if u.IsIconic(self.game_hwnd):
                    self._win.withdraw()
                else:
                    rect = wt.RECT()
                    u.GetWindowRect(self.game_hwnd, ctypes.byref(rect))
                    # 窗口客户区左上
                    self._win.geometry(
                        f"+{rect.left + 14}+{rect.bottom - 120}")
                    self._win.deiconify()
                    u.SetWindowPos(self._hwnd, -1, 0, 0, 0, 0,
                                   SWP_NOZORDER | SWP_NOACTIVATE)
        except Exception:  # noqa: BLE001
            pass
        self._job = self.root.after(300, self._follow)

    # ── 开关 ────────────────────────────────────────────────────────────
    def set_visible(self, visible: bool):
        self._visible = visible
        if self._win is None:
            return
        if visible:
            self._win.deiconify()
        else:
            self._win.withdraw()

    def close(self):
        try:
            if self._win is not None:
                self._win.destroy()
        except Exception:  # noqa: BLE001
            pass
        self._win = None
