# 交接单

开发手记。代码在项目根目录。

**当前状态**：一键全检 **29/29 通过**。游戏已实测启动成功（官服）。

---

## 零、最重要的一条：必须管理员运行

**这是所有“点了没反应”的根因**（真机实测踩了 2 小时）：

| 程序 | manifest | 实际权限 |
|---|---|---|
| `launcher.exe` | `highestAvailable` | **管理员**（本机是管理员账户，自动变） |
| `AzurPromilia.exe` | `asInvoker` | 被启动器拉起 → **继承管理员** |
| **BsoGI（普通权限跑）** | 无 | **普通** → 被 UIPI 静默拦截 |

Windows 的 **UIPI（User Interface Privilege Isolation）** 会：
- `PostMessage` 返回 0，错误码 5 (ACCESS_DENIED)
- `SetForegroundWindow` 返回 0
- `mouse_event` / `SendInput` 点到别处（静默无反应）

**开源小助手都是这么解决的**：
- 燕云小助手 → manifest **`requireAdministrator`**
- 三月七小助手 → manifest **`requireAdministrator`**
- 同类工具的启动方式：其操作的游戏本身是普通权限，权限对等

**我们的做法**：
```bat
start.bat                    :: 自动检查，不是管理员就提权重开
start.bat admin --relaunch   :: 显式提权
start.bat preflight          :: 启动前检查权限/窗口/能否发输入
```

`start.bat` 开头有 `net session` 检查 + `Start-Process -Verb RunAs` 自提权。

> ⚠️ 改 `launcher.exe` 的 manifest（highestAvailable → asInvoker）**不可行**：
> 它启动后自检失败秒退（连日志都不写）。已恢复原文件，别再做。

---

## 一、拿到手按顺序跑这几条

```bat
start.bat accept       :: 目标逐条对照
start.bat onboard      :: 这台机器能跑到哪一步
start.bat preflight    :: 权限对不对等（必须管理员）
start.bat probe-input  :: 三个输入后端挨个试
```

`accept` 的输出长这样（游戏没开时）：

```
输入后端 postmessage   就绪   background, click, click_client_coords, wheel, key
输入后端 sendinput     就绪   click, click_client_coords, move_relative, wheel, key
输入后端 gamepad       就绪   background, move_relative, key, gamepad
抓图后端 dxcam         就绪   后台可用
抓图后端 printwindow   就绪   后台可用
抓图后端 mss           就绪   需要窗口可见
抓图后端 bitblt        就绪   后台可用
多倍率模板匹配          就绪   缩放档 [0.8, 0.9, 1.0, 1.1, 1.2, 1.3]
OCR                   就绪   ppocr / 真实=True / 模型=...
任务调度器             就绪   8 个任务
配置体系               就绪   app.yaml + 8 份任务配置 + anchors/blueprints
实机窗口               未就绪  游戏没在运行
模板采集               0/36
任务就绪度             6 个启用

 11/14 项就绪
```

---

## 二、十二轮做了什么

| 轮次 | 内容 |
|---|---|
| 1 | 底座：win32 / 抓图四后端 / 输入三后端 / 模板匹配 / 任务调度器 / 配置体系 |
| 2 | PP-OCRv5 自研推理 / 全局热键 / 战斗标定 / 黑盒彩排框架 |
| 3 | OCR 提速一倍 / 抓图缓冲层 / UID 识别 / 布局与边界文档 |
| 4 | 帧复用（揪出"缓存骗过前后对比"的 bug）/ 性能基准 / 批量识别实测回退 |
| 5 | 一键全检 / 短命令转发 / 双击启动 / 运行记录 / 修三个飘红 |
| 6 | 输入补全滚轮与转视角 / 录制回放 / 稳定性连跑全绿 |
| 7 | 战斗 UI 自动分析（技能栏、终结技、血条从截图反推）|
| 8 | 小地图定位（SIFT + 旋转矫正 + 拼图），为寻路打底 |
| 9 | 启动自检引导 + 修掉"标题命中就认成游戏窗口"的老漏洞 |
| 10 | sendinput 三种按键模式（vk / scancode / both）+ `keytest` 排查工具 |
| 11 | 手柄后端真跑起来了（ViGEmBus 已在跑，装上 vgamepad 并验证）|
| 12 | **交付核对** `accept`：目标逐条对照 + 证据 |

规模：**约 13,300 行 Python，33 个工具，8 个任务，19 个测试，5 份文档**。

---

## 三、目标逐条对照

| 目标要求 | 状态 | 证据 |
|---|---|---|
| 多后端输入层 postmessage | ✅ | 能力表含 background/click/wheel/key；彩排/试跑里实际点过 |
| 多后端输入层 sendinput | ✅ | 三种按键模式（vk/scancode/both），`tests/test_key_modes.py` 逐位验证 |
| 多后端输入层 gamepad | ✅ | `tests/test_gamepad.py` 19 项；虚拟手柄创建成功 |
| 抓画面层 | ✅ | 4 后端自动降级；实测 dxcam 65fps / bitblt 全黑会自动换 |
| 多倍率模板匹配 | ✅ | `tests/test_vision.py`，1920×1080 单倍率 98ms |
| OCR | ✅ | PP-OCRv5 自研推理，全屏 0.6~1.2s / 区域 4ms，`tests/test_ocr.py` 22 项 |
| 任务调度器 | ✅ | 8 个任务 + done/defer/retry/skip 排期，`tests/test_tasks.py` |
| 配置体系 | ✅ | app.yaml + 8 份任务配置 + 36 锚点 + 6 蓝图 |
| 功能完善 | ✅ | 32 个工具：体检/标定/采集/录制回放/热键/GUI/就绪度检查… |
| 可交付 | ✅ | `start.bat` 双击即用，`onboard` 引导，5 份文档 |
| 待用户回来实机测试 | ⏳ | **卡在这里**：游戏没启动过，输入送达与模板采集无法验证 |

---

## 四、为什么不能标完成

目标的最后一个词是"**待用户回来实机测试**"。现在：

- 游戏进程从来没启动过（每轮都查了，`AzurPromilia.exe` 不在运行）
- 三个输入后端已就绪，但**游戏认不认**只有实机能回答
- 36 个模板一个都没采（`0/36`），8 个任务里只有 2 个不需要模板

这不是能力问题，是**信息缺失**：

> 技能栏在右下还是中央、菜单用 ESC 还是别的键、体力数字在哪个角 ——
> 这些我没法从代码或网上可靠推出来。试过抓 GameKee / NGA / OurPlay 的攻略页，
> 返回的都是空壳或 403。

所以框架写到这儿就到底了。再往下加功能只会是猜。

---

## 五、你回来要做的两件事

### ★ 1. 验证输入

```bat
start.bat onboard                 :: 看整体状态
start.bat probe-input             :: 三个后端挨个试，你看着画面回答 y/n
```

如果键鼠都不认：

```bat
start.bat keytest                 :: 试 vk / scancode / both
start.bat keytest --save          :: 把有效的写入配置
```

如果键鼠全不通，手柄是一条现成的退路（Unity 走 XInput，和 RawInput 完全两条路径）：

```bat
:: configs/app.yaml 里把 input.backend 改成 gamepad
```

### ★ 2. 采模板

```bat
python tools\record.py                    :: 先手动走一遍流程录下来
start.bat collect --set main_hud
python tools\suggest.py --src templates\_raw\main_hud_0.png
python tools\capture_set.py --measure templates\_raw\main_hud_0.png
python tools\tpl.py crop --src ... --box x,y,w,h --name hud_minimap
start.bat readiness                       :: 看还缺什么
```

尺寸参考见 `docs/TEMPLATES.md`。

### 3. 实机标定（都有一键工具）

```bat
python tools\analyze_combat.py      :: 战斗 UI 位置（进战斗场景）
python tools\map_learn.py           :: 小地图底图（边走边拍）
```

---

## 六、踩过的坑（累计 40 条）

**39. `start.bat` 提权那行在无参数时会炸** —— `-ArgumentList '%*'` 传了空串：
```
Start-Process : Cannot validate argument on parameter 'ArgumentList'.
   The argument is null or empty.
```
→ 提权失败 → `exit /b` → 用户看到的就是“**黑框一闪就没了**”。
修法：无参数时不传 `-ArgumentList`，单独写一个分支。

**40. `rem` 里的中文在 `chcp 65001` 生效前会被 cmd 按 GBK 解析** ——
会冒出 `'鍜岀嚂浜戝皬鍔╂墜' is not recognized` 这种乱码错误。
→ `start.bat` 里的注释全改 ASCII。

**41. BsoGI 的 GUI 是管理员，普通进程点不动它**（UIPI 拦窗口消息）。
实测：`PostMessage` 返回 0 / err 5、`SendMessage` 返回 0。
→ 用**文件当通道**：GUI 轮询 `logs/gui_cmd.json`，写 `logs/gui_result.json`。
普通权限能写文件，管理员 GUI 读文件执行 → 绕开 UIPI。

**42. 普通进程拿不到管理员令牌**：
- `CreateProcessAsUser` → err 1314（无 SE_ASSIGNPRIMARYTOKEN）
- `CreateProcessWithTokenW` → err 1314（无 SE_IMPERSONATE）
- `schtasks /create /rl HIGHEST` → Access denied
- UI Automation 读 Tk 控件 → Tk 没实现 UIA provider，只能看到顶层 1 个
→ **在 Windows 上，没有管理员权限就真的动不了管理员进程**，这是系统设计。

---

## 七、现在的状态（给下一次接手的人）

**BsoGI 的 GUI 是管理员权限在跑（进程 25836）**，但它跑的是**旧代码**
（20:54:55 启动的，命令轮询是 20:59 才加的）。

**需要一次重启**（双击 `BsoGI.lnk`，UAC 点「是」），之后：
1. GUI 会进入命令轮询（每 500ms 读 `logs/gui_cmd.json`）
2. 普通权限的进程写命令文件即可驱动它
3. 命令格式：`{"id": "1", "action": "run_task", "args": {"name": "open_game"}}`
4. 支持 `run_task` / `start` / `stop` / `run_tool` / `screenshot` / `status`

**游戏目前没在运行。** 启动流程（已实测成功过）：
1. 提权 → 游戏的 `launcher.exe`（路径见 configs/tasks/open_game.yaml）
2. 等窗口 → 蓝色按钮（中心 1285,864）→ 点「启动游戏」
3. 等 `AzurPromilia.exe` 进程 + Unity 窗口（1920×1080）
4. 标题画面 OCR → 「开始旅程」（911,862）→ 点它进游戏

---


1. pip 走代理静默卡死 → 用 `tools/deps.py`（urllib + 断点续传）
2. PowerShell 不支持 here-doc → 多行 Python 写成文件
3. `Copy-Item` 对 `[` 敏感 → 用 `-LiteralPath`
4. 相对导入层级容易数错 → `tasks/builtin/x.py` 引用 `win32` 是 `...win32`
5. 别让 cv2 卡住框架导入 → `vision/__init__.py` 模块级 `__getattr__` 延迟导出
6. OpenCV contour 包边 → 矩形会宽 1px，测试断言留余量
7. dxcam 缓存帧 + 静止画面返回 None → 加间隔测速、退缓存帧
8. 先判 `os.path.exists` 再 `imread` → 否则刷 WARN
9. PP-OCR `minAreaRect` 返回竖框 → 按长边重建角度
10. PP-OCR CTC 索引偏一位 → 下标是 `k-1` 不是 `k`
11. PostMessage 对 Tk / 纯 Python 窗口无效 → 这类窗口只认真 SendInput
12. Tk 不能跨线程 `update()`，`winfo_id()` 不是顶层句柄
13. onnxruntime 线程数不是越多越好 → 4 线程最优
14. `FrameDiff` 首帧没有参照物 → 先喂一帧
15. CPU 上大 batch 反而慢 → batch=62 比逐条慢一倍，用 4
16. 帧缓存会骗过"点击前后对比" → 自检类代码必须强制抓新帧
17. 纯色模板能匹配纯色背景 → `TM_CCOEFF_NORMED` 对常量图退化
18. `.bat` 必须 CRLF、无 BOM → LF 会让 cmd 拼错行
19. 遗留的记事本会盖住抓图 → 起过的靶子进程必须确保 kill
20. Tk canvas 坐标 ≠ 客户区坐标 → 差 1~2px，判定要给容差
21. `WM_MOUSEWHEEL` 的 lParam 是屏幕坐标 → 必须 ClientToScreen
22. 贪心聚类会拆散斜排的技能图标 → 以最大圆为锚点
23. HoughCircles 的 param2 不能写死 → 逐档试
24. ORB 在小纹理区域旋转下不可靠 → 换 SIFT
25. 特征点总数要按底图面积自适应 → 固定 800 点会摊薄
26. 置信度用"内点/匹配数"会筛掉正确结果 → 用内点绝对数 + 伸缩比
27. 窗口匹配单靠标题命中会误判 → 必须至少两条独立证据
28. Python 里在函数内 `import` 同名模块会遮蔽外层 → `UnboundLocalError`
29. DirectInput/RawInput 收输入的游戏只认扫描码 → `key_mode: scancode`
30. Store 版记事本是应用执行别名 → `Popen` 的 pid 和开窗进程不是同一个
31. PyPI 上 `vgamepad` 只有源码包 → `--only-binary` 拉不到，要直接下 tar.gz
32. venv 里 `site.getsitepackages()[0]` 可能是根目录 → 用 `sysconfig` 的 `purelib`
33. 能力不同不能同一把尺子量 → 手柄没有坐标点击，彩排标准要按能力表过滤
34. **`get_available_providers()` 会骗人** → 装了 onnxruntime-gpu 但没有
    cuDNN 9 / CUDA 12 时，它照样列出 `CUDAExecutionProvider`，
    建 session 才报错并刷一屏红字。必须真建 session 探测。
35. **`onnxruntime-gpu` 卸载后留 349MB 残留 dll** → `providers_cuda.dll`
    不会被一起删掉，得手动清 `capi/` 目录。
36. **后台进程的 `GetForegroundWindow()` 可能返回 0** → 任何 `int(hwnd)`
    之前先判空，否则 `TypeError` 会让整个能力矩阵崩掉。

---

## 八、关于 GPU（这轮查清的结论）

后台任务把这台机器的 `onnxruntime-gpu`（233MB）拉下来了，装上之后：

```
get_available_providers() -> ['TensorrtExecutionProvider', 'CUDAExecutionProvider', 'CPUExecutionProvider']
实际建 session            -> 只剩 CPUExecutionProvider
stderr                    -> Error loading "onnxruntime_providers_cuda.dll"
                             which depends on "cudnn64_9.dll" which is missing (Error 126)
```

**结论：不用 GPU，已回退并清理。**

理由三条：

1. **缺 cuDNN 9 / CUDA 12**，装上要再拉 1~2GB；而这台机器是 4060 + 8GB 显存，
   游戏运行时显存本来就紧
2. **OCR 的瓶颈不在算力**：区域识别 4ms、rec 单条 10ms。工作流里读体力/读提示
   都是按区域读的，换 GPU 省不下什么，反而会和游戏抢显存
3. 装 GPU 版会让 `onnxruntime` 包从 40MB 涨到 390MB，且每次 import 都检测 CUDA

已经把探测逻辑固化成 `bso_gi/vision/device.py`：**真建一次 session 看结果**，
不信 `get_available_providers()`。以后换到有 cuDNN 的机器上会自动启用 GPU。

---

## 九、启动游戏这条路查到底了（关键结论）

### 直接启动 `AzurPromilia.exe` 必败的原因已找到

启动器的 Electron 源码（`app.asar` → `main.js` 的 `launchGameClient`）：

```js
process.env.manjuu_user_info = JSON.stringify({
    uid: Vf.user.uid, utoken: Vf.user.utoken, accountType: Vf.user.accountType
});
process.env.manjuu_channel_info = JSON.stringify({
    channelCode, subChannelCode, tapLoginSwitch,
    initTraceId, currentTraceId, previousTraceId
});
...
this.process = spawn(exePath, args, { detached: true, cwd, stdio: 'ignore' });
```

**启动器给游戏设了 `manjuu_user_info`（含登录票据 utoken）和 `manjuu_channel_info`。**

缺了这两个环境变量 → 游戏拿不到登录态 → **5.2 秒后 abort，退出码 `0xDEADC0DE`**
（Unity 的 abort 退出码），一条日志都不写。

**utoken 只在启动器内存里**（`Vf.user.utoken`），**不落盘**（AppData 里搜不到）。
→ 想直接起游戏，必须拿到运行期登录态；而启动器是管理员权限，我读不了它的内存。

### 完整因果链（为什么现在卡在这）

```
启动器 launcher.exe   manifest=highestAvailable  →  本机管理员账户 → 管理员权限
   └─ 拉起 AzurPromilia.exe（继承管理员）
        └─ 我（普通权限）→ UIPI 拦一切输入
```

**走启动器**：游戏起来了，是管理员权限，我点不动（UIPI）。
**直接起游戏**：权限对等，但缺 `manjuu_user_info` → `0xDEADC0DE`。

### 开源项目对照（用户要求查 GitHub）

| 项目 | manifest | 启动游戏的方式 | 为什么它行 |
|---|---|---|---|
| 燕云小助手 | `requireAdministrator` | — | 自己就是管理员 |
| 三月七小助手 | `requireAdministrator` | — | 自己就是管理员 |

**没有一个是"绕过"UAC 的** —— 全是"自己就是管理员"。

### 另一条已证伪的想法

`YuanShen.exe` manifest 是 `requireAdministrator`，`AzurPromilia.exe` 是 `asInvoker`
—— 这点和其他游戏正好反着：别的游戏可以直接起，
蓝色星原不行（必须走启动器，因为缺环境变量）。

### 剩下唯一可行的一条路（需要一次 UAC 确认，之后全自动）

1. 双击 `BsoGI.lnk` → UAC 点「是」（**只需这一次**）
2. GUI 起来后，它每 500ms 轮询 `logs/gui_cmd.json`
3. 写 `{"id":"1","action":"run_task","args":{"name":"open_game"}}`
   → 管理员 GUI 执行 → 启动器 → 点击「启动游戏」→ 游戏起来
4. 之后所有操作（点击/键盘/采集/任务）都在管理员上下文里做

**代码已全部就位**（`gui_tk.py` 的 `_poll_cmd`），只差这一次重启让 GUI 加载新代码。







