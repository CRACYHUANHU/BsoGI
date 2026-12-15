"""把 PPOCR 接进 Ocr 门面：onnxocr 包没有也能用 PP-OCRv5。

改动点：
- 新引擎 `PpOcrEngine`（onnxruntime + 三个 onnx）
- `Ocr` 的选择顺序：onnxocr 包 → ppocr（自研） → digits
- 自动搜索模型目录（本机在 E:\YanYunHelper\_internal\onnxocr\models\ppocrv5）
"""
from __future__ import annotations

import logging
import os
import time
from dataclasses import dataclass
from typing import Iterable, Optional, Sequence

import cv2
import numpy as np

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class TextResult:
    """一次 OCR 结果。坐标是客户区坐标。"""

    text: str
    confidence: float
    x: int
    y: int
    w: int
    h: int

    @property
    def box(self) -> tuple[int, int, int, int]:
        return self.x, self.y, self.w, self.h

    @property
    def center(self) -> tuple[int, int]:
        return self.x + self.w // 2, self.y + self.h // 2

    def as_number(self, default: float = 0.0) -> float:
        """从文本里抠出第一个数字。"""
        import re

        m = re.search(r"-?\d[\d,]*\.?\d*", self.text)
        if not m:
            return default
        try:
            return float(m.group(0).replace(",", ""))
        except ValueError:
            return default

    def describe(self) -> str:
        return f"{self.text!r} conf={self.confidence:.2f} @{self.box}"


# ── 模型目录搜索 ────────────────────────────────────────────────────────
def find_ppocr_model() -> Optional[str]:
    """找 ppocrv5 模型目录（含 det/rec/cls 的那一级）。"""
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    try:
        from ..paths import APP_DIR, BUNDLE_DIR

        model_cands = [
            os.path.join(APP_DIR, "models", "ppocrv5"),      # 外部覆盖（exe 同级 / 源码根）
            os.path.join(BUNDLE_DIR, "models", "ppocrv5"),   # 打包进 _MEIPASS 的模型
        ]
    except Exception:  # noqa: BLE001
        model_cands = []
    cands = [
        os.environ.get("AP_LITE_OCR_MODEL", ""),
        *model_cands,
        os.path.join(here, "models", "ppocrv5"),
        r"E:\YanYunHelper\_internal\onnxocr\models\ppocrv5",
        r"F:\BsoGI\Models\ppocrv5",
    ]
    for c in cands:
        if c and os.path.exists(os.path.join(c, "det", "det.onnx")) and \
                os.path.exists(os.path.join(c, "rec", "rec.onnx")):
            return c
    return None


# ── 引擎抽象 ────────────────────────────────────────────────────────────
class OcrEngine:
    name = "base"

    @classmethod
    def is_available(cls) -> bool:
        return False

    def recognize(self, image: np.ndarray) -> list[TextResult]:
        raise NotImplementedError

    def close(self) -> None:
        pass


class PpOcrEngine(OcrEngine):
    """自研 PP-OCRv5 推理（onnxruntime）。"""

    name = "ppocr"

    def __init__(self, model_dir: Optional[str] = None, use_cls: bool = False,
                 det_max_side: Optional[int] = None):
        from .ppocr import PPOCR

        d = model_dir or find_ppocr_model()
        if not d:
            raise RuntimeError("找不到 PP-OCRv5 模型目录")
        kwargs = {}
        if det_max_side:
            kwargs["det_max_side"] = int(det_max_side)
        self._m = PPOCR(d, **kwargs)
        self._dir = d
        self._use_cls = use_cls

    @classmethod
    def is_available(cls) -> bool:
        try:
            import onnxruntime  # noqa: F401
        except ImportError:
            return False
        return find_ppocr_model() is not None

    def recognize(self, image: np.ndarray) -> list[TextResult]:
        # 小图没必要跑满分辨率：最长边超过 det_h 才缩，收益最明显
        out: list[TextResult] = []
        for b in self._m.recognize_fast(image, cls=self._use_cls):
            x, y, w, h = b.rect
            out.append(TextResult(b.text, float(b.score), x, y, w, h))
        return out


class OnnxOcrEngine(OcrEngine):
    """兼容 `onnxocr` 这个包（如果装了）。"""

    name = "onnxocr"

    def __init__(self, model_dir: Optional[str] = None):
        import onnxocr  # noqa: F401

        self._inst = None
        self._init(model_dir)

    @classmethod
    def is_available(cls) -> bool:
        try:
            import onnxocr  # noqa: F401
        except ImportError:
            return False
        return True

    def _init(self, model_dir: Optional[str]) -> None:
        import onnxocr

        d = model_dir or find_ppocr_model()
        base = os.path.dirname(d) if d and d.endswith("ppocrv5") else d
        if hasattr(onnxocr, "PaddleOCR"):
            self._inst = onnxocr.PaddleOCR(use_angle_cls=False, lang="ch",
                                           show_log=False, model_dir=base)
        elif hasattr(onnxocr, "OcrEngine"):
            self._inst = onnxocr.OcrEngine(model_dir=base)
        else:
            raise RuntimeError("onnxocr 没有已知的入口类")

    def recognize(self, image: np.ndarray) -> list[TextResult]:
        try:
            raw = self._inst.run(image) if hasattr(self._inst, "run") else self._inst.ocr(image)
        except Exception as e:  # noqa: BLE001
            log.warning("onnxocr 识别失败: %s", e)
            return []
        return list(_normalize_onnxocr(raw))


def _normalize_onnxocr(raw) -> Iterable[TextResult]:
    if not raw:
        return

    def walk(node):
        if isinstance(node, dict):
            box = node.get("box") or node.get("bbox") or node.get("points")
            text = node.get("text") or node.get("txt") or ""
            score = float(node.get("score") or node.get("conf") or 0.0)
            if box is not None and text:
                yield _mk(text, score, box)
            return
        if isinstance(node, (list, tuple)):
            if len(node) == 2 and isinstance(node[0], (list, tuple, np.ndarray)) \
                    and isinstance(node[1], (list, tuple)) and len(node[1]) == 2 \
                    and isinstance(node[1][0], str):
                yield _mk(node[1][0], float(node[1][1]), node[0])
                return
            for sub in node:
                yield from walk(sub)

    yield from walk(raw)


def _mk(text: str, score: float, box) -> TextResult:
    pts = np.array(box, dtype=float).reshape(-1, 2)
    x, y = pts[:, 0].min(), pts[:, 1].min()
    w, h = pts[:, 0].max() - x, pts[:, 1].max() - y
    return TextResult(str(text).strip(), score, int(x), int(y), int(w), int(h))


# ── 数字兜底 ────────────────────────────────────────────────────────────
_DIGIT_TEMPLATES: dict[str, np.ndarray] = {}


def _build_digit_templates() -> None:
    if _DIGIT_TEMPLATES:
        return
    for d in "0123456789":
        img = np.zeros((40, 30), np.uint8)
        cv2.putText(img, d, (2, 32), cv2.FONT_HERSHEY_SIMPLEX, 1.1, 255, 2, cv2.LINE_AA)
        _, th = cv2.threshold(img, 100, 255, cv2.THRESH_BINARY)
        ys, xs = np.where(th > 0)
        if len(xs) == 0:
            continue
        crop = th[ys.min():ys.max() + 1, xs.min():xs.max() + 1]
        _DIGIT_TEMPLATES[d] = cv2.resize(crop, (20, 32), interpolation=cv2.INTER_AREA)


class DigitMatcher:
    """数字兜底：切字符 + 模板比对。处理了字符粘连和动态高度。"""

    def __init__(self, threshold: float = 0.45):
        _build_digit_templates()
        self.threshold = threshold

    def _split(self, th, boxes):
        if not boxes:
            return []
        med_h = sorted(b[3] for b in boxes)[len(boxes) // 2]
        max_w = max(8, int(med_h * 0.85))
        out = []
        for x, y, w, h in boxes:
            if w <= max_w:
                out.append((x, y, w, h))
                continue
            n = max(2, int(round(w / max_w)))
            step = w / n
            for i in range(n):
                sx = int(round(x + step * i))
                ex = int(round(x + step * (i + 1)))
                if ex - sx >= 2:
                    out.append((sx, y, ex - sx, h))
        return sorted(out, key=lambda b: b[0])

    def read(self, roi: np.ndarray) -> tuple[str, float]:
        if roi is None or roi.size == 0:
            return "", 0.0
        gray = roi if roi.ndim == 2 else cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY)
        blur = cv2.GaussianBlur(gray, (3, 3), 0)
        _, th = cv2.threshold(blur, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
        if np.count_nonzero(th) > th.size * 0.6:
            th = 255 - th
        contours, _ = cv2.findContours(th, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        boxes = [cv2.boundingRect(c) for c in contours]
        if boxes:
            med_h = sorted(b[3] for b in boxes)[len(boxes) // 2]
            min_h = max(4, int(med_h * 0.5))
        else:
            min_h = 6
        boxes = [b for b in boxes if b[3] >= min_h and b[2] >= 1]
        boxes = self._split(th, boxes)

        text, scores = "", []
        for x, y, w, h in boxes:
            ch = cv2.resize(th[y:y + h, x:x + w], (20, 32), interpolation=cv2.INTER_AREA)
            best, best_score = "?", 0.0
            for d, tpl in _DIGIT_TEMPLATES.items():
                s = float(cv2.matchTemplate(ch, tpl, cv2.TM_CCOEFF_NORMED).max())
                if s > best_score:
                    best, best_score = d, s
            if best_score >= self.threshold:
                text += best
                scores.append(best_score)
            else:
                text += "?"
        return text, (sum(scores) / len(scores) if scores else 0.0)


class DigitOcrEngine(OcrEngine):
    name = "digits"

    def __init__(self):
        self._m = DigitMatcher()

    @classmethod
    def is_available(cls) -> bool:
        return True

    def recognize(self, image: np.ndarray) -> list[TextResult]:
        text, score = self._m.read(image)
        if not text:
            return []
        h, w = image.shape[:2]
        return [TextResult(text, score, 0, 0, w, h)]


# ── 门面 ────────────────────────────────────────────────────────────────
class Ocr:
    """对上层唯一的 OCR 入口。自动选引擎。"""

    ORDER = ("onnxocr", "ppocr", "digits")

    def __init__(self, prefer: str = "auto", model_dir: Optional[str] = None):
        self.engine: Optional[OcrEngine] = None
        self.name = "none"
        self._digits = DigitMatcher()
        order = [prefer] if prefer not in ("auto", "", None) else list(self.ORDER)
        if prefer == "none":
            return
        for cand in order:
            try:
                eng = self._build(cand, model_dir)
                if eng is not None:
                    self.engine = eng
                    self.name = eng.name
                    log.info("OCR 引擎: %s", self.name)
                    break
            except Exception as e:  # noqa: BLE001
                log.info("OCR 引擎 %s 启用失败: %s", cand, e)

    @staticmethod
    def _build(cand: str, model_dir: Optional[str]) -> Optional[OcrEngine]:
        if cand == "onnxocr" and OnnxOcrEngine.is_available():
            return OnnxOcrEngine(model_dir)
        if cand == "ppocr" and PpOcrEngine.is_available():
            return PpOcrEngine(model_dir)
        if cand == "digits":
            return DigitOcrEngine()
        return None

    @property
    def available(self) -> bool:
        return self.engine is not None

    @property
    def is_real(self) -> bool:
        """是不是真 OCR（能读任意文字），而不是只认数字的兜底。"""
        return self.name in ("onnxocr", "ppocr")

    def read(self, frame, region: Optional[tuple[int, int, int, int]] = None,
             *, min_conf: float = 0.4, timeout: float = 3.0) -> list[TextResult]:
        if self.engine is None:
            return []
        img = frame.image
        off_x, off_y = frame.offset
        if region is not None:
            rx, ry, rw, rh = region
            rx, ry = rx - off_x, ry - off_y
            img = img[max(0, ry):ry + rh, max(0, rx):rx + rw]
            off_x, off_y = off_x + max(0, rx), off_y + max(0, ry)
        if img.size == 0:
            return []

        t0 = time.perf_counter()
        try:
            results = self.engine.recognize(img)
        except Exception as e:  # noqa: BLE001
            log.warning("OCR 异常: %s", e)
            return []
        dt = time.perf_counter() - t0
        if dt > timeout:
            log.warning("OCR 耗时 %.2fs 超过阈值 %.1fs", dt, timeout)

        return [
            TextResult(r.text, r.confidence, r.x + off_x, r.y + off_y, r.w, r.h)
            for r in results if r.confidence >= min_conf
        ]

    def read_number(self, frame, region: tuple[int, int, int, int], *,
                    default: float = 0.0, min_conf: float = 0.3) -> float:
        """读一块区域里的数字。

        策略：**两条路都走，取更像数字的那个**。
        - 数字模板匹配快、对规整字形准，但文字会糊成 '?'
        - 通用 OCR 认字强，但对孤立数字（尤其白字黑底）容易误判成字母

        判定规则：谁读出来的"纯数字比例"高就用谁；相同时优先通用 OCR。
        """
        ox, oy = frame.offset
        x, y, w, h = region
        roi = frame.image[max(0, y - oy):y - oy + h, max(0, x - ox):x - ox + w]

        digit_val: Optional[float] = None
        if roi.size:
            text, conf = self._digits.read(roi)
            clean = text.replace("?", "")
            if conf >= min_conf and clean:
                try:
                    digit_val = float(clean)
                except ValueError:
                    digit_val = None

        if self.is_real:
            for r in self.read(frame, region, min_conf=min_conf):
                v = r.as_number(default=float("nan"))
                if v != v:
                    continue
                # 文本里"数字占比"高，才信它是数字
                digits = sum(c.isdigit() for c in r.text)
                visible = sum(not c.isspace() for c in r.text) or 1
                if digits / visible >= 0.5:
                    return v
            if digit_val is not None:
                return digit_val
            return default

        return digit_val if digit_val is not None else default

    def contains(self, frame, region, keywords: Sequence[str],
                 min_conf: float = 0.4) -> Optional[str]:
        norm = [k.replace(" ", "").lower() for k in keywords]
        for r in self.read(frame, region, min_conf=min_conf):
            t = r.text.replace(" ", "").lower()
            for k in norm:
                if k and k in t:
                    return k
        return None

    def close(self) -> None:
        if self.engine is not None:
            try:
                self.engine.close()
            except Exception:  # noqa: BLE001
                pass
            self.engine = None


def make_ocr(prefer: str = "auto", model_dir: Optional[str] = None) -> Ocr:
    return Ocr(prefer=prefer, model_dir=model_dir)
