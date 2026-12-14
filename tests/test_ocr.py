"""OCR 自测：三条引擎路径 + 门面行为。

跑这个需要（任选）：
- onnxruntime + PP-OCRv5 模型 → 测真实识别
- 都没有 → 只测 digits 兜底

用法::

    python tests/test_ocr.py
"""
from __future__ import annotations

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import cv2
import numpy as np

from bso_gi.capture.frame import Frame
from bso_gi.vision.ocr import (
    _DIGIT_TEMPLATES,
    DigitMatcher,
    DigitOcrEngine,
    Ocr,
    PpOcrEngine,
    TextResult,
    _build_digit_templates,
    find_ppocr_model,
)

fails = 0


def check(name, cond, detail=""):
    global fails
    if cond:
        print(f"  ok    {name}")
    else:
        fails += 1
        print(f"  FAIL  {name}  {detail}")


def render(text: str, w=300, h=60, fg=255, bg=0, scale=1.2, thick=3, color=False) -> np.ndarray:
    img = np.full((h, w), bg, np.uint8)
    cv2.putText(img, text, (8, int(h * 0.78)), cv2.FONT_HERSHEY_SIMPLEX, scale, fg, thick, cv2.LINE_AA)
    return cv2.cvtColor(img, cv2.COLOR_GRAY2BGR) if color else img


print("OCR 用例")
print("-" * 56)

# ── ① 数字兜底引擎 ─────────────────────────────────────────────────────
_build_digit_templates()
check("数字模板生成", len(_DIGIT_TEMPLATES) == 10, f"只有 {len(_DIGIT_TEMPLATES)} 个")

m = DigitMatcher()
for truth in ("7", "0", "4"):
    text, conf = m.read(render(truth, color=True))
    check(f"单字符 {truth}", text == truth, f"读到 {text!r}")

for truth in ("12", "480", "3"):
    text, _ = m.read(render(truth, color=True))
    check(f"多字符 {truth}", text.replace("?", "") == truth, f"读到 {text!r}")

text, _ = m.read(255 - render("25", color=True))
check("亮底暗字 25", text.replace("?", "") == "25", f"读到 {text!r}")

check("空图返回空串", m.read(np.zeros((40, 40, 3), np.uint8))[0] == "")
check("DigitOcrEngine 可用", DigitOcrEngine.is_available())

print(f"\nPP-OCR 模型目录: {find_ppocr_model() or '（没找到）'}")
print(f"PP-OCR 可用: {PpOcrEngine.is_available()}")

# ── ② 门面 ─────────────────────────────────────────────────────────────
o = Ocr()
check("门面有引擎", o.available)
print(f"  当前引擎: {o.name}（真实 OCR = {o.is_real}）")

# ── ③ 区域读数字（三条路径都要对）─────────────────────────────────────
big = np.zeros((200, 400, 3), np.uint8)
big[50:110, 100:400] = render("63", color=True)
f = Frame(image=big)
num = o.read_number(f, (100, 50, 300, 60), default=-1.0)
check("区域读数字 63", num == 63.0, f"读到 {num!r}")

# 带 offset 的帧
f2 = Frame(image=big, offset=(0, 0))
check("同帧重复读稳定", o.read_number(f2, (100, 50, 300, 60), default=-1.0) == 63.0)

# ── ④ 真实 OCR 才能做的：读文字 ────────────────────────────────────────
if o.is_real:
    canvas = np.full((120, 500, 3), 240, np.uint8)
    cv2.putText(canvas, "98/100", (12, 80), cv2.FONT_HERSHEY_SIMPLEX, 1.6, (20, 20, 20), 4, cv2.LINE_AA)
    fr = Frame(image=canvas)
    res = o.read(fr, min_conf=0.3)
    texts = [r.text for r in res]
    check("读数字串 98/100", any("98" in t for t in texts), f"读到 {texts}")
    hit = o.contains(fr, None, ["98"], min_conf=0.3)
    check("contains 命中", hit == "98", f"收到 {hit!r}")
else:
    print("  skip  文字识别（没有真实 OCR 引擎）")

# ── ⑤ TextResult ───────────────────────────────────────────────────────
check("as_number 解析", TextResult("12/20", 0.9, 0, 0, 1, 1).as_number() == 12.0)
check("as_number 千分位", TextResult("1,234", 0.9, 0, 0, 1, 1).as_number() == 1234.0)
check("as_number 无数字", TextResult("体力不足", 0.9, 0, 0, 1, 1).as_number(-1) == -1)
check("center", TextResult("x", 1.0, 10, 20, 4, 6).center == (12, 23))

print("-" * 56)
print("全部通过" if fails == 0 else f"{fails} 个失败")
sys.exit(0 if fails == 0 else 1)
