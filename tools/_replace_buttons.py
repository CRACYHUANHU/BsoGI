"""批量替换 gui_tk.py 里的 ttk.Button -> RoundButton。

做法：ttk.Button(parent, text=..., command=...)  →  _btn(parent, text=..., command=...)
在 gui_tk 里加一个 `_btn()` 工厂：
    def _btn(self, parent, text="", command=None, **kw) -> RoundButton
"""
from __future__ import annotations

import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
P = os.path.join(ROOT, "tools", "gui_tk.py")


def main() -> int:
    s = open(P, encoding="utf-8").read()

    # 1) 导入 RoundButton
    if "from gui_widgets import RoundButton" not in s:
        s = s.replace(
            "TOOLS = os.path.join(ROOT, \"tools\")",
            "TOOLS = os.path.join(ROOT, \"tools\")\n\n"
            "try:\n"
            "    from gui_widgets import RoundButton\n"
            "except Exception:  # noqa: BLE001\n"
            "    RoundButton = None",
            1,
        )

    # 2) ttk.Button(...) -> self._btn(...)
    n = s.count("ttk.Button(")
    s = s.replace("ttk.Button(", "self._btn(")

    # 3) 插入 _btn 工厂方法（放在 _build_header 之前）
    if "def _btn(self" not in s:
        factory = '''
    # ── 圆角按钮工厂 ────────────────────────────────────────────────────
    def _btn(self, parent, text: str = "", command=None, **kw):
        """圆角按钮（Canvas 画的）。替换 ttk.Button 用。"""
        if RoundButton is None:
            return ttk.Button(parent, text=text, command=command)
        bg = kw.pop("bg", None)
        fg = kw.pop("fg", None)
        return RoundButton(
            parent, text=text, command=command,
            bg=bg or "#2d2d34", fg=fg or "#e8e8ec",
            **{k: v for k, v in kw.items()
               if k in ("radius", "padx", "pady", "font", "width", "height",
                        "hover", "active")},
        )

    def _build_header(self):'''
        s = s.replace("    def _build_header(self):", factory, 1)

    open(P, "w", encoding="utf-8").write(s)
    print(f"替换 ttk.Button {n} 处 -> _btn")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
