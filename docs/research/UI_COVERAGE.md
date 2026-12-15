# 一条龙 UI 覆盖核对（UI_COVERAGE）

> 2026-12-16 05:45（Asia/Shanghai）｜researcher｜只读调研，未改代码、未提交
> 检查对象：一条龙默认配置 `open_game → self_check → claim_rewards → home_base → commission_activity`；其中 `activity_daily` 是 `commission_activity` 的阶段三（`with_activity=true`），`order_board` 由 `home_base` 的 `order_board` 步骤内部调用（[onedragon.yaml](../../configs/onedragon.yaml)）。
> 素材：11 张 [logs/real](../../logs/real) 截图、录屏帧 [logs/rec/v2..v5](../../logs/rec)、失败快照 [logs/frames](../../logs/frames)（41 张）、较早的 clean 截图（`lead_*`、`r8_*`、`b_*`）、[BsoGI-20261216.log](../../logs/BsoGI-20261216.log)、[ACTIVITY.md](ACTIVITY.md)、[HOME.md](HOME.md)、[BETTERGI_BEHAVIOR.md](BETTERGI_BEHAVIOR.md)。
> 方法：人工看全部 11 张 real 与关键失败帧；对 v2..v5 + real + frames 共 **234 帧**跑项目 `Ocr().read()` 全图 OCR；用 `bso_gi.vision.match.find_one` + `templates/anchors.yaml` 的 `scales` 对候选模板做离线匹配；并与当前 flow、日志逐项核对。**判定分级：**
> - ✅ 目标在截图里看得到，模板/OCR 在当前帧上可命中并能定位；
> - ⚠️ 看得到/能命中，但有**过时模板、点击点偏、页面锚点歧义、误匹配、只有旧录屏**等风险（详见 §3）；
> - ❌ 现有素材里**没有该界面/状态**（不代表游戏里没有），或按当前实现必然找不到。

---

## 0. 结论速览

- **主界面大多可见且可定位**：委托首页、危机讨伐列表（LV.30/LV.80）、难度 II 选中态、被阻截的路线、单人挑战、奇波对决中心（地区挑战/多人对决）、练习赛、F5 日常/周常与已领取行、种子仓库、一键添加、家园中枢两篮等，在 11 张 real + 旧 clean 截图/录屏里都有清晰证据；多数模板在当前帧上命中（见 §2 的实测分数）。
- **2026-12-16 05:00–05:18 实机仍有 3 个直接阻塞**（不是「看不见」，而是「看见但认错/点偏」）：
  1. `home_base`：货品出售→订单看板的页面确认/点击链路。订单看板页实际已打开（失败帧可见），但 `order_board_title` 模板在当前 UI 上 **0 命中**（旧图 1.0），`_cb_ensure_board` 只认这个模板 → 判失败。
  2. `commission_activity`：难度 II 的模板能中，但点在**模板中心 (100,227)**，而 II 字形实际在 (80..112, 252..282)；点击落在空白，页面仍是 LV.80，随后自然找不到「被阻截的路线」。
  3. `claim_rewards`：`全部领取` 被点了 3 次，按钮仍在，0 次领取；没有任何截图证明是「没有可领邮件」「弹了确认框」还是「点到了没生效」。属于**成功判据/证据缺口**。
- **因难度 II 卡住，12-16 当日没有跑到**：开始委托、自动战斗、打开宝箱、不领取结算、二次确认、战斗统计、返回、再进委托、匹配/PvP、F5 活跃领取。这一段仍只有 **12-15 的 v3（1918×1056）/ v4（1918×1040）录屏**和旧日志，需按新 UI 复核。
- **素材里完全看不到的状态（❌）**：二次确认框「是否放弃领取奖励并结算？」、战斗统计面板、活跃「获得/点击下方空白处关闭」弹窗、邮件「全部领取」后的状态/确认框；`mail_confirm` 锚点至今 `have:false`。
- **11 张 real 补齐了 BETTERGI_BEHAVIOR.md §8.2 中的多项目**：委托首页、危机讨伐（含难度 II 选中态）、奇波对决中心/多人对决/练习赛、收获弹窗、一键收取/种子管理、种子仓库/一键添加、F5 周常/已领取。**仍未补**：货品出售（打开后）、订单看板、星协集会卡片页、开始委托、战斗/自动战斗、宝箱/结算/确认/统计/返回、开始匹配/PvP、邮件、ESC 菜单（当前版）。
- **素材质量**：`logs/rec/v2` 与 `v5` 是**桌面录制**（含 BsoGI 界面、OneNote/Explorer 等），不能用于模板/坐标验证；真正干净的游戏录屏只有 `v3`（1918×1056）和 `v4`（1918×1040）；11 张 real 是 ~1919×1077–1079；失败帧 1920×1080。
- **离线回放结论（BETTERGI_BEHAVIOR.md §8）与实机不一致**：回放说「全部命中、无缺步」，但 05:00–05:18 实机仍败在 ensure_board 与难度 II；原因是回放只看「命中」，不看**点击点是否落在可点元素上**、**是否跳到了正确的下一页**、以及**模板是否随 UI 变化失效**。其中引用了 v2 的亮盒作为颜色校准；v2 是桌面录制（OCR 未见活动页文字），这条校准依据建议再确认。

---

## 1. 证据清单与可信度

| 来源 | 实际内容 | 可用于 | 注意 |
|---|---|---|---|
| [logs/real](../../logs/real)（11 张，03:22–03:24） | 委托首页（地区委托 tab）、危机讨伐 LV.80/LV.30、奇波对决中心 地区挑战/多人对决、耕作小屋、种子仓库、收获物品弹窗、F5 日常 100/周常 80/周常已领取 | 当前 UI 的可视性、模板实测、F5 颜色/已领取 | 无 家园中枢/菜单/货品出售/订单看板/星协集会卡片页/战斗/邮件；分辨率 1919×1077–1079 |
| [logs/rec/v3](../../logs/rec/v3)（77 帧，1918×1056） | 委托→星协集会→危机讨伐→难度 II→被阻截的路线→单人挑战→开始委托→自动战斗→打开宝箱→不领取结算→结算/战斗统计→返回→F5 | 危机段全链路 + F5 弹窗前的画面 | 12-15 录制；3s 抽帧，缺二次确认框/统计面板/奖励弹窗；y 比例异于 1080 |
| [logs/rec/v4](../../logs/rec/v4)（38 帧，1918×1040） | 委托→星协集会→奇波对决中心→多人对决→练习赛→开始匹配→匹配中→PvP→暂停/放弃对决→DUEL DEFEAT→退出→F5 | 奇波对决段全链路 | 12-15 录制；y 比例异于 1080；f_84 有「是否放弃对决？」 |
| [logs/rec/v2](../../logs/rec/v2)（20 帧） | 桌面/BsoGI 等（OCR：OneNote/Telegram/燕云小助/BsoGI 助手） | 不用于 UI 覆盖 | **不是干净游戏帧**；没有本任务目标界面 |
| [logs/rec/v5](../../logs/rec/v5)（47 帧） | 桌面录制；前段是 BsoGI 启动/主界面，f_90 后夹有家园/种子/危机画面（f_114 种子仓库、f_120/126 收获弹窗、f_132/135 危机讨伐） | 仅作存在性佐证（home_seed_add 的模板裁自 f_114） | **含 BsoGI/桌面窗口**，不能做坐标/阈值验证 |
| [logs/frames](../../logs/frames)（41 张，1920×1080） | 各次失败瞬间；含 05:00 货品出售页、05:18 订单看板页、05:00/05:18 危机讨伐 LV.80（难度未切）、04:49 牧场收获弹窗、02:2x 旧流程失败、更早错误帧 | 失败根因、当前 UI 判据 | 失败帧是「任务返回时」的画面，可能晚于实际失败动作数秒；如 04:49 的弹窗已 settled |
| 较早 clean 图 | [lead_home_center_1.png](../../logs/lead_home_center_1.png)（家园中枢/两篮）、[r8_sellpage.png](../../logs/r8_sellpage.png)（货品出售）、[lead_orders_page.png](../../logs/lead_orders_page.png)（订单看板）、[b_mail_1.png](../../logs/b_mail_1.png)/[b_mail_2.png](../../logs/b_mail_2.png)（邮件）、[lead_menu.png](../../logs/lead_menu.png)/[b_esc_menu.png](../../logs/b_esc_menu.png)（ESC 菜单） | 家园、出售、看板、邮件、菜单的模板来源/旧 UI 证据 | 12-15 的旧截图；当前 UI 可能已变（订单看板模板已失效） |
| [docs/research/ACTIVITY.md](ACTIVITY.md) | 危机讨伐/奇波对决/F5 的逐帧、模板、缺口 #1–#15 | 旧录屏的详细界面事实 | §8 已列：确认框、统计面板、获得弹窗、周常已领取、战斗开局等缺口 |
| [docs/research/BETTERGI_BEHAVIOR.md](BETTERGI_BEHAVIOR.md) §8 | 372 帧离线回放「全部命中」+ §8.2 建议补截列表 | 交叉检查 | 回放不验证点击结果与落地页；其 v2 亮盒校准依据与 v2 实际内容不符，需复核 |
| [BsoGI-20261216.log](../../logs/BsoGI-20261216.log) | 05:17–05:18 的 claim_rewards / home_base / commission_activity 逐步命中与失败 | 当前实现行为、真实得分/坐标 | 最新一次实际运行（12-16 05:18）。 |

---

## 2. 覆盖矩阵

### 2.1 家园收取

| 步骤（目标） | 证据 | 当前定位实测 | 判定 / 备注 |
|---|---|---|---|
| 家园中枢（入口 + 页面） | 旧 clean：[lead_home_center_1.png](../../logs/lead_home_center_1.png)；当前日志 05:18:09–11 | `home_hub_title` 1.0 @(132,46)；日志：菜单点家园中枢 0.97 成功 | ✅ 可定位；**不在 11 张 real 内** |
| 篮1 / 篮2（两篮） | 同上；日志 04:49:54 / 04:59:22 / 05:18:14 | `home_hub_basket_buildings` 1.0 @(385,730)；`home_hub_basket_ranch` 1.0 @(1675,870)；运行中 0.97–1.0 | ✅ 可点；弹窗关闭见下 |
| 收获物品弹窗（关 X） | [harvest_popup.png](../../logs/real/harvest_popup.png)；[basket2_popup 失败帧](../../logs/frames/scheduler-flow-fail-home_base-basket2_popup-044957.png) 等 6 张；日志 04:49 | 标题 OCR `收获物品~` 0.94；`harvest_popup_close` 在 settled 帧 1.0 @(1865,247)；04:49:54 运行时命中 0.91 @(1865,320) 并点空；04:50:00 兜底改为点 OCR 标题（点标题无用） | ⚠️ 看得到但关闭动作不稳，见 §3-G10 |
| 货品出售页 | [sell_orders 失败帧](../../logs/frames/scheduler-flow-fail-home_base-sell_orders-050030.png)（05:00）；[r8_sellpage.png](../../logs/r8_sellpage.png)；日志 05:18:15–16 | `sell_page_title` 0.955；`sell_page_orders` 0.984 @(100,1000)；OCR：`我的背包` 1.0、`货品出售` 1.0、页底 `订单看板` 0.96 @(94,1041) | ⚠️ 页面可见；`sell` 的 expect 在**仍是家园中枢**时就命中 hub 的「订单看板」（05:18:16），页面锚点歧义 + 点击标签，见 §3-G2 |
| 订单看板页 | [ensure_board 失败帧](../../logs/frames/scheduler-flow-fail-order_board-ensure_board-051825.png)（05:18，页面已打开）；[lead_orders_page.png](../../logs/lead_orders_page.png)（12-15）；日志 05:18:25/32 | 当前帧 OCR：`订单看板` 0.99 @(43,25)、`订单上限` 1.0、`提交材料` 1.0、`总刷新次数` 0.96；模板：`order_board_title` **当前 None** / 旧图 1.0；`order_refresh_icon` 1.0 | ⚠️ 页面确实打开了，但当前实现**只认 `order_board_title`** → `_cb_ensure_board` 判失败，见 §3-G1 |
| 一键收取（耕作小屋） | [home_farm.png](../../logs/real/home_farm.png) | `home_collect_all` 1.0 @(1382,907)；OCR 未读出「一键收取」（只读到「自动领取收获物！」「耕作小屋」等） | ✅ 模板可定位；最新流程未走到（先被订单看板卡住） |
| 种子管理入口 | 同上 | `home_seed_manage` 0.987 @(1595,950)；OCR 未读出「种子管理」 | ✅ 模板；流程里的 OCR 词 `种子管/种子管理` 在该帧没读到，靠模板 |
| 种子仓库页 | [seed_warehouse.png](../../logs/real/seed_warehouse.png) | 标题 OCR `种子仓库` 0.994；`home_seed_add` 1.0 @(1696,949)；`待添加` 多个；**`一键添加` 未被 OCR 读出** | ⚠️ 页名/词表不一致，`添加` 会先命中 `待添加`，见 §3-G9 |
| 一键添加 | 同上 | `home_seed_add` 1.0 | ✅ 模板；最新流程未走到（当前只在订单看板之后才到种子段） |

### 2.2 活跃一条线（委托 → 危机讨伐 → 奇波对决 → F5）

| 步骤（目标） | 证据 | 当前定位实测 | 判定 / 备注 |
|---|---|---|---|
| 委托首页（地区委托） | [commission_home.png](../../logs/real/commission_home.png)；旧 v3 f_12 | `commission_page` 1.0；OCR `委托` 0.971、`地区委托` 0.996、底部 `该星协集会` 0.847 | ✅ 可定位；底部 `星协集会` 虽被 OCR 读成「该星协集会」，子串仍命中，日志点击成功（05:18:40） |
| 星协集会卡片页 | v3 [f_15](../../logs/rec/v3/f_15.png) / [f_18](../../logs/rec/v3/f_18.png) | OCR `星协集会`；`commission_crisis` 0.874 @(1263,786)（v3 f_18）；**11 real 里没有该页** | ⚠️ 仅旧录屏；新 UI 未验证，建议补整屏 |
| 危机讨伐列表 | [crisis_lv80.png](../../logs/real/crisis_lv80.png)、[crisis_lv30.png](../../logs/real/crisis_lv30.png)；05:00/05:18 失败帧 | `commission_crisis_title` 0.997；OCR `危机讨伐` 0.962、`推荐等级：LV.30` 0.997 | ✅ 可定位；列表行是动态的（出现 S 行、倒计时等） |
| 难度 II | [crisis_lv30.png](../../logs/real/crisis_lv30.png)（选中态）；[crisis-difficulty-fail-050045.png](../../logs/frames/scheduler-crisis-difficulty-fail-050045.png)、[crisis_phase 失败帧](../../logs/frames/scheduler-flow-fail-commission_activity-crisis_phase-051849.png) | `commission_difficulty_2` 在 LV.30 帧 0.919、在 LV.80 失败帧 **1.0 @(50,180,100,95)**；但模板中心 (100,227)，II 字形实际 (80..112,252..282) → 点空，颜色复核仍暗 | ❌ **按当前实现点不到**；见 §3-G3 |
| 被阻截的路线 | [crisis_lv30.png](../../logs/real/crisis_lv30.png)（第 2 行）；v3 f_27/30/33/36/42 等 | OCR `被阻截的路线…` 0.898 @(202,246,201,59)；RHS `单人挑战`/`多人挑战` 可见 | ✅ 可见且可 OCR；被 G3 阻断（仍是 LV.80 时该行不存在） |
| 单人挑战 | [crisis_lv30.png](../../logs/real/crisis_lv30.png) | `commission_single` 0.999 @(1486,881)；OCR 把「单人挑战」读成「单人桃战」0.773（用模板） | ✅ 模板可定位 |
| 开始委托 | v3 [f_42](../../logs/rec/v3/f_42.png) | OCR `开始委托` 0.953 @(1522,916)；`commission_go` 1.0 @(1494,944) | ⚠️ 只有 12-15 录屏；当日未跑到 |
| 自动战斗（开关/横幅） | v3 [f_57](../../logs/rec/v3/f_57.png)（OFF）、[f_60](../../logs/rec/v3/f_60.png) 起（ON） | OFF：`battle_auto_off` 1.0 @(1866,51)；ON：f_60/f_63/…/f_114 共 11 帧 OCR `自动战斗中`；ON 帧该模板 None | ⚠️ 只有旧录屏；当前帧/阈值未验证 |
| 打开宝箱 + 不领取结算 | v3 [f_126](../../logs/rec/v3/f_126.png) / f_129 / [f_132](../../logs/rec/v3/f_132.png) | OCR `打开宝箱` 0.998、`不领取结算` 1.0 / 0.998、`领取结算` 0.993（须排除）；`settlement_decline` f_126 1.0、f_132 None（动画态） | ⚠️ 只有旧录屏；模板对动画态不稳，OCR 是主判据 |
| **确认（二次确认框）** | **无任何截图/帧**（v3 的 3s 抽帧没有；ACTIVITY.md §8.15 说是手机拍照） | 代码全 OCR：`是否放弃领取奖励并结算` 等 + 区域 (820,420,1000,520) 的 `确认/确定`；无模板 | ❌ 缺证据；见 §3-G4 |
| 战斗统计 | v3 [f_141](../../logs/rec/v3/f_141.png) / f_147 / [f_150](../../logs/rec/v3/f_150.png) | 按钮：OCR `战斗统计` 0.995；`battle_stats_btn` f_150 1.0（f_141 None）；**面板本身未拍到** | ❌ 面板/关闭方式缺证据；见 §3-G5 |
| 返回 | v3 [f_150](../../logs/rec/v3/f_150.png) | `commission_return` 1.0 @(1687,943)；OCR `返回` 0.618（模板为主） | ⚠️ 仅旧录屏 |
| 再进委托 | v4 [f_6](../../logs/rec/v4/f_6.png) / [f_9](../../logs/rec/v4/f_9.png) | OCR `委托`、`星协集会`、`危机讨伐`；`commission_page` 0.978 | ⚠️ 仅旧录屏（v4，1040 高） |
| 奇波对决中心 | [pvp_region.png](../../logs/real/pvp_region.png)、[pvp_multi.png](../../logs/real/pvp_multi.png) | OCR 标题 `奇波对决中心` 0.997 / 0.992；`pvp_center_card` 在 pvp_region 1.0，但它实际是 **`地区挑战` 选中 tab**（375×70），在 v4 f_9/f_15 None | ⚠️ 页面可定位；模板命名/语义错位，见 §3-G13 |
| 多人对决 tab | [pvp_multi.png](../../logs/real/pvp_multi.png) | OCR `多人对决` 0.985；`地区桃战` 0.883（错字） | ✅ tab 可见；OCR 区域/变体需容忍「地区桃战」 |
| 练习赛 | [pvp_multi.png](../../logs/real/pvp_multi.png)；v4 f_15/f_18 | `pvp_practice` 0.999；OCR `练习赛` 0.992；`邀请好发`/`皇冕杯` 是 OCR 误读 | ✅ 模板/OCR 均可定位 |
| 开始匹配 / 匹配中 | v4 [f_21](../../logs/rec/v4/f_21.png)；f_27..f_48 | `pvp_start_match` 1.0 @(970,1002)；OCR `开始匹配`；f_27–48 OCR `匹配中`（8 帧） | ⚠️ 仅旧录屏；v4 的 y 坐标需 ×1080/1040 |
| PvP / 暂停 / 放弃 / 退出 | v4 [f_81](../../logs/rec/v4/f_81.png)、[f_84](../../logs/rec/v4/f_84.png)、[f_90](../../logs/rec/v4/f_90.png)、f_93 | `pvp_pause` 1.0；`pvp_abandon_btn` 1.0；OCR `是否放弃对决？` 0.973、`退出挑战` 0.997、`DUEL DEFEAT` 0.955 | ⚠️ 仅旧录屏；f_84 同时有暂停菜单项「放弃对决」与确认框，代码两种都轮询 |
| F5 日常/周常 tab + 领取行 | [activity_daily100.png](../../logs/real/activity_daily100.png)、[activity_weekly80.png](../../logs/real/activity_weekly80.png)、[activity_weekly_claimed.png](../../logs/real/activity_weekly_claimed.png) | `activity_page` 1.0；`activity_weekly_tab` 1.0；`activity_claim` 0.999（日常）/0.928（周常）/None（已领取，正确）；区域 OCR 抓到 2 个 `已领取` | ✅ 可见/可定位；日常「已领取」态无实机帧（只有周常），“领取后”结果/弹窗见 §3-G8 |
| F5 活跃度宝箱（20/40/60/80/100） | 三张 activity 图（底部）：daily 全浅蓝平盒；weekly80 20–80 金褐、100 灰；weekly_claimed 20–80 金褐、**100 有白亮光环 + 红点** | OCR 数字大量误读：`L00`、`TO0`、`S0`、`0`；`milestone_click_points` 精确匹配会丢档。`milestone_box_lit` 对 OCR 读到的盒位（daily 20/60/80/100、weekly80 20、weekly_claimed 80）全部 True（彩色像素占比 0.29–0.38，旧阈值 0.02）；已领/不可领盒也会被判亮 | ❌ 数字识别不完整 + 亮/灰语义已变（旧高饱和判据失效）；见 §3-G6/G7 |
| F5 下方「获得/点击下方空白处关闭」弹窗 | **无任何帧**（v3 f_228 还在显示可领按钮；11 real 只有静态页） | 代码：REWARD_TEXTS=(`获得`,`点击下方空白处关闭`,`恭喜获得`)，区域 (420,160,1100,520) | ❌ 缺证据；见 §3-G8 |

### 2.3 领邮件

| 步骤（目标） | 证据 | 当前定位实测 | 判定 / 备注 |
|---|---|---|---|
| ESC 菜单 / 邮件入口 | [lead_menu.png](../../logs/lead_menu.png)、[b_esc_menu.png](../../logs/b_esc_menu.png)；日志 05:17:56 | `menu_btn_mail` 0.999 / 0.998；当前日志命中 1.00 @(286,116) | ⚠️ 旧图可用；11 real/v2–v5/frames 里没有 clean 菜单画面 |
| 邮件页 | [b_mail_1.png](../../logs/b_mail_1.png)、[b_mail_2.png](../../logs/b_mail_2.png)；日志 05:17:58 | `mail_claim_all` 1.0 / 0.885；`menu_btn_mail` 1.00；页面：邮箱、全部领取、全部删除、全部邮件 31/1000、未读邮件 0 | ⚠️ 仅 12-15 旧图；日志 05:17:58 命中 `mail_claim_all` 1.00（说明当前 UI 仍可认）；无当前截图 |
| 全部领取（及结果） | 日志 05:17:59–05:18:07；**无截图** | 05:17:59 点 `mail_claim_all` (725,820)；05:18:01/03/05 三次复查按钮仍在（1.00→0.87→0.87）；05:18:07 完成、领取 0 次 | ❌ 不能证明是否成功；b_mail_1 的「未读邮件 0」可能是本来就无可领；见 §3-G11 |
| 邮件确认框/奖励弹窗 | **无任何截图/帧**；`anchors.yaml` 的 `mail_confirm` 仍 `have:false`；代码未引用 | 代码只按 `mail_claim_all` 消失判成功；`REWARD_REGION` 从 `claim_rewards.py` | ❌ 缺证据；见 §3-G11 |

---

## 3. 「找不到 / 认不出」清单与建议

> 证据列里链接是可直接打开的文件。建议优先级：G1–G3 是**当前实机阻塞**，先修；G4/G5/G8/G11 是**缺证据**，需补拍；G6/G7/G9/G10 是**识别不稳**；G12 是旧证据待复核；G13 是命名/语义问题。

| # | 界面 / 目标 | 现状与证据 | 缺什么 | 建议（OCR 词 / 颜色 / 模板 / ROI） |
|---|---|---|---|---|
| **G1** | 订单看板页（标题识别） | 页面 05:18:25 已打开：[失败帧](../../logs/frames/scheduler-flow-fail-order_board-ensure_board-051825.png)；OCR `订单看板` 0.99 @(43,25)、`订单上限`/`提交材料` 1.0、`总刷新次数` 0.96；`order_board_title` 当前 **None**，旧图 1.0；`order_refresh_icon` 1.0 | 当前 UI 的整屏/标题模板；`_cb_ensure_board` 的模板-only 判据 | 给 `order_board_title` 重新裁（只留标题，不要带背景；从 05:18 帧裁）；或在 `_cb_ensure_board` 接受 OCR「订单看板」（限定 top-left ROI 0,0,320,90）+ 唯一页词「订单上限/提交材料/总刷新次数」；`order_refresh_icon` 1.0 可当兜底锚点 |
| **G2** | 货品出售 → 订单看板（页面识别 + 点击目标） | 05:00 页可见：[失败帧](../../logs/frames/scheduler-flow-fail-home_base-sell_orders-050030.png)；`sell_page_title` 0.955、`sell_page_orders` 0.984、`我的背包` 1.0；日志 05:18:16 `sell` 的 expect 还在 hub 时就命中了 hub 的「订单看板」；05:18:17 点 OCR 标签 (89,1038) 后 1s 仍停在同一页同文字，expect 再把同页「订单看板」当成成功 | 「货品出售页 vs 订单看板页 vs 家园中枢」的唯一判别词；以及点击点（模板 vs OCR 标签） | 出售页确认：`我的背包`（1.0）+ `按涨幅进行排序`/`周获取上限`/`出售` 按钮；看板页确认：`订单上限`/`提交材料`/`总刷新次数`；**不要把 `订单看板` 当作到达下一页的证据**（hub 底栏和出售页左下角都有这个词）。跳转点击用 `sell_page_orders` 模板中心 (100,1000)（或直接点图标区），不要点 OCR 文字中心 (94,1041) |
| **G3** | 难度 II（点击） | 模板当前能中，但中心不是按钮：[失败帧](../../logs/frames/scheduler-crisis-difficulty-fail-050045.png)；模板 100×95，II 字形在模板内 (30..62,72..94)，命中框 (50,180,100,95)，实际 II 字形 (80..112,252..282)；点击 (100,227) 落空，颜色复核「仍偏暗」，之后找不到「被阻截的路线」 | 模板紧裁；到达 LV.30 的确认锚点 | 把 `commission_difficulty_2` 裁到 II 字形（约 33×23，去掉上方空白）；或按当前帧实际偏移，把点击点取在字形区域中心（实测需向下约 40px，不是固定坐标盲点）；点后用 OCR `推荐等级：LV.30` 0.997 或 `LV.30` 0.924 确认切换，再辅以选中圆圈/行亮度颜色复核。现有的 `难度 II/II/Ⅱ` OCR 变体保留（`推荐等级：LV.80` 作为负判据） |
| **G4** | 不领取结算后的二次确认框（「是否放弃领取奖励并结算？」→ 确认） | 无任何帧/图；仅代码（[commission_activity.py](../../bso_gi/tasks/builtin/commission_activity.py) 的地区/全屏 OCR）与 ACTIVITY.md §8.15 的手机照片估算；OCR 词表：`是否放弃领取奖励并结算`、`确认/确定`、区域 (820,420,1000,520) | 一张实机截图（弹窗 + 按钮）；模板 | 补拍后加 `giveup_confirm.png`/`giveup_cancel.png`；OCR 用完整句 + `提示`，别在全局裸匹配「确认」（危机讨伐列表里有「已确认目标」S 行会误命中）；确认按钮应在右、绿色/亮色，位置按当前 UI 校准 |
| **G5** | 战斗统计面板 | 只有按钮：v3 [f_141](../../logs/rec/v3/f_141.png) OCR `战斗统计` 0.995；`battle_stats_btn` f_150 1.0；**面板打开态、关闭按钮、返回按钮无帧**（ACTIVITY.md §8.6 已列） | 面板截图（开/关）与关闭方式 | 补拍后确认：面板是否点「战斗统计」再点即可关、是否有 X/返回；OCR 可加 `伤害统计`、`队伍`、`MVP`、`战斗统计`、`关闭`、`返回`；加 `stats_close` 模板；保留「按钮与返回同时回到画面」的校验 |
| **G6** | 活跃度宝箱数字（20/40/60/80/100） | [activity_daily100.png](../../logs/real/activity_daily100.png)、[activity_weekly80.png](../../logs/real/activity_weekly80.png)、[activity_weekly_claimed.png](../../logs/real/activity_weekly_claimed.png)；区域 OCR 读成 `L00`/`TO0`/`S0`/`0`；`milestone_click_points` 精确字符串匹配会只留下部分档位（如 weekly_claimed 只读到 20、80） | 当前 UI 数字的稳定 OCR；以及能区分 5 个盒子的位置关系 | 对 (650,975,1220,105) 先放大 2×再 OCR；对常见误读做规范化（`L00`/`TO0`→`100`、`S0`→`60`、`0`→`40`，结合实测 x 槽位 794/1006/1216/1426/1638 归位）；x 槽位只用于归位/校验误读，**不用于盲点**；若数字读不稳，改用颜色/红点 + 截图前后对比确认可领；不要在没有“可领”证据时点 |
| **G7** | 活跃度宝箱「亮/可领」颜色 | 当前 UI 与 v3 不同：weekly_claimed 只有 100 号是**白亮光环 + 右上红点**，20–80 是金褐平盒；daily100 全浅蓝平盒；weekly80 的 100 是灰盒。离线 `milestone_box_lit` 对 OCR 读到的盒位（daily 20/60/80/100、weekly80 20、weekly_claimed 80）全部 True（色像素比 0.29–0.38，旧阈值 0.02）；`milestone_color_points` 还误报 (1786,1041)/(716,1066) | 新 UI 的「可领」颜色/模板；已领盒样式 | 把「白/黄亮环 + 右上红色角标」作为可领证据之一（例如 `R>170 & G<100 & B<100` 的红点 + 盒 ROI 内亮环占比），同时用 OCR/模板/截图前后对比复核，不能只凭单一颜色或模板低分判定「没有/不可领」；为「金褐已领」「浅蓝已领」「亮环可领」各采样式模板；旧 `min_ratio=0.02` 需按新图重标；`milestone_color_points` 的候选限制在 5 个槽位 ROI 并过滤宽度；点后以「红点/光环消失」并结合下一帧确认，不要以「高饱和消失」为唯一判据 |
| **G8** | 活跃领取/开盒后的「获得」弹窗 | 无帧；v3 f_195–228 只拍到可领按钮；全 234 帧找不到 `点击下方空白处关闭`/`恭喜获得`；ACTIVITY.md §8.1 已列 | 实机弹窗截图（文本、位置、关闭方式） | 补拍：OCR `获得`/`恭喜获得`/`点击下方空白处关闭`/`确认`；确认是点文字还是点空白/按钮；若与代码 REWARD_REGION (420,160,1100,520) 不符，调区域；加 `reward_popup_close` 模板（若存在 X/确认） |
| **G9** | 种子仓库页 / 种子管理 / 一键添加 | [seed_warehouse.png](../../logs/real/seed_warehouse.png) 标题实际是 `种子仓库` 0.994；`home_seed_add` 1.0；`待添加`×多个可被 OCR 读到；`一键添加` 反而没被 OCR 读出；flow 的 `seed_manage`/`seed_add` 目前词表有泛词 `添加`（不含 `种子仓库`） | 正确的页锚点；避免泛词误命中 | `seed_manage`/`seed_close` 判页加上 `种子仓库`（top-left/中间，或全屏）和 `优先播种高星种子`；把泛词 `添加` 改成 `一键添加`（并 `exclude/不含 待添加`）；当前 OCR 读不出 `种子管理`/`一键添加`，可用 `home_seed_manage` 0.987、`home_seed_add` 1.0 作为手段之一，并与放大区域 OCR/颜色/截图复核：模板失配不等于画面没有，但命中的模板中心也必须落在按钮上 |
| **G10** | 收获物品弹窗关闭（两篮 / 一键收取） | 帧里有 X：[harvest_popup.png](../../logs/real/harvest_popup.png)；04:49 失败帧 044957..045006；模板在 settled 帧 1.0 @(1865,247)，运行中 0.91 @(1865,320)；随后兜底点 OCR 标题（无效），最后空白点击才关掉 | 稳定的关闭动作；等待动画；点击目标 | 打开弹窗后等 0.3–0.5s 再匹配；限定 ROI (1800,200,120,140)；0.91 且位置漂移的命中不可直接点，先换 ROI/等待/重试后用模板、标题 OCR、颜色多手段复核；成功时模板命中中心 (1865,247..261)；`basket*_popup` 的点击目标用 X 模板（或点 (960,900) 空白），**不要点「~收获物品~」标题文本**；模板失配时也不能直接判弹窗不在，用标题/画面确认存在后再关 |
| **G11** | 邮件「全部领取」结果与确认 | 日志 05:17:59 点 (725,820) → 05:18:01/03/05 三次按钮仍在 → 0 次；[b_mail_1.png](../../logs/b_mail_1.png) 显示 `未读邮件 0`；无当前邮件截图、无 `是否...`/`确认`/`获得` 帧 | 当前邮件页、点击后状态、是否有一次确认框/奖励弹窗；`mail_confirm` 至今未采 | 先补拍：邮件页（当前 UI）、点「全部领取」后 1–2s 的截图。OCR 词：`邮箱`、`全部邮件`、`未读邮件`、`收藏邮件`、`全部领取`、`全部删除`、`确认`、`取消`、`获得`、`恭喜获得`。成功判据不要只用「按钮消失」：可结合 `未读邮件 N` 变化/弹窗出现/按钮变灰；若 `未读邮件 0` 且无奖励可领，应算“无可领”（不要重试 3 次）；如果实机确实有确认框，采 `mail_confirm.png` 并接入流程 |
| **G12** | 战斗段（开始委托/自动战斗/宝箱/结算/统计/返回）当前版本的证据 | 目前全靠 v3（1918×1056）：开始委托/自动战斗/不领取结算/统计按钮/返回都有；但 12-16 当日卡在难度 II，未拍到当前帧。`settlement_decline` 在 v3 f_132 还出现模板 None（OCR 0.998 仍可）；`battle_stats_btn` 在 f_141 None（OCR 0.995） | 当前 1920×1080 的 6 张关键帧 | 修好 G3 后按流程补拍：开始委托页、自动战斗 OFF/ON、打开宝箱、不领取结算按钮、二次确认（G4）、结算+统计按钮、战斗统计面板、返回；用这些重标 `battle_auto_off`、`settlement_decline`、`battle_stats_btn`、`commission_return` 的阈值/ROI；OCR 词：`自动战斗中`、`击败当前敌人`、`前往调查`、`打开宝箱，领取任务奖励`、`不领取结算`、`战斗统计`、`返回` |
| **G13** | `pvp_center_card` 名不副实 | 模板 375×70 实际是**地区挑战选中 tab**；[pvp_region.png](../../logs/real/pvp_region.png) 1.0；v4 f_9/f_15 None；页标题 OCR `奇波对决中心` 0.997/0.992 才是真正的页面锚点 | 命名/语义；地区挑战 tab 的专用名 | 改名为 `pvp_tab_region`（或重裁为真正的中心卡片）；页面确认用 OCR `奇波对决中心`；OCR 变体加 `地区桃战`；不要用 `pvp_center_card` 判断「到了奇波对决中心」 |
| **G14** | 星协集会卡片页当前 UI | 只有 v3 f_15/f_18（`commission_crisis` 0.874）；11 real 没有该页；05:18 实机只从「委托」OCR 点到「危机讨伐」卡（成功） | 当前 1920×1080 的星协集会页截图 | 补拍；保留 `commission_crisis` 模板（当前阈值 0.82 命中 0.874），OCR 变体「危机讨伐」已可用；若卡片布局变化需重裁 |

### 3.1 实测 OCR 读法（234 帧扫描 + 关键帧）

- **读得稳，可直接用于判页/定位**：`委托`、`地区委托`、`危机讨伐`、`推荐等级：LV.30` 0.997、`被阻截的路线…` 0.898、`打开宝箱`、`不领取结算`、`战斗统计`、`奇波对决中心`、`多人对决`、`练习赛`、`种子仓库` 0.994、`优先播种高星种子`、`已领取`（区域 OCR 抓到 2 行）、`日活跃度`/`周活跃度`、`订单看板`（看板页 0.99）、`订单上限`/`提交材料`/`总刷新次数`、`我的背包`。
- **能读但有错字**：`单人挑战`→`单人桃战` 0.773；`地区挑战`→`地区桃战` 0.922/0.883；`星冕杯`→`皇冕杯` 0.843；`邀请好友`→`邀请好发` 0.887；`星协集会`→`该星协集会` 0.847（子串仍命中）。→ 这类文字按钮用 OCR + 模板/放大区域复核；关键词可加「桃战」变体，或用邻近稳定词（如 `多人挑战`、`多人对决`）辅助。
- **读不出 / 漏读**：`一键收取`、`种子管理`、`一键添加` 在 11 real 全图 OCR 里都没读到（但模板分别 1.0 / 0.987 / 1.0）；盒子数字读成 `L00`/`TO0`/`S0`/`0`；`返回` 在 v3 f_150 只有 0.618（模板 1.0）。→ 换区域放大、模板、颜色等其它手段复核；不能因为 OCR 没读到就判画面里没有。

---

## 4. 跨界面问题（比单点识别更值得先改的）

1. **页面锚点必须唯一**：现在多条 expect 用了出现在多页的词，造成「同页自证成功」：
   - `sell` / `sell_orders` 的 expect 都含 `订单看板`；但 hub 底栏（(1541,1005)）和货品出售页左下（(94,1041)）都有该词；`我看板` 行在出售页与看板页都会命中 → 05:18 的 `sell_orders` 实际没跳转却通过。建议把「出售页=我的背包/按涨幅」「看板页=订单上限/提交材料/总刷新次数」分开。
   - `basket*` 的 expect 含 `家园中枢`，只要点击后仍在家园中枢即可通过（04:49 已验证）；若要点完弹窗再确认，应等「收获弹窗出现或消失」而不是利用 hub 的持续可见文字。
   - `确认` 太泛：危机讨伐列表有「已确认目标」S 行；建议只在确认框上下文/区域内用完整句「是否放弃领取奖励并结算」+ 右按钮。
2. **模板中心 ≠ 可点元素**：`commission_difficulty_2` 是典型（100×95 里 33×23 的 II 字在底部）；`harvest_popup_close` 也出现过 0.91 的偏移命中（(1865,320) vs 正确的 (1865,247)）。规范：小模板只裁元素本身；低分/位置不稳的命中不可直接当点击点，先换手段复核；点击时用页面元素中心（或按当前帧实测的偏移），不要只看模板分数。
3. **OCR 优先于模板的代价**：引擎 `any` 会把 `ocr_text` 排在模板前（引擎注释如此）。OCR 会把 `单人挑战`→`单人桃战`、`地区挑战`→`地区桃战`、`星冕杯`→`皇冕杯`、`邀请好友`→`邀请好发`，还读不出 `一键收取`/`种子管理`/`一键添加`，却会把 `待添加` 读成命中 `添加`、`已确认目标` 命中 `确认`。按规则文字按钮 OCR 优先；但 OCR 读不出/读错时要换手段复核（模板、放大后的区域 OCR、颜色），不能把 OCR 失配判成「没有」，也不能让泛词命中。`一键收取`/`种子管理`/`一键添加` 当前 OCR 读不出，需要用模板/区域 OCR/颜色多手段确认；`待添加`、`已确认目标` 这类字要用「含/不含」约束排除。
4. **颜色语义随 UI 版本变了**：v3 的亮蓝紫盒 → 当前（12-16）的「金褐已领/浅蓝已领 + 白亮环+红点可领」。`milestone_box_lit` 的旧阈值/高饱和判据在 OCR 读到的已领/未达成盒位上也**全为 True**，`milestone_color_points` 有误检。不要沿用 v2/v3 的颜色校准；用 11 real 重标（尤其 weekly_claimed 的 100 盒）。
5. **分辨率/缩放**：clean 帧有 1918×1056（v3）、1918×1040（v4）、1919×1077–1079（real）、1920×1080（frames）。各模板靠 `scales` 多数可命中（real 上实测），但 y 方向 1040→1080 的 3.8% 差和 1056→1080 的 2.3% 差会让点击坐标/几何判断偏移；v4 的坐标需要换算，不要把 v4 的坐标直接用于 1080 点击。`order_board_title` 的失效不是分辨率（旧图同为 1920×1080），是 UI/背景变了。
6. **v2/v5 不能当 UI 依据**：它们是桌面录制；v5 的 OCR 里混有 BsoGI 的「危机讨伐→奇波对决→F5活跃领取」等字符串，容易把 GUI 文本误当成游戏 UI 命中。只有 v3/v4 + 11 real + 旧 clean 图 + frames 可用于检测；v2/v5 的 OCR 混有应用文字，若引用其亮盒/坐标做校准，需确认那一帧里确实是活动页。
7. **离线回放 ≠ 实机**：回放证明「有命中」，不证明「点击生效/进对页面」。本轮 05:00–05:18 的 ensure_board（命中 OCR 但模板没中）、难度 II（模板中但点空）、mail（模板中但结果不明）都不在回放的结论覆盖内；应当以 `logs/frames` 的失败帧 + 最新日志为准。
8. **最新实机没跑到的段**：`commission_activity` 05:18 因 G3 停在危机讨伐；`home_base` 因 G1/G2 停在订单看板；所以 12-16 当日没有对「战斗/结算/统计/PvP/F5 领取」的新验证。`activity_daily` 在当日 05:18 未执行（只在 `commission_activity` 阶段三，而 commission 未完成）。不要把 11 real 的静态页验证当成这些动作已验证。

---

## 5. 建议补拍清单（按优先级）

1. **P0 当前阻塞相关**
   - 订单看板页当前 1920×1080（整屏；用于重裁 `order_board_title`；已用失败帧做证据但要正式图）。
   - 货品出售页打开后的当前整屏（11 real 缺；现有 `r8_sellpage.png` 是 12-15 旧图）；并补一张「点订单看板之后」的订单看板页。
   - 难度 II 选中后（LV.30，选中态）与 LV.80 未选中态的**整屏**（已有 real 选中态；需要一张 LV.80 下 II 的未选中态，最好 1920×1080）——用于重裁/验证 II 点击。
2. **P1 完全缺证据**
   - 不领取结算后的二次确认框（判定 G4）：弹窗整屏 + 按钮局部。
   - 战斗统计面板（G5）：打开态整屏 + 关闭后的画面。
   - 活跃「获得」弹窗（G8）：领取后 / 开盒后。
   - 邮件页当前 + 点「全部领取」后的画面（G11）；如出现确认框，也拍确认框；如无邮件可领，拍 `未读邮件 0` 的状态。
3. **P2 旧录屏需按新 UI 复核**
   - 星协集会卡片页、开始委托页、自动战斗 OFF/ON、打开宝箱+不领取结算、结算页（含返回）、奇波对决中心/开始匹配/匹配中/PvP 暂停+确认+退出、F5 领取后的已领取列表（日常已领取态未见）。
   - 收获弹窗「牧场」与「耕作小屋」的 X 位置（G10，当前 real 已有耕作小屋弹窗；牧场弹窗只在失败帧）。 
4. **给识别层的最小修改建议（需 lead 同意后另开任务，不在本次范围）**：修 `_cb_ensure_board`（接受 OCR/refresh_icon）、`_select_stage`（重裁/偏移+LV.30 校验）、活跃盒数字规范化与红点/亮环判定、订单看板/货品出售的页锚点唯一化。

---

## 6. 参考

- 当前流程与配置：[onedragon.yaml](../../configs/onedragon.yaml)、[home_base.yaml](../../configs/flows/home_base.yaml)、[commission_activity.yaml](../../configs/flows/commission_activity.yaml)、[activity_daily.yaml](../../configs/flows/activity_daily.yaml)、[claim_rewards.yaml](../../configs/flows/claim_rewards.yaml)、[order_board.yaml](../../configs/flows/order_board.yaml)
- 需求/边界：[HOME.md](HOME.md)、[ACTIVITY.md](ACTIVITY.md)（§8 缺口清单）、[BETTERGI_BEHAVIOR.md](BETTERGI_BEHAVIOR.md)（§8 离线回放）
- 11 张 real：[commission_home.png](../../logs/real/commission_home.png)、[crisis_lv80.png](../../logs/real/crisis_lv80.png)、[crisis_lv30.png](../../logs/real/crisis_lv30.png)、[pvp_region.png](../../logs/real/pvp_region.png)、[pvp_multi.png](../../logs/real/pvp_multi.png)、[home_farm.png](../../logs/real/home_farm.png)、[seed_warehouse.png](../../logs/real/seed_warehouse.png)、[harvest_popup.png](../../logs/real/harvest_popup.png)、[activity_daily100.png](../../logs/real/activity_daily100.png)、[activity_weekly80.png](../../logs/real/activity_weekly80.png)、[activity_weekly_claimed.png](../../logs/real/activity_weekly_claimed.png)
- 关键失败帧：[sell_orders-050030](../../logs/frames/scheduler-flow-fail-home_base-sell_orders-050030.png)、[ensure_board-051825](../../logs/frames/scheduler-flow-fail-order_board-ensure_board-051825.png)、[ensure_board-051832](../../logs/frames/scheduler-flow-fail-order_board-ensure_board-051832.png)、[crisis-difficulty-050045](../../logs/frames/scheduler-crisis-difficulty-fail-050045.png)、[crisis_phase-051849](../../logs/frames/scheduler-flow-fail-commission_activity-crisis_phase-051849.png)、[basket2_popup-044957](../../logs/frames/scheduler-flow-fail-home_base-basket2_popup-044957.png)
- 旧 clean 证据：[lead_home_center_1.png](../../logs/lead_home_center_1.png)、[r8_sellpage.png](../../logs/r8_sellpage.png)、[lead_orders_page.png](../../logs/lead_orders_page.png)、[b_mail_1.png](../../logs/b_mail_1.png)、[b_mail_2.png](../../logs/b_mail_2.png)、[lead_menu.png](../../logs/lead_menu.png)、[b_esc_menu.png](../../logs/b_esc_menu.png)
- 录屏帧示例：[v3 f_42](../../logs/rec/v3/f_42.png)（开始委托）、[v3 f_57](../../logs/rec/v3/f_57.png)（自动战斗 OFF）、[v3 f_60](../../logs/rec/v3/f_60.png)（ON）、[v3 f_126](../../logs/rec/v3/f_126.png)（不领取结算）、[v3 f_150](../../logs/rec/v3/f_150.png)（统计/返回）、[v4 f_84](../../logs/rec/v4/f_84.png)（放弃对决确认）、[v4 f_21](../../logs/rec/v4/f_21.png)（开始匹配）
- 当前日志：[BsoGI-20261216.log](../../logs/BsoGI-20261216.log)（05:17:53–05:18:49 的 claim_rewards / home_base / commission_activity）

> 说明：本次没有修改任何代码/配置/日志，没有 commit；只在 `docs/research/UI_COVERAGE.md` 新增本文件。文中坐标/得分均为离线实测或 12-16 05:18 日志中的值，坐标是 1920×1080 客户区基准（real 图 1919×1077–1079 时与本基准相差 1–3px）。模板/OCR 的判定以当前 11 real + 关键失败帧的实际匹配为准，未包含“只有旧版 v2/v5 桌面录制”的误命中。
