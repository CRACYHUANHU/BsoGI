"""由管理员 GUI 通过通道调用：滚轮（拉远/拉近镜头）。

用法（gui_cmd.json）::

    {"id":"scroll-1", "action":"run_tool",
     "args":{"script":"admin_scroll.py", "args":["-3"]}}   # 负=向后滚（拉远）

参数：
    args[0] = 滚轮格数（正=向前/拉近，负=向后/拉远）
    args[1] = 可选 hwnd
"""
from __future__ import annotations

import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

LOG = os.path.join(ROOT, "logs", "admin_scroll_out.txt")


def log(msg: str) -> None:
    try:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(f"[{time.strftime('%H:%M:%S')}] {msg}\n")
    except OSError:
        pass


def main(argv=None) -> int:
    argv = argv if argv is not None else sys.argv[1:]
    from bso_gi.win32 import api
    from bso_gi.win32.window import AZUR_PROMILIA, find_game_window

    api.set_process_dpi_aware()

    clicks = int(argv[0]) if argv else -3
    if len(argv) > 1:
        hwnd = int(argv[1], 0)
    else:
        w = find_game_window(AZUR_PROMILIA)
        if not w:
            log("!! 找不到游戏窗口")
            return 1
        hwnd = w.hwnd

    from bso_gi.input.sendinput import SendInputBackend

    api.try_set_foreground(hwnd)
    time.sleep(0.3)
    be = SendInputBackend(hwnd)
    be.start()
    try:
        be.scroll(clicks)
    finally:
        be.close()
    log(f"滚轮 {clicks} 格 hwnd=0x{hwnd:X}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
