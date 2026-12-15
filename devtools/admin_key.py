"""由管理员 GUI 通过通道调用：发送一个按键（支持按住 hold）。

用法（写进 gui_cmd.json）::

    {"id":"key-1", "action":"run_tool",
     "args":{"script":"admin_key.py", "args":["87", "0.5"]}}   # 87='W'

参数：
    args[0] = 虚拟键码（十进制或 0x 前缀）
    args[1] = 按住秒数（可选，默认 0.1）
    args[2] = 窗口 hwnd（可选，默认找游戏窗口）
"""
from __future__ import annotations

import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

LOG = os.path.join(ROOT, "logs", "admin_key_out.txt")


def log(msg: str) -> None:
    try:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(f"[{time.strftime('%H:%M:%S')}] {msg}\n")
    except OSError:
        pass


def main(argv=None) -> int:
    argv = argv if argv is not None else sys.argv[1:]
    if not argv:
        log("用法: admin_key.py <vk> [hold] [hwnd]")
        return 1

    from bso_gi.win32 import api
    from bso_gi.win32.window import AZUR_PROMILIA, find_game_window

    api.set_process_dpi_aware()

    vk = int(str(argv[0]), 0)
    hold = float(argv[1]) if len(argv) > 1 else 0.1
    if len(argv) > 2:
        hwnd = int(argv[2], 0)
    else:
        w = find_game_window(AZUR_PROMILIA)
        if not w:
            log("!! 找不到游戏窗口")
            return 1
        hwnd = w.hwnd

    from bso_gi.input import InputController

    api.try_set_foreground(hwnd)
    time.sleep(0.3)
    with InputController(hwnd, backend="sendinput") as ctrl:
        ctrl.key_press(vk, hold=hold)
    log(f"已按键 vk=0x{vk:02X} hold={hold}s hwnd=0x{hwnd:X}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
