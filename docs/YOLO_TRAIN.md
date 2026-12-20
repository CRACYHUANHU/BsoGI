# 大世界 YOLO：标注 → 训练 → 导出 ONNX → 启用

配套文档：`docs/YOLO.md`（检测层 `bso_gi/vision/yolo.py`、注册表 `configs/yolo/models.yaml`、采样工具 `devtools/collect_yolo_samples.py`）。

## 1. 当前数据集（已采样，待标注）

2026-12-18 用 `devtools/collect_yolo_samples.py` 从现有真实帧采样到 `logs/yolo_dataset/`：

| 项 | 数量 |
|---|---|
| 样本图 `images/` | **581 张**（logs/real 16 + logs/frames 148 + logs/screen_*.png 417） |
| `prelabels.jsonl` 记录 | 581 条 |
| 已预标注（有检测框） | **0**（尚未提供 `models/yolo/overworld_v1.onnx` 权重） |
| 待标注 | **581 张** |
| 体积 | 约 1098 MB（原图整屏，未裁剪 UID；仅本机 logs/，gitignore，不上传） |
| 标签目录 | 本次用 `--no-labels-dir` 未生成空标签，避免把未标注图当负样本 |

**缺口**：现有截图主要是菜单/家园/委托/活跃/订单等 UI 画面，不是大世界采集/战斗场景；对 `overworld` 9 类几乎都是待标注且大多无目标。需要用户/实机录屏补充大世界探索、采集、战斗整屏，才能训练出可用权重。

## 2. 类别表（必须与 `configs/yolo/models.yaml` 顺序一致）

`overworld_v1` 使用 `class_sets.overworld`：

| id | class_names | 中文 | 标注说明 |
|---|---|---|---|
| 0 | ore | 矿石 | 大世界可采集矿点/矿石 |
| 1 | tree | 树木 | 可砍伐树木/木材 |
| 2 | chest | 宝箱 | 世界宝箱 |
| 3 | egg | 奇波蛋 | 可拾取蛋 |
| 4 | shiny | 闪光奇波 | 闪光/稀有奇波 |
| 5 | enemy | 敌人 | 战斗目标 |
| 6 | mechanism | 机关 | 攀爬/解谜/可操作机关 |
| 7 | teleport | 传送点 | 锚点/传送机关 |
| 8 | interact | 交互提示 | 交互气泡/可拾取物 |

如需改类别：同时改 `class_sets.overworld.class_names` 与 `class_labels`（顺序即模型 class_id），并重新训练对应权重；不要只改一端。

## 3. 标注规范

1. **框紧贴目标**：矩形框包含目标可见主体，不留大量背景；目标中心点供点击使用，尽量让框中心落在目标主体上。
2. **类别只选表内 id**；不确定类别/看不清的不要乱标，宁可不标（记为负样本或忽略）。
3. **截断/遮挡**：被屏幕边缘截断但仍可识别时可标可见部分；完全遮挡/超出画面不标。小目标（远处矿石/蛋）只要有辨识特征就标，尽量补足不同距离。
4. **不标 UI 干扰**：鼠标、UID、血条、HUD、任务追踪、弹窗文字、玩家自己不要标（除非目标就是它）。
5. **负样本**：确实没有目标的整屏也保留（空 `.txt` 标签），帮助降低误检；但**未标注的图不要放空标签充数**。
6. **数据量建议**：每类 ≥ 300~500 个实例、至少 100 张出现图；总样本 1000~3000 张，训练集:验证集 ≈ 8:2；覆盖不同地图/天气/昼夜/角度。
7. **隐私**：整屏含 UID，只放本机 `logs/`（已 gitignore），**不要上传**到 GitHub/公开网盘；共享数据集/权重前先裁掉左下角 UID。
8. **格式**：Ultralytics YOLO txt：每行 `class_id cx cy w h`（归一化到 0~1，相对整屏宽高，`cx/cy` 为框中心）；图片与同名 `.txt` 放 `images/`、`labels/`（或按 Ultralytics 目录约定 `images/train` 等）。

推荐标注工具：LabelImg / Label Studio / CVAT / Roboflow 均可，导出 YOLO 格式。`prelabels.jsonl` 可用来查看图片路径、尺寸与已有预标注框（无权重时 detections 为空）。

## 4. 训练环境与训练

**运行时 venv 不装 ultralytics**（`E:\sd-stack\venv310` 只有 onnxruntime CPU 用于推理）。训练建议单独建环境（需 NVIDIA GPU 更佳；纯 CPU 也可小模型慢训）：

```powershell
# 训练环境（示例，独立 venv 或 conda）
pip install ultralytics
```

把 `logs/yolo_dataset` 整理成标准目录（例如）：

```
logs/yolo_dataset/
  images/train/*.png   images/val/*.png
  labels/train/*.txt   labels/val/*.txt
  dataset.yaml
```

`dataset.yaml` 示例（class 顺序必须与 `configs/yolo/models.yaml` 一致）：

```yaml
path: F:/GAMES/BsoGI/logs/yolo_dataset
train: images/train
val: images/val
names:
  0: ore
  1: tree
  2: chest
  3: egg
  4: shiny
  5: enemy
  6: mechanism
  7: teleport
  8: interact
```

训练（YOLOv8n/s 或 YOLO11n/s 均可，输入 640）：

```powershell
yolo detect train model=yolov8s.pt data=logs/yolo_dataset/dataset.yaml imgsz=640 epochs=100 batch=16 patience=30
# 或 YOLO11: yolo detect train model=yolo11s.pt data=... imgsz=640 epochs=100
```

导出 ONNX（opset 12、640、simplify；输出与 `output_format: auto` 兼容的 4+C 格式）：

```powershell
yolo export model=runs/detect/train/weights/best.pt format=onnx imgsz=640 opset=12 simplify=True dynamic=False
```

## 5. 放置与启用

1. 把导出的 ONNX 复制为：`F:\GAMES\BsoGI\models\yolo\overworld_v1.onnx`
2. 检查注册表（应显示 `exists: true`、classes 9、onnxruntime True）：

```powershell
python -c "from bso_gi.vision.yolo import ModelRegistry; print(ModelRegistry(root='.').status())"
```

3. 先离线验证模型能出框（用 `yolo_dataset/images` 任意一张，或 `logs/real`）：
```powershell
python devtools/collect_yolo_samples.py --source logs/real --out logs/yolo_prelabel_check --model overworld_v1 --no-labels-dir
```
看 `prelabels.jsonl` 是否有合理框；也可用真实大世界帧人工核对框位置。
4. 在 flow YAML 里使用 `type: yolo`（`name` 为类别名可用逗号/列表多选；`min_conf` 默认模型阈值；`region` 可选，客户区 1920×1080）：

```yaml
- id: pickup_ore
  recognize:
    type: yolo
    model: overworld_v1
    name: ore
    min_conf: 0.45
    # region: [0, 0, 1920, 1080]
  action:
    type: click
```
命中时返回最高分框中心（`Hit.center`）作为点击目标，与 `template` 同级；失败按 flow 的等待/重试/AI 兜底处理。

5. 验证单测：
```powershell
python tests/test_yolo.py
```
（覆盖 flow `type: yolo` 识别、name 过滤、region 过滤、fake backend 离线推理闭环。）

## 6. 还缺什么

- `models/yolo/overworld_v1.onnx` 权重（需训练导出，当前不存在）。
- 足量大世界真实帧与人工标注（当前 581 张待标注，且多为 UI 画面，大世界目标不足）。
- 正式训练前的数据划分/清洗（train/val、去除重复帧、补负样本）。
- 若以后打包分发：需把 `models/yolo/*.onnx` 加入 `BsoGI.spec` 资源（当前未改打包）。
