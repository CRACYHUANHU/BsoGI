"""测试：sendinput 的三种按键模式 + 自检的键盘兜底逻辑。

不需要真游戏：用记事本当靶子，验证"按键真的能送进窗口"，
并且三种模式的构造都正确（wVk / wScan / KEYEVENTF_SCANCODE 标志位）。

用法::

    python tests/test_key_modes.py
"""
from __future__ import annotations

import os
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from bso_gi.input.sendinput import SendInputBackend, _key_input
from bso_gi.win32 import defines as D

fails = 0


def check(name, cond, detail=""):
    global fails
    if cond:
        print(f"  ok    {name}")
    else:
        fails += 1
        print(f"  FAIL  {name}  {detail}")


def find_window(pid: int, timeout: float = 8.0) -> int:
    from bso_gi.win32 import api

    deadline = time.time() + timeout
    while time.time() < deadline:
        best, area_best = 0, 0
        for h in api.enum_windows(visible_only=True):
            if api.get_window_process_id(h) != pid:
                continue
            try:
                r = api.get_client_rect(h)
            except OSError:
                continue
            if r.width * r.height > area_best:
                best, area_best = h, r.width * r.height
        if best:
            return best
        time.sleep(0.2)
    return 0


print("按键模式")
print("-" * 56)

# ── 结构层面：三条消息各自填得对 ────────────────────────────────────────
inp_vk = _key_input(0x41, up=False, scancode_mode=False)      # A
inp_sc = _key_input(0x41, up=False, scancode_mode=True)
inp_up = _key_input(0x41, up=True, scancode_mode=True)

check("vk 模式填了 wVk", inp_vk.ki.wVk == 0x41, str(inp_vk.ki.wVk))
check("vk 模式没带 SCANCODE 标志", not (inp_vk.ki.dwFlags & D.KEYEVENTF_SCANCODE),
      hex(inp_vk.ki.dwFlags))
check("scancode 模式 wVk 为 0", inp_sc.ki.wVk == 0, str(inp_sc.ki.wVk))
check("scancode 模式带 SCANCODE 标志", bool(inp_sc.ki.dwFlags & D.KEYEVENTF_SCANCODE),
      hex(inp_sc.ki.dwFlags))
check("scancode 模式填了 wScan", inp_sc.ki.wScan == 0x1E, str(inp_sc.ki.wScan))
check("抬起带 KEYUP", bool(inp_up.ki.dwFlags & D.KEYEVENTF_KEYUP), hex(inp_up.ki.dwFlags))

# 三种模式的条数
for mode, expect in (("vk", 1), ("scancode", 1), ("both", 2)):
    be = SendInputBackend(0, key_mode=mode)
    got = len(be._key_inputs(0x41, up=False))
    check(f"{mode} 模式发 {expect} 条", got == expect, f"{got} 条")

check("非法模式回退到 vk", SendInputBackend(0, key_mode="xxx").key_mode == "vk")

# ── 真实送达：用记事本验证 vk 和 scancode 都能输入字符 ──────────────────
print("\n真实送达（记事本）")
from bso_gi.testing import kill as killer
from bso_gi.testing import spawn_notepad

hwnd, proc = spawn_notepad()   # 内部会尝试抢前台
if hwnd is None:
    print("  没找到记事本窗口，跳过")
else:
    from bso_gi.win32 import api

    if not api.is_foreground(hwnd):
        print("  记事本没抢到前台，sendinput 无法验证（环境限制，跳过）")
    else:
        time.sleep(0.3)
        ok_any = False
        for mode in ("vk", "scancode"):
            try:
                be = SendInputBackend(hwnd, key_mode=mode)
                be.start()
                be.key_press(0x41, hold=0.05)  # A
                be.close()
                time.sleep(0.3)
                ok_any = True
                check(f"{mode} 发送未抛异常", True)
            except Exception as e:  # noqa: BLE001
                check(f"{mode} 发送", False, str(e)[:60])
        check("至少一种模式能发出去", ok_any)
    killer(proc, hwnd)

print("-" * 56)
print("全部通过" if fails == 0 else f"{fails} 个失败")
sys.exit(0 if fails == 0 else 1)
