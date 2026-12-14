"""由管理员 GUI 通过通道调用：点一个坐标（管理员权限才能操作管理员窗口）。

用法（写进 gui_cmd.json）::

    {"id":"click-1", "action":"run_tool",
     "args":{"script":"admin_click.py", "args":["959","883"]}}

第一个参数是 x，第二个是 y，第三个（可选）是窗口 hwnd。
窗口默认取游戏窗口（find_game_window 找 AzurPromilia）。
"""
from __future__ import annotations

import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

LOG = os.path.join(ROOT, "logs", "admin_click_out.txt")


def log(msg: str) -> None:
    try:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(f"[{time.strftime('%H:%M:%S')}] {msg}\n")
    except OSError:
        pass
    try:
        print(msg, flush=True)
    except UnicodeEncodeError:
        pass


def main(argv=None) -> int:
    argv = argv if argv is not None else sys.argv[1:]
    if len(argv) < 2:
        log("用法: admin_click.py x y [hwnd]")
        return 1

    import ctypes

    from bso_gi.win32 import api
    from bso_gi.win32.window import AZUR_PROMILIA, find_game_window

    api.set_process_dpi_aware()
    log(f"管理员={bool(ctypes.windll.shell32.IsUserAnAdmin())}")

    x, y = int(float(argv[0])), int(float(argv[1]))
    if len(argv) >= 3:
        hwnd = int(argv[2], 0)
    else:
        w = find_game_window(AZUR_PROMILIA)
        if not w:
            log("!! 找不到游戏窗口")
            return 1
        hwnd = w.hwnd
        log(f"游戏窗口: {w.describe()}")

    from bso_gi.input import InputController

    api.try_set_foreground(hwnd)
    time.sleep(0.5)
    with InputController(hwnd, backend="sendinput") as ctrl:
        ctrl.move_to(x, y)
        time.sleep(0.25)
        ctrl.click(x, y)
    log(f"已点击 ({x},{y}) hwnd=0x{hwnd:X}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
