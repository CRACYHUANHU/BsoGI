"""PP-OCR 实测：用合成中英文图片验证检测 + 识别。
"""
from __future__ import annotations

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import cv2
import numpy as np

from bso_gi.vision.ppocr import PPOCR

MODEL = r"E:\YanYunHelper\_internal\onnxocr\models\ppocrv5"

img = np.full((300, 700, 3), 245, np.uint8)
cv2.putText(img, "1234", (30, 80), cv2.FONT_HERSHEY_SIMPLEX, 2.0, (0, 0, 0), 4, cv2.LINE_AA)
cv2.putText(img, "Abc", (30, 170), cv2.FONT_HERSHEY_SIMPLEX, 2.0, (0, 0, 0), 4, cv2.LINE_AA)
cv2.putText(img, "98/100", (30, 260), cv2.FONT_HERSHEY_SIMPLEX, 1.6, (0, 0, 0), 4, cv2.LINE_AA)
cv2.imwrite(os.path.join(ROOT, "logs", "_ocr_test.png"), img)

m = PPOCR(MODEL)
boxes = m.recognize(img)
print(f"检测到 {len(boxes)} 块")
for b in boxes:
    print(f"  {b.text!r:16s} score={b.score:.3f} rect={b.rect}")
