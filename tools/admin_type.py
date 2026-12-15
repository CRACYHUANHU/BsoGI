"""由管理员 GUI 通过通道调用：在文本输入框里 Ctrl+A 全选后输入文本。

用法: admin_type.py <text> [mode]
  mode=replace（默认）：Ctrl+A 全选 → 输入 text（替换原内容）
  mode=append：直接输入 text（不选择）
"""
from __future__ import annotations

import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

LOG = os.path.join(ROOT, "logs", "admin_type_out.txt")


def log(msg: str) -> None:
    try:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(f"[{time.strftime('%H:%M:%S')}] {msg}\n")
    except OSError:
        pass


def main(argv=None) -> int:
    argv = argv if argv is not None else sys.argv[1:]
    if not argv:
        log("用法: admin_type.py <text> [replace|append]")
        return 1
    text = argv[0]
    mode = argv[1] if len(argv) > 1 else "replace"

    from bso_gi.win32 import api
    from bso_gi.win32.window import AZUR_PROMILIA, find_game_window

    api.set_process_dpi_aware()
    w = find_game_window(AZUR_PROMILIA)
    if not w:
        log("!! 找不到游戏窗口")
        return 1
    hwnd = w.hwnd

    from bso_gi.input import InputController

    api.try_set_foreground(hwnd)
    time.sleep(0.25)
    with InputController(hwnd, backend="sendinput") as ctrl:
        if mode != "append":
            ctrl.hotkey(0x11, 0x41)   # Ctrl+A
            time.sleep(0.1)
        ctrl.type_text(text)
    log(f"已输入 {text!r} mode={mode} hwnd=0x{hwnd:X}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
