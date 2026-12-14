"""统一的图像帧类型：所有 capture 后端都吐这个。"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Optional

import numpy as np


@dataclass
class Frame:
    """一帧画面（BGR 三通道）。

    **坐标系约定**：``image`` 永远是「客户区原点对齐」的，
    可以比客户区大（比如整屏截取后裁剪），但左上角必须对应客户区的 (0, 0)。
    ``offset`` 记录这一帧相对于客户区左上的偏移，正常情况下是 (0, 0)。
    """

    image: np.ndarray  # HxWx3 uint8, BGR
    timestamp: float = field(default_factory=time.time)
    offset: tuple[int, int] = (0, 0)
    scale: float = 1.0
    source: str = ""

    @property
    def shape(self) -> tuple[int, int]:
        h, w = self.image.shape[:2]
        return w, h

    @property
    def width(self) -> int:
        return int(self.image.shape[1])

    @property
    def height(self) -> int:
        return int(self.image.shape[0])

    def is_blank(self, threshold: float = 3.0) -> bool:
        """判断是不是全黑/全白帧——独显全屏下 BitBlt 常见的失败表现。"""
        if self.image.size == 0:
            return True
        sample = self.image[::8, ::8].astype(np.int16)
        return float(sample.std()) < threshold

    def to_client(self, x: int, y: int) -> tuple[int, int]:
        """图像坐标 -> 客户区坐标。"""
        return (x + self.offset[0], y + self.offset[1])

    def to_image(self, x: int, y: int) -> tuple[int, int]:
        return (x - self.offset[0], y - self.offset[1])

    def crop(self, left: int, top: int, right: int, bottom: int) -> "Frame":
        left = max(0, left)
        top = max(0, top)
        right = min(self.width, right)
        bottom = min(self.height, bottom)
        return Frame(
            image=self.image[top:bottom, left:right].copy(),
            offset=(self.offset[0] + left, self.offset[1] + top),
            scale=self.scale,
            source=self.source,
        )

    def scale_to(self, width: int, height: int) -> "Frame":
        import cv2

        if (self.width, self.height) == (width, height):
            return self
        img = cv2.resize(self.image, (width, height), interpolation=cv2.INTER_AREA)
        return Frame(image=img, offset=(0, 0), scale=width / max(1, self.width), source=self.source)
