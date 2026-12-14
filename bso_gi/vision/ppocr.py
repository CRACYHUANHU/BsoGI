"""PP-OCRv5 推理：不依赖 onnxocr 包，直接用 onnxruntime 跑三个 onnx 模型。

为什么自己写：`onnxocr` 这个包在不同版本里 API 差别大、还拖一堆依赖；
而我们要的东西很固定 —— 检测框 + 方向分类 + 文字识别，
三个 onnx 模型做三件事，写两百行比适配别人的包省事且可控。

模型来源（任一即可，均已在 `vision/ocr.py` 的搜索路径里）::

    <dir>/models/ppocrv5/det/det.onnx     检测
    <dir>/models/ppocrv5/rec/rec.onnx     识别
    <dir>/models/ppocrv5/cls/cls.onnx     方向分类（可选）
    <dir>/models/ppocrv5/ppocrv5_dict.txt 字符表

本机已知来源：`E:\\YanYunHelper\\_internal\\onnxocr\\models\\ppocrv5`。

流程：
    图 → 等比缩放到 32 的倍数（最长边 960）→ det 出概率图 → 二值化 + 轮廓
    → 每块透视变换到 48x320 → 方向分类（0°/180°）→ rec 出字符概率
    → 按字符表解码（CTC）+ 置信度过滤
"""
from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from typing import Optional

import cv2
import numpy as np

log = logging.getLogger(__name__)


@dataclass
class OcrBox:
    """检测到的一块文本。坐标是**图像坐标**。"""

    quad: np.ndarray  # 4x2，左上开始的四个角
    text: str
    score: float

    @property
    def rect(self) -> tuple[int, int, int, int]:
        xs, ys = self.quad[:, 0], self.quad[:, 1]
        x, y = int(xs.min()), int(ys.min())
        return x, y, int(xs.max() - x), int(ys.max() - y)


# ── DB 后处理 ───────────────────────────────────────────────────────────
def boxes_from_bitmap(prob: np.ndarray, scale_x: float, scale_y: float,
                      thresh: float = 0.3, box_thresh: float = 0.5,
                      unclip_ratio: float = 1.6, min_size: int = 3) -> list[np.ndarray]:
    """把 det 输出的概率图变成文本框（4 点）。

    注意两个坑：
    1. 概率图和输入图同尺寸（PP-OCRv5 det 是 same-size 输出），
       所以 scale 是把「缩放后的输入」换回原图，不是把 prob 换回输入。
    2. `minAreaRect` 在文字是横排时返回 (w,h,angle) 里的 w<h、angle=90，
       按其给出的角度直接 `boxPoints` 会得到**竖着的框**，
       必须自己按"长边=宽"重建角度。
    """
    bitmap = (prob > thresh).astype(np.uint8)
    contours, _ = cv2.findContours(bitmap, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
    boxes: list[np.ndarray] = []
    for c in contours[:1000]:
        if len(c) < 4:
            continue
        (cx, cy), (rw, rh), angle = cv2.minAreaRect(c)
        if min(rw, rh) < min_size:
            continue
        # 长边作为文本宽度方向，统一成 angle ∈ (-45, 45]
        if rw < rh:
            rw, rh, angle = rh, rw, angle - 90
        while angle <= -45:
            angle += 90
        while angle > 45:
            angle -= 90

        # 面积过滤
        if rw * rh < 30:
            continue

        # 得分：框内概率均值
        x, y, bw, bh = cv2.boundingRect(c)
        patch = prob[y:min(prob.shape[0], y + bh), x:min(prob.shape[1], x + bw)]
        score = float(patch.mean()) if patch.size else 0.0
        if score < box_thresh:
            continue

        # 外扩：仿 PaddleOCR 的 unclip（按周长/面积比做距离外扩）
        area = rw * rh
        perimeter = 2 * (rw + rh)
        distance = area * unclip_ratio / max(perimeter, 1e-6)
        rw2, rh2 = rw + 2 * distance, rh + 2 * distance

        pts = cv2.boxPoints(((cx, cy), (rw2, rh2), angle))
        pts = pts.astype(np.float32)
        pts[:, 0] = np.clip(pts[:, 0] * scale_x, 0, 1e6)
        pts[:, 1] = np.clip(pts[:, 1] * scale_y, 0, 1e6)
        boxes.append(_order_points(pts))
    return boxes


def _order_points(pts: np.ndarray) -> np.ndarray:
    """把 4 个点排成 左上、右上、右下、左下。"""
    s = pts.sum(axis=1)
    d = np.diff(pts, axis=1).ravel()
    ordered = np.zeros((4, 2), dtype=np.float32)
    ordered[0] = pts[np.argmin(s)]
    ordered[2] = pts[np.argmax(s)]
    ordered[1] = pts[np.argmin(d)]
    ordered[3] = pts[np.argmax(d)]
    return ordered


def crop_quad(img: np.ndarray, quad: np.ndarray, size: tuple[int, int]) -> np.ndarray:
    """透视变换把一块文本拉成 size（宽, 高）。"""
    tw, th = size
    dst = np.array([[0, 0], [tw, 0], [tw, th], [0, th]], dtype=np.float32)
    m = cv2.getPerspectiveTransform(quad.astype(np.float32), dst)
    return cv2.warpPerspective(img, m, (tw, th), borderValue=0)


# ── CTC 解码 ────────────────────────────────────────────────────────────
def ctc_decode(pred: np.ndarray, char_list: list[str]) -> tuple[str, float]:
    """pred: (T, C) 字符概率。返回 (文本, 平均置信度)。

    PP-OCRv5 的输出类别数是 ``len(dict) + 2``：
      index 0        = blank
      index 1..N     = 字符表第 0..N-1 项
      index N+1      = 空格 / 特殊符号
    所以字符表索引要 **减 1**，不能直接用 ``k-1`` 当列表下标
    （少了这一步，所有中文都会偏一位，识别出 `?`）。
    """
    n = len(char_list)
    idx = pred.argmax(axis=1)
    probs = pred.max(axis=1)
    out: list[str] = []
    scores: list[float] = []
    last = -1
    for i, k in enumerate(idx):
        k = int(k)
        if k == last:
            continue
        last = k
        if k <= 0:
            continue
        pos = k - 1
        if pos < n:
            out.append(char_list[pos])
            scores.append(float(probs[i]))
        elif pos == n:
            out.append(" ")
            scores.append(float(probs[i]))
        # 超出的是 padding / 未使用类别，丢弃
    return "".join(out), (sum(scores) / len(scores) if scores else 0.0)


class PPOCR:
    """PP-OCRv5 三模型封装。"""

    def __init__(self, model_dir: str, *, num_threads: Optional[int] = None,
                 det_max_side: int = 640):
        import onnxruntime as ort

        self.dir = model_dir
        if num_threads is None:
            # 实测：全屏 det 在 4 线程时最快（20 核机器上 934ms→607ms），
            # 再多反而因为调度开销变慢；小区域影响不大，所以 4 是安全值。
            num_threads = min(4, os.cpu_count() or 2)
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = int(num_threads)
        opts.inter_op_num_threads = 1
        opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL

        # provider 用真实探测的结果，而不是 ort.get_available_providers()：
        # 后者装了 onnxruntime-gpu 但没 cuDNN 时**照样说 CUDA 可用**，
        # 等到建 session 才报错并刷一屏红字。
        try:
            from .device import pick_providers

            prov = pick_providers()
        except Exception:  # noqa: BLE001
            prov = ["CPUExecutionProvider"]
        log.info("PP-OCR 推理设备: %s", prov[0])

        def load(*parts: str):
            p = os.path.join(model_dir, *parts)
            if not os.path.exists(p):
                raise FileNotFoundError(p)
            return ort.InferenceSession(p, sess_options=opts, providers=prov)

        self.det = load("det", "det.onnx")
        self.rec = load("rec", "rec.onnx")
        self.cls = None
        if os.path.exists(os.path.join(model_dir, "cls", "cls.onnx")):
            try:
                self.cls = load("cls", "cls.onnx")
            except Exception as e:  # noqa: BLE001
                log.info("方向分类模型加载失败（跳过）: %s", e)

        self.chars = self._load_chars(model_dir)
        self.det_h = max(160, int(det_max_side))  # det 输入最长边

        self.rec_h, self.rec_w = self._rec_shape()
        log.info("PP-OCR 就绪: det/rec%s, %d 字符, det 最长边 %d",
                 "+cls" if self.cls else "", len(self.chars), self.det_h)

    @staticmethod
    def _load_chars(model_dir: str) -> list[str]:
        for name in ("ppocrv5_dict.txt", "dict.txt"):
            p = os.path.join(model_dir, name)
            if os.path.exists(p):
                with open(p, "r", encoding="utf-8") as f:
                    chars = [line.rstrip("\n") for line in f]
                if chars and chars[0].strip() == "blank":
                    chars = chars[1:]
                return chars
        # 模型目录上一级也找一下
        parent = os.path.dirname(os.path.dirname(model_dir))
        p = os.path.join(parent, "ppocrv5_dict.txt")
        if os.path.exists(p):
            with open(p, "r", encoding="utf-8") as f:
                return [line.rstrip("\n") for line in f]
        raise FileNotFoundError(f"找不到字符表（{model_dir} 下没有 ppocrv5_dict.txt）")

    def _rec_shape(self) -> tuple[int, int]:
        try:
            shape = self.rec.get_inputs()[0].shape
            if isinstance(shape[2], int) and isinstance(shape[3], int) and shape[3] > 0:
                return int(shape[2]), int(shape[3])
        except Exception:  # noqa: BLE001
            pass
        return 48, 320

    # ── 检测 ────────────────────────────────────────────────────────────
    def detect(self, img_bgr: np.ndarray) -> list[np.ndarray]:
        h, w = img_bgr.shape[:2]
        scale = min(1.0, self.det_h / max(h, w))
        nw = max(32, int(round(w * scale / 32)) * 32)
        nh = max(32, int(round(h * scale / 32)) * 32)
        resized = cv2.resize(img_bgr, (nw, nh))

        inp = resized.astype(np.float32) / 255.0
        mean = np.array([0.485, 0.456, 0.406], dtype=np.float32)
        std = np.array([0.229, 0.224, 0.225], dtype=np.float32)
        inp = (inp - mean) / std
        inp = inp.transpose(2, 0, 1)[None].astype(np.float32)

        name = self.det.get_inputs()[0].name
        prob = self.det.run(None, {name: inp})[0]
        prob = np.asarray(prob)
        while prob.ndim > 2:
            prob = prob[0]
        return boxes_from_bitmap(prob, scale_x=w / nw, scale_y=h / nh)

    # ── 方向分类 ────────────────────────────────────────────────────────
    def _is_rotated(self, crop: np.ndarray) -> bool:
        if self.cls is None:
            return False
        inp = cv2.resize(crop, (192, 48)).astype(np.float32) / 255.0
        inp = (inp - 0.5) / 0.5
        inp = inp.transpose(2, 0, 1)[None].astype(np.float32)
        try:
            out = self.cls.run(None, {self.cls.get_inputs()[0].name: inp})[0]
            return int(np.argmax(out)) == 1
        except Exception:  # noqa: BLE001
            return False

    # ── 识别 ────────────────────────────────────────────────────────────
    def recognize_crop(self, crop: np.ndarray) -> tuple[str, float]:
        ch, cw = crop.shape[:2]
        if ch < 4 or cw < 4:
            return "", 0.0
        # 保持长宽比缩放，不足补白
        ratio = cw / ch
        target_h = self.rec_h
        target_w = max(min(self.rec_w, int(round(target_h * ratio))), 16)
        resized = cv2.resize(crop, (target_w, target_h)).astype(np.float32) / 255.0
        resized = (resized - 0.5) / 0.5
        pad = np.zeros((target_h, self.rec_w, 3), dtype=np.float32)
        pad[:, :target_w] = resized
        inp = pad.transpose(2, 0, 1)[None]

        out = self.rec.run(None, {self.rec.get_inputs()[0].name: inp})[0]
        pred = np.asarray(out)[0]  # (T, C)
        return ctc_decode(pred, self.chars)

    def recognize_batch(self, crops: list[np.ndarray]) -> list[tuple[str, float]]:
        """批量识别。省掉 N 次模型调用的固定开销（实测 batch=2 时 9.9→7.9ms/条）。

        做法：所有 crop 缩放到相同的 (48, rec_w)，堆成一个 N 维张量跑一次。
        代价是短文本右半边补白（反正本来就是补白）。
        """
        if not crops:
            return []
        arrs = []
        for crop in crops:
            ch, cw = crop.shape[:2]
            if ch < 4 or cw < 4:
                arrs.append(np.zeros((self.rec_h, self.rec_w, 3), dtype=np.float32))
                continue
            ratio = cw / ch
            tw = max(min(self.rec_w, int(round(self.rec_h * ratio))), 16)
            r = cv2.resize(crop, (tw, self.rec_h)).astype(np.float32) / 255.0
            r = (r - 0.5) / 0.5
            pad = np.zeros((self.rec_h, self.rec_w, 3), dtype=np.float32)
            pad[:, :tw] = r
            arrs.append(pad)

        batch = np.stack(arrs).transpose(0, 3, 1, 2)  # (N,3,H,W)
        out = self.rec.run(None, {self.rec.get_inputs()[0].name: batch})[0]
        pred = np.asarray(out)
        results: list[tuple[str, float]] = []
        for i in range(pred.shape[0]):
            results.append(ctc_decode(pred[i], self.chars))
        return results

    def recognize(self, img_bgr: np.ndarray, *, min_score: float = 0.4) -> list[OcrBox]:
        out: list[OcrBox] = []
        for quad in self.detect(img_bgr):
            w = float(np.linalg.norm(quad[1] - quad[0]))
            h = float(np.linalg.norm(quad[3] - quad[0]))
            if w < 6 or h < 6:
                continue
            crop = crop_quad(img_bgr, quad, (self.rec_w, self.rec_h))
            if self._is_rotated(crop):
                crop = cv2.rotate(crop, cv2.ROTATE_180)
            text, score = self.recognize_crop(crop)
            if text and score >= min_score:
                out.append(OcrBox(quad=quad, text=text, score=score))
        return out

    # ── 加速：不开方向分类 ──────────────────────────────────────────────
    def recognize_fast(self, img_bgr: np.ndarray, *, min_score: float = 0.4,
                       cls: bool = False, batch_size: int = 4) -> list[OcrBox]:
        """同 :meth:`recognize`，但可选跳过方向分类，且按小批识别。

        实测（1600x1027，62 个框，CPU）：
            逐个      561ms   （9.0ms/条）
            batch=4   约 560ms（与逐个持平）
            batch=62  1201ms  （19.4ms/条，**大 batch 反而慢一倍**）

        原因是 CPU 上大 batch 的中间张量撑爆缓存，收益变负。
        所以这里默认用小批（4），不追求"一次跑完"。
        """
        quads = self.detect(img_bgr)
        crops: list[np.ndarray] = []
        keep: list[np.ndarray] = []
        for quad in quads:
            w = float(np.linalg.norm(quad[1] - quad[0]))
            h = float(np.linalg.norm(quad[3] - quad[0]))
            if w < 6 or h < 6:
                continue
            crops.append(crop_quad(img_bgr, quad, (self.rec_w, self.rec_h)))
            keep.append(quad)
        if not crops:
            return []

        # 小批跑；批量没有收益（甚至更慢）就退回逐个
        texts: list[tuple[str, float]] = []
        if batch_size and batch_size > 1:
            for i in range(0, len(crops), batch_size):
                texts.extend(self.recognize_batch(crops[i:i + batch_size]))
        else:
            texts = [self.recognize_crop(c) for c in crops]

        out: list[OcrBox] = []
        for quad, crop, (text, score) in zip(keep, crops, texts):
            if cls and self._is_rotated(crop):
                text, score = self.recognize_crop(cv2.rotate(crop, cv2.ROTATE_180))
            if text and score >= min_score:
                out.append(OcrBox(quad=quad, text=text, score=score))
        return out
