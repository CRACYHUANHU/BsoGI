# BetterGI「后台输入」行为调研

> 日期：2026-12-16｜对象：`babalae/better-genshin-impact`（公开源码/设计文档/FAQ/开发者文档；默认分支 `refactor/20260930`，最后 push 2026-12-12，下称「当前分支」）
> 范围：只记录**行为与原理**（截屏→识别→点击链路、PostMessage 后台输入怎么构造消息、是否抢焦点、已知限制），不摘录/不移植源码。文件路径按当前分支给出，行号会变。
> 相关的框架级对比见 [GAP_VS_BETTERGI.md](GAP_VS_BETTERGI.md)；本文只讲这条链路。

---

## 0. 先给结论

- **BetterGI 的「后台输入」= Win32 `PostMessage` 直接投递到游戏窗口消息队列**，不是 `SendMessage`、不是 `SendInput`、不是驱动/虚拟 HID。Win32 键鼠后端同时持有两条通道：**Foreground = SendInput（真实键鼠，需要前台）**，**Background = PostMessage**；由业务/触发器按场景选。
- **默认抓图是 BitBlt（窗口 DC）**，可切 DwmGetDxSharedSurface / WindowsGraphicsCapture（含 HDR 版）/ WGC V2；**没有 DXGI DesktopDuplication，也没有 PrintWindow**。抓的是**游戏窗口客户区**，不是整屏桌面。最小化时调度器**直接不抓帧**；失焦（被遮挡）时只要存在可后台触发器（或画中画）就仍会抓，但**只跑后台触发器**。
- **后台输入只有少数功能在用**：自动剧情（`AutoSkip`）的「后台模式」——默认**关闭**，开启后只在游戏失去前台时启用、且「只用交互键进行剧情」；以及自动开门（`GameLoading`，可后台）。自动拾取/自动吃药/快速传送/独立任务等都走前台 SendInput；任务开始时会等主界面并恢复焦点。
- **「后台」并不等于完全不动鼠标**：纯 Background 通道（键盘、左右键点击）不移动真实光标、不调用 `SetForegroundWindow`/`SetCursorPos`；只有「消息级激活」——每次操作前，若游戏不在前台就补发 `WM_ACTIVATE`。但自动剧情后台模式里某些**基于图像的点击**（邀约选项、跳过按钮、底部三角、关闭角色弹窗）调用 `Region.BackgroundClick()`：**先把真实鼠标移到目标，后台通道点击，再移回原位**（短暂借光标）。
- **最小化不支持**：`TaskTriggerDispatcher` 在 `window.IsMinimized` 时直接返回；Win32 运行环境绑定也拒绝最小化窗口。被遮挡（但未最小化）可工作，前提是所选截图方式能出图、且有可后台触发器；BetterGI FAQ 另提醒顶置悬浮窗遮挡会影响识别。
- **限制**：需管理员权限（游戏本身管理员启动；否则无法模拟点击/被 UIPI 拦）；安全软件可能拦模拟输入；Win11「窗口化游戏优化」会破坏 BitBlt（软件自动改注册表，但要重启游戏）；云原神只支持 WGC，且要手动选窗；后台通道不支持相对鼠标、中键/侧键/滚轮；**某些游戏对后台消息有限制/不响应**（官方 JS 文档原话），游戏若用 RawInput/DirectInput 收键鼠或依赖真实前台焦点，PostMessage 也会无效。

---

## 1. 截屏 → 识别 → 点击 的流程

### 1.1 一帧的主流程
- `TaskTriggerDispatcher` 定时器每 **50 ms**（默认 `TriggerInterval=50`）Tick 一次：判断窗口存活/最小化/前台 → 抓一帧 → 用 `CaptureContent` 建**区域树**（桌面 → 捕获区 → 归一化到 1080p，所有子区域坐标自动换算）→ 计算当前界面类别 `CurrentGameUiCategory` → 按优先级调用各触发器的 `OnCapture`（有独占触发器时只跑独占；UI 类别刚变化的 30s 内全部跑一遍；暂停计数>0 时本帧全部不跑，但不阻塞 Tick）。
- 触发器/任务里的识别（模板、颜色、OCR、`Detect`）拿到的区域通过 `RecognitionObject` 描述；识别结果是一个带坐标的 `Region`，调用 `Click()`/`ClickTo()` 走**前台通道**，或需要后台时显式走 `InputHub.Background`。
- 另有 `FrameCaptured` 只读旁路（给性能指标/外部工具用）；Tick 有性能指标（抓图/处理耗时）。

### 1.2 抓图方式与「前后台」行为
| 抓图模式（`CaptureModes`） | 机制（行为层） | 备注 |
|---|---|---|
| **BitBlt（默认）** | 取窗口 DC（`GetDC(hWnd)`）做 GDI BitBlt，输出客户区 | 默认模式；Win11「窗口化游戏优化」开启时常黑屏，软件会自动关该开关但**需重启游戏**；FAQ 建议抓不到图就换截图方式 |
| `DwmGetDxSharedSurface` | 用 `DwmGetDxSharedSurface` 取窗口的 DWM 共享表面再转纹理 | 窗口级；启动/绑定时会 `ShowWindow(SW_RESTORE)` |
| `WindowsGraphicsCapture` | Windows.Graphics.Capture 的**窗口项**（`CreateItemForWindow`）；关闭鼠标指针捕获与边框 | 窗口级；官方 FAQ：**云原神只能用它** |
| `WindowsGraphicsCapture（HDR）` | 同上，多一条 HDR 帧池/色彩转换路径 | 用于 HDR 游戏 |
| `WindowsGraphicsCapture V2` | 另一套 WGC 实现（帧率上限 min update interval、CPU/GPU 颜色转换开关） | 性能/兼容性调优用 |

- **没有** DXGI DesktopDuplication（桌面复制），**没有** PrintWindow。所以截图是「抓这个窗口的客户区」，而不是「抓屏幕」。
- **最小化**：`TaskTriggerDispatcher` 在 `window.IsMinimized` 时直接 `return`（不抓帧、不跑触发器）；`Win32RuntimeProvider` 绑定最小化窗口会直接报错（"游戏窗口不能最小化"）。
- **失焦（被遮挡/切到别处）**：调度器仍会进入 Tick；但 Win32 窗口标记 `RequiresForeground=true`，此时**只有 `IsBackgroundRunning` 的触发器**会被允许运行，并且**只有存在这种后台触发器（或画中画需要）时才继续抓帧**；否则不抓帧直接返回。`IsBackgroundRunning` 当前只有：`AutoSkip`（看 `RunBackgroundEnabled`，默认 false）和 `GameLoading`（自动开门，恒为 true，优先级 999）。
- 因此「被遮挡也能工作」针对的是：**后台触发器场景**（后台自动剧情/自动开门/画中画）。普通独立任务、自动拾取等仍然按前台路径走（等主界面、恢复焦点、用 SendInput）。
- 识别侧注意：BetterGI FAQ 明确提醒「不要让悬浮窗（温度/CPU 等）遮挡游戏内容，会影响识别」——即实际使用中遮挡会影响部分截图方式/识别，官方不保证所有遮挡场景都能抓。

### 1.3 识别之后怎么点
- 普通触发器和独立任务：`InputHub.Foreground`（SendInput；真实键鼠；要求游戏在前台）。`WaitForGameReadyTask` 等会等可操作界面、失焦时用激活窗口/最小化后恢复等办法找回焦点，必要时把鼠标移回游戏内。
- 后台路径：`InputHub.Background`（PostMessage）。谁会用：`AutoSkip` 后台模式（键盘为主，部分图像点击走 `BackgroundClick()`）、`GameLoading`（后台鼠标点击）、以及 JS 脚本里 `new PostMessage()`（走的也是 `InputHub.Background`）。

---

## 2. 「后台输入」用的机制

- **机制**：Win32 `PostMessage(hWnd, msg, wParam, lParam)` 投递消息到游戏窗口队列。不是同步 `SendMessage`（不阻塞等游戏处理），不是 `SendInput`，不是驱动级。
- **目标窗口**：游戏顶层窗口句柄（`Win32GameWindow`/`Win32RuntimeProvider` 找到的那个）；客户区坐标。
- **消息级激活**：后台通道在**每次按键/鼠标操作前**检查 `GetForegroundWindow() != hWnd`，若是就先 `PostMessage(WM_ACTIVATE, 1, 0)`（`WA_ACTIVE`），让游戏认为窗口被激活——**这只是消息，不改变系统前台窗口**。`PostMessageSimulator` 的注释写明「游戏在后台时需要先发送它，按键和点击才会生效」。
- **谁在使用、何时使用**：
  - `AutoSkip`：`UseBackgroundOperation = IsBackgroundRunning && !Window.IsForeground`；即只有用户开了「后台模式」且游戏失焦时，才走后台通道（配置项默认关闭；设置页文案「启用后台模式（会只用交互键进行剧情）」「后台模式下会自动切换到使用交互键」）。
  - 后台模式里键盘：空格跳过、交互键（`GIActions.PickUpOrInteract`）、`ESC` 关闭弹页等；黑屏点击用 `InputHub.Background.Mouse.LeftButtonClick()`。
  - 后台模式里某些图像定位后的点击：调 `Region.BackgroundClick()`（见 §4）。
  - `GameLoading`：可后台，用 `InputHub.Background.Mouse.LeftButtonClick()` 自动开门。
  - **其余功能**（自动拾取、自动吃药、快速传送、技能 CD、地图遮罩、独立任务等）都是前台通道。
- JS 开发者文档（官方）对 `new PostMessage()` 的说明：后台操作、游戏窗口不需要在前台；支持 `keyDown/keyUp/keyPress/click`；注意事项里写着「**某些游戏可能对后台消息有限制**」「性能比前台消息更好」。
- **被遮挡/最小化时怎么操作**：
  - 被遮挡（未最小化）：PostMessage 与 Z 序无关，窗口级抓图不依赖窗口在最前；所以后台触发器可以「自己抓图→后台发消息」。但游戏若忽略后台消息、或截图方式在黑屏状态出不了图，就不行。
  - 最小化：不支持（§1.2）；不存在「最小化后继续截图/点击」的路径。
  - 若游戏在失焦时暂停渲染/停止逻辑（Unity 可配置 Run In Background），后台模式也会失效；BetterGI 的后台剧情模式也依赖游戏在后台继续跑。

---

## 3. 消息构造要点

> 以下是当前分支后台通道实际发出的东西（行为描述）。BsoGI 的对应实现见 §6。

### 3.1 鼠标
| 项 | BetterGI 后台通道的行为 |
|---|---|
| 位置来源 | 走**客户区坐标**。`MoveMouseTo` 只做换算：把 0–65535 的归一化绝对坐标→屏幕坐标→`ScreenToClient` 成客户区坐标，**记下来给后续点击用，不发任何消息、不动真实光标**；未调用过时默认 `(16,16)` |
| WM_MOUSEMOVE | **后台通道不发送**（没有移动消息；只有 down/up）。JS 的 `click()` 也只用当前记下的点 |
| 左键 | `WM_LBUTTONDOWN` → 睡 **100 ms** → `WM_LBUTTONUP`（通道的 `Mouse.LeftButtonClick()`）；单独 down/up 也可用 |
| 右键 | `WM_RBUTTONDOWN` → 100 ms → `WM_RBUTTONUP` |
| lParam | `(y << 16) | (x & 0xFFFF)`，x/y 为客户区坐标 |
| wParam | 当前通道的 down/up 都传 **0**（不置 `MK_LBUTTON`；历史/辅助变体有按下传 1 的写法）。坐标只在 lParam |
| 鼠标键范围 | 仅左右键；**中键/侧键/滚轮**：警告（warn）后忽略 |
| 相对移动 | **不支持**（警告后忽略）——所以后台转视角/3D 镜头不行 |
| 释放 | 所有经后台按下的键/鼠标键都有记录，`ReleaseAll` 按记录发 WM_KEYUP / WM_*BUTTONUP（不依赖 `GetAsyncKeyState`） |

### 3.2 键盘
| 项 | BetterGI 后台通道的行为 |
|---|---|
| 消息序列 | `WM_KEYDOWN` →（可选）`WM_CHAR` → `WM_KEYUP`；`keyPress` 是三个连发，`keyDown`/`keyUp` 可分开；没有内置的按住延时（需要自己 down→sleep→up；`LongKeyPress` 是 1000 ms） |
| wParam | 虚拟键码 VK |
| `WM_KEYDOWN` lParam | 低 16 位重复次数=**1**；bit16–23 = `MapVirtualKey(vk, 0)` 的扫描码；bit24 = 扩展键标志；首次按下 bit30（前一状态）=0、bit31（转换状态）=0 |
| `WM_KEYUP` lParam | 同上，再加 bit30=1（之前为按下）和 bit31=1（正在释放） |
| 扩展键（bit24） | 按真实键盘规则：右 Ctrl/右 Alt、方向键、Ins/Del/Home/End/PgUp/PgDn、小键盘 `/`、NumLock、Break、PrintScreen、左右 Win、菜单键；左 Ctrl/左 Alt 不算（避免被识别成右 Alt） |
| `WM_CHAR` | 会发，但 **wParam 仍是 VK 值、不是字符码**（设计文档明确写「本次不动」的历史不一致）；对游戏按键通常不需要 |
| 自动重复 | 不模拟连发（重复次数固定 1）；要按住就保持 down 一段时间后再 up |
| 释放 | 按记录发 WM_KEYUP |

### 3.3 历史坑（对我们有借鉴）
- 旧版把后台键盘的 lParam 扫描码写死为 `0x1E`（A 键）——按下 `0x1E0001`、抬起 `0xC01E0001`；当前分支已按 VK 计算 scan 并补扩展键位（`Docs/design/input-hub.md` §5.6）。这是「PostMessage 后台按键没反应」类问题的典型根因，BsoGI 的实现已按标准算 scan。
- 旧版 `ReleaseAllKey` 依赖 `GetAsyncKeyState`，只能覆盖 SendInput；后台按下的键释放不了，现已按通道记录释放。
- 旧版后台不支持 `WM_CHAR` 的真实字符码、侧键映射有已知缺陷（文档 §4.3）。

---

## 4. 怎么避免「抢鼠标/抢焦点」

- **纯 Background 通道不会**：
  - 不调用 `SetForegroundWindow`、不调用 `SetCursorPos`/`SetCursor`、不发 `SendInput`；鼠标键盘只进目标窗口的消息队列。
  - 不做系统级激活；只在目标窗口消息层面补 `WM_ACTIVATE(1,0)`。真实前台窗口、真实光标位置不受影响。
  - 因此「后台模式下看剧情/发按键」时用户可以在别的窗口继续打字（除非游戏自身逻辑导致行为异常）。
- **但有两处会碰真实光标/焦点**：
  1. `Region.BackgroundClick()`：先 `GetCursorPos` 记原位 → 用**前台通道移动真实鼠标**到目标 → 用**后台通道**点击 → 睡 10ms → 把鼠标移回原位。自动剧情的后台模式在邀约选项、跳过按钮、底部三角、关闭角色弹窗等「按图找点」的场景用它。所以这个「后台」是短暂借光标的。
  2. `BringGameToFrontAfterBackgroundDialogEnabled`（默认关闭）：后台剧情结束后把游戏激活切回前台。
- 自动剧情的后台选项选择不走鼠标点击，而是走 `ChatOptionChooseUseKey`（用交互键/方向键选），这是「避免真正动鼠标」的部分。
- 前台路径（SendInput）本身就要求游戏在前台，会移动真实鼠标/发真实键；任务/「等待主界面」会用焦点恢复（失焦时激活窗口、必要时最小化再恢复、鼠标挪回游戏内）——这与「后台模式不抢焦点」是两套策略。
- 结论：**BetterGI 的「不抢焦点」来自 PostMessage 本身；「不抢鼠标」在纯通道点击/键盘时成立，但带 `BackgroundClick` 的路径会短暂移动鼠标并复位。**

---

## 5. 已知限制（含官方文档/FAQ 的说法）

- **管理员权限 / UIPI**：官方 FAQ「为什么需要管理员权限？」——「游戏是以管理员权限启动的，软件不以管理员权限启动的话没有权限模拟鼠标点击」。安全软件（360、拦截加强的 Defender）可能拦截模拟点击；FAQ 还有「模拟键鼠消息发送失败」类报错说明。
- **Windows 版本 / 系统设置**：
  - Win11 的「窗口化游戏优化」会让 **BitBlt 截图**失效（FAQ 引 issue #92），BetterGI 启动时自动将其改为关闭，但**需要重启游戏**才生效；仍不行就换截图方式。
  - 云原神：只支持 `WindowsGraphicsCapture` 截图方式，且有多个窗口时要用「手动选择窗口」；这与输入无关但影响整条链路。
  - WGC HDR / WGC V2 是 BGI 自带的适配，不是所有环境都可用。
- **后台通道的能力边界**：仅左右键、客户区坐标、无 `WM_MOUSEMOVE`、无相对移动、无中键/侧键/滚轮；点击坐标来自上次 `MoveMouseTo`（默认 16,16）。键盘无连发；`WM_CHAR` 的 wParam 是 VK（历史遗留）。
- **消息级激活的局限**：`WM_ACTIVATE` 是发给目标窗口的消息，不会让 `GetForegroundWindow()` 变成游戏；如果游戏逻辑（或引擎）用真实前台状态/焦点来决定是否接受输入，就会不响应。Unity 是否后台运行、是否用 RawInput/新 Input System 接收键鼠，因游戏而异。
- **最小化**：完全不抓帧、不触发、不操作（见 §1.2）。
- **遮挡**：窗口级抓图 + PostMessage 理论上支持「被遮挡」，但 FAQ 提醒顶置悬浮窗会挡住画面影响识别；具体取决于截图方式与显卡/系统环境。
- **后台能力是 opt-in**：自动剧情的后台模式默认关闭，只覆盖该功能的「对话/邀约」等界面（`SupportsGameUiCategory = Talk`）；自动拾取/吃药/传送/独立任务不走后台。JS 文档也提示「某些游戏可能对后台消息有限制」。
- **未做/不提供**：驱动级/虚拟 HID 键鼠；后台相对鼠标（镜头旋转）方案；PostMessage 并不绕过反作弊/保护（这是常规 Win32 消息，游戏可以不处理）。

---

## 6. 对 BsoGI 的结论与建议

### 6.1 现状（对照 BetterGI）
- BsoGI 已有 `bso_gi/input/postmessage.py`：`PostMessageW` 到目标 hwnd、客户区坐标、`WM_MOUSEMOVE` + down/up、`MK_LBUTTON`、`WM_KEYDOWN/UP` 的标准 lParam（scan+扩展+bit30/31）、`WM_ACTIVATE/WM_ACTIVATEAPP/WM_SETFOCUS` 预激活、`WM_MOUSEWHEEL`（屏幕坐标）、中键、实验性相对 `WM_MOUSEMOVE`、按住键释放记录。**与 BetterGI 的后台通道同级或更全**；差别：BetterGI 会补 `WM_CHAR`（wParam=VK 的怪写法）、点击 down→up 固定 100ms、中键/侧键/滚轮/相对移动直接忽略、不补 `WM_SETFOCUS/WM_ACTIVATEAPP`、点击位置依赖上次记下的指针。BsoGI 每次点击自带坐标，更可控。
- BsoGI 自己记录的实测：2026-12-14 的 `self_check` 用 `postmessage` 做探针，画面几乎无变化（窗口 1600×1027，非 1920×1080 的游戏画面），随后 fallback 的 `sendinput` 因游戏不在前台未测；2026-12-16 多次 `self_check` 用 `sendinput`（1920×1080）画面变化 28–63、判定有效，当前 `configs/app.yaml` 的 `input.backend` 已是 `sendinput`。另有 `docs/NOTES.md` 记录过普通进程向管理员 GUI 发 `PostMessage` 返回 0/err 5（UIPI）。
  → 结论：**目前没有充分证据表明 AzurPromilia 的 Unity 窗口接受 PostMessage**；这只是「尚未验证」，不能反推为「必然无效」。要下结论必须专门做一次 A/B。
- 历史/文档侧还提到：PostMessage 对 Tk/纯 Python 窗口无效、部分游戏用 RawInput 导致无效（`docs/NOTES.md`、`docs/SCOPE.md`）；这是一般规律，需以本游戏为准。

### 6.2 如果要在 UnityWndClass 游戏窗口上试后台输入（建议的最小做法）
1. **前提**：BsoGI 以管理员运行（`elevation.py`/`preflight.py` 已做预检）；游戏窗口可见、**不能最小化**；若游戏被遮挡，抓图必须用**窗口级后端**——BsoGI 的 `printwindow`/`bitblt` 是窗口级候选；`dxcam`（DXGI 桌面复制）和 `mss`（桌面）会抓到遮挡物，不适合「被遮挡还能用」的场景。想更稳可以后续补 WGC（`Windows.Graphics.Capture` 窗口项，BGI 在云原神场景只用它）。
2. **发送方式**：`PostMessageW(hwnd, ...)`，不 `SendMessage`；目标是游戏顶层窗口，坐标一律**客户区坐标**。
3. **前置激活**：调用 `GetForegroundWindow()` 比较；不等则每次操作前投 `WM_ACTIVATE(1, 0)`。BsoGI 现在额外发的 `WM_ACTIVATEAPP(1,0)`、`WM_SETFOCUS(hwnd,0)` 可以保留；如果做 A/B，建议做成开关（先测「仅 WM_ACTIVATE」与「三者都发」的差异）。
4. **鼠标**：
   - 先投 `WM_MOUSEMOVE(0, lParam(x,y))`（BsoGI 已做；BetterGI 不做）→ `WM_LBUTTONDOWN`（wParam 用 `MK_LBUTTON`，BsoGI 当前做法；BetterGI 的通道实际用 0，两种都可以，必要时 A/B）→ 等 **80–120ms**（BetterGI 是 100ms；BsoGI 现在 `click` 的 `hold` 默认 0.02s、随后另有 `click_settle` 0.04s，后台模式建议调长）→ `WM_LBUTTONUP`（wParam 0）；右键同理（`WM_RBUTTONDOWN/UP` + `MK_RBUTTON`）。
   - lParam = `((y & 0xFFFF) << 16) | (x & 0xFFFF)`。
   - 不调用 `SetCursorPos`/`SetForegroundWindow`；不期望能转镜头（`move_by` 只是实验；Unity 多半走 RawInput，无效）。
5. **键盘**：
   - `WM_KEYDOWN` wParam=VK；lParam = `1 | (scan<<16) | (extended ? 1<<24 : 0)`（首次按下 bit30=0、bit31=0）；按住 30–100ms（移动/长按可更久；必要时隔几十 ms 再补发一次 WM_KEYDOWN 模拟连发，但 BGI 本身不补发）；`WM_KEYUP` lParam 再加 `(1<<30)|(1<<31)`。扩展键表用 BsoGI 现有那份即可（`sendinput.py`/`postmessage.py` 已有）。
   - `WM_CHAR`：BetterGI 会发（wParam=VK）。对游戏动作键通常不需要；BsoGI 暂可不发。如果将来要**向后台游戏的输入框输入文字**，应按标准补 `WM_CHAR`（wParam=字符码，lParam 可同 KEYDOWN），而不是照搬 BGI 的 VK 写法。
6. **验证顺序（强烈建议先做）**：
   - 用 `self_check` 的思路做**可逆、高信号**的 A/B（不要把点击设在会改设定的按钮上）：
     a. 让游戏窗口可见但把焦点切到桌面/别的窗口（即 `IsForeground=false`、游戏仍在渲染）；
     b. 先测**键盘**：向后台 `WM_KEYDOWN/UP` 的 `ESC`（主界面按 ESC 会开菜单、再按关闭），用 `screen_state`/前后帧 diff 判是否生效；
     c. 再测鼠标：在一个**只读界面**（如主界面空白/某会弹提示的只读区域）投 `WM_MOUSEMOVE`+左键 down/up，比较 diff；分别试「有/无 WM_ACTIVATE」「有/无 WM_MOUSEMOVE」「hold 20ms/100ms」「wParam 0/MK_LBUTTON」；
     d. 成功则把结果写进 `devices.json`（BsoGI 已有设备探测缓存），并允许以 `postmessage` 作为后台候选；失败则回到 `sendinput`（前台 + `focus_window`）或 `gamepad`。
   - 目前 BsoGI 的 `configs/app.yaml` 已设 `sendinput`，且有前台自检成功记录；在 A/B 通过之前，**不要把默认后端改回 postmessage**。
7. **能力预期**：
   - 最可能生效：后台键盘单键、后台点击（窗口 UI 按钮）。
   - 不太可能生效：后台相对鼠标/转视角、滚轮、中键/侧键（BGI 明确不支持；BsoGI 虽能投递但不保证游戏读）。
   - 绝不要依赖：最小化窗口时操作；游戏失焦后停止逻辑/停止渲染的情况。
   - 如果游戏强制要求真实前台（`GetForegroundWindow` 是它）才接受输入：PostMessage 方案无解，只能前台 SendInput 或虚拟手柄；这时「不抢焦点」与「可用」不可兼得。

### 6.3 一句话给决策
> **后台输入在 BetterGI 是「特定功能 + 用户开关 + PostMessage 消息级激活」的窄路径，不是通用模式。** BsoGI 当前的 PostMessage 构造已经对齐甚至更全面；下一步不是改协议，而是**在 AzurPromilia 上做一次干净的后台 A/B 自检**——键盘 ESC 先行、再测鼠标、对比是否发激活/移动消息与高亮时长；通过则作为「不抢焦点」的可选后端，不通过就保留 sendinput（前台）作为主路径，并把「后台不可用」写进文档。

---

## 7. 参考链接

**BetterGI 官方文档 / FAQ**
- FAQ（管理员权限、安全软件拦截、BitBlt/Win11、云原神只支持 WGC、遮挡影响识别、更换截图方式）：<https://www.bettergi.com/faq.html>
- 开发者文档《后台消息模拟》（`new PostMessage()` 的用途、方法、注意事项「某些游戏可能对后台消息有限制」）：<https://www.bettergi.com/dev/js/postmessage.html>
- 自动剧情与邀约（后台模式的用户侧说明）：<https://www.bettergi.com/feats/timer/skip.html>（后台选项的文字在客户端「实时触发 → 自动剧情」设置页，见下面 TriggerSettingsPage）

**BetterGI 源码/设计文档（当前分支 `refactor/20260930`；2026-12-15 读取）**
- 设计文档：输入层 <https://github.com/babalae/better-genshin-impact/blob/refactor/20260930/Docs/design/input-hub.md>（§5.5 前后台通道行为表、§5.6 键盘 lParam 修正、§4.3 历史问题）
- 设计文档：实时触发器生命周期 <https://github.com/babalae/better-genshin-impact/blob/refactor/20260930/Docs/design/realtime-trigger.md>（Tick/后台触发器/暂停/优先级/9 个触发器）
- 输入后端：<https://github.com/babalae/better-genshin-impact/blob/refactor/20260930/BetterGenshinImpact/Core/Input/Backends/Win32/Win32InputBackend.cs>、<https://github.com/babalae/better-genshin-impact/blob/refactor/20260930/BetterGenshinImpact/Core/Input/Backends/Win32/PostMessageChannel.cs>
- 后台消息构造：<https://github.com/babalae/better-genshin-impact/blob/refactor/20260930/BetterGenshinImpact/Core/Simulator/PostMessageSimulator.cs>、<https://github.com/babalae/better-genshin-impact/blob/refactor/20260930/BetterGenshinImpact/Core/Simulator/ExtendedKeys.cs>
- 后台点击借用光标：<https://github.com/babalae/better-genshin-impact/blob/refactor/20260930/BetterGenshinImpact/GameTask/Model/Area/Region.cs>（`BackgroundClick`）、<https://github.com/babalae/better-genshin-impact/blob/refactor/20260930/BetterGenshinImpact/GameTask/Model/Area/DesktopRegion.cs>
- 后台模式触发：<https://github.com/babalae/better-genshin-impact/blob/refactor/20260930/BetterGenshinImpact/GameTask/AutoSkip/AutoSkipTrigger.cs>、<https://github.com/babalae/better-genshin-impact/blob/refactor/20260930/BetterGenshinImpact/GameTask/AutoSkip/AutoSkipConfig.cs>
- 设置页文案（后台模式/自动切回前台/画中画）：<https://github.com/babalae/better-genshin-impact/blob/refactor/20260930/BetterGenshinImpact/View/Pages/TriggerSettingsPage.xaml>
- 自动开门（可后台）：<https://github.com/babalae/better-genshin-impact/blob/refactor/20260930/BetterGenshinImpact/GameTask/GameLoading/GameLoading.cs>
- 调度器（50ms、最小化跳过、失焦只跑后台触发器、WM_ACTIVATE 之外不抢焦点）：<https://github.com/babalae/better-genshin-impact/blob/refactor/20260930/BetterGenshinImpact/GameTask/TaskTriggerDispatcher.cs>
- 截图模式与实现：<https://github.com/babalae/better-genshin-impact/blob/refactor/20260930/Fischless.GameCapture/CaptureModes.cs>、<https://github.com/babalae/better-genshin-impact/blob/refactor/20260930/Fischless.GameCapture/GameCaptureFactory.cs>、<https://github.com/babalae/better-genshin-impact/blob/refactor/20260930/Fischless.GameCapture/BitBlt/BitBltCapture.cs>、<https://github.com/babalae/better-genshin-impact/blob/refactor/20260930/Fischless.GameCapture/BitBlt/BitBltSession.cs>、<https://github.com/babalae/better-genshin-impact/blob/refactor/20260930/Fischless.GameCapture/Graphics/GraphicsCapture.cs>、<https://github.com/babalae/better-genshin-impact/blob/refactor/20260930/Fischless.GameCapture/DwmSharedSurface/SharedSurfaceCapture.cs>
- 默认截图模式（AllConfig 里默认 `BitBlt`、`AutoFixWin11BitBlt=true`、`TriggerInterval=50`）：<https://github.com/babalae/better-genshin-impact/blob/refactor/20260930/BetterGenshinImpact/Core/Config/AllConfig.cs>
- Win11 BitBlt 问题：#92 <https://github.com/babalae/better-genshin-impact/issues/92>
- JS 后台封装（`new PostMessage()` 走 `InputHub.Background`）：<https://github.com/babalae/better-genshin-impact/blob/refactor/20260930/BetterGenshinImpact/Core/Script/Dependence/Simulator/PostMessage.cs>

**BsoGI 侧（当前工作树）**
- PostMessage 后端：[bso_gi/input/postmessage.py](../../bso_gi/input/postmessage.py)
- 输入选择/自检：[bso_gi/tasks/builtin/self_check.py](../../bso_gi/tasks/builtin/self_check.py)、[configs/app.yaml](../../configs/app.yaml)
- 已知 UIPI/输入经验：[docs/NOTES.md](../../docs/NOTES.md)（第 41 条：普通进程向管理员 GUI `PostMessage` 返回 0/err 5；第 11 条：PostMessage 对 Tk/纯 Python 窗口无效）、[docs/SCOPE.md](../../docs/SCOPE.md)（PostMessage 对部分游戏无效）
- 实机自检记录：`logs/session.jsonl`（2026-12-14 16:39 的 `postmessage` 探针 diff≈0.003/无效，窗口 1600×1027；2026-12-16 多次 `sendinput`、1920×1080 自检 diff 28–63/有效）、`logs/selftest.json`、`logs/capabilities.json`
- 相关框架对比：[GAP_VS_BETTERGI.md](GAP_VS_BETTERGI.md)

> 说明：BsoGI 的「2026-12-14 postmessage 探针无效」不能单独作为「PostMessage 对本游戏无效」的结论——窗口尺寸非 1920×1080、且当时 sendinput 回退也因不在前台未测试；请按 §6.2 做一次干净的 A/B 后再定后端。

---

## 8. BsoGI 侧结论（2026-12-16）：默认 sendinput，postmessage 仅作可选后端

**结论：`configs/app.yaml` 的 `input.backend` 保持 `sendinput`（前台真实键鼠，实机有效）。**
postmessage（窗口消息后台输入）**不默认启用**，作为可选后端保留（`input.backend: postmessage` 可手动切）。原因：现有证据里**没有任何一条「postmessage 在《蓝色星原：旅谣》游戏窗口上生效」的正面观测**，只有一条弱阴性；而 sendinput 有多条稳定的正面自检。

### 8.1 证据（本机日志）

| 日期 / 后端 | 窗口 | 探针结果 | 出处 |
|---|---|---|---|
| 2026-12-14 16:39 `postmessage` | 1600×1027 | **diff 0.003，`click_effective=false`**（几乎无反应）；回退 sendinput 也因「游戏不在前台」没测成 | `logs/session.jsonl`（self_check stats：`backend_used=postmessage`, `click_diff=0.003`, `fallback_tried[0].error=游戏不在前台`） |
| 2026-12-15 21:13 / 21:14 `postmessage`（启动器） | 启动器窗口 `Chrome_WidgetWin_1`（Electron） | OCR 找到「启动游戏」→ 投递点击 → 20 秒内没等到游戏窗口（无反应） | `logs/BsoGI-20261215.log` 21:13:50–21:14:40（`输入后端已选定: postmessage（备用: 无）` → `点了 (314,644)`/`点了 (367,616)` → 一直 `find_game_window` 无游戏窗口） |
| 2026-12-16 03:38–03:39 启动器 | 同上（Electron） | 窗口消息点击 6 秒无反应 → 日志明确记「窗口消息点击没反应 → 已用真实鼠标重点一次」，真实鼠标（sendinput）点下去后 1 秒内就起了游戏 | `logs/BsoGI-20261216.log` 03:38:38–03:38:45、03:39:09–03:39:15、03:39:51 |
| 2026-12-16 00:27–03:40 `sendinput`（游戏窗口 `UnityWndClass`，1920×1080） | 1920×1080 | **多次有效：diff 96.21 / 96.49 / 98.75 / 61.58 / 28.09 / 63.45 / 57.04 / 31.25**（`click_effective=true`）；`logs/selftest.json` 03:40 也是 `backend_used=sendinput, click_diff=31.255` | `logs/session.jsonl` self_check 条目、`logs/BsoGI-20261216.log`、`logs/selftest.json` |

> 注意这张表的边界：12-14 那条阴性是**旧窗口尺寸 1600×1027**、且当时 sendinput 回退未测；12-15/12-16 的窗口消息失败都发生在**启动器（Electron）**，不是游戏窗口本身。所以准确说法是：**「postmessage 在本游戏未获证实」**，不是「已证实无效」。按 research 文档 §6.2 的干净 A/B（1920×1080、前台/后台各测 ESC + 菜单点击）仍待补做——用户 2026-12-16 指示后不再为此启动游戏。

### 8.2 2026-12-16 为什么没能补 A/B

- 03:44 后游戏/启动器已关闭（抓图报「无效的窗口句柄」）；当时进程是普通权限（UAC 开，`run_as_admin.py` 的 `CreateProcessWithTokenW` 因无 `SeImpersonatePrivilege` 报 err=1314，没有可借的 elevated GUI/admin_agent）。
- 试过把 B服启动器设为 `HKCU\...\AppCompatFlags\Layers` 的 `RUNASINVOKER` 以非管理员启动（让游戏与测试进程同 IL）：启动器 **0.5 秒内静默退出（rc=0，不写窗口/不写日志）**；直接启动 `AzurPromilia.exe` 也不行（无参数跑 ~29 秒后自行退出；带 `-popupwindow -screen-width 1920 -screen-height 1080` 约 4 秒即退出，退出码 0xDEADC0DE（3735929054））。该注册表值已删除，无残留进程。
- 结论：**没有可用的实机验证通道**，不再尝试启动游戏/启动器（用户指示）。

### 8.3 这轮对 postmessage 代码做了什么（保留为可选后端）

- `bso_gi/input/postmessage.py`
  - 键盘 lParam 修正：首次 `WM_KEYDOWN` 的 bit30=0（之前固定写 1 = 伪造 auto-repeat，部分 Unity/输入处理会忽略或误判）；`WM_KEYUP` 仍 bit30=1 + bit31=1；repeat=1、scan=`MapVirtualKey(vk,0)<<16`、扩展键 bit24 不变。
  - 激活消息：窗口不在前台时，操作前先投递 `WM_ACTIVATEAPP(1,0)` → `WM_ACTIVATE(WA_ACTIVE=1, hwnd)` → `WM_SETFOCUS(0,0)`；只用 PostMessage，不调 `SetForegroundWindow`、不抢真实前台（`activation=False` 可关）。
  - 鼠标：`WM_MOUSEMOVE → WM_LBUTTONDOWN(wParam=MK_LBUTTON) → 短 sleep → WM_LBUTTONUP`，客户区坐标；鼠标消息发给客户区 (x,y) 处**最深的可见子窗口**（`ChildWindowFromPointEx` 逐层下钻；Electron/Chromium 启动器真正受理鼠标的是子窗口；Unity 一般没有子窗口＝顶层窗口；`child_target=False` 强制顶层）。
  - 失败信息带 msg / hwnd / GetLastError（UIPI 权限不足时能看出来，不再只是一句「PostMessage 失败」）。
- `bso_gi/input/__init__.py`：`InputController._call` 只在当前后端是 `sendinput` 时才 `ensure_focus()`——postmessage 后台投递绝不抢焦点/移动鼠标（之前无条件抢前台，等于把后台输入变成前台输入）。
- `tests/test_input.py`：补 14 项（点击/按键消息序列、lParam 位、激活消息有/无、子窗口命中、发送失败报错）；原有测试（bit30、能力表、滚轮坐标）同步更新。

### 8.4 以后想重启窗口消息输入怎么验

1. 以管理员启动 BsoGI（或直接用管理员终端，和游戏同 IL）→ 游戏开到主界面（`home_inside` 状态）。
2. `configs/app.yaml` 设 `input.backend: postmessage`（或直接构造 `PostMessageBackend(hwnd)`），先发 ESC：抓帧对比 + `detect_state` 看是否从 `home_inside` 变 `menu`；再 `PostMessage` 点 ESC 菜单「邮件」按钮（~286,116）看是否进 `mail` 状态（出现 `mail_claim_all` 模板）。
3. 任一类（键/鼠）无效 → 该类就地退回 sendinput；两类都无效 → `input.backend` 保持 `sendinput` 并在本文档记下这次 A/B 的 diff 数据。真正做 A/B 时要保证两次都在 1920×1080、同一状态、同一坐标，并记录前后帧 diff 与状态名。
