"""圆角按钮（Tk 没有原生圆角，用 Canvas 画）。

Tk 的 ttk.Button 是系统画的原生按钮，无法圆角。
所以改用 Canvas：画一个圆角矩形 + 文字，绑 <Button-1> 做点击。

用法::

    b = RoundButton(parent, text="开始托管", command=fn,
                    bg="#4c8dff", fg="#ffffff", radius=10)
    b.pack(side="left")
    b.set_enabled(False)   # 禁用
"""
from __future__ import annotations

import tkinter as tk
from typing import Callable, Optional


def round_rect(canvas: tk.Canvas, x1: int, y1: int, x2: int, y2: int,
               r: int, **kw) -> int:
    """在 canvas 上画圆角矩形，返回 item id。

    Tk 没现成的圆角矩形；用 polygon + smooth 模拟。
    smooth=1 会变成 B 样条，圆角会过圆；用 3 点 + smooth 做近似圆角。
    """
    points = [
        x1 + r, y1,
        x2 - r, y1,
        x2, y1,
        x2, y1 + r,
        x2, y2 - r,
        x2, y2,
        x2 - r, y2,
        x1 + r, y2,
        x1, y2,
        x1, y2 - r,
        x1, y1 + r,
        x1, y1,
    ]
    return canvas.create_polygon(points, smooth=True, **kw)


class RoundButton(tk.Canvas):
    """圆角按钮：Canvas 画圆角矩形 + 居中文字。"""

    def __init__(self, parent, text: str, command: Optional[Callable] = None,
                 bg: str = "#2d2d34", fg: str = "#e8e8ec",
                 hover: str = "#3a3a44", active: str = "#4c8dff",
                 radius: int = 12, padx: int = 18, pady: int = 8,
                 font=("Microsoft YaHei UI", 10, "bold"),
                 width: int | None = None, height: int | None = None,
                 disabled_bg: str = "#2a2a30", disabled_fg: str = "#6b6b75", **kw):
        self._text = text
        self._command = command
        self._bg = bg
        self._fg = fg
        self._bhover = hover
        self._active = active
        self._radius = radius
        self._font = font
        self._disabled = False
        self._disabled_bg = disabled_bg
        self._disabled_fg = disabled_fg

        # 先量文字尺寸来决定 canvas 大小
        tmp = tk.Label(parent, text=text, font=font)
        try:
            tw = tmp.winfo_reqwidth()
            th = tmp.winfo_reqheight()
        finally:
            tmp.destroy()

        self._bw = width or (tw + padx * 2)
        self._bh = height or (th + pady * 2)

        # ttk.LabelFrame 这类 ttk 控件没有 bg 选项，cget 会抛错 → 用常亮色兜底
        try:
            pbg = parent.cget("bg")
        except Exception:  # noqa: BLE001
            pbg = "#25252b"

        super().__init__(parent, width=self._bw, height=self._bh,
                         bg=pbg, highlightthickness=0, bd=0, **kw)

        self._bg_item = round_rect(self, 0, 0, self._bw, self._bh, radius,
                                   fill=bg, outline="")
        self._text_item = self.create_text(self._bw // 2, self._bh // 2, text=text,
                                           fill=fg, font=font)

        self.bind("<Button-1>", self._on_press)
        self.bind("<ButtonRelease-1>", self._on_release)
        self.bind("<Enter>", self._on_enter)
        self.bind("<Leave>", self._on_leave)
        self.configure(cursor="hand2")

    # ── 事件 ────────────────────────────────────────────────────────────
    def _on_enter(self, _e=None):
        if not self._disabled:
            self.itemconfigure(self._bg_item, fill=self._bhover)

    def _on_leave(self, _e=None):
        self.itemconfigure(self._bg_item, fill=self._bg)

    def _on_press(self, _e=None):
        if not self._disabled:
            self.itemconfigure(self._bg_item, fill=self._active)

    def _on_release(self, e=None):
        if self._disabled:
            return
        self.itemconfigure(self._bg_item, fill=self._bg)
        # 只在按钮范围内才算点击
        if e is not None:
            if 0 <= e.x <= self._bw and 0 <= e.y <= self._bh:
                if self._command:
                    self._command()

    # ── 对外 ────────────────────────────────────────────────────────────
    def set_enabled(self, enabled: bool):
        self._disabled = not enabled
        if self._disabled:
            self.itemconfigure(self._bg_item, fill=self._disabled_bg)
            self.itemconfigure(self._text_item, fill=self._disabled_fg)
            self.configure(cursor="")
        else:
            self.itemconfigure(self._bg_item, fill=self._bg)
            self.itemconfigure(self._text_item, fill=self._fg)
            self.configure(cursor="hand2")

    def configure_text(self, text: str):
        self._text = text
        self.itemconfigure(self._text_item, text=text)

    # 兼容 ttk.Button 的 configure(state="disabled"/"normal", bg=..., fg=..., font=...)
    def configure(self, cnf=None, **kw):
        state = kw.pop("state", None)
        if state is not None:
            self.set_enabled(state != "disabled")
        # bg/fg/font 这些是 Canvas 没有的选项 —— 改内部的图形元素
        if "bg" in kw:
            self._bg = kw.pop("bg")
            self.itemconfigure(self._bg_item, fill=self._bg)
        if "fg" in kw:
            self._fg = kw.pop("fg")
            self.itemconfigure(self._text_item, fill=self._fg)
        if "font" in kw:
            self._font = kw.pop("font")
            self.itemconfigure(self._text_item, font=self._font)
        if "text" in kw:
            self.configure_text(kw.pop("text"))
        if cnf or kw:
            super().configure(cnf, **kw)

    config = configure
