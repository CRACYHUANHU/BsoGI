# BsoGI 学习路线：识别兜底、大世界路线、桌面分身与实时触发定位

日期：2026-12-18  
BsoGI 快照：`HEAD 568452f` + 团队 WIP（取 15:47–15:54 的文件现状；期间 `bso_gi/tasks/triggers.py` 于 15:50、`tools/gui_tk.py` 于 15:51:48、`configs/triggers.yaml` 于 15:53 再次更新，导航与触发表单已变，引用时以当次文件为准）。  
OK-AP 本地源码快照：`app.json` 报 `v0.11.3`；本次实际读取的是 `F:\ok-ap-http-update\data\apps\ok-ap\working`（lead 给的 `E:\下载\ok-ap-win32-China-full-v0.11.3\ok-ap\data\apps\ok-ap\working` 在本机不存在）。只读 README/docs 与相关本地源码，未运行 ok-ap、未移植源码。

手册依据（AGENTS.md）：§〇.1（每一步截图→识别→点→新帧确认）、§〇.2（未经用户同意不得私自增加任何功能/规则/步骤/依赖）、§〇.3（判断看截图，模板只是辅助）、§〇.6（不启动游戏验证）、§〇.7（不改游戏内存/文件、不注入）、§一.3（GUI 保留指定页面：启动 / 实时触发 / 独立任务 / 一条龙 / 辅助操控 / 运行日志 / 环境检测 / 设置）、§一.10（大世界自动跑图/采集/战斗/YOLO 以后再做）、§三（不移植源码、不能硬编码坐标兜底）、§五（截图只在本机 logs，含 UID 不上传）、§六（说话先列条文）、§七（先看参考、不移植源码、不要反复实机试错）。

> 本文是路线与机制设计，不是授权改动。按 AGENTS §〇.2，下面所有“以后 / 建议 / 需要补”的项目都要用户明确同意后才能立项；当前仍以完成既有全流程、实机验证、测试与交付为最高优先级。

## 0. 结论摘要

1. **学习型 CV 的插槽已经搭好，但还没成为可用能力**：`bso_gi/vision/yolo.py` 有模型注册表、ONNX/OpenCV 推理封装、YOLO 输出解析与 NMS，`flow` 引擎已有 `type: yolo` 识别并带假后端单测；`bso_gi/vision/ai_assist.py` 有 OpenAI 兼容的 VLM 兜底，flow 在 recognize/action/expect 三次重试耗尽后才会调用。**当前没有任何 flow 使用 yolo；没有 YOLO 权重/标注样本；AI 默认关闭，只执行 click，且把整帧（含 UID）发给配置的 endpoint**。先立好“OCR/经典 CV/YOLO 主判据 + VLM 只做最后兜底”的分工和护栏，再谈模型。
2. **大世界路线执行器目前只有零件**：`bso_gi/navigation`（高程 NavGrid/A*/路线 JSON/朝向）只在自身与 `tests/test_navigation.py` 被引用；`bso_gi/vision/minimap.py` 能从小地图底图定位但无真实底图、无任务接入；`tools/map_learn.py` 需玩家边走边采样拼底图。**没有 `maps/` 数据、没有路线录制/执行、没有世界坐标标定，也没有闪光检测器**。建议的机制是“固定轨迹/路点执行 + 多帧确认闪光 → 释放输入并暂停给玩家星结 → 用户显式继续 → 小地图重定位 → 回暂停点/接回航段 → 续跑”，任何一步不满足就停在暂停态，不自动传送、不盲走；ok-ap 的 `RoutePause` 是暂停后交给玩家，并未做自动回原位，这部分是 BsoGI 的新增设计，风险要单独验收。
3. **桌面分身不是 CreateDesktop 一句话的事**：Win32 `CreateDesktop` 能在当前窗口站建一个桌面并让新进程在 `winsta0\\<Desktop>` 启动，但同一窗口站任一时刻只有一个输入桌面，`SendInput` 没有目标 HWND、只进入输入桌面的输入流；不 `SwitchDesktop` 激活新桌面时，宿主 BsoGI 的 SendInput 不会把输入送进那个隐藏桌面，`SwitchDesktop` 又把用户当前桌面切走、失去“分身”意义。ok-ap 本地源码的“分身”实际是 **Windows 子会话 + 会话内 Agent（WTSQueryUserToken / CreateProcessAsUserW + 独立输入代理）**，不是 `CreateDesktop`。当前 BsoGI 应保持“同桌面 + WGC 抓图 + SendInput 要求前景”的已验证路径；真正需要后台分身时，要按子会话架构另立项目，不能靠 `CreateDesktop` 偷懒。
4. **「实时触发」的内核已经变强，需同步收紧定位与护栏**：15:50 的 `TriggerEngine` 已支持 `state/ocr/template/yolo/ai/always/window` 条件（可 any/all）和 `run_task/key/click/notify` 动作；15:51 的 GUI 也已补齐这些条件/动作的完整编辑表单。**但 `key/click`（以及 notify）绕过 `TaskCoordinator` 直接执行，只有 `run_task` 检查“忙就跳过”；没有共享输入锁/失败退避，条件未命中时每个 tick 重新评估，AI/YOLO 条件可能高频空转。**建议把它定位为“**空闲任务触发 + 只读通知**”的普通模式；`key/click`、`ocr/template/yolo/ai` 条件和动作归开发者/实验模式，并先加“不能与活动任务并行输入”、失败退避、新帧确认与 AI 限频/脱敏。`实时触发` 标题按 AGENTS §一.3 保留。
5. **「辅助操控 → 开发者」已在 WIP 中改动，方向对但与手册冲突**：`tools/gui_tk.py` 15:51:48 把 `_build_tools` 的开发/采集/标定/录制回放工具挪到导航底部新增的「开发者」页，主导航变成 启动 / 实时触发 / 独立任务 / 一条龙 / 运行日志 / 环境检测 / 设置（7 项），**原「辅助操控」不再显示**。把开发工具与普通用户功能分开方向正确（ok-ap 也把调试任务限制 debug）；但 AGENTS §一.3 仍要求页面清单含“辅助操控”。需 lead/用户确认：若这是用户最新决定，就同步手册；否则要保留真正的“辅助操控”入口（当前没有经批准的用户辅助功能，就如实写暂无），不能静默删页面或拿开发者页冒充。

---

## 1. 学习型 CV 路线：YOLO / 经典 CV / OCR / VLM 的分工

### 1.1 BsoGI 现在的真实状态

| 能力 | 现状（文件 / 行为） | 缺口 |
|---|---|---|
| OCR | `bso_gi/vision/ocr.py`、`ppocr.py`、`textdet.py`、`ocr_region.py`；flow 的 `ocr_text`/`ocr_all` 已在所有当前 flow 使用；`screen_state.detect_state(use_ocr=True)` 可做页面兜底 | 非文本/图标/物体不认；文字变体、遮挡、数字误读需要区域/重复词/多源复核 |
| 经典 CV | `match.py`（模板）、`color.py`（颜色/区域比例）、`shapes.py`（形状/亮色/信封/关闭 X）、`screen_state.py`（模板组合 + OCR 兜底）；flow 支持 `template`/`template_all`/`color`/`shape`/`state`/`numeric`/`frame_diff`/`any`/`all` | 模板只是辅助（AGENTS §〇.3）；窗口尺寸/语言/主题变化会失配；没有专门的大世界物体/闪光检测器 |
| YOLO | `bso_gi/vision/yolo.py`：`ModelRegistry` 读 `configs/yolo/models.yaml`（`overworld` 9 类：ore/tree/chest/egg/shiny/enemy/mechanism/teleport/interact；默认 `overworld_v1`，输入 640×640，`conf 0.35`，`iou 0.45`，`max_det 100`；模型路径 `models/yolo/overworld_v1.onnx`）；`YoloDetector` letterbox、YOLOv8/YOLOv5/end2end 输出解析、NMS、Frame offset；ONNX Runtime（CPU）/OpenVINO/CV DNN 后端；`engine.py:_recognize_yolo` 已支持 flow 的 `recognize: {type: yolo, model?, name?, region?, min_conf?}`（[tests/test_yolo.py](../../tests/test_yolo.py) 用 fake backend 覆盖）；`devtools/collect_yolo_samples.py` 可采样/预标注 | **权重不存在**（加载会抛/返回 miss）、**无标注数据**、`configs/flows` 里 **0 个 yolo 步骤**；`docs/YOLO.md` §5 仍写“尚未接进 flow”，与当前 engine 已支持矛盾（该文档落后于代码）；没有训练/导出/回归门禁脚本，ONNX Runtime 以外后端未实测；类别语义只是建议 |
| AI/VLM 兜底 | `bso_gi/vision/ai_assist.py`：OpenAI 兼容本地服务（Ollama/LM Studio/vLLM），`configs/app.yaml` 的 `ai.enabled=false`、`endpoint=""`、`model=""`、`timeout=12`；发送整帧 PNG base64 + 步骤上下文，要求只输出 JSON `{action: click / key / wait / none, x,y/key, confidence, reason}`；`parse_ai_response` 校验；任何异常/超时/解析失败返回 None。`flow/engine.py:_try_ai_fallback` 在 recognize / action / expect 的确定性重试**全部耗尽**后才调用；只执行 `action=click`；点击后 sleep 0.4、取新帧，用 expect（最多 5 秒）/ 整帧平均差 `diff >= 0.8` / 再识别目标来确认；失败保存 `*-ai` 失败帧并原样 defer | `key/wait/none` 虽能解析但不执行；没有步骤白名单；不看 `confidence` 门槛；**整帧含左下 UID 原样发给 endpoint**（不是强制 localhost）；没有全局预算/限速/缓存；`diff >= 0.8` 对动画/弹窗可能误认为确认；`_ai_fallback_active` 防重入但不防跨步骤多次调用；无离线评测集与灰度开关；`docs/YOLO.md` 未涵盖 VLM |

补充：

- `docs/YOLO.md` 提到了模型权重、样本、流/GUI 接入和打包缺口，仍可作为训练前资料；但“当前只提供识别层/尚未接进 flow”的表述需要以当前 `engine.py` 为准，后续文档同步不要只改代码不改说明。
- `ai_assist` 的 “本地服务” 只是命名，`endpoint` 可填任意 URL；在用户明确禁止把含 UID 的截图传外部的前提下，**必须本地/内网可控地址并先做 UID 区域遮蔽或裁剪**，不能靠“默认关闭”当作唯一保护。
- `Engine` 的 `_ai_fallback_active` 只在单次调用期间为真；AI 点击失败后返回 None，外层仍按原流程失败路径（保存失败帧 + defer），**不会第二次让 AI 猜**——这是正确方向，应保留。
- 本地 ok-ap（v0.11.3）的 docs/src 中未检索到 VLM/OpenAI 兼容兜底实现；它有参考价值的是 YOLO 模型注册/Detector 组织与 `docs/dev/shiny.md` 的“经典 CV + 学习校验器”。VLM 兜底没有 ok-ap 对应实现，按 BsoGI 自己的 `ai_assist` 与本文护栏设计走。

### 1.2 分工原则（按画面类型决定，不是按模型新旧）

核心原则：

1. **文字/UI 语义优先 OCR**：按钮字、页面标题、数字、弹窗提示、错误原因。模板/颜色只验证状态或位置，不能单模板判“没有”。
2. **状态/亮暗/进度/简单形状用经典 CV**：颜色占比、亮环/红点、血条、开关、圆角按钮、关闭 X、图标轮廓。速度快、可解释、可离线复现；参数要用真实帧标定。
3. **大世界物体/图标类别用 YOLO**：矿、树、宝箱、蛋、敌、机关、传送点、交互物、闪光等外观多变的类。YOLO 输出是候选框，**不负责文字、不负责页面状态、不负责语义判断**；命中后仍要做点击前/后的截图确认和风险门控。
4. **固定外观的关键图标可走“经典 CV + 学习型轻量校验器”**：这是 ok-ap 的最重要经验。`src/image/shiny_detector.py` + `src/image/shiny_appearance.py` + `docs/dev/shiny.md` 对“闪光奇波”不是直接上大模型/YOLO，而是：小地图/野外两路视图 → 颜色/完整构图候选 → 像素外观模板 + 线性 SVM 校验；离线评估里 CNN 并没有减少误报（`docs/dev/shiny.md` §2026-12-15 离线评测），因此发布版移除 CNN。这说明**“学习型 CV”不等于到处上 YOLO/大模型**：对高频、固定图标优先小而快的经典 CV/学习校验器；类别多、外观变化大的再上 YOLO。
5. **VLM 只做最后兜底，不做第一判据**：用于“已按截图规则重试仍卡住、目标含义不明确”的步骤；不适合 50ms 级实时循环，不适合资源消费/星结/购买/放弃对决等高风险动作，不代替离线验证。

按场景的建议矩阵：

| 场景 | 主判据 | 辅助/复核 | 学习型 | VLM 兜底 |
|---|---|---|---|---|
| 当前固定日常（菜单、邮件、家园、活跃、委托/PvP 等） | OCR（按钮/标题）+ 经典 CV（状态/颜色/形状） | `expect` 新帧、区域 OCR、模板 as auxiliary | 不用 YOLO | 仅卡死步骤，默认不启用；需白名单 |
| HUD（体力/活跃度/血条/自动战斗开关/战斗统计） | OCR 数字/关键词 + 颜色/条宽 | 数值容差、区域裁剪、多帧变化 | YOLO 可辅助图标，不是主判据 | 不做实时判定 |
| 大世界物件（矿/树/宝箱/蛋/敌/机关/传送/交互） | YOLO（模型就绪后） | 经典 CV 兜底、OCR 读 F/交互提示、到点后新帧确认 | 是 | 卡死时人工确认或低权重兜底，不直接盲点 |
| 闪光奇波（小地图/野外图标） | 经典 CV 外观候选 + 学习校验器（高精度、约 7ms 级） | 同视图多帧确认；野外与小地图分开确认；YOLO 的 `shiny` 类可作候选补充 | 是（轻量校验优先） | **不用于暂停触发**（延迟/不稳定/误报代价） |
| 未知弹窗/异常画面 | OCR 关键词 + 经典 CV 结构 | 一次 ESC/空白兜底（已有日志/次数限制） | 不用 | 仅在允许的步骤、且只用 click、后帧确认 |

> 表中的“多帧确认”参数、YOLO 阈值、VLM 门槛都尚未用 BsoGI 的实机数据标定；本文只给机制，不把数值写成既定规则（AGENTS §〇.2）。

### 1.3 失败兜底策略：一条可审计的阶梯

建议把每个步骤的识别失败按以下阶梯处理（保持现有 flow 的“先重试、后 defer、不假 done”语义）：

1. **同一帧多源并列**：OCR / 经典 CV / YOLO 都使用同一 `Frame`，不各自重新取帧；用 flow 的 `any`/`all` 组合（现有 `_recognize` 已按 frame 传入）。优先级可以按场景，但不要用“模板低分”直接推出“画面没有”。
2. **确定性重试**：沿用 step 的 timeout / poll / attempts / nudge；每个识别源失败要带原因进入日志（例如 YOLO 缺权重、OCR 未命中、颜色比例不足），不能吞掉成“无目标”。
3. **YOLO 降级**：启动/加载时用 `ModelRegistry.status()` 查权重与后端；缺权重、后端不可用、推理异常都只产生 miss，不阻塞流程，并回落到经典 CV/OCR 的 `any` 分支；模型存在时才启用 yolo 步骤。模型版本、类别表、阈值变更需要重新跑离线回放。
4. **VLM 最后一步**：仅当 `ai.enabled=true`、endpoint/model 可用、且该步骤在允许名单（以后按用户需要定义）时，在 recognize/action/expect 的确定性尝试耗尽后调用一次；只接受校验通过的 `click`；点击后必须新帧确认（expect 命中 / 目标重新识别 / 足够画幅变化）；不通过就保存 `step-ai` 帧并 defer，**不重复问、不连续点**。`key/wait/none` 目前只记录不执行，保持这个保守行为；如果以后要放开 `key`，必须先有按键白名单与影响评估。
5. **VLM 的硬护栏（当前代码尚未完全具备，先写进设计）**：
   - endpoint 限制为本机回环或用户明确允许的受控地址；发送前对左下 UID 区做与 `ok-ap` 类似的遮挡/裁掉方式（本机日志截图也不上传）；
   - 每步骤/每分钟调用预算、超时 12s 的硬上限、失败冷却；不得做无限连环调用；
   - 需要 `confidence` 下限，并且对“高影响步骤”（星结、购买、体力/开盒、放弃对决等）禁用 AI 兜底；
   - 记录每次 AI 请求的步骤、耗时、结果、原因、是否确认；失败帧只放本机 `logs/`；
   - 是否允许 `key` / `wait` 执行必须另行设计；当前只执行 click 是对的，不要默默扩大。
6. **人工/下一任务**：VLM 也不可用时，按原流程失败（defer + 失败帧 + 具体步骤），不把不确定当完成。已有 `_run_step` 的最后一次失败保存 `scheduler-flow-fail-*` 的逻辑继续保留。
7. **离线数据与上新流程（学习型 CV 的“学习”）**：
   - 样本：`devtools/collect_yolo_samples.py` 已可采图/生成 `prelabels.jsonl`、`labels/*.txt`、`dataset.yaml`；样本只放本机 `logs/`，不提交、不上传；整屏含 UID 的图不能作为公开样本。
   - 标注/拆分：按时间段/天气/距离/地图分组，训练/验证/留出隔离；负样本（无目标、遮挡、贴边、过曝）必须显式保留；不能用同一段连续帧同时进训练和验证。
   - 训练/导出：ONNX 权重放 `models/yolo/<name>.onnx`（`configs/yolo/models.yaml` 可注册多个模型/类别组）；当前环境有 onnxruntime/opencv/torch，缺 ultralytics/onnx（训练/导出在外部环境完成）；不要把权重直接塞进仓库（由用户提供/决定分发）。
   - 上线门槛：离线验证的每类 precision/recall、阴性帧误报数、延迟、内存；先影子运行（只记录不动作或只通知）再接入真实流程；模型/类别/阈值变化要可回滚。
   - 模型分工：大世界物体用 YOLO；固定图标（如闪光奇波）优先经典 CV + 轻量学习校验器（ok-ap 的 SVM 经验），只有类别多、变形大时才用大模型；不要为一个小图标先上 CNN。

### 1.4 学习型 CV 路线的小结

- **现在不应把 yolo/ai 接入现有日常 flow**：现有 flow 0 个 yolo 步骤、AI 默认关闭是正确的默认状态；先补齐模型/样本/VLM 护栏，等用户批准大世界阶段再落地。
- 如果用户批准做“大世界”或“学习型 CV”，优先顺序应是：
  1. 离线数据/模型：先跑通一个大世界模型（如 `overworld_v1`）的标注、训练、离线评估和 `registry.status()`；
  2. 只读接入：flow/触发器中以 `notify`/日志模式影子运行，人工看误报；
  3. 低风险点击：先用于不消耗资源、不改变账号状态的目标（交给正常 flow 的新帧确认）；
  4. VLM：仅本地、脱敏、白名单、降级；永远排在 OCR/经典 CV/YOLO 后面。
- ok-ap 的 YOLO 组织（`src/yolo/model_registry.py`、`src/core/detector/yolo_detector.py`：统一 `detect(frame)->Hit`、多候选 pick 策略、必须接收外部帧）可以借行为；BsoGI 已有类似 `Hit`/frame 管线，不移植代码。

---

## 2. 大世界：固定路线执行器 + 闪光暂停/原位续跑

### 2.1 ok-ap 本地源码里已经验证的做法（只读观察）

- **路线**：`docs/dev/development.md` 的“路线导航与类型扩展 / 录制与回放”说明：站到起点、按实际位置逐段录制路径；路线存 V3 JSON/JSONL，分段可重录/回放；执行器用小地图定位和朝向闭环修正方向，到点判定；支持 `meta.py` 自定义调度器；发现可恢复异常会尝试回起点重跑当前子路线。
- **闪光检测**：`docs/dev/shiny.md` + `src/image/shiny_detector.py` + `src/image/shiny_appearance.py`：小地图裁剪 `[17,273)×[0,256)`（1080p）与野外（缩到 960×540 并遮住小地图）两路独立；先用颜色/构图候选，再做外观+SVM；同屏多枚、互不相交才保留；小地图右耳/野外右耳坐标统一到 960×540。默认阈值：小地图 0.08、野外 0.15（本地相关分数、非概率）；离线 1,054 张阴性帧 0 误报（其自家数据）。
- **多帧确认**：`src/image/kibo_hunt.py` 的 `ShinyConfirmation`：当前帧必须与前两次有效扫描之一在同一视图命中、间隔 ≤0.65s、右耳位移上限小地图 16px / 野外 48px；两路不互相确认；同一帧对象/相同时间戳不重复计数；只把确认后的框交给暂停/通知；去重/移动配对有专门规则。
- **暂停与交还**：`src/route/shiny_scheduler.py` 的 `ShinyScheduler.on_frame()` 在确认到闪光时 `raise RoutePause("发现闪光奇波！已停止操作，请前往捕捉。", frame, notification_frame=...)`；`RoutePause` 定义在 `src/route/base_scheduler.py`，继承 `TaskDisabledException`，注释是“在已释放按住输入后把控制交还玩家”。通知帧先画框，再经项目 `screenshot_processor` 做 UID 遮挡；`docs/dev/super_queue.md` 写明 `RoutePause` 会停止本次调度、保留现场，**禁止自动传送、归位或切到家园**。
- **恢复**：ok-ap 刷闪任务在暂停后由玩家接手；重新启动/继续时从起点重新跑当前子路线（不是“回暂停原位”）。`docs/dev/development.md` 说明传送/导航/途径点异常才回起点重试；`RoutePause` 不作为自动恢复信号。超级队列也不会在闪光暂停期间自动恢复。
- **另一个容易混淆的“闪光”**：`src/tasks/trigger/auto_flash_defense_task.py` + `src/combat/flash_response.py` + `src/image/combat_flash.py` 的“自动闪避与弹反”是**战斗红/黄光招式提示**，高频采样（默认 60Hz）、去重同一闪光、首帧响应；它不是“闪光奇波图标”。BsoGI 做路线闪光暂停时不要把它和战斗闪避混在一起；战斗闪避属于另一类高风险实时输入功能，当前用户未要求。

**可以学的**：双视图分开确认、同视图 2/3 帧确认、只把确认结果交给暂停、暂停前释放输入、通知截图脱敏、暂停后绝不自动继续。
**不能照抄的**：具体阈值/窗口/右耳坐标/代码结构；BsoGI 的分辨率、UI、底图、地图和用户规则不同，要重新采集和标定。ok-ap 暂停后不会自动回原位，BsoGI 的“回到原位续跑”必须自行设计验证和失败回退。

### 2.2 BsoGI 现有依赖的真实状态

| 依赖 | 已有 | 尚缺 |
|---|---|---|
| `bso_gi/navigation` | `grid.py`：`NavGrid`（`format: bso-nav-grid`，`elevation`/`blocked`/`terrain_cost`/`waypoints`/`specials`（jump/zipline/climb 等跨越边））；`astar.py`：8 邻域 A*、坡度/高差代价、不可走/特殊边；`route.py`：`Route`/`RouteStep` JSON；`heading.py`：屏幕朝向↔网格方向/输入方向；`tests/test_navigation.py` 用合成数据覆盖。纯 Python+numpy，不读内存/不碰窗口 | **只在自身和测试中被 import**；没有任务/GUI 接入；没有路线录制/执行控制器；没有真实 `maps/`；没有世界/网格坐标标定；NavGrid 需要高程，纯视觉暂无高程来源 |
| `bso_gi/vision/minimap.py` | `MiniMapLocator.load("maps/main_area.npz")`、`locate(frame)` 返回 `MinimapPose(x,y,heading_deg,confidence,inliers,scale)`（x/y 是**底图像素坐标**）；`crop`、`stitch`、`save`；默认 `MinimapConfig.region=(24,24,200,200)`、inset 4、circular_mask、SIFT（注释：SIFT 约 80ms、旋转下比 ORB 稳；ORB 需候选角） | 没有真实底图（仓库无 `maps/`）；默认小地图裁区未用实机帧校准（与旧研究建议的 77..214/55..192 及 ok-ap 的 1080p 裁区不同）；无时间滤波/多帧位姿融合；没有与 `navigation` 或任何 task 的连接；定位失败/最小时钟等没有产品级门控 |
| `tools/map_learn.py` | 手动边走边抓小地图裁片，变化够大才保存，拼成大底图并保存 `.npz`；可指定 region/interval/seconds/change/out/raw-dir | 需要玩家自己走；没有全图覆盖/质量评估；不产生高程/可走网格；没有地图版本/来源/UID 处理之外的发布流程；没有路线自动推导；默认 region 仍是 24,24,200,200，未与当前截图校核 |
| 路线执行/记录 | 只有 `devtools/record.py` + `tools/replay.py` 的低层点击/按键时序宏，以及 `bso_gi/vision/minimap.py`/`map_learn.py` 的定位/底图零件 | 没有“按实际玩家位置的分段录制/回放”、到点动作、路径点/升降、按键保持/松开、异常重试、报告、断点续跑 |
| 闪光检测 | `configs/yolo/models.yaml` 有 `shiny` 类；`bso_gi/vision/yolo.py` 可推理（但无权重）；没有经典 CV 闪光检测器；没有暂停交还 | 需要采集小地图/野外两路真实样本、训练/校验、多帧确认；否则不能把暂停交给未验证检测器 |

**核心缺口（按依赖顺序）**：

1. **底图与坐标标定**：`map_learn` 的底图像素 → 角色世界/网格坐标的比例、原点、旋转/多地图；没有它，`MinimapPose` 只能报像素，不能喂 `NavGrid`，也不能判“回到原位”。
2. **小地图 ROI/性能/稳定性**：先用实机 1920×1080 帧校准 region、inset、圆形遮罩、锁定方向；测 SIFT 在目标机器上的延迟；加连续定位丢失的停手策略。未校准前不要写“固定坐标”。
3. **路线格式与执行器**：需要记录每段轨迹（或至少路点序列 + 朝向/按键持续）和点位动作；固定路线执行器要闭环取位、控制镜头/移动、到达判定、到点动作、每步新帧确认；A* 只在偏离/回原位时作为恢复，不是固定路线的主路径。
4. **闪光检测器**：优先经典 CV 候选 + 轻量学习校验（双视图/多帧确认），YOLO 的 shiny 只是候选补充；不要用 VLM 做高频暂停触发器。
5. **暂停/恢复状态机**：`TaskCoordinator.pause/resume` 是任务级暂停，不是本路线断点续跑；需要路线任务自己的 `WAIT_USER`/checkpoint 语义（详见 2.3）。

### 2.3 机制设计：固定路线执行器 + 闪光暂停 + 原位续跑

> 以下是机制设计，不是现在要写的代码；所有阈值均待实机数据标定，不构成未经用户同意的新规则。

#### 2.3.1 数据模型（最小版）

一条固定路线至少保存：

- `route_id` / `map_id` / 底图版本（底图 hash 或带 `source/version` 的元数据）；
- 起点（地图坐标、底图/传送点标识）、每段/每点：地图坐标或轨迹采样 `[(x_map, y_map, heading_deg?, t), ...]`；到点动作（停靠扫描/交互/无动作/传送/升降保持记录等）；该点的可重入性与完成条件；
- 分段编号、点编号、路线版本/作者/说明；
- 若做飞行/升降，保存按键保持/松开时间与顺序（水平坐标来自小地图，绝对高度不可直接读取；需要额外证据，先不要承诺全 3D）。

BsoGI 的 `bso_gi/navigation.Route/RouteStep` 目前是“格子寻路结果”，不是录制轨迹；要新增独立的 `RecordedRoute`/`RouteCheckpoint` 类型（或 schema 扩展），不要把低层 `RouteStep` 当成录制路线的完成品。底图像素坐标要能通过标定参数映射到 NavGrid 的世界/cell 坐标（`cell_size`/`origin`/scale），否则无法和 `NavGrid` 的 `elevation` 网格协同。

#### 2.3.2 路线任务状态机

```
IDLE
  → START_ROUTE（校验底图/路线/当前世界 HUD；必要时传送至起点并确认落点）
  → LOCATE（小地图定位 + 稳定帧）
  → FOLLOW_SEGMENT（按轨迹/路点闭环修正朝向+前进；每帧/短周期重定位）
  → ARRIVED（到达阈值 + 新帧确认）
  → POINT_ACTION（可配置：扫一圈/交互/无动作；每步新帧确认）
  → NEXT_POINT / 下一段
  → ROUTE_DONE
```

任意时刻并行一个**只读的** `FLASH_WATCH(frame)`（复用同一帧，不额外取帧）：

- 只在世界 HUD/小地图可见的有效帧上检测；菜单/加载/标题/黑屏/战斗全屏演出等帧跳过并清空短期历史（是否在战斗中暂停，按用户最终要求定；默认路线刷闪可先按 ok-ap 的“扫点/途经时检测”范围，不在菜单误触发）。
- 候选检测使用双视图（小地图/野外）各自的历史；同视图 2/3 帧确认（参考 ok-ap 的 0.65s 与位移上限，但必须用 BsoGI 实机帧重新标定）；两个视图的候选不互相确认；同一帧不重复计数。
- 每次确认只产生一个 handoff 事件；清空该点后的历史，防止同一次闪光每秒重复触发。

**暂停（HANDOFF）顺序**：

1. 一旦确认闪光（或检测到不可继续的定位/输入异常）立即置 `pause_requested`，**停止发新输入**；
2. 调用输入层 `release_all()`（`bso_gi/input/base.py` 已有方法）释放按住的键/鼠标，等待确认；若释放失败/窗口丢失，直接进入“请人工接管”的硬停，不继续任何动作；
3. 保存 checkpoint：当前段/点/阶段（FOLLOW/ARRIVED/POINT_ACTION 前或后）、最后可靠 `pause_pose`（底图坐标+朝向）、待完成的动作、路线版本、时间；保存最后一帧/确认框（本机 `logs/`；外部通知前按 UID 规则脱敏）；
4. 记录日志与叠加层提示：**“发现闪光奇波，已暂停。请手动完成星结；完成后按继续路线。”** 不按星键、不打开星结界面、不自动索敌、不自动捕捉；星结完全交给玩家；
5. 保持暂停态，不因“闪光图标从画面消失”就自动恢复——图标消失可能是玩家已处理、也可能移动/离开/误检。

**玩家手动完成后，显式“继续路线”**（GUI 按钮/热键；不是自动恢复）：

1. 取新帧，确认处于可操作的世界 HUD（不是菜单/加载/弹窗/战斗/星结界面）；不满足就停留在等待态并提示；
2. 小地图定位：需要连续稳定结果（次数/时间阈值待标定）；定位不到就**留在暂停态**，提示玩家站到主世界或重新选择路线；禁止盲走、禁止自动传送；
3. 与 checkpoint 比较：
   - **在暂停点附近**（按标定后的距离阈值）：直接恢复当前段的剩余步骤；如果暂停发生在某点的 `POINT_ACTION` 中且动作未完成，重做该点的动作（动作必须可重入），已完成则跳过；不重放已经确认完成的路径段。
   - **偏离暂停点但仍在原路线附近**：按 ok-ap 的“接回当前段（rejoin）”思想，从当前位置接回记录的轨迹/下一段；接回后重新到达行确认，不把“已离开”当作已完成。
   - **离得较远或无法接回**：用 `NavGrid` A* 从当前 pose 规划回 `pause_pose`（仅当网格/坐标标定可用）或沿录制轨迹反向短程返回；计算/执行期间每步新帧确认、随时可停；如果无可用网格/无底图/定位丢失，停止并向用户提供选择：**从头重跑当前子路线 / 取消路线**，不静默传送或静默从头跑。
   - **路线/底图版本变化**：拒绝继续，要求用户确认重新开始；不把旧 checkpoint 套到新地图。
4. 恢复后先重置闪光确认历史，避免刚恢复就因旧帧再次暂停；后续再次发现闪光，重新走完整暂停/交还流程。
5. 如果任务/程序在暂停期间重启：从磁盘读取的 checkpoint 只能作为候选；需用户确认当前位置/继续，不能自动恢复执行。

**异常/失败表**：

| 情况 | 行为 |
|---|---|
| 确认闪光 | 释放输入、保存 checkpoint、通知玩家；不自动星结 |
| 只有单帧/单视图候选 | 不暂停；继续观察（是否需要“只通知”由用户决定） |
| 释放输入失败/窗口消失 | 硬停并报警；不假定输入已松开 |
| 小地图丢定位 > 阈值 | 立即松键、原地停；连续丢失则暂停并提示，不能盲走 |
| 玩家未完成/未点继续 | 保持暂停，可一直等；不自动超时继续 |
| 玩家走了很远/无路可回 | 提示“从头重跑 / 取消”；不自动回滚或强制传送 |
| 回程中再次确认闪光 | 重新暂停，更新 checkpoint，不叠加自动动作 |
| 底图/版本/分辨率不符 | 拒绝路线，提示更新底图；不猜测坐标 |
| 路线点动作重复风险（采集/开箱等） | checkpoint 区分“前/后”，未确认前不重复消耗性动作；不确定则人工 |

#### 2.3.3 与现有 BsoGI 架构的衔接（不新增“自己的小规则”）

- 现有 `TaskContext` / `FlowEngine` 擅长固定 UI 步骤；大世界固定路线需要任务内循环（每帧/短周期帧输入），但**仍必须走截图→判断→输入→新帧确认**，不能变成“定时按 W 几秒”。
- 当前 `TaskCoordinator` 只允许一个活动任务，且其 `pause/resume` 是外部控制，不是任务内部检查点；路线任务在 `WAIT_USER` 时不能继续发输入，也不能让触发器/其他任务抢占。若要支持跨任务接管，需先实现单执行权 + 输入仲裁（见第 4 节），当前不做。
- 路线执行器失败/暂停的结果必须进入现有日志、失败帧和任务结果语义：暂停 ≠ done；取消/失败 ≠ 静默继续；用户可见下一步。

#### 2.3.4 依赖落地顺序（如果以后用户批准“大世界”）

1. **离线标定**：用现有 `logs/real`/截图或用户新录屏，校核小地图 ROI、锁定方向、SIFT 延迟、底图覆盖；先做静态位置回放，不启动游戏。
2. **静态底图 + 定位**：用 `map_learn` 采集底图；验证 `MinimapLocator.locate` 在已有帧/回放上的误差、丢失率；确定底图像素↔世界/网格标定（不能靠猜）。
3. **固定路线录制/回放**：先支持短路线、单段、步行；保存轨迹/朝向/按键；回放时只做定位闭环；暂不做 A* 自动绕障和飞行。
4. **闪光检测器离线评估**：单独采小地图/野外正负样本；先做离线混淆矩阵与误报回归；确认阈值/多帧窗口；不直接上实机暂停。
5. **暂停/交还/继续**：先做 dry-run 状态机（无游戏输入）与日志演练，再做真实路线；验证释放、checkpoint、显式继续、失败回退。
6. **恢复与回原位**：用 A* 或反向轨迹；先把“无路/定位丢失就停”的路径验通；之后再考虑飞行升降。
7. 每一步需用户确认；当前阶段停在文档，不改代码。

---

## 3. 桌面分身（Win32 CreateDesktop）可行性与 SendInput 关系

### 3.1 BsoGI 当前输入/抓图模型（事实）

- `bso_gi/capture/__init__.py` 自动抓图顺序：**WGC（窗口级，窗口被遮挡也能抓）→ DXGI（DesktopDuplication，桌面）→ mss（桌面）→ PrintWindow（GDI，D3D 常黑）→ BitBlt**；失败连续 3 次降级。WGC 只抓目标窗口客户区，但仍需本机能拿到 HWND；`bso_gi/win32/window.py` 通过 `EnumWindows` 枚举**当前桌面**的可见顶层窗口。
- `bso_gi/input/sendinput.py`：默认 SendInput；`SendInputBackend._check_focus()` 先检查 `api.is_foreground(hwnd)`，必要时 `try_set_foreground(hwnd)`，不在前台就抛 `InputError`；坐标按虚拟桌面归一化（`VIRTUALDESK`）。输入没有“目标窗口/hidden desktop”参数。
- `bso_gi/input/base.py` 有 `release_all()`；`postmessage` 后端存在但本游戏未证实，默认关；`gamepad` 模块存在。当前一条龙/流程只有单窗口、单桌面。
- 当前已验证路线：游戏在**当前桌面**、窗口化/无边框，抓图（优先 WGC）在前台/后台遮挡下可用；**输入必须让游戏回到前台**再 SendInput。这是目前所有任务可工作的前提。

### 3.2 Win32 CreateDesktop 的实际边界

- `CreateDesktopW` 在当前窗口站（WinSta0）创建桌面，并把桌面**分配给调用线程**；新桌面不自动可见/不可接收用户输入。要让别的进程在该桌面启动，通常要把 `STARTUPINFO.lpDesktop` 指到 `winsta0\\<Desktop>`（或让辅助进程自己 `SetThreadDesktop`；有窗口/钩子的线程不能再换桌面）。
- 同一窗口站只有一个**输入桌面**；`SwitchDesktop` 的官方说明是“使指定桌面可见并激活，使其能接收用户输入”。不激活的桌面不是输入桌面；用户键鼠不会进入它。
- `SendInput` 不是按 HWND 投递，而是把事件插入系统键盘/鼠标输入流，最终由当前输入桌面的前台窗口接收（Windows 的 UIPI 也要求调用方完整性级别不低于目标）。**宿主 BsoGI 进程在默认桌面调用 SendInput 时，事件不会定向到另一个非活动桌面里的游戏窗口**。即使 BsoGI 的 `_check_focus` 在另一个桌面找到窗口，`SetForegroundWindow`/`GetForegroundWindow` 是当前桌面的概念，也无法把输入送过去。
- 抓图同样跨不过去：`EnumWindows` 只枚举当前桌面；DXGI DesktopDuplication/mss 抓的是当前活动桌面；WGC 是窗口级、可能能抓被遮挡的同一桌面窗口，但**对“非活动 CreateDesktop 上的 D3D/Unity 游戏窗口能否持续出帧”没有现成保证**（未验证；不要假设）。PrintWindow/BitBlt 对现代 D3D 游戏本来就常黑，不能作兜底承诺。
- 因此：
  - `CreateDesktop` 建隐藏桌面 + 宿主 `SendInput`：**不可行**（除非切桌面；切了用户看不到原桌面，分身意义不在）；
  - `CreateDesktop` + 新桌面内放一个 Agent 自己发输入：输入仍受该桌面是否为输入桌面限制；要稳定接收键鼠仍需 `SwitchDesktop` 激活，或改走 `PostMessage`（本游戏未验证）——这条也要原型验证，不能先写进产品；
  - 若要“用户在默认桌面正常用键鼠，游戏在另一桌面/会话后台跑”，需要的是**单独的输入桌面/会话**，不是在同一窗口站建一个非活动桌面。

### 3.3 ok-ap 本地源码的“分身”其实是什么

- `ok/child_session/`：`launcher.py` 用 `WTSQueryUserToken` + `CreateProcessAsUserW` 把游戏/代理启动到 **Windows 子会话**；进程启动时 `lpDesktop = r'winsta0\\default'` 是**该子会话里的默认桌面**，不是宿主当前桌面里的新桌面。`host.py` 把 agent 启动项写进子会话用户的 Startup 文件夹。
- `ok/device/interaction_methods/child_session.py`：文档说明“每个调用都转发给 agent；agent 用 pynput 在子会话内输入；这里不触碰宿主的鼠标/键盘”。`src/interaction/child_session.py` 负责键位映射、按压计数、按键释放与输入锁。
- 子会话有自己的桌面/输入队列，宿主桌面继续可用；所以真正的“分身”隔离靠 **子会话 + 会话内 Agent/捕获/输入**。这不是 `CreateDesktop`，也不共享 BsoGI 的 SendInput 后端。代价是：要管理员/令牌、子会话 agent 生命周期、额外 Python 环境/启动项、RPC、清点/回收会话、窗口/标题匹配跨会话；比 CreateDesktop 重得多。
- 本地 ok-ap 源码中检索不到 `CreateDesktop/CreateDesktopW` 用法；不要把它当作 ok-ap 的实现方式。

### 3.4 结论与“要不要补”

- **当前结论：不做、不推荐用 CreateDesktop 冒充桌面分身。** 当前 BsoGI 的目标是现有全流程；单账号、本地客户端、SendInput 前台方案已验证。任何“离开前台也能控制”的承诺在 CreateDesktop 下对 SendInput 不成立；强做会导致“看起来有第二个桌面但游戏收不到输入/抓不到帧”，比没有更糟。
- 如果用户以后明确要求“后台分身/多开/同时用电脑”：先做**无游戏**的小原型验证（见 3.5 的检查表），再按结果决定是否走 ok-ap 的 **子会话 Agent** 路线；不要直接改正式代码，也不能移植 ok-ap 代码。成本与风险高，排在大世界之后也要谨慎。
- 可行的最小替代次序：
  1. 保持同桌面 + 窗口化/无边框 + WGC + SendInput 前台（现在）；
  2. 若只需要“抓图时不被遮挡”，WGC 已覆盖；不需要桌面分身；
  3. 若确实需要“用户在别的桌面工作、游戏继续跑”，评估子会话 Agent（独立立项）或第二台机器/虚拟机；不要试图用非活动 CreateDesktop + 宿主 SendInput。

### 3.5 若以后评估：只对假窗口做原型验证（不启动游戏）

建议的验证表（每项记录结果与失败原因，再决定是否投入）：

1. `CreateDesktop` + `SetThreadDesktop`/`lpDesktop` 启动一个无游戏、仅 GDI 的测试窗口；
2. 分别测试 `EnumWindows` 与 `EnumDesktopWindows` 能否拿到另一桌面的窗口；
3. 在该桌面非活动时，宿主 `SendInput` / `SwitchDesktop` 后的 `SendInput` 是否到达测试窗口（用窗口消息日志/按键回调确认）；
4. WGC、PrintWindow、BitBlt、DXGI 对非活动桌面窗口能否出帧（再换一个 D3D11 测试窗口）；
5. `release_all`/焦点切换在切换桌面后的行为；
6. 再决定是否值得走子会话 Agent 或放弃。

---

## 4. 「实时触发」与「辅助操控 → 开发者页」的重新定位

### 4.1 现状（15:47–15:54 快照；调研期间已变过多次）

**`bso_gi/tasks/triggers.py` + `configs/triggers.yaml` + `TriggerEngine`**

- 数据模型/条件：`state`（画面状态）/ `ocr`（OCR 关键词）/ `template`（模板）/ `yolo`（YOLO 类别，模型缺权重时无结果）/ `ai`（`ai_assist` 返回 click/key 且 conf 达门槛）/ `always` / `window`；支持 `any`/`all` 组合（`_eval_condition`，深度上限 4）。
- 动作：`run_task`（走 `coordinator.run(task, source="trigger")`，协调器忙返回 None 就跳过、不记冷却）、`key`（`Actions`/输入后端）、`click`（OCR 找文字或坐标，点击前抓帧；找不到文字记 miss）、`notify`（日志 + 事件/通知回调）。
- 轮询：后台线程按 `app.yaml` 的 `capture.trigger_interval_ms`（默认 50ms，下限 20ms）逐触发器评估；`interval` 是成功后的限频/冷却，`_last_fire` 记录成功，`_last_attempt` 仅在点击文字未找到时更新。**条件未命中的触发器每个 tick 会再次评估/抓图**（OCR/YOLO/AI 条件会反复耗 CPU；AI 条件可能反复请求模型）。`run_task` 忙时跳过；**`key`/`click`/`notify` 不经过协调器，不检查是否有活动任务，也没有共享输入锁**；`_get_input` 为每个 hwnd 建独立输入后端。
- **GUI（`tools/gui_tk.py` 15:51:48）已补齐新能力**：`实时触发` 页新增 `keywords / template / threshold / yolo_classes / yolo_model / ai_prompt / action_type / key / click_text / click_x / click_y / notify_msg` 等变量；`_trigger_collect_form()` 会把 `condition`/`action` 完整写入并保存。也就是说，普通用户现在可以从界面配出 `ocr/template/yolo/ai` 条件与 `key/click/notify` 动作，**不再只是 YAML 入口**。`configs/triggers.yaml` 于 15:53 更新为新版示例注释（含 OCR/template/YOLO/AI/key/click/notify 示例，全部注释关闭），文件仍是 `triggers: []`。
- `screen_state.detect_state(use_ocr=False)` 作为 state 条件默认检测器（模板/启发式，不含 OCR 兜底）；`ocr` 条件走 `Ocr`；`yolo` 走 `vision.yolo`；`ai` 走 `ai_assist`（未启用时返回 None）。
- `run_task` 与“一条龙/独立任务”共享唯一的 `TaskCoordinator` 运行权，因此**不能在一条龙运行中抢跑**；但 `key/click` 可以在活动任务运行时并行发输入——这是当前最大风险。

**导航 / 开发者页（`tools/gui_tk.py` 15:51:48）**

- 当前 WIP：主导航为 启动 / 实时触发 / 独立任务 / 一条龙 / 运行日志 / 环境检测 / 设置（7 项）；导航最下方另有「开发者」按钮。`_pages` 中 `developer` 挂 `_build_tools`，旧键 `tools`/`tool` 别名指向它；**原主导航的「辅助操控」已从此清单移除**。`gui_tk.py` 文件头也改成了“启动 / 实时触发 / 独立任务 / 一条龙 / 运行日志 / 环境检测 / 设置 / 开发者（导航最下面）”，与 AGENTS §一.3 的 8 页清单（含“辅助操控”）不一致。
- `_build_tools` 的全部内容仍是开发/维护工具：资源采集（抓底图/量坐标/找候选/打开 _raw）、模板与配置（采集进度/任务就绪度/核对配置/运行记录/打开模板目录/打开配置目录）、标定与自测（窗口标定/战斗标定/战斗自动分析/离线自测/靶机试跑/扫 Python）、录制与回放（开始录制/回放最近一次）、输出框。没有游戏内辅助功能（如自动拾取、实时格挡等）。

### 4.2 ok-ap 的分层做法（可借鉴的行为）

- **用户任务 / 触发任务 / 调试任务分开**：`src/tasks/trigger/` 的接管理解/小游戏/自动冲刺/自动跳过剧情/星结辅助是用户可在正常界面开启的“触发任务”，各自带独立开关与配置；`src/tasks/test/` 的调试任务通过 `self.visible = self.debug` 只在 `main_debug.py` 显示（`docs/dev/development.md`「调试任务只在 debug 模式露面」）；调优项以 `_` 前缀隐藏（`任务配置项的显示与隐藏`）。
- 触发任务的实时监控是**任务自己的循环/线程**（例如自动闪避有 60Hz 采样、去重、确认后才按键；星结辅助有三道闸门与点击冷却），不是“每 50ms 拼一个 OCR + 随便发键”的通用轮询。
- BsoGI 的 `TriggerEngine` 应借鉴这种“分工 + 安全门”，而不是把 ok-ap 的触发任务名字直接搬过来；具体任务是否做要用户批准。

### 4.3 重新定位建议

**A. 「实时触发」：保留页面（§一.3），但分普通/实验两层；新能力不能在无护栏时面向普通用户**

- 当前 GUI 已经能配置 `ocr/template/yolo/ai` 条件和 `key/click/notify` 动作；在以下护栏完成前，不建议把这些作为普通用户功能宣传或发布：
  1. **单执行器/输入互斥**：`TriggerEngine` 的 `key/click/notify` 必须与 `TaskCoordinator` 共享唯一输入权；有任务运行（含一条龙）时一律 `busy` 跳过，除非是任务内明确交接；不能让两个执行者同时投 SendInput。
  2. **失败退避与共享帧**：条件不命中也要按 `interval`（或单独失败冷却）退避，不要每 50ms 重复 OCR/YOLO/AI；同一轮多触发器共享抓图/识别结果；AI 条件要有独立限频/预算/失败冷却，且受 `ai.enabled`、本地 endpoint、UID 脱敏约束。
  3. **动作后确认**：`key`/`click` 后取新帧确认；文本点击未看到目标就等下一轮，不重复盲点；坐标点击要校验范围/前台/焦点；高风险步骤（星结、购买、开盒、体力消耗、放弃对决等）禁用触发器动作。
  4. **权限分层**：普通模式建议只保留 `state/always/window` + `run_task`/`notify`（空闲时整任务/通知）；`ocr/template/yolo/ai` + `key/click` 归“开发者/实验”，需要显式开发者模式。若用户明确要求普通模式可配这些，再按用户要求放开，但仍先补 1–3。
  5. **语义正名**：`TriggerEngine` 是“通用条件-动作规则引擎/空闲任务触发（实验）”，不是完整的 BetterGI 式前台实时接管；后者（自动拾取、闪避、小游戏等）需专门任务 + 输入仲裁，另行立项。
- 当前 GUI 已是完整表单；如收紧普通模式，必须同步在 UI 上分层和标注，不能只靠用户自觉。

**B. 「辅助操控 → 开发者」：方向对，但先解决与 AGENTS §一.3 的冲突**

- 当前 WIP 已把开发工具挪到导航底部「开发者」，主导航不再有“辅助操控”；这与 ok-ap 把调试任务只在 debug 模式显示、调优项隐藏的分层方向一致，也避免把模板/标定按钮当成用户辅助功能。
- 但 AGENTS §一.3 明文要求页面包含“辅助操控”，而 `gui_tk.py` 自身文件头也列了 8 个页面且现在是“开发者”而非“辅助操控”。需要 lead/用户明确后二选一：
  1. 若这是用户最新确认的信息架构：同步更新 AGENTS §一.3 的页面清单（以及 UI 测试/文档），把“辅助操控”正式替换为“开发者”（或保留一个只读入口）；不要让手册与代码长期不一致。
  2. 若尚未确认：恢复一个真正的“辅助操控”入口（当前没有经批准的用户辅助功能，就明确写“暂无游戏内辅助功能”，不是拿开发按钮凑数），把“开发者”作为独立底部入口；不要静默删除用户要求的页面。
- 普通模式不展示 `_build_tools` 的模板/标定/自测/录制回放按钮；开发工具保留在开发者页，供维护/采集使用；不新增未批准的用户辅助功能。
- 这与 ok-ap 的“用户任务 / 触发任务 / 调试任务分开”同方向；BsoGI 的 CLI/`--no-ui` 开发工具仍可从命令行使用，不必占普通用户主页面。

**C. 与任务内部 interrupt 的边界**

- `configs/flows/_common.yaml` 的 `interrupts`（家园等级提升、奖励弹窗、月卡、报刊等）是**任务内部**的页面识别与兜底，已经和当前步骤绑定；不要搬到 `TriggerEngine` 里，否则会出现“后台触发器 + 当前任务”同时点同一个弹窗。
- `TriggerEngine` 只处理跨任务/空闲时的调度与通知，或（开发者模式下）显式受控的实时小工具；不要让两个执行者同时对同一画面输入。

### 4.4 位置调整的判定表

| 项 | 当前（15:53 WIP） | 建议定位 | 是否现在改 |
|---|---|---|---|
| 实时触发页里的 state/always/window + run_task/notify | 有、默认空、run_task 协调器忙跳过；notify 已支持 | 保留为“空闲任务触发 + 通知”；文案讲清“只空闲时跑整任务” | 文案/说明需用户同意后改；当前不改 |
| triggers 的 key/click/ocr/template/yolo/ai | 引擎 15:50 已支持；GUI 15:51 已补齐编辑；key/click 绕过协调器、条件失败每 tick 重评、无共享输入锁、AI 无条件限频/脱敏 | 开发者/实验模式；普通模式先只跑 run_task/notify；先补输入互斥、失败退避、共享帧、动作后确认与 AI 护栏 | **当前 WIP 已向普通用户暴露；建议收紧，改动需 lead/用户确认** |
| 辅助操控/开发者页 | 当前 WIP 把开发工具移到导航底部“开发者”，主导航只有 7 项（无“辅助操控”）；与 AGENTS §一.3 的 8 页清单冲突 | 方向对：开发工具归开发者页；但需用户/lead 明确是否用“开发者”替换手册里的“辅助操控”，否则恢复真正的“辅助操控”入口（可如实写暂无功能） | 等确认后处理；不静默删页面、不新增功能 |
| 顶层导航 | 7 主页面 + 底部开发者（当前 WIP） | 以 AGENTS §一.3 与用户最新确认共同为准 | 不擅自再调整 |


---

## 5. 建议的推进顺序（等用户批准才做）

1. **当前目标优先**：按 AGENTS §〇 完成现有 full chain、真机验证、测试全绿、提交与打包；以上路线/桌面分身/触发器扩展都不进入当前版本。
2. 如果用户批准“学习型 CV/大世界”：
   - 先做离线底图/定位校准和闪光样本采集（不启动游戏；用已有帧/录屏）；
   - 先做经典 CV + 轻量学习校验的闪光检测（双视图/多帧/离线误报）；YOLO `overworld_v1` 另走标注/训练/评估，先影子模式；
   - 固定路线执行器先步行/短路线/单段；再接暂停交还与显式继续；最后才做回原位/A* 恢复；
   - VLM 兜底只在本地、脱敏、白名单、限频、可审计前提下逐步试验；不把 AI 当高频主判据。
3. 桌面分身：除非用户明确要求后台多开/同时用电脑，否则不立项；立项也先做假窗口原型，并优先评估子会话 Agent，不用 CreateDesktop + SendInput 当捷径。
4. 实时触发/开发者页：先确认“辅助操控 → 开发者”的导航改动是否已获用户同意并对齐 AGENTS §一.3；普通模式只保留空闲 `run_task`/`notify`；在输入互斥、失败退避、共享帧和新帧确认补齐前，实验条件/动作不要作为普通用户功能发布。

## 6. 参考与文件

- BsoGI：
  - [bso_gi/vision/yolo.py](../../bso_gi/vision/yolo.py)、[configs/yolo/models.yaml](../../configs/yolo/models.yaml)、[docs/YOLO.md](../../docs/YOLO.md)、[tests/test_yolo.py](../../tests/test_yolo.py)、[devtools/collect_yolo_samples.py](../../devtools/collect_yolo_samples.py)
  - [bso_gi/vision/ai_assist.py](../../bso_gi/vision/ai_assist.py)、[tests/test_ai_assist.py](../../tests/test_ai_assist.py)、[configs/app.yaml](../../configs/app.yaml)、[bso_gi/flow/engine.py](../../bso_gi/flow/engine.py)
  - [bso_gi/navigation/README.md](../../bso_gi/navigation/README.md)、[bso_gi/vision/minimap.py](../../bso_gi/vision/minimap.py)、[tools/map_learn.py](../../tools/map_learn.py)、[tests/test_navigation.py](../../tests/test_navigation.py)、[docs/research/NAVIGATION.md](NAVIGATION.md)
  - [bso_gi/capture/__init__.py](../../bso_gi/capture/__init__.py)、[bso_gi/capture/wgc.py](../../bso_gi/capture/wgc.py)、[bso_gi/input/sendinput.py](../../bso_gi/input/sendinput.py)、[bso_gi/input/base.py](../../bso_gi/input/base.py)、[bso_gi/win32/window.py](../../bso_gi/win32/window.py)
  - [bso_gi/tasks/triggers.py](../../bso_gi/tasks/triggers.py)、[configs/triggers.yaml](../../configs/triggers.yaml)、[tools/gui_tk.py](../../tools/gui_tk.py)、[configs/flows/_common.yaml](../../configs/flows/_common.yaml)
- OK-AP 本地（v0.11.3，`F:\ok-ap-http-update\data\apps\ok-ap\working`）：
  - `docs/dev/shiny.md`、`docs/dev/development.md`、`docs/dev/super_queue.md`
  - `src/image/shiny_detector.py`、`src/image/shiny_appearance.py`、`src/image/shiny_views.py`、`src/image/kibo_hunt.py`
  - `src/route/shiny_scheduler.py`、`src/route/base_scheduler.py`、`src/route/default_scheduler.py`
  - `src/tasks/trigger/auto_flash_defense_task.py`、`src/combat/flash_response.py`、`src/image/combat_flash.py`
  - `src/yolo/model_registry.py`、`src/core/detector/yolo_detector.py`、`src/core/detector/base.py`
  - `ok/child_session/launcher.py`、`ok/child_session/host.py`、`ok/device/interaction_methods/child_session.py`、`src/interaction/child_session.py`
- Windows API（只读检索）：[CreateDesktopW](https://learn.microsoft.com/en-us/windows/win32/api/winuser/nf-winuser-createdesktopw)、[SwitchDesktop](https://learn.microsoft.com/en-us/windows/win32/api/winuser/nf-winuser-switchdesktop)、[SendInput](https://learn.microsoft.com/en-us/windows/win32/api/winuser/nf-winuser-sendinput)；社区对非活动桌面收不到合成输入的实测讨论：<https://stackoverflow.com/questions/27841643/newly-created-desktop-doesnt-receive-keyboard-events>。
