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
        self._mark_win: tk.Toplevel | None = None
        self._mark_canvas: tk.Canvas | None = None
        self._boxes: list[dict] = []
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
            w.attributes("-alpha", 0.55)
        except tk.TclError:
            pass
        self._win = w

        # 文字：左对齐，带一点阴影才有可读性
        self._label = tk.Label(
            w, text="", bg="#000000", fg="#ffffff",
            font=("Microsoft YaHei UI", 8), justify="left", anchor="w",
            padx=8, pady=5)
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
        # 抓屏时排除自己（WDA_EXCLUDEFROMCAPTURE）：DXGI 看不到遮罩，不会挡住游戏按钮的识别
        try:
            u.SetWindowDisplayAffinity(hwnd, 0x00000011)
        except Exception:  # noqa: BLE001
            pass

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
                    # 窗口客户区顶部居中（避开左下的按钮/标签）
                    w = self._win.winfo_width()
                    gw = max(1, rect.right - rect.left)
                    x = rect.left + max(0, (gw - w) // 2)
                    self._win.geometry(f"+{x}+{rect.top + 8}")
                    self._win.deiconify()
                    u.SetWindowPos(self._hwnd, -1, 0, 0, 0, 0,
                                   SWP_NOZORDER | SWP_NOACTIVATE)
        except Exception:  # noqa: BLE001
            pass
        self._job = self.root.after(300, self._follow)

    # ── 识别框（参考 BetterGI 的识别结果可视化行为：透明、点击穿透、框+文字） ──
    def set_recognition_boxes(self, boxes: list[dict] | None):
        """画识别框：boxes=[{box:[x,y,w,h] 或 center:[x,y], text/desc, score, kind}]。

        坐标按 1920x1080 参考画面给出，按游戏窗口客户区缩放；独立透明点击穿透窗口，
        不阻挡游戏输入。外部未调用时不创建，不影响原文字 HUD。
        """
        self._boxes = list(boxes or [])
        self._ensure_mark_window()
        self._draw_marks()

    def _ensure_mark_window(self):
        if self._mark_win is not None:
            return
        w = tk.Toplevel(self.root)
        w.overrideredirect(True)
        w.configure(bg="#010203")
        w.attributes("-topmost", True)
        try:
            w.attributes("-transparentcolor", "#010203")
        except tk.TclError:
            pass
        c = tk.Canvas(w, bg="#010203", highlightthickness=0)
        c.pack(fill="both", expand=True)
        self._mark_win = w
        self._mark_canvas = c
        w.update_idletasks()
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
        self._mark_hwnd = hwnd

    def _draw_marks(self):
        c = self._mark_canvas
        if c is None or self._win is None:
            return
        try:
            rect = wt.RECT()
            u.GetClientRect(self.game_hwnd, ctypes.byref(rect))
            cw, ch = max(1, rect.right), max(1, rect.bottom)
            # 游戏窗口客户区在屏幕上的位置
            pt = wt.POINT(0, 0)
            u.ClientToScreen(self.game_hwnd, ctypes.byref(pt))
            c.delete("all")
            sx, sy = cw / 1920.0, ch / 1080.0
            for b in self._boxes:
                box = b.get("box")
                if box and len(box) >= 4:
                    x, y, bw, bh = [float(v) for v in box[:4]]
                elif b.get("center"):
                    cx0, cy0 = b["center"]
                    x, y, bw, bh = cx0 - 12, cy0 - 12, 24, 24
                else:
                    continue
                x1, y1 = x * sx, y * sy
                x2, y2 = (x + bw) * sx, (y + bh) * sy
                color = "#ff3b30" if b.get("phase") == "recognize" else "#34c759"
                c.create_rectangle(x1, y1, x2, y2, outline=color, width=2)
                label = str(b.get("text") or b.get("desc") or b.get("kind") or "")
                if b.get("score") is not None:
                    label += f" {float(b['score']):.2f}"
                if label:
                    c.create_text(x1 + 2, max(2, y1 - 10), anchor="sw", fill=color,
                                  text=label[:40], font=("Microsoft YaHei UI", 8))
            self._mark_win.geometry(f"{cw}x{ch}+{pt.x}+{pt.y}")
            self._mark_win.deiconify()
            u.SetWindowPos(getattr(self, "_mark_hwnd", 0), -1, 0, 0, 0, 0,
                           SWP_NOZORDER | SWP_NOACTIVATE)
        except Exception:  # noqa: BLE001
            pass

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
