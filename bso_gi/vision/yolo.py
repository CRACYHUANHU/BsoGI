"""大世界 YOLO 目标检测层（模型注册表 + ONNX 推理封装）。

只做推理与后处理，不绑定任何具体模型权重：
- 配置：``configs/yolo/models.yaml``（模型名 → ONNX 路径、类别表、输入尺寸、阈值、backend）
- 推理：``YoloDetector.detect(frame)`` 返回 ``Detection`` 列表；也可 ``to_dict()`` 得
  ``[{cls, cls_name, label, conf, box, center}]``
- 支持 Ultralytics YOLOv8（4+C）、YOLOv5（5+C）与端到端 N×6 输出；letterbox + 类别 NMS
- backend：onnxruntime CPU 优先；可选 OpenVINO；无 onnxruntime 时回退 OpenCV DNN；测试可注入 fake backend
"""
from __future__ import annotations

import importlib.util
import os
from dataclasses import dataclass, field
from typing import Any, Mapping, Optional, Sequence

import numpy as np

try:
    from ..paths import CONFIG_DIR, BUNDLE_CONFIG_DIR, APP_DIR
except Exception:  # pragma: no cover - 允许单独 import 测试
    CONFIG_DIR = os.path.join(os.getcwd(), "configs")
    BUNDLE_CONFIG_DIR = CONFIG_DIR
    APP_DIR = os.getcwd()


class YoloError(RuntimeError):
    """YOLO 检测层通用错误。"""


class ModelNotFoundError(YoloError):
    """注册表里没有该模型或模型权重文件不存在。"""


class BackendUnavailableError(YoloError):
    """没有可用的推理后端。"""


@dataclass(frozen=True)
class Detection:
    """一个检测结果。box=(x, y, w, h) 为原图/客户区像素坐标。"""

    cls: str
    cls_id: int
    conf: float
    box: tuple[int, int, int, int]
    label: str = ""

    @property
    def center(self) -> tuple[int, int]:
        x, y, w, h = self.box
        return x + w // 2, y + h // 2

    def to_dict(self) -> dict[str, Any]:
        x, y, w, h = self.box
        return {
            "cls": self.cls,
            "cls_id": int(self.cls_id),
            "label": self.label or self.cls,
            "conf": round(float(self.conf), 4),
            "box": [int(x), int(y), int(w), int(h)],
            "center": list(self.center),
        }


@dataclass
class ModelSpec:
    name: str
    path: str
    class_names: tuple[str, ...] = ()
    input_size: tuple[int, int] = (640, 640)   # (宽, 高)
    conf_threshold: float = 0.35
    iou_threshold: float = 0.45
    backend: str = "auto"
    output_format: str = "auto"                # auto | v8 | v5 | end2end
    max_det: int = 100
    class_labels: dict[str, str] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, name: str, data: Mapping[str, Any], *,
                  root: str = APP_DIR,
                  class_sets: Optional[Mapping[str, Any]] = None) -> "ModelSpec":
        data = dict(data or {})
        names = data.get("class_names")
        labels = dict(data.get("class_labels") or {})
        if not names and data.get("classes"):
            cval = data["classes"]
            if isinstance(cval, str) and class_sets and cval in class_sets:
                cs = class_sets[cval] or {}
                names = cs.get("class_names") or []
                labels = dict(cs.get("class_labels") or labels)
            elif isinstance(cval, (list, tuple)):
                names = list(cval)
        if not names:
            names = []
        size = data.get("input_size") or [640, 640]
        if isinstance(size, int):
            iw = ih = int(size)
        else:
            iw, ih = int(size[0]), int(size[1])
        raw_path = str(data.get("path") or data.get("onnx") or "")
        path = raw_path
        if raw_path and not os.path.isabs(raw_path):
            path = os.path.normpath(os.path.join(root, raw_path))
        args: dict[str, Any] = {
            "name": name,
            "path": path,
            "class_names": tuple(str(x) for x in names),
            "input_size": (max(32, iw), max(32, ih)),
            "conf_threshold": float(data.get("conf_threshold", 0.35)),
            "iou_threshold": float(data.get("iou_threshold", 0.45)),
            "backend": str(data.get("backend", "auto") or "auto").lower(),
            "output_format": str(data.get("output_format", "auto") or "auto").lower(),
            "max_det": max(1, int(data.get("max_det", 100))),
            "class_labels": labels,
        }
        return cls(**args)


class InferenceBackend:
    """推理后端接口：输入 NCHW float32，返回输出数组列表。"""

    name = "base"

    def infer(self, blob: np.ndarray) -> list[np.ndarray]:  # pragma: no cover - interface
        raise NotImplementedError


class OnnxRuntimeBackend(InferenceBackend):
    name = "onnxruntime"

    @classmethod
    def available(cls) -> bool:
        return importlib.util.find_spec("onnxruntime") is not None

    def __init__(self, path: str):
        if not self.available():
            raise BackendUnavailableError("onnxruntime 未安装")
        if not os.path.isfile(path):
            raise ModelNotFoundError(f"模型文件不存在: {path}")
        import onnxruntime as ort  # type: ignore

        opts = ort.SessionOptions()
        opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        self.session = ort.InferenceSession(path, sess_options=opts,
                                            providers=["CPUExecutionProvider"])
        self.input_name = self.session.get_inputs()[0].name
        self.output_names = [o.name for o in self.session.get_outputs()]

    def infer(self, blob: np.ndarray) -> list[np.ndarray]:
        outs = self.session.run(None, {self.input_name: blob.astype(np.float32)})
        return [np.asarray(o) for o in outs]


class OpenVinoBackend(InferenceBackend):
    name = "openvino"

    @classmethod
    def available(cls) -> bool:
        return importlib.util.find_spec("openvino") is not None

    def __init__(self, path: str):
        if not self.available():
            raise BackendUnavailableError("openvino 未安装")
        if not os.path.isfile(path):
            raise ModelNotFoundError(f"模型文件不存在: {path}")
        try:
            import openvino as ov  # type: ignore
            core = ov.Core()
            model = core.read_model(path)
            self.compiled = core.compile_model(model, "CPU")
            self.infer_request = self.compiled.create_infer_request()
        except Exception as e:  # noqa: BLE001
            raise BackendUnavailableError(f"OpenVINO 加载失败: {e}") from e

    def infer(self, blob: np.ndarray) -> list[np.ndarray]:
        res = self.infer_request.infer({0: blob.astype(np.float32)})
        return [np.asarray(v) for v in res.values()]


class CvDnnBackend(InferenceBackend):
    name = "cv_dnn"

    @classmethod
    def available(cls) -> bool:
        try:
            import cv2  # noqa: F401
            return hasattr(cv2, "dnn")
        except Exception:  # noqa: BLE001
            return False

    def __init__(self, path: str):
        import cv2  # type: ignore

        if not os.path.isfile(path):
            raise ModelNotFoundError(f"模型文件不存在: {path}")
        self.net = cv2.dnn.readNetFromONNX(path)

    def infer(self, blob: np.ndarray) -> list[np.ndarray]:
        self.net.setInput(blob.astype(np.float32))
        out = self.net.forward()
        return [np.asarray(out)]


def _select_backend(spec: ModelSpec, backend: Optional[InferenceBackend] = None) -> InferenceBackend:
    if backend is not None:
        return backend
    wanted = (spec.backend or "auto").lower()
    if wanted == "onnxruntime":
        return OnnxRuntimeBackend(spec.path)
    if wanted == "openvino":
        return OpenVinoBackend(spec.path)
    if wanted in ("cv_dnn", "opencv", "opencv_dnn"):
        return CvDnnBackend(spec.path)
    # auto: onnxruntime CPU → openvino → cv2.dnn
    errors: list[str] = []
    for cls in (OnnxRuntimeBackend, OpenVinoBackend, CvDnnBackend):
        if not cls.available():
            continue
        try:
            return cls(spec.path)
        except Exception as e:  # noqa: BLE001
            errors.append(f"{cls.name}: {e}")
    if not os.path.isfile(spec.path):
        raise ModelNotFoundError(f"模型文件不存在: {spec.path}（请提供 ONNX 权重）")
    raise BackendUnavailableError("没有可用推理后端: " + "; ".join(errors or ["onnxruntime/openvino/cv2.dnn 均不可用"]))


def letterbox_bgr(image: np.ndarray, input_size: tuple[int, int]
                  ) -> tuple[np.ndarray, dict[str, Any]]:
    """BGR 图 → 等比缩放 + 灰边填充到 input_size，返回 (图, 几何变换参数)。"""
    try:
        import cv2
    except Exception as e:  # pragma: no cover
        raise YoloError(f"需要 opencv: {e}") from e
    if image is None or getattr(image, "size", 0) == 0:
        raise YoloError("输入图像为空")
    img = image
    if img.ndim == 2:
        img = cv2.cvtColor(img, cv2.COLOR_GRAY2BGR)
    elif img.ndim == 3 and img.shape[2] == 4:
        img = cv2.cvtColor(img, cv2.COLOR_BGRA2BGR)
    ih, iw = img.shape[:2]
    tw, th = int(input_size[0]), int(input_size[1])
    scale = min(tw / float(iw), th / float(ih))
    nw, nh = max(1, int(round(iw * scale))), max(1, int(round(ih * scale)))
    resized = cv2.resize(img, (nw, nh), interpolation=cv2.INTER_LINEAR)
    canvas = np.full((th, tw, 3), 114, dtype=np.uint8)
    pad_x = (tw - nw) // 2
    pad_y = (th - nh) // 2
    canvas[pad_y:pad_y + nh, pad_x:pad_x + nw] = resized
    meta = {"orig_w": iw, "orig_h": ih, "input_w": tw, "input_h": th,
            "scale": scale, "pad_x": pad_x, "pad_y": pad_y}
    return canvas, meta


def preprocess_image(image: np.ndarray, input_size: tuple[int, int]
                     ) -> tuple[np.ndarray, dict[str, Any]]:
    """BGR → letterbox → NCHW float32 RGB /255。"""
    import cv2

    canvas, meta = letterbox_bgr(image, input_size)
    rgb = cv2.cvtColor(canvas, cv2.COLOR_BGR2RGB)
    blob = rgb.transpose(2, 0, 1)[None, ...].astype(np.float32) / 255.0
    return np.ascontiguousarray(blob), meta


def box_iou(a: Sequence[float], b: Sequence[float]) -> float:
    """xywh 框 IoU。"""
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    ix = max(0.0, min(ax + aw, bx + bw) - max(ax, bx))
    iy = max(0.0, min(ay + ah, by + bh) - max(ay, by))
    inter = ix * iy
    union = aw * ah + bw * bh - inter
    return float(inter / union) if union > 0 else 0.0


def nms_indices(boxes: Sequence[Sequence[float]], scores: Sequence[float],
                iou_threshold: float = 0.45) -> list[int]:
    """类别无关 NMS（调用方按类别分组）；返回保留索引，按分数降序。"""
    order = sorted(range(len(boxes)), key=lambda i: float(scores[i]), reverse=True)
    kept: list[int] = []
    for i in order:
        if all(box_iou(boxes[i], boxes[j]) <= iou_threshold for j in kept):
            kept.append(i)
    return kept


@dataclass
class _Candidate:
    cls_id: int
    conf: float
    cx: float
    cy: float
    w: float
    h: float


def _normalize_output(outputs: Sequence[np.ndarray], spec: ModelSpec) -> np.ndarray:
    if not outputs:
        raise YoloError("模型没有输出")
    arr = np.asarray(outputs[0], dtype=np.float32)
    if arr.ndim == 3 and arr.shape[0] == 1:
        arr = arr[0]
    elif arr.ndim == 3 and arr.shape[1] == 1:
        arr = arr[:, 0, :]
    if arr.ndim == 1:
        arr = arr.reshape(1, -1)
    if arr.ndim != 2:
        raise YoloError(f"无法解析 YOLO 输出形状: {tuple(np.asarray(outputs[0]).shape)}")
    nc = len(spec.class_names)
    fmt = spec.output_format
    cols_v8, cols_v5 = 4 + nc, 5 + nc
    # Ultralytics 常见 [C, N] / [N, C] 两种布局
    if fmt == "v8":
        if arr.shape[0] == cols_v8 and arr.shape[1] != cols_v8:
            arr = arr.T
    elif fmt == "v5":
        if arr.shape[0] == cols_v5 and arr.shape[1] != cols_v5:
            arr = arr.T
    elif fmt == "end2end":
        if arr.shape[1] != 6 and arr.shape[0] == 6:
            arr = arr.T
    else:
        if arr.shape[1] in (cols_v8, cols_v5):
            pass
        elif arr.shape[0] in (cols_v8, cols_v5):
            arr = arr.T
        elif arr.shape[1] == 6:
            pass
        elif arr.shape[0] == 6:
            arr = arr.T
    return arr


def parse_outputs(outputs: Sequence[np.ndarray], meta: Mapping[str, Any], spec: ModelSpec, *,
                  conf_threshold: Optional[float] = None,
                  iou_threshold: Optional[float] = None,
                  offset: tuple[int, int] = (0, 0)) -> list[Detection]:
    """解析模型输出 → NMS → 原图坐标 Detection 列表。"""
    arr = _normalize_output(outputs, spec)
    if arr.size == 0:
        return []
    conf_thr = float(spec.conf_threshold if conf_threshold is None else conf_threshold)
    iou_thr = float(spec.iou_threshold if iou_threshold is None else iou_threshold)
    nc = len(spec.class_names)
    cols = int(arr.shape[1])
    fmt = spec.output_format
    candidates: list[_Candidate] = []

    if fmt == "end2end" or (fmt == "auto" and cols == 6 and nc != 2):
        for row in arr:
            x1, y1, x2, y2, conf, cls_raw = [float(v) for v in row[:6]]
            if conf < conf_thr:
                continue
            cid = int(round(cls_raw))
            w, h = x2 - x1, y2 - y1
            if w <= 0 or h <= 0:
                continue
            candidates.append(_Candidate(cid, conf, x1 + w / 2.0, y1 + h / 2.0, w, h))
    elif cols == 4 + nc or fmt == "v8":
        if cols < 4 + max(1, nc):
            raise YoloError(f"YOLOv8 输出列数 {cols} 与类别数 {nc} 不匹配")
        for row in arr:
            scores = row[4:4 + nc] if nc else row[4:]
            if scores.size == 0:
                continue
            cid = int(np.argmax(scores))
            conf = float(scores[cid])
            if conf < conf_thr:
                continue
            cx, cy, w, h = [float(v) for v in row[:4]]
            if w <= 0 or h <= 0:
                continue
            candidates.append(_Candidate(cid, conf, cx, cy, w, h))
    elif cols == 5 + nc or fmt == "v5":
        if cols < 5 + max(1, nc):
            raise YoloError(f"YOLOv5 输出列数 {cols} 与类别数 {nc} 不匹配")
        for row in arr:
            obj = float(row[4])
            scores = row[5:5 + nc] if nc else row[5:]
            if scores.size == 0:
                continue
            cid = int(np.argmax(scores))
            conf = obj * float(scores[cid])
            if conf < conf_thr:
                continue
            cx, cy, w, h = [float(v) for v in row[:4]]
            if w <= 0 or h <= 0:
                continue
            candidates.append(_Candidate(cid, conf, cx, cy, w, h))
    else:
        raise YoloError(f"无法识别输出列数 {cols}（类别数 {nc}, format={fmt}）")

    if not candidates:
        return []
    # 坐标尺度：归一化(0..1) 或 letterbox 输入像素
    scale = float(meta["scale"])
    pad_x, pad_y = float(meta["pad_x"]), float(meta["pad_y"])
    iw, ih = int(meta["input_w"]), int(meta["input_h"])
    orig_w, orig_h = int(meta["orig_w"]), int(meta["orig_h"])
    off_x, off_y = int(offset[0]), int(offset[1])
    max_coord = max(max(abs(c.cx), abs(c.cy), abs(c.w), abs(c.h)) for c in candidates)
    normalized = max_coord <= 2.0
    if normalized:
        for c in candidates:
            c.cx *= iw; c.w *= iw
            c.cy *= ih; c.h *= ih

    by_class: dict[int, list[_Candidate]] = {}
    for c in candidates:
        if c.cls_id < 0 or (nc and c.cls_id >= nc):
            continue
        by_class.setdefault(c.cls_id, []).append(c)
    out: list[Detection] = []
    for cid, group in by_class.items():
        boxes = []
        valid = []
        for c in group:
            x = (c.cx - c.w / 2.0 - pad_x) / scale
            y = (c.cy - c.h / 2.0 - pad_y) / scale
            w = c.w / scale
            h = c.h / scale
            x0, y0 = max(0.0, x), max(0.0, y)
            x1, y1 = min(float(orig_w), x + w), min(float(orig_h), y + h)
            if x1 <= x0 or y1 <= y0:
                continue
            valid.append((c, (x0, y0, x1 - x0, y1 - y0)))
        boxes = [v[1] for v in valid]
        scores = [v[0].conf for v in valid]
        kept = nms_indices(boxes, scores, iou_thr)
        name = spec.class_names[cid] if cid < len(spec.class_names) else str(cid)
        label = spec.class_labels.get(name, name)
        for k in kept:
            c, b = valid[k]
            out.append(Detection(cls=name, cls_id=cid, conf=float(c.conf),
                                 box=(int(round(b[0] + off_x)), int(round(b[1] + off_y)),
                                      max(1, int(round(b[2]))), max(1, int(round(b[3])))),
                                 label=label))
    out.sort(key=lambda d: d.conf, reverse=True)
    return out[:max(1, int(spec.max_det))]


class YoloDetector:
    """单个 YOLO 模型的推理封装。"""

    def __init__(self, spec: ModelSpec, backend: Optional[InferenceBackend] = None):
        self.spec = spec
        self.backend = _select_backend(spec, backend)

    @classmethod
    def from_file(cls, spec: ModelSpec, backend: Optional[InferenceBackend] = None) -> "YoloDetector":
        return cls(spec, backend=backend)

    def detect(self, frame_or_image: Any, *, conf: Optional[float] = None,
               iou: Optional[float] = None) -> list[Detection]:
        img = getattr(frame_or_image, "image", frame_or_image)
        off = getattr(frame_or_image, "offset", (0, 0)) or (0, 0)
        blob, meta = preprocess_image(np.asarray(img), self.spec.input_size)
        outputs = self.backend.infer(blob)
        return parse_outputs(outputs, meta, self.spec, conf_threshold=conf,
                             iou_threshold=iou, offset=(int(off[0]), int(off[1])))


class ModelRegistry:
    """YOLO 模型注册表：加载 YAML，按名字取 spec / 构造 detector。"""

    def __init__(self, config_path: Optional[str] = None, *, root: Optional[str] = None):
        self.root = os.path.abspath(root or APP_DIR)
        if config_path is None:
            candidates = [
                os.path.join(CONFIG_DIR, "yolo", "models.yaml"),
                os.path.join(BUNDLE_CONFIG_DIR, "yolo", "models.yaml"),
                os.path.join(self.root, "configs", "yolo", "models.yaml"),
            ]
            config_path = next((p for p in candidates if os.path.isfile(p)), candidates[0])
        self.config_path = os.path.abspath(config_path)
        self.models: dict[str, ModelSpec] = {}
        self.default_model: str = ""
        self._detectors: dict[str, YoloDetector] = {}
        self.load_error: str = ""
        self.reload()

    def reload(self) -> None:
        self.models = {}
        self._detectors = {}
        self.default_model = ""
        self.load_error = ""
        if not os.path.isfile(self.config_path):
            self.load_error = f"找不到模型注册表: {self.config_path}"
            return
        try:
            import yaml  # type: ignore
            with open(self.config_path, encoding="utf-8") as f:
                data = yaml.safe_load(f.read()) or {}
        except Exception as e:  # noqa: BLE001
            self.load_error = f"读取模型注册表失败: {e}"
            return
        class_sets = data.get("class_sets") or {}
        for name, mdata in (data.get("models") or {}).items():
            try:
                self.models[str(name)] = ModelSpec.from_dict(
                    str(name), mdata or {}, root=self.root, class_sets=class_sets)
            except Exception as e:  # noqa: BLE001
                self.load_error = f"模型 {name} 配置无效: {e}"
        self.default_model = str(data.get("default_model") or "")
        if not self.default_model and self.models:
            self.default_model = next(iter(self.models))

    def list_models(self) -> list[str]:
        return sorted(self.models)

    def get(self, name: Optional[str] = None) -> ModelSpec:
        key = str(name or self.default_model or "").strip()
        if not key or key not in self.models:
            raise ModelNotFoundError(
                f"未注册模型 {key!r}；可用: {', '.join(self.list_models()) or '无'}"
                + (f" ({self.load_error})" if self.load_error else ""))
        return self.models[key]

    def status(self) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for name in self.list_models():
            spec = self.models[name]
            rows.append({
                "name": name,
                "path": spec.path,
                "exists": os.path.isfile(spec.path),
                "classes": len(spec.class_names),
                "input_size": list(spec.input_size),
                "conf_threshold": spec.conf_threshold,
                "iou_threshold": spec.iou_threshold,
                "backend": spec.backend,
                "default": name == self.default_model,
                "backends": {
                    "onnxruntime": OnnxRuntimeBackend.available(),
                    "openvino": OpenVinoBackend.available(),
                    "cv_dnn": CvDnnBackend.available(),
                },
            })
        return rows

    def detector(self, name: Optional[str] = None, *,
                 backend: Optional[InferenceBackend] = None) -> YoloDetector:
        spec = self.get(name)
        if backend is not None:
            return YoloDetector(spec, backend=backend)
        key = spec.name
        if key not in self._detectors:
            self._detectors[key] = YoloDetector(spec)
        return self._detectors[key]

    def detect(self, frame_or_image: Any, model: Optional[str] = None, *,
               conf: Optional[float] = None, iou: Optional[float] = None,
               backend: Optional[InferenceBackend] = None) -> list[Detection]:
        return self.detector(model, backend=backend).detect(frame_or_image, conf=conf, iou=iou)


_REGISTRY: Optional[ModelRegistry] = None


def get_registry(refresh: bool = False) -> ModelRegistry:
    global _REGISTRY
    if _REGISTRY is None or refresh:
        _REGISTRY = ModelRegistry()
    return _REGISTRY


def detect(frame_or_image: Any, model: Optional[str] = None, **kwargs: Any) -> list[Detection]:
    """便捷入口：frame → Detection 列表（需先从配置注册模型并放好 ONNX 权重）。"""
    return get_registry().detect(frame_or_image, model=model, **kwargs)


__all__ = [
    "BackendUnavailableError",
    "CvDnnBackend",
    "Detection",
    "InferenceBackend",
    "ModelNotFoundError",
    "ModelRegistry",
    "ModelSpec",
    "OnnxRuntimeBackend",
    "OpenVinoBackend",
    "YoloDetector",
    "YoloError",
    "box_iou",
    "detect",
    "get_registry",
    "letterbox_bgr",
    "nms_indices",
    "parse_outputs",
    "preprocess_image",
]
