"""启动前检查：权限对不对等、游戏在不在、能不能发输入。

这是「点了没反应」的**第一道防线**——UIPI 拦截是静默的，不查权限就会
白折腾半天（我们真踩过：游戏是管理员权限、工具是普通权限，
换成 SendInput / PostMessage / SetForegroundWindow 全都不起作用）。

用法::

    python -m bso_gi preflight
"""
from __future__ import annotations

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def main() -> int:
    from bso_gi.elevation import can_send_input_to, is_admin, process_elevated
    from bso_gi.win32 import api
    from bso_gi.win32.window import AZUR_PROMILIA, find_game_window

    api.set_process_dpi_aware()

    print("=" * 62)
    print(" 启动前检查")
    print("=" * 62)

    # 1) 本进程权限
    me = is_admin()
    print(f" 本进程管理员: {me}")

    # 2) 游戏窗口
    w = find_game_window(AZUR_PROMILIA)
    if not w:
        print(" 游戏窗口: 没找到（先启动游戏）")
        print("=" * 62)
        return 1
    print(f" 游戏窗口: {w.describe()}")
    print(f"   客户区: {w.client_size[0]}x{w.client_size[1]}")

    pid = w.pid
    tgt = process_elevated(pid)
    print(f" 游戏进程管理员: {tgt}")

    # 3) 权限对等
    ok, why = can_send_input_to(w.hwnd)
    print(f" 能否发输入: {'能' if ok else '不能'} —— {why}")

    if not ok:
        print()
        print(" 修复：")
        print("   右键 start.bat -> 以管理员身份运行")
        print("   或：start.bat admin --relaunch")
        print("=" * 62)
        return 2

    # 4) 抓图
    try:
        from bso_gi.capture import ScreenCapture

        with ScreenCapture(w.hwnd) as cap:
            f = cap.grab()
            print(f" 抓图: {cap.backend.name if cap.backend else '?'} "
                  f"{f.width}x{f.height} 空白={f.is_blank()}")
    except Exception as e:  # noqa: BLE001
        print(f" 抓图失败: {e}")

    print("=" * 62)
    print(" 可以开始")
    return 0


if __name__ == "__main__":
    sys.exit(main())
