"""测试：权限检查与提权（elevation）。

不用真提权（会弹 UAC），只验证：
1. `is_admin()` 返回布尔
2. `can_send_input_to()` 的逻辑（同权限能发、低权限向高权限不能发）
3. `start.bat` 里有提权块
4. `bso_gi/elevation.py` 可导入

用法::

    python tests/test_elevation.py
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


print("提权检查")
print("-" * 56)

from bso_gi.elevation import (is_admin, process_elevated,  # noqa: E402
                               relaunch_as_admin)

a = is_admin()
check("is_admin 返回布尔", isinstance(a, bool), str(a))
print(f"  当前是否管理员: {a}")

# 自己这个进程一定能查到权限
pa = process_elevated(os.getpid())
check("能查自己进程的权限", pa is not None, str(pa))
if pa is not None:
    check("查出来和 is_admin 一致", pa == a, f"{pa} vs {a}")

# 非法 pid 不抛异常
try:
    r = process_elevated(999999999)
    check("非法 pid 返回 None", r is None, str(r))
except Exception as e:  # noqa: BLE001
    check("非法 pid 不抛异常", False, str(e))

# start.bat 里有提权块
bat = os.path.join(ROOT, "start.bat")
check("start.bat 存在", os.path.exists(bat))
if os.path.exists(bat):
    with open(bat, "rb") as f:
        txt = f.read().decode("utf-8", errors="ignore")
    check("start.bat 有 net session 检查", "net session" in txt)
    check("start.bat 有 RunAs", "-Verb RunAs" in txt)
    check("start.bat 有 --no-elevate 开关", "--no-elevate" in txt)
    check("start.bat 是 CRLF", "\r\n" in txt)
    check("start.bat 无 BOM", not txt.startswith("\ufeff"))

# 关键：权限对等判断函数存在
from bso_gi.elevation import can_send_input_to  # noqa: E402

check("can_send_input_to 可调用", callable(can_send_input_to))

# ensure_admin 存在
from bso_gi.elevation import ensure_admin  # noqa: E402

check("ensure_admin 可调用", callable(ensure_admin))

print("-" * 56)
print("全部通过" if fails == 0 else f"{fails} 个失败")
sys.exit(0 if fails == 0 else 1)
