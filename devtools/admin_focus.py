"""由管理员 GUI 通过通道调用：把游戏窗口切到前台。

普通权限的 SetForegroundWindow 会被 UIPI 拒（返回 0），
所以走命令通道 → 管理员进程 → 切前台。
"""
from __future__ import annotations

import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

LOG = os.path.join(ROOT, "logs", "admin_focus_out.txt")


def log(msg: str) -> None:
    try:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(f"[{time.strftime('%H:%M:%S')}] {msg}\n")
    except OSError:
        pass


def main() -> int:
    from bso_gi.win32 import api
    from bso_gi.win32.window import AZUR_PROMILIA, find_game_window

    api.set_process_dpi_aware()
    w = find_game_window(AZUR_PROMILIA)
    if not w:
        log("!! 找不到游戏窗口")
        return 1

    hwnd = w.hwnd
    u = api.user32
    if u.IsIconic(hwnd):
        u.ShowWindow(hwnd, 9)   # SW_RESTORE
        time.sleep(0.5)
    ok = u.SetForegroundWindow(hwnd)
    time.sleep(0.5)
    fg = int(u.GetForegroundWindow() or 0)
    log(f"SetForegroundWindow={ok}  fg=0x{fg:X}  target=0x{hwnd:X}  match={fg == hwnd}")
    return 0 if fg == hwnd else 1


if __name__ == "__main__":
    sys.exit(main())
