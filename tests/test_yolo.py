"""YOLO 检测层离线单测（不依赖真实模型/游戏）。

用法::

    python tests/test_yolo.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from types import SimpleNamespace

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from bso_gi.vision.yolo import (  # noqa: E402
    BackendUnavailableError,
    Detection,
    InferenceBackend,
    ModelNotFoundError,
    ModelRegistry,
    ModelSpec,
    YoloDetector,
    box_iou,
    letterbox_bgr,
    nms_indices,
    parse_outputs,
    preprocess_image,
)

fails = 0


def check(name, cond, detail=""):
    global fails
    if cond:
        print(f"  ok    {name}")
    else:
        fails += 1
        print(f"  FAIL  {name}  {detail}")


class FakeBackend(InferenceBackend):
    name = "fake"

    def __init__(self, outputs):
        self.outputs = outputs
        self.blob = None

    def infer(self, blob):
        self.blob = blob
        return [np.asarray(o, dtype=np.float32) for o in self.outputs]


print("YOLO：letterbox / 预处理")
img = np.zeros((180, 320, 3), dtype=np.uint8)
canvas, meta = letterbox_bgr(img, (640, 640))
check("letterbox 输出尺寸 640x640、scale=2、上下 pad=140",
      canvas.shape == (640, 640, 3) and abs(meta["scale"] - 2.0) < 1e-6
      and meta["pad_x"] == 0 and meta["pad_y"] == 140, str(meta))
blob, meta = preprocess_image(img, (640, 640))
check("预处理 NCHW float32 RGB /255", blob.shape == (1, 3, 640, 640)
      and blob.dtype == np.float32 and abs(float(blob.max()) - 114 / 255.0) < 1e-5)

print("\nYOLO：输出解析（YOLOv8 4+C / YOLOv5 5+C / end2end）+ NMS")
nc = 3
spec = ModelSpec(name="t", path="", class_names=("ore", "enemy", "chest"),
                 input_size=(640, 640), conf_threshold=0.4, iou_threshold=0.45,
                 class_labels={"ore": "矿石", "enemy": "敌人", "chest": "宝箱"})
# 两个同类重叠框（保留高分的），一个异类框，一个低于阈值
# 原图坐标 → letterbox 坐标：x_lb = x*2, y_lb = y*2+140
rows = [
    [240, 250, 80, 60, 0.90, 0.01, 0.01],   # ore box(100,40,40,30)
    [244, 254, 80, 60, 0.80, 0.01, 0.01],   # ore 重叠 box(102,42,40,30)
    [540, 360, 40, 40, 0.01, 0.70, 0.01],   # enemy box(260,100,20,20)
    [50, 170, 20, 20, 0.20, 0.01, 0.01],    # 低于阈值
]
out = np.array([rows], dtype=np.float32)  # [1, N, 7] = 4+nc
dets = parse_outputs([out], meta, spec)
check("YOLOv8：过滤低分 + 同类 NMS + 坐标还原到原图",
      len(dets) == 2 and dets[0].cls == "ore" and dets[0].label == "矿石"
      and abs(dets[0].conf - 0.9) < 1e-5
      and abs(dets[0].box[0] - 100) <= 2 and abs(dets[0].box[1] - 40) <= 2
      and dets[1].cls == "enemy" and abs(dets[1].box[0] - 260) <= 2,
      str([(d.cls, d.conf, d.box) for d in dets]))
check("Detection.to_dict 字段 cls/conf/box/center",
      dets[0].to_dict().get("cls") == "ore" and "conf" in dets[0].to_dict()
      and "box" in dets[0].to_dict() and "center" in dets[0].to_dict())

# [C, N] 布局自动转置
out_t = out.transpose(0, 2, 1)
dets_t = parse_outputs([out_t], meta, spec)
check("YOLOv8：[1,C,N] 布局自动转置", len(dets_t) == 2 and dets_t[0].cls == "ore",
      str(len(dets_t)))

# YOLOv5：5+nc（obj * cls）
v5_rows = [[240, 250, 80, 60, 0.8, 0.9, 0.1, 0.1]]
v5_spec = ModelSpec(name="v5", path="", class_names=("ore", "enemy", "chest"),
                    input_size=(640, 640), conf_threshold=0.3, iou_threshold=0.45)
d5 = parse_outputs([np.array([v5_rows], dtype=np.float32)], meta, v5_spec)
check("YOLOv5 5+C：conf = obj * cls_score", len(d5) == 1 and d5[0].cls == "ore"
      and abs(d5[0].conf - 0.72) < 1e-5, str([(d.cls, d.conf) for d in d5]))

# end2end：x1,y1,x2,y2,conf,cls（letterbox 像素）
e2e = np.array([[[200, 220, 280, 280, 0.95, 2]]], dtype=np.float32)
e2e_spec = ModelSpec(name="e2e", path="", class_names=("ore", "enemy", "chest"),
                     input_size=(640, 640), conf_threshold=0.3, output_format="end2end")
de = parse_outputs([e2e], meta, e2e_spec)
check("end2end N×6：解析 x1y1x2y2 + 类别", len(de) == 1 and de[0].cls == "chest"
      and abs(de[0].box[0] - 100) <= 2 and abs(de[0].box[1] - 40) <= 2, str(de))

check("NMS 同框保留高分、不同框保留", nms_indices(
    [(0, 0, 10, 10), (1, 1, 10, 10), (100, 100, 10, 10)],
    [0.8, 0.9, 0.7], 0.45) == [1, 2])
check("box_iou 基本值", abs(box_iou((0, 0, 10, 10), (5, 0, 10, 10)) - 1 / 3) < 1e-3)

print("\nYOLO：Detector（fake backend）+ frame offset")
fake = FakeBackend([out])
det = YoloDetector(spec, backend=fake)
frame = SimpleNamespace(image=img, offset=(50, 30))
res = det.detect(frame)
check("detect：走预处理 → backend → 后处理，框加 frame.offset",
      fake.blob is not None and fake.blob.shape == (1, 3, 640, 640)
      and len(res) == 2 and abs(res[0].box[0] - 150) <= 2 and abs(res[0].box[1] - 70) <= 2,
      str([(d.cls, d.box) for d in res]))
res_low = det.detect(img, conf=0.95)
check("detect：conf 参数覆盖阈值（全部被过滤）", res_low == [])

print("\nYOLO：模型注册表")
with tempfile.TemporaryDirectory() as td:
    cfg = os.path.join(td, "models.yaml")
    with open(cfg, "w", encoding="utf-8") as f:
        f.write("""class_sets:
  overworld:
    class_names: [ore, tree, chest]
    class_labels: {ore: 矿石, tree: 树木, chest: 宝箱}
models:
  demo:
    path: models/demo.onnx
    classes: overworld
    input_size: [640, 640]
    conf_threshold: 0.35
    iou_threshold: 0.45
    backend: auto
default_model: demo
""")
    reg = ModelRegistry(cfg, root=td)
    check("注册表读取 class_set + default_model",
          reg.default_model == "demo" and reg.list_models() == ["demo"]
          and reg.get().class_names == ("ore", "tree", "chest")
          and reg.get().class_labels["ore"] == "矿石")
    st = reg.status()
    check("status 报模型文件不存在 + 本机后端可用性",
          len(st) == 1 and st[0]["exists"] is False and st[0]["classes"] == 3
          and "onnxruntime" in st[0]["backends"])
    try:
        reg.detector("demo")
        ok_missing = False
    except ModelNotFoundError:
        ok_missing = True
    check("权重文件不存在时明确报 ModelNotFoundError", ok_missing)
    # fake backend 仍可离线跑通（不读磁盘权重）
    det2 = reg.detector("demo", backend=FakeBackend([out]))
    check("注册表可注入 fake backend 做离线验证", det2.spec.name == "demo")

print("\nYOLO：默认注册表（仓库配置）")
reg = ModelRegistry(root=ROOT)
rows = reg.status()
check("configs/yolo/models.yaml 可加载、默认模型 overworld_v1、9 类",
      reg.default_model == "overworld_v1" and len(rows) == 1
      and rows[0]["classes"] == 9 and len(reg.get().class_names) == 9,
      str(rows))

print("\nYOLO：标注/采样工具")
with tempfile.TemporaryDirectory() as td:
    import cv2
    src = os.path.join(td, "src.png")
    cv2.imwrite(src, np.full((120, 200, 3), 80, dtype=np.uint8))
    out_dir = os.path.join(td, "dataset")
    from devtools.collect_yolo_samples import main as collect_main

    rc = collect_main(["--source", src, "--out", out_dir, "--no-labels-dir"])
    check("采样工具：源图 → images/ + prelabels.jsonl + dataset.yaml",
          rc == 0 and os.path.isfile(os.path.join(out_dir, "images", "src.png"))
          and os.path.isfile(os.path.join(out_dir, "prelabels.jsonl"))
          and os.path.isfile(os.path.join(out_dir, "dataset.yaml")))
    line = json.loads(open(os.path.join(out_dir, "prelabels.jsonl"), encoding="utf-8").readline())
    check("prelabels.jsonl 含 image/width/height/detections 字段",
          line.get("image") == "images/src.png" and line.get("width") == 200
          and line.get("height") == 120 and line.get("detections") == [])

print("\nYOLO：flow recognize `type: yolo`（fake backend）")
from bso_gi.flow import flow_from_dict, run_flow  # noqa: E402


class _Log:
    def __init__(self): self.lines = []
    def _a(self, lv, m, *a):
        try: self.lines.append((lv, m % a if a else str(m)))
        except Exception: self.lines.append((lv, str(m)))
    def info(self, m, *a): self._a("info", m, *a)
    def action(self, m, *a): self._a("action", m, *a)
    def warn(self, m, *a): self._a("warn", m, *a)
    def debug(self, m, *a): self._a("debug", m, *a)


class _FlowCtx:
    def __init__(self, img):
        self.log = _Log()
        self.clicks = []
        self._img = img
    def should_stop(self): return False
    def sleep(self, _s): pass
    def invalidate(self): pass
    def frame(self, force=False): return SimpleNamespace(image=self._img, offset=(0, 0))
    def grab_or_none(self): return SimpleNamespace(image=self._img, offset=(0, 0))
    def click(self, x, y, **_kw): self.clicks.append((int(x), int(y)))


# overworld_v1: 9 类，4+9=13 列；输入 640x640，1920x1080 图 scale=1/3、pad_y=140
_rows = []
for cls_id, conf, (ox, oy, ow, oh) in [
    (0, 0.90, (100, 100, 40, 20)),   # ore 中心 (120,110)
    (1, 0.95, (300, 200, 60, 40)),   # tree 中心 (330,220)
]:
    cx = (ox + ow / 2) / 3.0
    cy = (oy + oh / 2) / 3.0 + 140
    row = [0.0] * 13
    row[0], row[1], row[2], row[3] = cx, cy, ow / 3.0, oh / 3.0
    for i in range(9):
        row[4 + i] = conf if i == cls_id else 0.01
    _rows.append(row)
_yolo_out = np.array([_rows], dtype=np.float32)
_img_full = np.zeros((1080, 1920, 3), dtype=np.uint8)

ctx = _FlowCtx(_img_full)
flow = flow_from_dict({
    "name": "t_flow_yolo", "defaults": {"timeout": 0.2, "poll_interval": 0.01, "retry": 0},
    "steps": [{"id": "find_ore", "recognize": {"type": "yolo", "name": "ore",
                                               "model": "overworld_v1", "min_conf": 0.5},
               "action": {"type": "click"}}],
})
res = run_flow(ctx, flow, yolo_backend=FakeBackend([_yolo_out]))
check("flow yolo：按 name=ore 过滤（忽略更高分 tree）→ 点框中心 (120,110)",
      res.verb.value == "done" and len(ctx.clicks) == 1
      and abs(ctx.clicks[0][0] - 120) <= 2 and abs(ctx.clicks[0][1] - 110) <= 2,
      f"{res.verb} {res.message} clicks={ctx.clicks}")

ctx = _FlowCtx(_img_full)
flow_any = flow_from_dict({
    "name": "t_flow_yolo_any", "defaults": {"timeout": 0.2, "poll_interval": 0.01, "retry": 0},
    "steps": [{"id": "find_best", "recognize": {"type": "yolo", "model": "overworld_v1",
                                               "min_conf": 0.5},
               "action": {"type": "click"}}],
})
res = run_flow(ctx, flow_any, yolo_backend=FakeBackend([_yolo_out]))
check("flow yolo：name 为空取最高分 tree → 点 (330,220)",
      res.verb.value == "done" and len(ctx.clicks) == 1
      and abs(ctx.clicks[0][0] - 330) <= 2 and abs(ctx.clicks[0][1] - 220) <= 2,
      f"{res.verb} clicks={ctx.clicks}")

ctx = _FlowCtx(_img_full)
flow_region = flow_from_dict({
    "name": "t_flow_yolo_region", "defaults": {"timeout": 0.05, "poll_interval": 0.01, "retry": 0},
    "steps": [{"id": "find_ore", "recognize": {"type": "yolo", "name": "ore",
                                               "model": "overworld_v1",
                                               "region": [200, 150, 300, 200]},
               "action": {"type": "click"}}],
})
res = run_flow(ctx, flow_region, yolo_backend=FakeBackend([_yolo_out]))
check("flow yolo：region 外目标不算命中 → 不点击、defer",
      res.verb.value == "defer" and ctx.clicks == [], f"{res.verb} {res.message}")

print("-" * 56)
print("全部通过" if fails == 0 else f"{fails} 个失败")
sys.exit(0 if fails == 0 else 1)
