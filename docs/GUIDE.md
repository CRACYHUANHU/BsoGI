# BsoGI 使用手册（速查）

> 详细的原理和设计取舍在 `NOTES.md`，这里只讲"怎么做"。

## 0. 一句话状态

框架已完成并自测通过（17/17）。**现在缺两样东西**：
1. 模板图（36 项，一张都还没采）
2. 实机确认输入后端能不能送到游戏里

---

## 1. 常用命令

| 想干什么 | 命令 |
|---|---|
| 打开界面 | 双击桌面「BsoGI 助手」或 `start.bat` |
| **一键全检** | `start.bat all-checks` |
| 环境体检 | `start.bat doctor` |
| 能力矩阵 | `start.bat capabilities` |
| 性能基准 | `start.bat bench` |
| 标定窗口 | `start.bat calibrate` |
| 全链路试跑（用记事本） | `start.bat dry-run` |
| 黑盒彩排（假游戏窗口） | `start.bat rehearse` |
| 离线自测 | `start.bat selftest` |
| 验证输入（要看着游戏） | `start.bat probe-input` |
| OCR 实测 | `start.bat ocr --src 图.png` |
| 抓底图 | `start.bat collect --set main_hud` |
| 量坐标 | `python tools\capture_set.py --measure templates\_raw\main_hud_0.png` |
| 找候选模板 | `python tools\suggest.py --src templates\_raw\main_hud_0.png` |
| 裁模板 | `python tools\tpl.py crop --src <图> --box x,y,w,h --name <键>` |
| 看采集进度 | `python tools\tpl.py list` |
| 看哪些任务能跑 | `python tools\readiness.py` |
| 核对配置 | `python tools\check_config.py` |
| 看运行记录 | `start.bat session` |
| 建桌面快捷方式 | `python tools\make_shortcut.py` |
| 跑单个任务 | `start.bat run --task self_check --once` |
| 正式托管 | `start.bat run` |

---

## 2. 采集模板的完整流程

### 2.1 抓底图

游戏切到目标界面（比如大世界），然后：

```bat
python tools\capture_set.py --set main_hud --count 3
```

底图存到 `templates\_raw\main_hud_0.png` / `_1.png` / `_2.png`。

### 2.2 量坐标

```bat
python tools\capture_set.py --measure templates\_raw\main_hud_0.png
```

弹出窗口，图上有 100px 网格。**按住左键拖一个框**，松手后终端会打出：

```
框: x=40 y=40 w=120 h=120
  box: [40, 40, 120, 120]
```

按 `q` 退出。

### 2.3 裁成模板

```bat
python tools\tpl.py crop --src templates\_raw\main_hud_0.png --box 40,40,120,120 --name hud_minimap
```

`--name` 必须是 `templates\anchors.yaml` 里已有的键（36 项任选），
裁完会**自动**把那一项改成 `have: true`。

### 2.4 批量裁（一次多个）

```bat
python tools\capture_set.py --batch 你的清单.yaml
```

清单格式见 `tools\crops.example.yaml`。

### 2.5 目标：让 main_hud 蓝图活起来

先采这 3 个，`menu_roundtrip` 任务就能跑：

| 键 | 是什么 | 建议框 |
|---|---|---|
| `hud_minimap` | 左上角小地图外框 | 约 120x120 |
| `hud_skillbar` | 底部技能栏（取一块特征） | 约 300x120 |
| `menu_panel_bg` | ESC 菜单的面板标题栏 | 约 300x80 |

> 框不要取太大：模板越大越慢，也越容易因为背景变化匹配不上。
> **取单个按钮/图标最好**，取一排图标就取其中最有辨识度的那一个。

---

## 3. 三份配置文件

### `configs\app.yaml` —— 全局

```yaml
capture:
  backend: auto        # auto / wgc / dxgi / bitblt / printwindow / mss
input:
  backend: auto        # postmessage / sendinput / gamepad / auto
  focus_on_demand: true
behavior:
  jitter: 3            # 点击抖动
  thinking_delay_min: 0.3
  long_pause_every: 40
```

改完重启生效。抓图方式也可以不改文件：打开界面「截图器设置 → 截屏模式」下拉选 WGC / DXGI / BitBlt / PrintWindow / 自动（写回 `capture.backend`）；`auto` 按 WGC → DXGI → mss → PrintWindow → BitBlt 从好到差排，前一个不可用或失败会自动降级到下一个。

### `configs\tasks\<名字>.yaml` —— 单任务

```yaml
enabled: true
interval: 14400       # 秒
entry: menu_btn_mail  # 入口模板名
buttons: [mail_claim_all, mail_confirm]
```

**所有入口和按钮都写模板名**，不写坐标。这样界面改版只要重采模板，不用改代码。

### `templates\anchors.yaml` —— 模板登记

36 项，每项：

```yaml
hud_minimap:
  have: false         # ← 采集后变 true
  desc: 左上角小地图外框
  scales: [0.9, 1.0, 1.1]   # 可选：多倍率
  threshold: 0.85
```

`have: false` 的项不参与识别（不会因为文件缺失报错）。

---

## 4. 任务怎么排期

每个任务返回四种结果之一：

| 结果 | 含义 | 下次什么时候跑 |
|---|---|---|
| `done` | 跑完了 | 按 `interval` |
| `defer` | 条件不够（体力不足/次数用完/模板没采） | 按返回的秒数 |
| `retry` | 出错 | 默认 600 秒后 |
| `skip` | 今天不跑了 | 24 小时后 |

**关键**：一个任务失败不影响别的任务。调度器会截图存档再继续下一个。

---

## 5. 出问题怎么查

### 抓图黑屏

```bat
start.bat doctor
```

看抓图那一段。`bitblt FAIL 全黑帧` 是独显下的正常现象（已验证），
`auto` 会自动换后端。如果**所有**后端都 FAIL，把游戏改成窗口化。

### 点了没反应

```bat
start.bat probe-input
```

会逐个后端点击，你看着游戏画面回答 y/n。选中的会写进 `app.yaml`。

### 认不出东西

```bat
python tools\check_config.py
```

看是不是模板没采、或者蓝图引用了不存在的锚点。

### 任务一直 defer

```bat
python tools\readiness.py
```

会列出每个任务缺哪几个模板。补上就能跑。

---

## 6. 目录速查

```
configs\app.yaml           全局配置
configs\tasks\*.yaml       任务配置
configs\devices.json       后端探测缓存
templates\anchors.yaml     模板登记（36 项）
templates\blueprints.yaml  界面蓝图（6 个）
templates\*.png            模板图
templates\_raw\            采集的底图
logs\BsoGI-YYYYMMDD.log  运行日志
logs\frames\               截图（含出错截图）
logs\selftest.json         自检结果
logs\doctor.json           体检报告
logs\calibrate.json        标定报告
```
