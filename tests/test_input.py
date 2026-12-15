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

# ── PostMessageBackend 消息序列（假 user32，不碰真窗口）─────────────────
print("\n后台消息序列（假 user32）")
from types import SimpleNamespace  # noqa: E402

import bso_gi.input.postmessage as _pm  # noqa: E402
from bso_gi.input.base import InputError as _InputError  # noqa: E402


class _FakeUser32:
    def __init__(self, fg=0, child=0, ok=1):
        self.fg = fg
        self.child = child
        self.ok = ok
        self.sent = []

    def PostMessageW(self, hwnd, msg, wp, lp):
        self.sent.append((int(hwnd), int(msg), int(wp), int(lp)))
        return self.ok

    def GetForegroundWindow(self):
        return self.fg

    def MapVirtualKeyW(self, vk, mode):
        return 0x1E  # 任意扫描码

    def ChildWindowFromPointEx(self, hwnd, pt, flags):
        return self.child if (hwnd == HWND and pt.x == 100 and pt.y == 200) else 0


def _with_fake(fake, fn):
    orig = _pm.api
    _pm.api = SimpleNamespace(
        user32=fake,
        client_to_screen=lambda h, x, y: (x + 100, y + 50),
        screen_to_client=lambda h, sx, sy: (sx - 100, sy - 50),
    )
    try:
        return fn()
    finally:
        _pm.api = orig


from bso_gi.win32 import defines as _D  # noqa: E402

HWND = 0x1234
CHILD = 0x5678
lp100 = D_MAKELPARAM(100, 200)


def _mk(activation=False, child_target=False):
    return PostMessageBackend(HWND, activation=activation, click_settle=0.0, child_target=child_target)


# 1) 点击序列：WM_MOUSEMOVE → WM_LBUTTONDOWN(MK_LBUTTON) → WM_LBUTTONUP
f = _FakeUser32()
be = _mk()
_with_fake(f, lambda: be.click(100, 200, hold=0.0))
check("点击消息序列 = MOUSEMOVE / LBUTTONDOWN / LBUTTONUP",
      [(m, wp, lp) for _h, m, wp, lp in f.sent] == [
          (_D.WM_MOUSEMOVE, 0, lp100),
          (_D.WM_LBUTTONDOWN, _D.MK_LBUTTON, lp100),
          (_D.WM_LBUTTONUP, 0, lp100),
      ],
      str(f.sent))
check("点击消息发给顶层窗口（无子窗口时）", all(h == HWND for h, *_ in f.sent))
check("LBUTTONDOWN 的 wParam 是 MK_LBUTTON", f.sent[1][2] == _D.MK_LBUTTON)

# 2) 键盘：WM_KEYDOWN / WM_KEYUP，lParam 位对
f = _FakeUser32()
be = _mk()
_with_fake(f, lambda: be.key_press(0x1B, hold=0.0))
check("按键消息序列 = KEYDOWN / KEYUP 各一条", [m for _h, m, wp, lp in f.sent] == [_D.WM_KEYDOWN, _D.WM_KEYUP], str(f.sent))
kd, ku = f.sent[0], f.sent[1]
check("KEYDOWN wParam = vk、lParam repeat=1+scan<<16（bit30/31=0）",
      kd[2] == 0x1B and (kd[3] & 0xFFFF) == 1 and ((kd[3] >> 16) & 0xFF) == 0x1E
      and ((kd[3] >> 30) & 3) == 0, bin(kd[3]))
check("KEYUP wParam = vk、lParam release 位 30/31=1", ku[2] == 0x1B and ((ku[3] >> 30) & 3) == 3, bin(ku[3]))

# 3) 激活消息：不在前台时先补 WM_ACTIVATEAPP / WM_ACTIVATE / WM_SETFOCUS
f = _FakeUser32(fg=0)
be = _mk(activation=True)
_with_fake(f, lambda: be.click(100, 200, hold=0.0))
check("不在前台：先补 ACTIVEAPP 0x1C → ACTIVATE(WA_ACTIVE=1) → SETFOCUS",
      [m for _h, m, wp, lp in f.sent[:3]] == [0x001C, _D.WM_ACTIVATE, _D.WM_SETFOCUS]
      and f.sent[1][2] == 1 and f.sent[1][3] == HWND and f.sent[2][2] == 0,
      str(f.sent[:3]))
check("激活消息 + 点击共 6 条，全部 PostMessage 投递", len(f.sent) == 6)
f = _FakeUser32(fg=HWND)
be = _mk(activation=True)
_with_fake(f, lambda: be.click(100, 200, hold=0.0))
check("已在前台：不补激活消息（只有 3 条鼠标消息）", len(f.sent) == 3, str(f.sent))
f = _FakeUser32(fg=0)
be = _mk(activation=False)
_with_fake(f, lambda: be.click(100, 200, hold=0.0))
check("activation=False：不补激活消息", [m for _h, m, wp, lp in f.sent] == [_D.WM_MOUSEMOVE, _D.WM_LBUTTONDOWN, _D.WM_LBUTTONUP])

# 4) 子窗口命中：点在子窗口上就发给子窗口（坐标仍是客户区坐标）
f = _FakeUser32(child=CHILD)
be = _mk(child_target=True)
_with_fake(f, lambda: be.click(100, 200, hold=0.0))
check("点落在子窗口：三条鼠标消息都发给子窗口",
      len(f.sent) == 3 and all(h == CHILD for h, *_ in f.sent), str(f.sent))
check("子窗口消息的 lParam 仍按客户区坐标打包", all(lp == lp100 for _h, _m, _w, lp in f.sent))
f = _FakeUser32(child=CHILD)
be = _mk(child_target=False)
_with_fake(f, lambda: be.click(100, 200, hold=0.0))
check("child_target=False：强制发给顶层窗口", all(h == HWND for h, *_ in f.sent))

# 5) PostMessageW 返回 0 → InputError，带 msg/hwnd
f = _FakeUser32(ok=0)
be = _mk()
try:
    _with_fake(f, lambda: be.click(100, 200, hold=0.0))
    _err = None
except _InputError as e:
    _err = str(e)
check("PostMessage 失败 → InputError（含 msg / hwnd）", _err is not None and "PostMessage" in _err and "0x1234" in _err, str(_err))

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
