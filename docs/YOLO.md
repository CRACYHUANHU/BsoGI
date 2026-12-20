# 大世界 YOLO 检测准备

面向下一步「大世界自动跑图 / 采集 / 战斗」的最小检测层。行为参考 ok-ap 的思路（模型注册 + 推理封装 + 带标注整屏截图），实现自立，未移植其源码。

## 1. 本机可用推理环境（2026-12-18 检查 E:\sd-stack\venv310）

| 包 | 是否安装 | 说明 |
|---|---|---|
| onnxruntime | ✅ **1.23.2**（CPUExecutionProvider） | 默认推理后端 |
| opencv (cv2) | ✅（含 cv2.dnn） | 图像预处理 / 备用 DNN 后端 |
| numpy / PyYAML | ✅ | 张量 / 配置 |
| openvino | ❌ | 代码已留 `OpenVinoBackend`（装上即可选 `backend: openvino`） |
| ultralytics / onnx | ❌ | 不参与推理，仅训练/导出阶段需要（可在别的环境导出 ONNX） |
| torch | ✅（训练/导出可用，推理不依赖） | — |

当前缺 **模型权重**：注册表默认 `models/yolo/overworld_v1.onnx` 不存在；加载会明确报 `ModelNotFoundError`。

## 2. 识别层（`bso_gi/vision/yolo.py`）

- **模型注册表** `ModelRegistry`：读 `configs/yolo/models.yaml`（自动找 `configs/` / bundle 配置目录）：
  - `class_sets`：类别组 `class_names`（英文 id）+ `class_labels`（中文显示名）。
  - `models.<name>`：`path`（相对应用根或绝对）、`classes`（引用类别组）、`input_size: [宽,高]`、`conf_threshold`、`iou_threshold`、`backend`（auto/onnxruntime/openvino/cv_dnn）、`output_format`（auto/v8/v5/end2end）、`max_det`。
  - `default_model`；`registry.status()` 返回每个模型的权重是否存在、类别数、本机后端可用性。
- **推理封装** `YoloDetector.detect(frame_or_image, conf=?, iou=?)`：
  - 输入 `Frame`（用 `.image` 与 `.offset`，结果框换算回客户区）或 BGR ndarray。
  - 预处理：letterbox 等比缩放 + 灰边 114 + BGR→RGB + NCHW float32 /255。
  - 后处理：自动识别 Ultralytics YOLOv8 `4+C`、YOLOv5 `5+C`、端到端 `N×6`（x1y1x2y2,conf,cls）；兼容 `[1,N,C]` / `[1,C,N]` / 归一化或像素坐标；按类别做 NMS + 置信度阈值 + 坐标还原/裁剪。
  - 返回 `Detection(cls, cls_id, conf, box=(x,y,w,h), label)`；`to_dict()` 即 `{cls, cls_id, label, conf, box, center}`。
  - 也可注入 `backend`（实现 `infer(blob) -> [ndarray]`）做离线测试/假模型。
- 便捷入口：`bso_gi.vision.yolo.detect(frame, model="overworld_v1")`、`get_registry()`。

```python
from bso_gi.vision.yolo import get_registry
reg = get_registry()
det = reg.detector("overworld_v1")          # 需要 models/yolo/overworld_v1.onnx
for d in det.detect(frame):
    print(d.cls, d.label, d.conf, d.box, d.center)
```

## 3. 类别建议（`configs/yolo/models.yaml`）

`overworld` 组（9 类，后续按标注数据增删，改 YAML 即可）：

| id | 英文 | 中文 | 典型目标 |
|---|---|---|---|
| 0 | ore | 矿石 | 大世界矿点 / 可采集矿石 |
| 1 | tree | 树木 | 可砍伐树木 / 木材 |
| 2 | chest | 宝箱 | 世界宝箱 |
| 3 | egg | 奇波蛋 | 可拾取蛋 |
| 4 | shiny | 闪光奇波 | 闪光/稀有奇波 |
| 5 | enemy | 敌人 | 战斗目标 |
| 6 | mechanism | 机关 | 攀爬/解谜/操作机关 |
| 7 | teleport | 传送点 | 锚点/传送机关 |
| 8 | interact | 交互提示 | 交互气泡/可拾取物 |

以后要分「采集物 / 战斗 / 导航」多模型时，在 `models:` 下加多个条目（如 `overworld_items_v1`、`overworld_combat_v1`），共用或各自定义 `class_sets`。

## 4. 样本采集 / 预标注工具（`devtools/collect_yolo_samples.py`）

不启动游戏；只处理已有截图或当前已运行的窗口。

```powershell
# 从已有整屏截图/目录收集样本（生成空预标注列表，待标注）
python devtools/collect_yolo_samples.py --source logs/real --out logs/yolo_dataset

# 当前运行中的游戏窗口截 20 张（不会启动游戏；没窗口会报错）
python devtools/collect_yolo_samples.py --window --count 20 --interval 1.0 --out logs/yolo_dataset

# 有 ONNX 权重后自动预标注（模型输出框 → prelabels.jsonl + labels/*.txt）
python devtools/collect_yolo_samples.py --source logs/real --out logs/yolo_dataset --model overworld_v1
```

输出：
- `images/` 样本整屏图（原图，不裁剪 UID；截图只放本机 logs/ 不上传）
- `prelabels.jsonl` 每行 `{image,width,height,detections:[{cls,cls_id,label,conf,box,center}]}`（无模型时 detections 为空列表）
- `labels/*.txt` YOLO 标注格式 `class_id cx cy w h`（归一化；空文件=负样本；可用 `--no-labels-dir` 关闭）
- `dataset.yaml`（train/val=images，names 来自模型类别或默认 9 类）

标注流程建议：先采 300~1000 张不同时间段/天气/距离的大世界整屏 → 用标注工具（LabelImg / CVAT / Roboflow 等）按 `prelabels.jsonl` 的图片与类别补框 → 导出 YOLO 格式 → 训练 YOLOv8n/s（输入 640）→ 导出 ONNX → 放到 `models/yolo/overworld_v1.onnx` → 用 `registry.status()` 确认 `exists: true`。

## 5. 还缺什么

1. **模型权重**：`models/yolo/overworld_v1.onnx`（需要用户提供或由标注数据训练导出）。
2. **标注样本**：`logs/` 里现有截图没有大世界采集物/敌人/机关/传送点的 YOLO 标注；需要按上面的采样工具收集并人工标注。
3. **接入流程/GUI**：当前只提供识别层与采样预标注工具，尚未接进 flow 的 recognize 类型（例如 `yolo: {model, conf, region}`）或大世界任务；等权重与样本落地后再接，避免空转。
4. **打包**：`BsoGI.spec` 目前只复制 OCR 模型；正式启用 YOLO 时需把 `models/yolo/*.onnx` 加进打包资源（本次未改打包，未构建 exe）。

## 6. 测试

```powershell
python tests/test_yolo.py
```

覆盖：letterbox/预处理、YOLOv8/YOLOv5/end2end 解析、NMS、frame offset、Detector fake backend、注册表加载/缺权重报错/默认配置、采样工具（源图 → images/prelabels.jsonl/dataset.yaml）。
