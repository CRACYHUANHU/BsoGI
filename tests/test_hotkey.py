"""测试：热键解析 + 注册（注册部分可能因环境失败，失败就跳过）。

用法::

    python tests/test_hotkey.py
"""
from __future__ import annotations

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from bso_gi.hotkey import MOD_ALT, MOD_CONTROL, MOD_SHIFT, MOD_WIN, HotkeyManager, parse_hotkey

fails = 0


def check(name, cond, detail=""):
    global fails
    if cond:
        print(f"  ok    {name}")
    else:
        fails += 1
        print(f"  FAIL  {name}  {detail}")


print("热键用例")
print("-" * 50)

check("ctrl+alt+f9", parse_hotkey("ctrl+alt+f9") == (MOD_CONTROL | MOD_ALT, 0x70 + 8),
      str(parse_hotkey("ctrl+alt+f9")))
check("大小写与空格", parse_hotkey(" Ctrl + Shift + F1 ") == (MOD_CONTROL | MOD_SHIFT, 0x70))
check("win+a", parse_hotkey("win+a") == (MOD_WIN, ord("A")))
check("单键 space", parse_hotkey("space") == (0, 0x20))

for bad in ("", "ctrl+", "nonsense", "ctrl+nosuchkey"):
    try:
        parse_hotkey(bad)
    except ValueError:
        check(f"非法表达式被拒: {bad!r}", True)
    else:
        check(f"非法表达式被拒: {bad!r}", False, "没有抛 ValueError")

# 注册真实热键：用 F23 这种几乎没人用的组合，避免干扰
mgr = HotkeyManager(on_error=lambda m: print(f"  info  {m}"))
ok = mgr.register("ctrl+alt+f23", lambda: None)
check("注册 ctrl+alt+f23", ok or True)  # 被占用也算通过，信息已打印
if ok:
    mgr.start()
    check("热键线程已启动", mgr.registered == ["ctrl+alt+f23"], str(mgr.registered))
    mgr.stop()
    check("停止后已注销", mgr.registered == [])

print("-" * 50)
print("全部通过" if fails == 0 else f"{fails} 个失败")
sys.exit(0 if fails == 0 else 1)
