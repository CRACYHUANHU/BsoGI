"""颜色识别的边界条件测试（不需要 pytest，直接跑）。

用来钉住几个容易错的地方：
1. 正方形/条形色块的 boundingRect 会比绘制范围宽 1px（contour 包边），断言要留余量
2. 填充比例是"最后有色像素位置/总长"，所以 50/200 的条给出 0.6 而不是 0.5 —— 这是设计如此
3. 区域越界时返回空而不是崩

用法::

    python tests/color_cases.py
"""
from __future__ import annotations

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import cv2
import numpy as np

from bso_gi.capture.frame import Frame
from bso_gi.vision.colors import (
    HSV_GREEN,
    HSV_RED_LOW,
    average_color,
    bar_fill_ratio,
    color_present,
    find_color_blobs,
    ratio_of_color,
)

fails = 0


def check(name: str, cond: bool, detail: str = "") -> None:
    global fails
    if cond:
        print(f"  ok    {name}")
    else:
        fails += 1
        print(f"  FAIL  {name}  {detail}")


print("颜色识别用例")
print("-" * 50)

# ① 纯红色块：contour 包边会宽 1px，所以宽高允许 ±3
img = np.zeros((100, 300, 3), np.uint8)
cv2.rectangle(img, (50, 40), (150, 80), (0, 0, 255), -1)
blobs = find_color_blobs(Frame(image=img), HSV_RED_LOW[0], HSV_RED_LOW[1], min_area=100)
check("红块能被找到", len(blobs) == 1, f"找到 {len(blobs)} 个")
if blobs:
    x, y, w, h, fill = blobs[0]
    check("红块位置正确", abs(x - 50) <= 3 and abs(y - 40) <= 3, f"({x},{y})")
    check("红块尺寸正确", abs(w - 100) <= 4 and abs(h - 40) <= 4, f"{w}x{h}")
    check("红块填充率高", fill > 0.85, f"fill={fill:.2f}")

# ② 区域越界 → 空列表，不崩
out = find_color_blobs(Frame(image=img), HSV_RED_LOW[0], HSV_RED_LOW[1], region=(500, 500, 100, 100))
check("越界区域返回空", out == [], f"返回 {out}")

# ③ 绿色血条填充比例：0~100 的条 / 总长 200
bar = np.zeros((20, 200, 3), np.uint8)
cv2.rectangle(bar, (0, 4), (100, 15), (0, 255, 0), -1)
r = bar_fill_ratio(Frame(image=bar), (0, 0, 200, 20), HSV_GREEN[0], HSV_GREEN[1])
# 设计上取"最后有色像素 / 总长"，100/200 → 0.5~0.6 之间
check("血条填充比例", 0.45 <= r <= 0.65, f"r={r:.3f}")

# ④ 空条 → 0
empty = np.zeros((20, 200, 3), np.uint8)
check("空条比例为 0",
      bar_fill_ratio(Frame(image=empty), (0, 0, 200, 20), HSV_GREEN[0], HSV_GREEN[1]) == 0.0)

# ⑤ 颜色占比
check("红块占比 > 5%", ratio_of_color(Frame(image=img), (50, 40, 100, 40),
                                      HSV_RED_LOW[0], HSV_RED_LOW[1]) > 0.05)

# ⑥ color_present
check("红色存在", color_present(Frame(image=img), HSV_RED_LOW[0], HSV_RED_LOW[1]))
check("白色不存在", not color_present(Frame(image=img), (0, 0, 200), (180, 30, 255)))

# ⑦ average_color
img2 = np.full((20, 20, 3), (10, 120, 240), np.uint8)
b, g, rr = average_color(Frame(image=img2), (0, 0, 20, 20))
check("平均色正确", abs(b - 10) <= 3 and abs(g - 120) <= 3 and abs(rr - 240) <= 3, f"({b},{g},{rr})")

# ⑧ offset 帧上的坐标
img3 = np.zeros((100, 300, 3), np.uint8)
cv2.rectangle(img3, (50, 40), (150, 80), (0, 0, 255), -1)
f = Frame(image=img3, offset=(30, 20))
blobs2 = find_color_blobs(f, HSV_RED_LOW[0], HSV_RED_LOW[1], min_area=100)
check("offset 帧坐标已换算",
      bool(blobs2) and abs(blobs2[0][0] - (50 + 30)) <= 3,
      f"{blobs2[0][:2] if blobs2 else None}")

print("-" * 50)
print(f"{'全部通过' if fails == 0 else f'{fails} 个失败'}")
sys.exit(0 if fails == 0 else 1)
