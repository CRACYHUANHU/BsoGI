"""测试：手柄后端（需要 ViGEmBus 驱动 + vgamepad）。

没有驱动时整组跳过——手柄后端本来就是"可选的高级路线"，
环境不具备不该让自检变红。

验证内容：
1. 依赖检测 `is_available()`
2. 能创建虚拟手柄、按 A/B/X/Y、推摇杆、扣扳机
3. `move_by` / `scroll` 映射到摇杆和扳机
4. `click` 退化成一个 A 键（手柄没有坐标概念）
5. 能力表标记正确

用法::

    python tests/test_gamepad.py
"""
from __future__ import annotations

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

fails = 0
skipped = 0


def check(name, cond, detail=""):
    global fails
    if cond:
        print(f"  ok    {name}")
    else:
        fails += 1
        print(f"  FAIL  {name}  {detail}")


print("手柄后端")
print("-" * 50)

from bso_gi.input.gamepad import GamepadBackend

avail = GamepadBackend.is_available()
check("依赖检测返回布尔", isinstance(avail, bool))

if not avail:
    print("  skip  ViGEmBus / vgamepad 未就绪，跳过实测")
    print("-" * 50)
    print("（环境不具备，不算失败）")
    sys.exit(0)

b = GamepadBackend(0)
b.start()

# ① 按键
for btn in ("A", "B", "X", "Y", "START", "LB"):
    try:
        b.press_button(btn, hold=0.01)
        ok = True
        err = ""
    except Exception as e:  # noqa: BLE001
        ok, err = False, str(e)[:40]
    check(f"按键 {btn}", ok, err)

# ② 摇杆与扳机
for name, fn in (
    ("右摇杆", lambda: b.right_stick(0.5, -0.3)),
    ("左摇杆", lambda: b.left_stick(-0.2, 0.4)),
    ("扳机", lambda: b.trigger(left=0.3, right=0.8)),
):
    try:
        fn()
        ok, err = True, ""
    except Exception as e:  # noqa: BLE001
        ok, err = False, str(e)[:40]
    check(name, ok, err)

# ③ move_by → 右摇杆
try:
    b.move_by(120, -60)
    ok, err = True, ""
except Exception as e:  # noqa: BLE001
    ok, err = False, str(e)[:40]
check("move_by 映射到摇杆", ok, err)

# ④ scroll → 右扳机
try:
    b.scroll(-2)
    ok, err = True, ""
except Exception as e:  # noqa: BLE001
    ok, err = False, str(e)[:40]
check("scroll 映射到扳机", ok, err)

# ⑤ click 退化成 A
try:
    b.click(100, 200)
    ok, err = True, ""
except Exception as e:  # noqa: BLE001
    ok, err = False, str(e)[:40]
check("click 退化成 A 键", ok, err)

# ⑥ 能力表
caps = GamepadBackend.capabilities
check("能力表：后台可用", caps.background)
check("能力表：能转视角", caps.move_relative)
check("能力表：不支持坐标点击", not caps.click_client_coords)
check("能力表：标记为手柄", caps.gamepad)

# ⑦ 未知按键应当报错
try:
    b.press_button("NOT_A_BUTTON")
    check("未知按键报错", False, "没抛异常")
except Exception:  # noqa: BLE001
    check("未知按键报错", True)

b.close()
check("close 之后可重复调用", True)
b.close()

print("-" * 50)
print("全部通过" if fails == 0 else f"{fails} 个失败")
sys.exit(0 if fails == 0 else 1)
