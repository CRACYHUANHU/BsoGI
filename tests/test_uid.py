"""UID 候选识别的单元测试（不需要窗口）。

用法::

    python tests/test_uid.py
"""
from __future__ import annotations

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))

from find_uid import is_candidate, normalize

fails = 0


def check(name, cond, detail=""):
    global fails
    if cond:
        print(f"  ok    {name}")
    else:
        fails += 1
        print(f"  FAIL  {name}  {detail}")


print("UID 候选规则")
print("-" * 48)

check("normalize 去空格冒号", normalize("UID: 123 456") == "UID123456", normalize("UID: 123 456"))
check("normalize 去星号", normalize("193******53") == "19353", normalize("193******53"))
check("normalize 去全角括号", normalize("（123456）") == "123456", normalize("（123456）"))

cases = [
    ("123456", True),
    ("UID12345678", True),
    ("UID: 987654321", True),
    ("193******53", False),      # 脱敏后数字太少
    ("玩家昵称", False),
    ("32.5M tok缓存命中99.7%", False),  # 数字占比低
    ("12345", False),            # 太短（默认 min_len=6）
    ("123456789012345678", False),  # 太长
]
for text, expect in cases:
    ok, compact = is_candidate(text, 6, 16)
    check(f"{text!r} -> {compact!r}", ok == expect, f"期望 {expect} 得到 {ok}")

# 边界：正好 6 位和 16 位
check("6 位边界", is_candidate("100000", 6, 16)[0])
check("16 位边界", is_candidate("1234567890123456", 6, 16)[0])

print("-" * 48)
print("全部通过" if fails == 0 else f"{fails} 个失败")
sys.exit(0 if fails == 0 else 1)
