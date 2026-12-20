# BsoGI 全量框架蓝图（先写清，再按顺序改）

参考来源（只借鉴行为/思路，不移植源码）：
- BetterGI（better-genshin-impact）：截图→识别→点击→确认的行为模型、遮罩、桌面分身（子会话 + RDP ActiveX + 会话内 agent）
- ok-ap（longer-sausage/ok-ap，本地 v0.11.3 源码）：任务注册/一条龙/超级队列、实时触发、YOLO 管线（battle_end）、经典 CV 专用检测器
- 桌面分身：MadeSpark/DesktopTwin、batvbs/DesktopTwin

## 0. 总体分层

```
GUI (Tk)  ├ 启动 / 实时触发 / 独立任务 / 一条龙 / 运行日志 / 环境检测 / 设置 / 开发者
          │
决策层    ├ F2 流程引擎（YAML flow）  ├ F4 一条龙协调器  ├ F5 实时触发引擎
          │
任务层    ├ F3 独立任务（珠子）：registry + Task 类 + param_schema + configs/tasks/*.yaml
          │
感知层    ├ F1 截图（WGC→DXGI→mss→PrintWindow→BitBlt）
          ├ F1 识别源并列：OCR(PP-OCR) / 模板匹配 / 颜色 / 形状 / YOLO / AI(VLM 兜底)
          │
执行层    ├ SendInput（前台，默认）/ postmessage（备选，未证实）/ 会话内 agent（桌面分身）
          │
数据/设施 ├ F12 日志·失败帧·回放·诊断   ├ F13 测试（单测/fake/replay_flow）  ├ F11 版本/更新
```

## 1. 框架清单与状态

| 编号 | 框架 | 目标 | 现状 | 参考 |
|---|---|---|---|---|
| F1 | 感知框架 | 一张截图多手段并列读画面；任一强证据成立；YOLO 泛化 + 经典 CV 兜速度 + OCR 管文字 | OCR/模板/颜色/形状已有；`vision/yolo.py` 骨架 + flow `type: yolo` 已接，无权重；`ai_assist.py` 已接 flow 兜底（多 provider，默认关） | ok-ap src/image、src/yolo；BetterGI |
| F2 | 流程引擎 | YAML 步骤：recognize→action→expect→branch/interrupt/skip_to；失败重试；截图为准 | 已有 `bso_gi/flow/`；`_common.yaml` interrupts（reward_popup / 月卡 / 报刊 / 家园升级 / 出货结算） | BetterGI 行为 |
| F3 | 独立任务 | 每颗珠子自包含：name/label/description/param_schema/default_enabled；`configs/tasks/<name>.yaml`；registry 注册一行即可被 GUI 显示 | 已有 13 个任务 + game_update + 16 个 beta 占位任务（默认停用，GUI 可见）；ParamSpec/param_schema 移到类上；隐藏 example/bridge/order_board/activity_daily | ok-ap tasks |
| F4 | 一条龙 | 把 enabled 且 order 里的独立任务串起来顺序执行；一次只允许一个活动任务；就绪门（title/loading/unknown→等；game_update 豁免）；失败 continue/defer；after_action | 已有 coordinator.run_pipeline + gui_cmd `run_pipeline`；10 步基本跑通，weekly_boxes 新判定待整条验证 | BetterGI 一条龙、ok-ap DailyTask |
| F5 | 实时触发 | 条件（state/ocr/template/yolo/ai/always/window + any/all）→ 动作（run_task/key/click/notify）；interval 限频；异常不崩 | 模型/引擎/GUI 已扩展；已加输入互斥（任务忙时可排队）、冷却、miss 退避、`trigger_stats` 状态行；AI 护栏待做 | ok-ap trigger 任务 |
| F6 | 大世界导航·路线 | 底图(map_learn)→定位(minimap)→NavGrid/A*→路线执行器（航点逐段，可 checkpoint/暂停/恢复） | 已接：`bso_gi/tasks/routes.py`（RoutePlan / RouteRunner / WorldRouteTask `world_route`：航点逐段、minimap 定位纠偏、到达确认、动作+截图确认、checkpoint/暂停/恢复/中断、传送）；`bso_gi/navigation/worldmap.py`（底图+标定换算）；`navigation/grid_builder.py`（底图→NavGrid）+ `navigation/astar.py`；示例 `configs/routes/example.yaml`、`configs/tasks/world_route.yaml`、`configs/app.yaml` 热键；`maps/` 尚无实机底图 | ok-ap route/patrol；BetterGI 地图 |
| F7 | 闪光检测·中断 | 路线中途发现闪光 → 暂停 → 记检查点 → 提醒玩家（星结交给玩家）→ 玩家「继续」→ 回原位/接回航段 → 续跑 | 已实现：`bso_gi/vision/shiny.py`（金色 HSV 检测 + 双帧确认 + ShinyWatcher，经典 CV，未用 YOLO 权重）；路线执行器闪光暂停→notify（事件 `shiny_pause`）→检查点 `paused_flash`→「继续路线」热键/按钮→回原位续跑；未实机验证 | ok-ap RoutePause、shiny_detector |
| F8 | AI 兜底 | 前面手段都失手才调 VLM：截图+上下文 → JSON click/key/wait/none → 点击 → 新帧确认；多 provider 顺序试；key 不入库；限频脱敏 | `ai_assist.py`（openai_compatible/ollama/anthropic/gemini）+ flow 钩子 + 单测完成；未用真实 key 实测 | — |
| F9 | 桌面分身 | 子会话 + RDP ActiveX（AxHost）连本机子会话 + 临时计划任务把程序送进子会话 + 会话内 agent（截图/SendInput）+ 文件 IPC | 探针验证全通（session 2、agent、shot/click、宿主鼠标不动）；**未上游戏**（要 1920×1080 重开 + 输密码） | BetterGI ChildSessionService、DesktopTwin |
| F10 | GUI | 8 页：启动/实时触发/独立任务/一条龙/运行日志/环境检测/设置/开发者；参数行自动生成；检查更新 | 已改：导航含开发者页、设置版本更新/配置方案/窗口适配/定时任务/数据统计/界面语言、触发下拉扩展、隐藏多余卡片、全局热键、计划任务、触发表状态行、运行记录导出、开发者页识别框开关/区域标定/截图/宏录制回放/流程导入导出；需重启后可见 | BetterGI / ok-ap GUI |
| F11 | 版本/更新 | `__version__`=1.0.0；设置→检查更新 比 GitHub release；打开下载页 | 已有；版本号已对齐 | ok-ap updater |
| F12 | 日志·诊断 | 失败存帧 logs/frames；replay；check_templates；diagnose_logs；session 记录 | 已有 | — |
| F13 | 测试 | 单测(fake)：test_flow/test_ai_assist/test_yolo/test_triggers/test_desktop_clone/test_gui…；replay_flow | 新增 test_automation_framework.py（80 项）、test_second_batch.py（51 项）、test_framework_batch3.py（失败策略/i18n/beta 任务）；其余见 all_checks | — |

## 2. 「先先后改」顺序

### P0 收尾（现在）
- 把上一轮三颗珠子（claim_rewards / order_board+home_base / pvp_phase）与 weekly_boxes 新判定在整条一条龙里再跑一遍，全 done
- all_checks 全绿后 commit + 打新版本

### P1 感知统一
- F1：大世界采样（已有 581 待标注）→ 标注 → 训 `overworld_v1.onnx` → flow 加 `yolo` 步骤
- F8：填 api key → 实测 AI 兜底一次（真实截图 → JSON → 点击确认）
- F5 护栏：触发 key/click 与一条龙输入互斥、miss 退避、AI 限频脱敏

### P2 大世界
- F6（框架已落地，待实机）：map_learn 采底图 → minimap 标定 → NavGrid → 路线执行器（checkpoint）
- F7（经典 CV 已落地，待实机/YOLO 权重）：shiny 检测 → 暂停/提醒/玩家星结 → 继续 → 回原位

### P3 桌面分身
- F9：`start --hold 3600 --width 1920 --height 1080` → 计划任务送 launcher → 验证 D3D 渲染/WGC/agent 输入 → 接进 App

### P4 打磨
- GUI 细节、文档、发布、打包（含 models/yolo、configs/ai_keys.example.yaml）

## 3. 约定
- 一切以截图为准；每步点后抓新帧确认；不假 done
- 未经同意不加功能；文档与 key 不进库

## 4. 功能全景（不止 F1–F13；按模块列全，状态：✅已有 / 🟡部分 / ⬜未做）

### A. 游戏内自动化任务（独立任务珠子，可单独跑也可挂一条龙）
| 模块 | 具体功能 | 状态 |
|---|---|---|
| 启动/登录 | 启动器开游戏、资源更新确认、重启确认、开始旅程、登录领月卡/签到 | ✅/🟡（月卡/每日签到/活动签到 beta 占位） |
| 领取 | 邮件全部领取、每日签到、月卡、等级提升奖励、活动签到 | ✅ 邮件；🟡 月卡/每日签到/活动签到=beta 占位，等级奖励已有自动关闭 |
| 家园经营 | 小篮子收取→货品出售、订单看板提交/刷新、耕作小屋一键收取、种子管理一键添加（高星优先）、一键收获、播种/浇水、加工、餐桌投喂 | ✅ 收取/出售/订单/种子；🟡 播种/浇水/加工/餐桌=beta 占位（餐桌步骤排除金色食物） |
| 委托·活跃 | 危机讨伐（难度 II 被阻截的路线、自动战斗、不领取结算、结算页返回）、奇波对决练习赛 PvP（放弃对决/退出挑战）、F5 活跃每日/周常领取与宝箱 | ✅ |
| 日常任务 | 每日委托（清体力）、周常任务、往厄残影、星临图志、成就领取 | 🟡 每日委托有任务类（默认停用）；周常/往厄残影/星临图志/成就=beta 占位 |
| 大世界 | 自动寻路（底图+小地图定位+A*）、传送锚点、矿物/树木/宝箱/奇波蛋采集路线、自动拾取、闪光奇波检测→暂停提醒→继续 | 🟡 框架已接（world_route 路线跑图 + 传送 + 采集/交互动作 + 闪光暂停/继续）；需实机采集底图与标定验证，自动拾取/采集物专用识别待做 |
| 战斗 | 回合制/自动战斗开关、技能释放（元素反应）、闪避、目标选择、逃跑、战斗后结算点击 | 🟡 自动战斗开关有 |
| 探索收集 | 探索度、图鉴、收集册、拍照点、解谜机关 | 🟡 beta 占位（菜单 OCR 导航到探索/图鉴并尝试领取） |
| 副本/挑战 | 秘境、材料本、首领、周本、限时活动关卡、活动兑换 | 🟡 beta 占位（导航到副本/活动入口） |
| 商店/经济 | 商店购买（周限购/值得买）、兑换所、素材兑换、抽卡、派遣/探索委托、合成/锻造/料理 | 🟡 beta 占位（导航到兑换所/周限购，只碰免费领取，不主动消耗货币） |
| 角色养成 | 升级、突破、技能升级、装备强化、奇波培养/进化、编队 | 🟡 beta 占位（打开角色养成页，未实机标定） |
| 社交 | 好友赠送/领取、公会/协会签到、助战 | 🟡 beta 占位（好友/协会页，赠送/签到 OCR 按钮） |

### B. 通用自动化框架（BetterGI 有的行为/框架）
| 框架 | 说明 | 状态 |
|---|---|---|
| 实时触发触发器 | 画面状态/OCR/模板/YOLO/颜色/AI/始终/窗口 → 动作：跑任务/按键/点击/通知；间隔、限频、互斥、退避、冷却、多条件 any/all、逻辑组合 | ✅ 基本 + 冷却恢复/失败退避/忙时排队/状态统计 |
| 定时/计划任务 | 每天定时跑一条龙（如 04:05）、定时重启、定时停止、cron 式计划 | ✅ 每日/每周 HH:MM 计划（`configs/schedules.yaml` + GUI + ScheduleRunner） |
| 游戏窗口管理 | 窗口绑定/选择、多开窗口列举、窗口失焦处理、分辨率适配（1920×1080 标定/缩放映射）、全屏/窗口化切换、前台/后台输入切换 | ✅ 点击坐标按客户区比例映射（1920 不变）、`window.title_match` 按标题选多开窗口、`remember_last` 记住 hwnd、最小化自动还原、失焦/最小化写日志 |
| 全局热键 | 启停热键（F9 开始/停止）、急停、截图热键 | ✅ F9 开始/停止一条龙（`app.yaml` hotkey 可配）；急停/截图热键待做 |
| 宏录制回放 | 录制鼠标键盘操作→回放（带截图确认） | ✅ `bso_gi/macro.py`：录制点击/按键/间隔/截图确认点到 `configs/macros/<name>.json`；回放逐步执行+确认帧；CLI `python -m bso_gi.macro` + 开发者页入口；默认关闭 |
| 脚本/自定义任务 | 用户自定义 YAML 流程/脚本、脚本市场、任务导入导出 | ✅ YAML 流程 schema 校验 + zip/json 导入导出（任务/流程/一条龙/全部），非法不改现状；脚本市场 ⬜ |
| 遮罩/识别框/调试 | 识别框叠加、OCR 调试、模板抓取器、截图对比、区域标定工具 | ✅ 开发者页：识别框叠加开关（默认关）、区域标定器（拖选/输入得到 x,y,w,h 复制剪贴板）、截图保存 |
| 通知 | 完成后 QQ/微信/邮件/钉钉/飞书 webhook 通知、失败告警 | ✅ 企业微信/钉钉/飞书/通用 webhook；事件过滤（task_done/task_fail/pipeline_done） |
| 桌面分身 | 子会话 RDP AxHost + 会话内 agent（截图/SendInput），不占宿主鼠标 | 🟡 探针通，未上游戏 |
| 会话内输入/后台输入 | SendInput 前台 / PostMessage / 驱动级（未做） | 🟡 |
| 掉线/异常恢复 | 崩溃检测→重启游戏→回到断点继续；卡死检测（画面长时间不变→ESC/nudge）；网络断开重连 | 🟡 RecoveryWatcher：窗口消失→重新 open_game、画面不动→ESC nudge；失败策略 `failure_policy`（retry/skip/stop）+ `logs/failures.jsonl` 聚合；断点继续/断网重连待做 |
| 无人值守 | 长时间跑批、多账号轮换、错峰调度、日志归档、远程查看进度（Web/手机） | 🟡 `bso_gi/unattended.py`：一条龙完成后按 enabled schedules 保持运行；失败自动重启（次数/冷却限制）；多开账号窗口用 `window.title_match` 选择；账号轮换登录/远程进度 ⬜ |
| 自动更新 | 检查更新/下载/安装 | 🟡 检查有 |
| 数据统计 | 每日收益统计、任务耗时统计、成功率、产出曲线、日志导出 | ✅ 任务耗时/结果记录（session.jsonl）、GUI 导出 CSV/JSON、`--export`；收益/产出曲线待做 |
| 配置管理 | 配置方案（多套配置切换）、导入导出、备份 | ✅ `bso_gi/profiles.py`：`configs/profiles/<name>/` 快照（app/onedragon/schedules/triggers/tasks/flows/macros 等），GUI 设置页新建/切换/删除/导出 zip/导入 zip，切换留备份；重启生效 |
| 多语言 | 界面语言 | 🟡 zh/en：`configs/ui.yaml` + 设置页切换（重启生效）；已覆盖导航/顶栏/开发者入口，业务页文案仍中文 |
| 性能 | 截图后端降级、识别耗时预算、低 CPU/GPU 模式 | 🟡 截图后端降级已有；flow 每步耗时写日志 + 单条耗时统计；预算/低占用模式未做 |

### C. 识别体系（学习型 CV）
| 手段 | 状态 |
|---|---|
| OCR(PP-OCR) / 模板匹配 / 颜色 / 形状 / 数字 / 状态 | ✅ |
| YOLO 检测（overworld：矿/树/宝箱/蛋/闪光/敌人/机关/传送/交互；battle_end 等） | 🟡 骨架+数据集采集，无权值 |
| 实例分割/关键点（人物/怪物血条/头像） | ⬜ |
| AI VLM 兜底（多 provider：OpenAI 兼容/Anthropic/Gemini/Ollama） | 🟡 代码完成，未实测 |
| 小地图定位、底图拼接(map_learn)、方向估计、NavGrid/A* | ✅ 零件齐全并接入 world_route（`vision/minimap.py`、`vision/worldmap.py`、`navigation/grid_builder.py`、`navigation/astar.py`、`navigation/heading.py`；需实机底图/标定） |
| 状态机 screen_state（title/loading/main_hud/home/reward/pvp/结算/活跃页…） | ✅ |
| 回放数据集与自动回归（replay_flow/frames/dataset 版本化） | ✅ |

### D. 工程/发布
构建 exe+zip、release/网盘分发、文档（README/AI_ASSIST/YOLO_TRAIN/FRAMEWORKS/OK_AP_GAP）、CI 测试 all_checks、日志/诊断工具、隐私（key 不入库、截图不入库）| 🟡 发布有 v1.0.0

## 5. 建议分期（等用户回来后再动手）
- 一期（现成基础）：P0 收尾 + 完善家园/委托已有点 + F5 护栏 + 定时任务 + 全局热键 + 通知
- 二期（学习型）：YOLO 标注/训练 → 大世界采集路线 → 闪光暂停 → 自动拾取/传送
- 三期：战斗、日常任务、商店、副本、活动
- 四期：养成/社交/无人值守/多账号/数据统计

## 6. 第一批自动化框架落地（2026-12-19）

配置文件：`configs/app.yaml`
- `hotkey.toggle_pipeline: f9`：开始/停止一条龙（热键被占用时不崩，日志提示冲突）。
- `notify`：`enabled` / `type`（wecom/dingtalk/feishu/generic）/ `url` / `timeout` / `events`（task_done、task_fail、pipeline_done 等）。
- `recovery`：`enabled` / `max_restarts` / `stall_seconds` / `poll_seconds` / `nudge_max` / `nudge_cooldown`；窗口消失按次数重新走 open_game，画面长时间不动按 ESC nudge。

计划任务：`configs/schedules.yaml`（GUI「设置 → 定时任务」可增删改启停；每天/每周 HH:MM，动作 `run_pipeline` 或 `run_task:<任务名>`；默认空列表；后台线程 `ScheduleRunner` 启动后每分钟检查一次，同日不重复触发）。

触发器：`bso_gi/tasks/triggers.py` 提供冷却剩余、上次触发、命中次数、失败退避、任务忙时排队；GUI 触发表逐行显示状态。

运行记录：任务结束写入 `logs/session.jsonl`；GUI「设置 → 数据统计」的「导出统计 CSV / 导出统计 JSON」可导出，命令行 `python -m bso_gi.session --export csv`。

## 7. 第二批框架落地（2026-12-20）

### 通用框架
- **配置方案**：`bso_gi/profiles.py`，目录 `configs/profiles/<name>/`；GUI 设置 → 配置方案（新建/切换/删除/导出 zip/导入 zip）；切换自动备份当前配置。
- **YAML 流程导入导出**：`bso_gi/flow_io.py`，支持任务/流程/一条龙/全部（zip/json），导入前校验 schema，非法不改现状；GUI 设置 → 流程导入导出 + 开发者页入口。
- **窗口/分辨率适配**：`bso_gi/input/coords.py`（1920×1080 参考坐标按客户区比例映射）；`bso_gi/window.py` 的 `pick_window_by_title`；`configs/app.yaml` 的 `window.title_match`（按标题选多开窗口）、`window.remember_last`（记住上次 hwnd）；最小化自动还原、失焦写日志。
- **宏录制回放**：`bso_gi/macro.py`，宏存 `configs/macros/<name>.json`；CLI `python -m bso_gi.macro`；开发者页可录制/回放；回放每步可截图确认（`frame_dir`）。
- **开发者页工具**：识别框叠加开关（默认关，`overlay.show_boxes`）、区域标定器（拖选得 x,y,w,h 并复制剪贴板）、截图保存、宏录制回放、流程导入导出。
- **无人值守**：`bso_gi/unattended.py`，`app.yaml` 的 `unattended` 段（enabled/stay_for_schedules/auto_restart/max_restarts/restart_cooldown）；一条龙结束有启用计划则保持运行；失败按上限自动重启一条龙；多开账号窗口通过 `window.title_match` 选。
- **每步耗时统计**：flow 引擎每个 step 写 `[耗时] 步骤 … ms`，并汇总共几步/最慢前三步。
- **多语言**：`bso_gi/i18n.py` + `configs/ui.yaml`；设置 → 界面 → 界面语言中文/English（重启生效）；目前覆盖导航、顶栏、开发者入口，业务页面仍中文。

### 稳定性（A）
- `bso_gi/failure_policy.py`：`app.yaml failure_policy`（enabled/task_retries/retry_delay/on_failure），单任务 `configs/tasks/<name>.yaml` 可用 `retry`/`max_retries`/`retry_delay`/`on_failure` 覆盖。
- 协调器一条龙：任务失败按策略自动重试（发 `retry` 事件）、`skip` 跳到下一个、`stop` 停止；最终失败汇总写 `logs/failures.jsonl`，并附在 `pipeline_finish` 事件 summary/stats。
- 卡死检测：RecoveryWatcher 画面连续不变 → 按 ESC nudge（有次数/冷却限制）；窗口消失 → open_game 重新拉起（有上限）。

### 游戏任务（C，全部 beta 占位，默认停用）
新任务在 `bso_gi/tasks/builtin/beta_tasks.py` 注册进 `bso_gi/tasks/registry.py`，每个都有 `configs/tasks/<name>.yaml`（`enabled:false`、`beta:true`）和 `configs/flows/<name>.yaml`（菜单 → OCR 文案入口 → 操作/领取），GUI 独立任务页可见，中文标题带「（beta）」：
- 家园：`home_planting`（播种）、`home_watering`（浇水）、`home_processing`（加工）、`home_dining`（餐桌，添加食物步骤排除「金色/传说/珍馐」）；
- 任务/签到：`weekly_tasks`、`abyss_shade`、`star_atlas`、`achievements`、`daily_checkin`、`monthly_card`、`event_checkin`；
- 探索/副本：`exploration_collect`、`dungeon_event`；
- 商店/养成/社交：`shop_economy`（只碰免费领取，不主动消耗货币）、`character_growth`、`social_association`。
- 现有 `daily_commission`（日常委托 清体力）保留独立任务，未加入一条龙。
- 这些 beta 流程靠 OCR 文案导航，未实机截图验证，跑不通会 defer 并写明哪一步没认到；放在独立任务页手动启用/启动，首次运行请人在旁边看着。

## 8. 第三批框架落地（2026-12-20）大世界导航与闪光中断

### 新增/改动文件
- `bso_gi/tasks/routes.py`：路线执行器与任务。
  - `RoutePlan` / `RoutePoint` / `TeleportPoint` / `MoveDefaults`：读取 `configs/routes/<name>.yaml`（format `bso-route-plan`）；point 用 `waypoint` 或 `world:[x,y]` 指定坐标，`action` 为 `move`（默认）/`collect`/`interact`（可带 `key`）/`teleport`；加载时校验重复 id、未知动作、缺坐标、world 与 waypoint 同时给、teleport 引用不存在、空 points → `RouteError`；`plan.version()` 为内容指纹。
  - `RouteCheckpoint`：保存/读取检查点（路线名/版本/底图版本/段索引/阶段/状态/待执行动作等）；`RouteRunner.load_resume` 在路线版本或底图版本不符时不恢复。
  - `RouteRunner`：逐段 minimap 定位 → 偏差纠正 → 到达 → 动作 → 截图确认；每段写日志；支持暂停/继续/中断；闪光暂停记 `paused_flash` 检查点 → 通知 → 等「继续」→ 回原位 → 续跑。
  - `WorldRouteTask`（name `world_route`，中文标签「大世界路线跑图」，参数 route/map/checkpoint/resume/flash）；缺底图返回 defer（reason `route_map_missing`）；`route_control()` / `request_route_continue()` 供热键与 GUI 使用。
  - 传送：先走到传送点触发位 → 按 M 打开地图 → 点传送点 → 点确认 → 关地图 → 用世界坐标确认到达。
- `configs/routes/example.yaml`：示例路线（4 段 + `home_hub` 传送点）。
- `configs/tasks/world_route.yaml`：任务配置（默认停用）。
- `bso_gi/navigation/worldmap.py`：`MapCalibration`（原点/米每像素/旋转；像素↔世界坐标）、`WorldMap`（底图 npz + map.json + grid.json，`locate` 返回世界坐标与朝向）、`build_grid_from_map`（按可走像素生成 NavGrid）。
- `bso_gi/vision/shiny.py`：`ShinyConfig`（亮金色 HSV 区间、面积、minimap 区域）、`ShinyDetector`（field / minimap 两视角，坐标带帧偏移）、`ShinyConfirmation`（连续多帧 + 位移门限，只确认一次）、`ShinyWatcher`。闪光检测用经典颜色 CV，未接 YOLO 权重。
- 接线：`configs/app.yaml` 加 `hotkey.continue_route: ctrl+alt+f8`、`notify.events` 加 `shiny_pause`；`bso_gi/config.py`（HotkeyConfig.continue_route、NOTIFY_EVENT_KINDS）、`bso_gi/tasks/coordinator.py`（`continue_route` 热键处理）、`tools/gui_tk.py`（热键条「继续路线」按钮/项、设置页热键项）、`bso_gi/tasks/registry.py`（注册 `world_route`）。
- 测试：`tests/test_world_route.py`（标定、WorldMap、底图→NavGrid→A*、配置校验与版本指纹、检查点往返、闪光检测/双帧确认、路线走点/动作/失败、闪光暂停→通知→继续→回原位→续跑、中断恢复/版本校验、传送、任务注册与热键/GUI 接线）。

### 需真实机器验证
- 底图与标定：用 `tools/map_learn.py` 实机采底图 → 填标定（原点/比例/旋转）→ 生成可走区域 → 写 `configs/routes/<name>.yaml` 实际航点。
- 小地图定位参数（区域、是否圆形遮罩、SIFT/ORB、内点数门限）需按实机小地图标定。
- 移动与转向（前进键按住时长、镜头转向的像素/度换算、朝向计数方向）需实机标定。
- 闪光 HSV 区间需实机确认不会把小地图上的金色图标/传送点误报为闪光。
- 传送点地图界面点击坐标与到达确认需实机标定。
- 重启 BsoGI 后确认设置页/热键条出现「继续路线」并实测热键。
