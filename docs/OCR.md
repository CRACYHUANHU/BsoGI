# OCR 使用与调优

> 目标：不靠模板也能"看懂"界面上的字。体力、次数、活动名、提示语都能读。

## 一、现在用的是哪套

三层，自动挑：

| 顺序 | 引擎 | 条件 | 速度 | 能读什么 |
|---|---|---|---|---|
| 1 | `onnxocr` 包 | 装了 `onnxocr` | 中 | 任意文字 |
| 2 | **`ppocr`（自研）** | 装了 `onnxruntime` + 有模型 | **小区域 ~40ms，全屏 ~1.2s** | 任意中英文数字 |
| 3 | `digits` | 永远可用 | <5ms | 只认规整数字 |

本机现在用的是 **`ppocr`**，模型来自
`E:\YanYunHelper\_internal\onnxocr\models\ppocrv5`（PP-OCRv5，18383 个字符）。

想换模型位置就设环境变量：

```bat
set AP_LITE_OCR_MODEL=D:\somewhere\ppocrv5
```

目录结构要求：

```
ppocrv5\
├── det\det.onnx        检测
├── rec\rec.onnx        识别
├── cls\cls.onnx        方向分类（可选）
└── ppocrv5_dict.txt    字符表
```

## 二、为什么不是直接调 `onnxocr` 包

那个包不同版本 API 差别大，还拖一堆依赖（`opf`、`shapely` 等）。
我们要的东西很固定，所以 `bso_gi/vision/ppocr.py` 自己写了三百行：
det 出概率图 → 轮廓 → 最小外接矩形 → 透视变换 → CTC 解码。
结果可控，也方便调（比如关掉方向分类提速）。

## 三、两个必须知道的坑（都踩过了）

### 坑 1：`minAreaRect` 给的框是竖的

横排文字 `minAreaRect` 返回 `(w,h,angle)` 里 `w<h`、`angle=90`，
直接 `boxPoints` 会得到**竖起来的框**，裁出来全是横线。
必须按"长边=宽度"重建角度：

```python
if rw < rh:
    rw, rh, angle = rh, rw, angle - 90
while angle <= -45: angle += 90
while angle > 45: angle -= 90
```

### 坑 2：CTC 索引要减 1

PP-OCRv5 的 rec 输出类别是 `len(dict)+2`：
`0` 是 blank，`1..N` 对应字符表第 `0..N-1` 项，`N+1` 是空格。
所以解码时下标是 `k-1`，**不能直接用 `k`**。搞错了整串中文会偏一位变问号。

## 四、速度：全屏 1.2s 太慢怎么办

det 是整图跑的，全屏必然慢。三种做法：

1. **只 OCR 关心的区域**（最有效）
   ```python
   ctx.ocr_regions("stamina", (60, 40, 160, 40))   # 登记一次
   snap = ctx.read_region("stamina")               # 之后随时读
   ```

2. **用 `RegionOcr` 的缓存**（同一帧不重复识别，默认 0.5s 内有效）

3. **关掉方向分类**（默认已关）：游戏里文字基本都是正的，省一次推理

实测：

| 范围 | 耗时 |
|---|---|
| 1600×1027 全屏 | ~1200 ms |
| 820×120 区域 | ~39 ms |
| 缓存命中 | <1 ms |

## 五、怎么用

### 命令行先看看能不能认出来

```bat
:: 抓当前游戏画面
start.bat ocr

:: 或者对着已有截图
python -m bso_gi ocr --src templates\_raw\main_hud_0.png --min-conf 0.5
```

输出会列出每一块文字的位置、尺寸、置信度、内容。
**如果游戏界面上的中文能认出来，就可以用 OCR 替代一部分模板。**

### 在任务里用

```python
# 读数字
stamina = ctx.read_number((60, 40, 160, 40), default=-1)

# 找关键字
hit = ctx.has_text((600, 300, 500, 80), ["体力不足", "已用完"])

# 区域 OCR（带缓存，高频读用它）
ctx.ocr_regions("tip", (600, 300, 500, 80), keywords=("体力不足",))
snap = ctx.read_region("tip")
if snap and not snap.empty:
    print(snap.text, snap.confidence)
```

### 日常委托里的用法

`configs/tasks/daily_commission.yaml` 里已经接好了：

```yaml
ocr:
  enabled: true
  stamina_region: [60, 40, 160, 40]   # 量出来再填
  min_stamina: 20
  tip_region: [600, 400, 400, 80]
```

判断顺序：**模板（energy_insufficient）→ 体力数字 → 提示文本**，
三重保险，任何一路命中就停。

## 六、什么时候 OCR 不如模板

- **图标、按钮**：没有文字，模板唯一选择
- **极小字号**（<12px）：OCR 容易糊，模板更稳
- **艺术字 / 强描边**：OCR 置信度低，模板更好
- **高频判断**（每 100ms 一次）：OCR 再快也吃不消，用模板或颜色

一句话：**文字类用 OCR，图标类用模板，状态类用颜色。** 三者互补。
