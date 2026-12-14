"""测试：区域 OCR 的缓存、限速、关键字命中。

用法::

    python tests/test_ocr_region.py
"""
from __future__ import annotations

import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import cv2
import numpy as np

from bso_gi.capture.frame import Frame
from bso_gi.vision.ocr import Ocr
from bso_gi.vision.ocr_region import RegionOcr, ResourceReader

fails = 0


def check(name, cond, detail=""):
    global fails
    if cond:
        print(f"  ok    {name}")
    else:
        fails += 1
        print(f"  FAIL  {name}  {detail}")


canvas = np.full((400, 800, 3), 240, np.uint8)
cv2.putText(canvas, "120/180", (30, 80), cv2.FONT_HERSHEY_SIMPLEX, 1.4, (10, 10, 10), 3, cv2.LINE_AA)
cv2.putText(canvas, "ERROR", (30, 200), cv2.FONT_HERSHEY_SIMPLEX, 1.2, (10, 10, 10), 3, cv2.LINE_AA)
frame = Frame(image=canvas)

o = Ocr()
print(f"引擎: {o.name}（真实 OCR = {o.is_real}）")
print("-" * 55)

r = RegionOcr(o, ttl=10.0)
r.add("stamina", (20, 40, 400, 70))
r.add("tip", (20, 160, 400, 70), keywords=("ERROR", "错误"))

snap = r.read(frame, "stamina")
check("区域读到 stamina", snap is not None and not snap.empty, str(snap))
check("stamina 是 120", snap is not None and snap.as_number(-1) == 120.0,
      str(snap.as_number(-1) if snap else None))

# 缓存命中：第二次应该几乎瞬时
t0 = time.perf_counter()
r.read(frame, "stamina")
dt = (time.perf_counter() - t0) * 1000
check("缓存命中(<50ms)", dt < 50, f"{dt:.1f}ms")

# 强制刷新会真的重跑
r.read(frame, "stamina", force=True)

hit = r.hit(frame, "tip")
check("关键字命中", hit is not None, f"收到 {hit!r}")

num = r.number(frame, "stamina", default=-1)
check("number() 封装", num == 120.0, str(num))

# 未登记的区域返回 None
check("未登记区域返回 None", r.read(frame, "nope") is None)

# 不存在关键字的区域
r.add("empty_area", (600, 300, 180, 90), keywords=("ERROR",))
check("空白区域不误报", r.hit(frame, "empty_area") is None)

# ResourceReader
rr = ResourceReader(o, {"stamina": (20, 40, 400, 70), "tip": (20, 160, 400, 70)})
check("ResourceReader.stamina", rr.stamina(frame) == 120.0, str(rr.stamina(frame)))
check("ResourceReader 提示词命中", rr.has_insufficient_tip(frame) is False)  # 只认中文关键词

# 限速：连续调用应该被节流
r2 = RegionOcr(o, ttl=0.0, max_per_second=3.0)
r2.add("a", (20, 40, 400, 70))
t0 = time.perf_counter()
for _ in range(3):
    r2.read(frame, "a")
dt = time.perf_counter() - t0
check("限速生效(3次≥0.6s)", dt >= 0.6, f"{dt:.2f}s")

print("-" * 55)
print("全部通过" if fails == 0 else f"{fails} 个失败")
sys.exit(0 if fails == 0 else 1)
