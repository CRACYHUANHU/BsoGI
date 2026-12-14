"""快速文本检测：用 OpenCV 形态学找出"像文字"的区域，替代 PP-OCR 的 det 模型。

动机：全屏 OCR 里 rec（识别）只占 ~10ms/框，大头是 det。而游戏界面上
大部分文字是**规整的横排、高对比、成块**的，用形态学就能框住，
比神经网络 det 快一个数量级。

做法（经典的 MSER/形态学文本检测简化版）：
1. 灰度 + 梯度（Sobel）或自适应二值化，拿到前景
2. 用横向长核做膨胀，把同一行的字连成一条
3. 用纵向核再膨胀，把行聚成块
4. 取外接矩形，按宽高比 / 面积 / 填充率过滤

局限（写在代码里，别指望它全能）：
- 斜排文字、艺术字、低对比文字会漏
- 竖排文字（中文偶尔有）过滤规则会误杀
- 边框、图标里的高对比结构可能被当成文字 → 需要过滤

所以它是**可选的快路径**：先用它框，框不准就退回 PP-OCR det。
"""
from __future__ import annotations

import logging
from dataclasses import dataclass

import cv2
import numpy as np

log = logging.getLogger(__name__)


@dataclass
class TextBox:
    x: int
    y: int
    w: int
    h: int

    @property
    def rect(self) -> tuple[int, int, int, int]:
        return self.x, self.y, self.w, self.h

    @property
    def quad(self) -> np.ndarray:
        """转成 PP-OCR 的 4 点格式（左上→右上→右下→左下）。"""
        return np.array(
            [[self.x, self.y], [self.x + self.w, self.y],
             [self.x + self.w, self.y + self.h], [self.x, self.y + self.h]],
            dtype=np.float32,
        )


def find_text_regions(
    img_bgr: np.ndarray,
    *,
    min_w: int = 12,
    min_h: int = 10,
    max_h_ratio: float = 0.25,
    min_fill: float = 0.15,
    connect_h: int = 9,
    connect_v: int = 3,
    binary_mode: str = "gradient",
) -> list[TextBox]:
    """返回一组"像文字"的矩形（图像坐标）。

    Args:
        img_bgr: BGR 图
        min_w / min_h: 最小宽高（像素），过滤噪点和单个标点
        max_h_ratio: 最高块高度不超过图高的这个比例（防止框住大色块）
        min_fill: 框内前景像素占比下限
        connect_h: 横向连接核宽度（把同一行的字连起来）
        connect_v: 纵向连接核高度（把多行聚成一块）
        binary_mode: ``gradient``（Sobel 边缘，适合深色底亮字）
                     或 ``otsu``（自适应二值化，适合亮色底）
    """
    if img_bgr is None or img_bgr.size == 0:
        return []

    gray = img_bgr if img_bgr.ndim == 2 else cv2.cvtColor(img_bgr, cv2.COLOR_BGR2GRAY)
    H, W = gray.shape[:2]

    if binary_mode == "gradient":
        # 用水平方向的 Sobel：文字有强水平梯度，大色块没有
        grad = cv2.Sobel(gray, cv2.CV_8U, 1, 0, ksize=3)
        _, mask = cv2.threshold(grad, 0, 255, cv2.THRESH_BINARY | cv2.THRESH_OTSU)
    else:
        mask = cv2.adaptiveThreshold(gray, 255, cv2.ADAPTIVE_THRESH_MEAN_C,
                                     cv2.THRESH_BINARY_INV, 15, 8)

    # ① 横向连接成行
    k_h = cv2.getStructuringElement(cv2.MORPH_RECT, (max(3, connect_h), 3))
    rows = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, k_h)
    # ② 纵向聚成块
    k_v = cv2.getStructuringElement(cv2.MORPH_RECT, (max(3, connect_v), max(3, connect_v)))
    blocks = cv2.morphologyEx(rows, cv2.MORPH_CLOSE, k_v)

    contours, _ = cv2.findContours(blocks, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    out: list[TextBox] = []
    max_h = int(H * max_h_ratio)
    for c in contours:
        x, y, w, h = cv2.boundingRect(c)
        if w < min_w or h < min_h or h > max_h:
            continue
        # 宽高比：文字行通常宽 > 高*1.2
        if w / max(1, h) < 1.2:
            continue
        patch = mask[y:y + h, x:x + w]
        fill = float(np.count_nonzero(patch)) / max(1, patch.size)
        if fill < min_fill:
            continue
        out.append(TextBox(x, y, w, h))

    # 去掉包含关系（大框吃掉小框）
    out.sort(key=lambda b: b.w * b.h)
    kept: list[TextBox] = []
    for b in out:
        inside = False
        for k in kept:
            if (b.x >= k.x and b.y >= k.y
                    and b.x + b.w <= k.x + k.w and b.y + b.h <= k.y + k.h):
                inside = True
                break
        if not inside:
            kept.append(b)
    return kept


def merge_lines(boxes: list[TextBox], gap_ratio: float = 0.4) -> list[TextBox]:
    """把竖直方向上紧邻的框合并（同一段文字被拆成两行时用）。"""
    if not boxes:
        return []
    boxes = sorted(boxes, key=lambda b: (b.y, b.x))
    merged: list[TextBox] = []
    for b in boxes:
        attached = False
        for m in merged:
            # 水平重叠且竖直间距小
            overlap = min(b.x + b.w, m.x + m.w) - max(b.x, m.x)
            if overlap <= 0:
                continue
            vgap = max(b.y, m.y) - min(b.y + b.h, m.y + m.h)
            if -2 <= vgap <= max(4, int(min(b.h, m.h) * gap_ratio)):
                x0 = min(m.x, b.x)
                y0 = min(m.y, b.y)
                x1 = max(m.x + m.w, b.x + b.w)
                y1 = max(m.y + m.h, b.y + b.h)
                m.x, m.y, m.w, m.h = x0, y0, x1 - x0, y1 - y0
                attached = True
                break
        if not attached:
            merged.append(TextBox(b.x, b.y, b.w, b.h))
    return merged
