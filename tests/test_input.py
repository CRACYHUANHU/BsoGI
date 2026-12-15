"""输入层单测：wParam/lParam 打包、滚轮坐标换算、能力表一致性。

这些 Message 打包最容易出错，而且错了不会报错——只是"点了没反应"。
所以逐个位验证。

用法::

    python tests/test_input.py
"""
from __future__ import annotations

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

fails = 0


def check(name, cond, detail=""):
    global fails
    if cond:
        print(f"  ok    {name}")
    else:
        fails += 1
        print(f"  FAIL  {name}  {detail}")


print("输入层打包")
print("-" * 52)

from bso_gi.input import BACKEND_NAMES
from bso_gi.input.postmessage import D_MAKELPARAM, D_MAKEWPARAM, PostMessageBackend, _key_lparam

# ── lParam 打包 ─────────────────────────────────────────────────────────
lp = D_MAKELPARAM(100, 200)
check("lParam 低位是 X", (lp & 0xFFFF) == 100, hex(lp))
check("lParam 高位是 Y", ((lp >> 16) & 0xFFFF) == 200, hex(lp))

lp2 = D_MAKELPARAM(1920, 1080)
check("lParam 大坐标不溢出", (lp2 & 0xFFFF) == 1920 and ((lp2 >> 16) & 0xFFFF) == 1080, hex(lp2))

lp3 = D_MAKELPARAM(0, 0)
check("lParam 零值", lp3 == 0)

# ── wParam 打包（滚轮） ─────────────────────────────────────────────────
wp = D_MAKEWPARAM(120, 0)
check("滚轮向上 wParam", wp == 120, hex(wp))
wp2 = D_MAKEWPARAM((-120) & 0xFFFF, 0)
check("滚轮向下 wParam 是负数补码", (wp2 & 0xFFFF) == 0xFF88, hex(wp2))
# 有符号解释应当等于 -120
signed = wp2 & 0xFFFF
if signed >= 0x8000:
    signed -= 0x10000
check("负数能还原成 -120", signed == -120, signed)

wp3 = D_MAKEWPARAM(120, 0x0008)  # Ctrl 按下
check("wParam 高位是键状态", ((wp3 >> 16) & 0xFFFF) == 8, hex(wp3))

# ── 键盘 lParam ─────────────────────────────────────────────────────────
down = _key_lparam(0x41, up=False)   # A
up = _key_lparam(0x41, up=True)
check("键盘按下（首次）bit30=0", ((down >> 30) & 1) == 0, bin(down))
check("键盘按下 bit31=0", (down >> 31) & 1 == 0, bin(down))
check("键盘抬起 bit30=1", (up >> 30) & 1 == 1, bin(up))
check("键盘抬起 bit31=1", (up >> 31) & 1 == 1, bin(up))
check("repeat count = 1", (down & 0xFFFF) == 1, hex(down))

ext = _key_lparam(0x25, up=False)  # ← 方向键，属于扩展键
check("方向键带扩展位", (ext >> 24) & 1 == 1, bin(ext))

nonext = _key_lparam(0x41, up=False)  # A
check("普通字母不带扩展位", (nonext >> 24) & 1 == 0, bin(nonext))

# ── 能力表 ──────────────────────────────────────────────────────────────
print("\n能力表")
for name, cls in BACKEND_NAMES.items():
    caps = cls.capabilities
    print(f"  {name:12s} bg={int(caps.background)} click={int(caps.click)} "
          f"wheel={int(caps.wheel)} moveby={int(caps.move_relative)} key={int(caps.key)}")

pm = BACKEND_NAMES["postmessage"].capabilities
si = BACKEND_NAMES["sendinput"].capabilities
gp = BACKEND_NAMES["gamepad"].capabilities

check("后台后端能滚轮", pm.wheel)
check("后台后端不能转视角", not pm.move_relative)
check("前台后端能滚轮", si.wheel)
check("前台后端能转视角", si.move_relative)
check("前台后端不是后台", not si.background)
check("手柄是后台", gp.background)
check("手柄能转视角", gp.move_relative)
check("手柄不能点坐标", not gp.click_client_coords)

# ── 每个后端都实现了 scroll / move_by（不抛 NotImplemented）──────────
print("\n方法实现")
for name, cls in BACKEND_NAMES.items():
    has_scroll = cls.scroll is not __import__("bso_gi.input.base", fromlist=["InputBackend"]).InputBackend.scroll
    has_moveby = cls.move_by is not __import__("bso_gi.input.base", fromlist=["InputBackend"]).InputBackend.move_by
    check(f"{name} 实现了 scroll", has_scroll)
    check(f"{name} 实现了 move_by", has_moveby)

# ── postmessage 的滚轮要用屏幕坐标 ──────────────────────────────────────
print("\n滚轮坐标（需要真窗口）")
try:
    import ctypes

    hwnd = ctypes.windll.user32.GetForegroundWindow()
    if hwnd:
        from bso_gi.win32 import api

        api.set_process_dpi_aware()
        sx, sy = api.client_to_screen(hwnd, 10, 10)
        check("ClientToScreen 可用", isinstance(sx, int) and isinstance(sy, int), f"{sx},{sy}")
    else:
        print("  没有前台窗口，跳过")
except Exception as e:  # noqa: BLE001
    print(f"  跳过: {e}")

print("-" * 52)
print("全部通过" if fails == 0 else f"{fails} 个失败")
sys.exit(0 if fails == 0 else 1)
