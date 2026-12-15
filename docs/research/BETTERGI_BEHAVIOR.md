# BetterGI 行为对照（只作思路参考，不移植源码）

参考仓库：`babalae/better-genshin-impact`（参考分支 `refactor/20260930`）。
本文只记录**行为/设计思路**和我们的对应实现，不复制 BetterGI 的代码、命名或文件结构。
实际对照时重点阅读了其 `Core/Recognition/RecognitionObject.cs` 的识别对象定义与公开行为
（ROI、模板阈值/多匹配/遮罩、OCR 包含/正则匹配、结果 `DrawOnWindow` 等），其余按公开
行为与我们的实测复现做行为级对照；网络/分支不可用时以行为描述为准，不做逐行翻译。

## 1. 识别模型与组合

| BetterGI 行为 | 我们的实现 |
|---|---|
| 识别对象是“可组合的识别条件”：每项有 ROI、名称/来源信息，模板项有阈值（默认 0.8）、是否彩色/灰度、是否使用遮罩、最大匹配数；OCR 项有包含匹配（全含/任一含）与正则匹配。 | `bso_gi/flow/schema.py` 的 recognize：`template`（name/threshold/region/scales）、`ocr_text`（keywords/regex/exclude/region/min_conf）、`state`、`numeric`、`always`。 |
| 多个条件通过 And/Or 组合，按“能命中即返回结果”的思路执行；命中结果包含位置、分数/文本，供后续点击与绘制。 | `engine.py::_recognize` 支持 `any` / `all`；`any` 采用稳定排序把 `ocr_text` 放在模板之前（**文字按钮优先 OCR，模板只兜底**），`all` 汇总结果。 |
| 文字按钮优先用文字识别，模板适合图形/图标（X、宝箱、篮子、勾选框）；只靠单一模板换 UI 就失效。 | 本轮把 `any` 里的 OCR 子项排前；commission `_click_text_or_template` 改为 OCR 文字框中心优先→模板兜底；菜单委托加 OCR 变体；claim 的活跃/全部领取改 OCR 主识别。 |
| 模板匹配结果不止一个时可返回多个结果（FindAll 语义），点击前要有明确结果对象。 | 我们的 `ctx.find/find_all/find_one` 与 flow 识别结果 `Hit(center, box, score, text)` 对应；无命中不盲点，写 `[没找到]`。 |
| 模板阈值为经验值，过低误匹配、过高换版本失效；需要用真实帧反复体检。 | `devtools/check_templates.py` / `devtools/replay_flow.py` 扫描真实帧阈值；`templates/anchors.yaml` 存阈值/尺度；失败自动存 fresh frame。 |

## 2. 识别失败 / 重试 / 等待 / 点击确认

| BetterGI 行为 | 我们的实现 |
|---|---|
| 等待不是一次调用：在超时内按间隔循环识别，直到命中；点击后重新抓帧/识别确认目标（不要拿旧帧继续）。 | `engine.py::_wait_recognize`：timeout/poll 循环，每轮 `frame(force=True)`；每步 action 后重新抓帧再判 `expect`，日志 `[没找到]/[未确认]/[确认]`。 |
| 点击一个识别结果前，先获得真实结果位置（模板框中心/OCR 文字框中心），移动到位置并考虑界面稳定；点击后确认页面变化。 | `_do_click`/`_do_action` 只点识别结果中心或显式 template/ocr 目标；点击后 `_safe_invalidate` + `expect` 确认；失败重试由步骤 retry/timeout 控制。 |
| 失败不会只等：有超时、重试次数、终止/继续策略；超时结果要能说明失败原因。 | `Step.retry/timeout/poll_interval`；失败返回 `defer` 写明步骤与原因；`all_checks` 检查。 |
| 意外弹窗可能打断任何等待，应在等待循环里先处理。 | `interrupts`：每轮先识别 interruption（家园等级提升、奖励/获得弹窗、月卡、报刊/财经）→ 执行 close/blank_click → invalidate → 继续原目标；max_times 限制。 |
| 未知弹窗：可按 Esc 关闭；但要限制次数、不能越退越远。 | 通用 fallback：目标持续未出现 → 可选 popup_close 模板（仅具体 flow 显式配置；通用默认关闭，避免误点页面右上角 X）→ ESC（每等待 2 次/全局 4 次）→ 点空白；日志 `[兜底] 目标没出现，按 ESC 试关闭 (第N次)`；页面切换等待 25-40s 可配。 |
| 真实失败现场要可回看。 | 引擎在识别超时/动作失败/expect 失败时 fresh frame 保存到 `logs/frames/*flow-fail-<flow>-<step>-*.png`，日志 `[截图]`。 |

## 3. 遮罩窗口 / 识别结果可视化

| BetterGI 行为 | 我们的实现 |
|---|---|
| 识别命中时可在游戏窗口上绘制识别框（模板框/文字框+文字），叠加层透明、置顶、不抢鼠标/点击穿透；识别项可配置是否绘制。 | 现有 `tools/gui_overlay.py` 是游戏窗口上的透明置顶点击穿透 HUD（文本状态）。本轮在 flow 引擎增加可选的识别结果发布钩子（`ctx.on_recognition`/`recognition_hook`），输出 `{flow, step, kind, desc, box, center, text, score}`；`Overlay` 增加识别框绘制入口（`set_recognition_boxes`，按窗口尺寸缩放，矩形+标签，透明点击穿透）。GUI 未注入钩子时不影响现有文字 HUD。 |
| 识别结果可视化只用于调试/观察，不应阻挡游戏输入。 | Overlay 使用独立透明顶层窗口 + `WS_EX_TRANSPARENT`；绘制层不参与识别/点击。 |

## 4. 一条龙 / 调度语义

| BetterGI 行为 | 我们的实现 |
|---|---|
| 配置组 → 任务列表按顺序执行；每项任务有自己的完成/失败结果；可配置失败继续或停止、完成后动作（如退出/通知）。 | `CoordinatesScheduler`/`OnedragonConfig` 顺序执行任务；任务返回 `TaskResult(done/defer/retry)`；一条龙按配置继续/停止、发通知/记录 session；`tests/test_onedragon.py`、`test_coordinator.py` 覆盖。 |
| 任务之间要有确定的起始状态；上一任务停在菜单/弹窗时，下一任务不能假设已在大世界。 | `coordinator._wait_game_ready` 等就绪；任务入口自行确认/进入目标页；commission `_open_hub` 现在先确认 ESC 菜单是否已开（菜单已开直接找委托，不再重复 ESC 关掉），`open_hub` 失败时记录轮数/点击次数；claim 只领邮件后以菜单/大世界状态收尾。 |
| 失败要可诊断：哪个任务/步骤、原因、快照。 | `session.jsonl` + `logs/frames`；`devtools/diagnose_logs.py` 汇总最近失败步骤与快照；`replay_flow.py` 回放真实帧。 |

## 5. 启动游戏 / 进入游戏就绪

| BetterGI 行为 | 我们的实现 |
|---|---|
| 启动/连接游戏后先等待标题、加载、进入可操作状态；轮询有超时与日志。 | `bso_gi/tasks/coordinator.py::_wait_game_ready`：识别 `title/loading/unknown` 为未就绪，默认 2s 轮询、超时 180s 可配；日志 `[等待]/[就绪]`，超时合成 defer 保留 `open_game`。 |
| 未就绪时不要在每个任务里各写一套等待。 | 由 coordinator 统一等待；任务只关心自己的入口状态（如 ESC 菜单/页面）。 |

## 6. 本轮失败对照与修复

| 现象（02:21~02:23 一条龙） | 行为根因 | 修复 |
|---|---|---|
| `claim_rewards` open_activity 没看到 activity_page | 流程仍包含活动页；用户要求暂时只领邮件；且活动页跳转被弹窗/菜单状态干扰 | `configs/flows/claim_rewards.yaml` 只保留 open_menu→open_mail→claim_mail；label/description 改「领取邮件」；claim 回调仍保留但不调用活动步骤。 |
| `home_base` sell 后 `sell_orders` 没看到订单看板；连续点到 `popup_close (1865,47)` | (1) 通用 fallback 默认点 `popup_close`，它是通用右上角 X，在出售页/菜单上会把正常页面关掉，导致后续退到 3D 家园；(2) 订单看板 OCR 关键词/区域/置信度太严，模板旧版与现 UI 不匹配 | 通用 fallback 默认不再点 popup_close（`template: ""`，仅具体 flow 显式配置）；订单看板 OCR 加变体（订单看板/看扳/看版/看）扩区域到 `[0,900,700,180]`、min_conf 降至 0.25；页面等待 30s；文本按钮 OCR 优先。 |
| `commission_activity` open_hub 第 1 轮菜单里找不到委托 → ESC → ESC 重新打开 → 点模板成功；随后难度 II 模板找不到、目标条目也没选到、ESC×3 后退回家园 | (1) 旧 `menu_btn_commission` 在现菜单仅 0.815 < 0.85，已从 015127 快照重裁（1.0）；(2) 菜单委托 OCR 读不出，已加 OCR 变体并降低 min_conf；(3) `_select_stage` 只认旧难度 II 模板，现 UI/版本不匹配 → 没选到难度后直接失败并 ESC 回退；(4) open_hub 成功条件/等待时间过短 | 新模板 + v2 + OCR 变体/多尺度/OCR 优先；`_open_hub` 默认 30s、菜单已开直接找委托、加载中不按 ESC；`_select_stage` 加 OCR 兜底（难度 II / 难度Ⅱ / II / Ⅱ）；失败文案带尝试次数；失败快照自动保存。 |
| 02:22 日志 `[兜底] … 点到 popup_close (1865,47)` 很多次 | 通用 X 模板误匹配页面关闭按钮 | 同上：通用 fallback 不再默认点 popup_close；保留 interrupts 对已知弹窗的特定关闭（房屋等级提升/奖励/报刊等）。 |

## 7. 自检/回归工具

- `devtools/replay_flow.py`：真实帧逐步扫描 flow recognize/action/expect，输出命中帧、最高分/阈值、坐标、未见步骤、expect 不可达步骤。
- `devtools/check_templates.py`：全部模板 × 真实帧最佳分 vs anchors 阈值，报低分与建议。
- `devtools/diagnose_logs.py`：扫最新 BsoGI 日志 + session.jsonl，汇总 defer/没找到/未确认/重试并关联快照。
- 三者已接入 `tools/all_checks.py --no-ui --fast`。

## 8. 全流程真实帧离线回归结果（2026-12-16）

用现有全部真实帧（`logs/frames/` 全部快照 + `logs/rec/v2..v5` + `logs/lead_*/r2_*/r8_*/b_*/g4_*/g5_*/game-*`，共 **372 帧**）跑：
`devtools/replay_flow.py --ocr-frames 60 --json logs/_replay_full.json`、`devtools/check_templates.py --quick --json logs/_tpl_full.json`、`devtools/diagnose_logs.py`。

### 8.1 结论（全流程离线回放）
- **372 帧覆盖下：没有任何 flow 步骤“未见命中”；没有任何 expect 等不到目标；flow 引用模板低分项为 0**（模板/OCR/颜色：可识别步骤全部命中）。
- 逐 flow：`activity_daily` 全步骤命中；`claim_rewards`（只领邮件）open_menu/open_mail/claim_mail 命中；`home_base` 全步骤命中（sell_orders 模板=1.000@r8_sellpage、OCR「订单看板」=0.997@(41,1020)）；`commission_activity` open_hub/crisis_phase/pvp_center/pvp_phase 命中；`order_board` 全命中。
- 颜色探针：`milestone_color_points` 在 228 帧有亮块候选（v2/f_0 的 40/60 亮盒已对齐 ±45px）；颜色判据已用 v2/f_0 校准。
- 02:21~02:23 失败根因已修：通用 fallback 的 popup_close 误点关闭页（已默认停用）；claim 只领邮件；难度 II 旧模板（已加 OCR 变体 + 选中颜色复核）；委托菜单旧模板（已重裁 1.0 + v2 + OCR 变体）；页面等待升 15-30s；订单看板 OCR 变体/区域/阈值已放宽。

### 8.2 实机下次重点补截画面（新 UI 版本敏感/模板待校准）
| 页面 / 步骤 | 说明 |
|---|---|
| 货品出售页（打开后、点订单看板前） | sell_page_title/sell_page_orders 来自旧截图；已靠 OCR「订单看板」兜底，建议新 UI 整屏重裁 |
| 委托首页（commission_page） | 模板最佳 0.706 < 0.86（lead_home_1）；flow 以 OCR「委托」为主，建议补新 UI 整屏 |
| 星协集会卡片页 / 危机讨伐列表 / 难度 II 选中态 | commission_difficulty_2 模板 0.585 < 0.82；已加难度 OCR 变体 + 颜色复核，仍需实机帧校准 |
| 奇波对决中心 / 多人对决 / 匹配 / PvP 暂停/放弃/退出 | pvp_center_card 0.604 < 0.88、pvp_pause 0.428；回放靠 OCR 变体覆盖，建议补整屏 |
| 家园收获弹窗 / 耕作小屋一键收取 | harvest_popup_close 0.711 < 0.85、home_collect_all 0.720 < 0.85；一键收取已 OCR 优先，弹窗建议重裁 |
| activity 周常选中页 / 已领取行 | 周常页由旧录屏覆盖；已领取颜色双保险需实机绿勾/灰底帧校准阈值 |
| 战斗结算/统计/自动战斗开关 | battle_stats_btn / settlement_decline / battle_auto_off 在 quick 扫描分数偏低；自动战斗已有绿弧颜色判定，建议补新 UI 结算页 |

> 说明：全量 replay 模板/颜色扫描全部 372 帧，OCR 抽 60 帧（`--ocr-frames 60`；全帧 OCR 过慢）；失败时 flow 引擎自动保存 fresh frame 到 `logs/frames/scheduler-flow-fail-<flow>-<step>-*.png`。`check_templates --quick` 的低分模板多为未进 flow 的旧模板（hud_skillbar 等），flow 引用模板在全量回放里已全部达到阈值。
