# PvP 段与 F5 活跃段真实帧核对（2026-12-17）

范围：`logs/BsoGI-20261217.log` 00:04~00:12 那轮，相关失败快照与 `logs/screen_0*.png`、`logs/real/*.png`。
手册相关条文：判断看当前截图；模板/OCR/颜色/形状只是并列手段，不能单模板阈值定生死；点后新帧确认；不盲点。

## 1. 00:04 那轮实际失败项

| 时间 | 步骤 | 现象 | 真实帧 | 结论 |
|---|---|---|---|---|
| 00:06:16 | claim_rewards.claim_mail | 点全部领取后 OCR 文本变化但无奖励弹窗/按钮仍在 → defer | `logs/frames/scheduler-flow-fail-claim_rewards-claim_mail-000616.png` | 不在本核对范围，另案处理 |
| 00:07:18 | home_base.collect_check | 等「一键收取」30s 超时（空箱没有按钮） | `scheduler-flow-fail-home_base-collect_check-000718.png` | 空箱分支问题，非模板 |
| 00:11:09~00:11:12 | commission_activity.pvp_phase 退出挑战 | 点「退出挑战」后判定没进下一页，重找退出挑战 3 次未命中；随后 expect 看到「离开家园」→ 算成功 | 日志 00:11:01~00:11:12 | 实际已退出页面；是确认目标/延迟判错，导致重找时目标已消失；不是 pvp_exit 模板问题 |
| 00:11:27~00:11:56 | activity_daily.weekly_tab | 30s 等「activity_weekly_tab 或 OCR 周常活跃/周常活」超时 → defer | `scheduler-flow-fail-activity_daily-weekly_tab-001156.png`、`scheduler-flow-fail-commission_activity-activity-001156.png` | **失败帧已是 3D 家园**（OCR：离开家园/唤回奇波/家园中枢/雌狗之家…），不是活跃页；根因是 00:11:24 奖励弹窗 `[中断] 看到 奖励弹窗 → 按 escape` 连续按了 2 次 ESC，把活跃页也关掉/退到家园。不是模板/OCR 丢失。 |
| 00:50:54 | commission_activity.pvp_center | 另一次失败快照 | `scheduler-flow-fail-commission_activity-pvp_center-005054.png` | 画面是 3D 家园（OCR：唤回奇波/雌狗之家/离开家园），不是奇波对决中心；属于该轮进入/退层问题，非 PvP 模板 |

### 00:11 weekly_tab 的关键证据
- `logs/screen_001117.png`（00:11:17，失败前 39s）OCR：`日常活跃 0.98`、`周常活跃 1.00`、`已领取 0.94~0.98`；说明当时活跃页正常，周常 tab 文字清晰可见。
- 同帧模板分：`activity_weekly_tab = 0.619`（低于 0.85），因为该模板是**周常选中态**（自匹配 `logs/real/activity_weekly80.png` = **0.999**）；在「日常选中」页命中 0.619 属正常，不应拿它当周常 tab 的判决。
- `activity_page = 1.000`、`activity_close = 0.994`、`activity_claim = 0.426`（此帧任务是已领取/无领取按钮）、`find_bright_targets` 底部 5 个亮块 (818/1029/1239/1449/1659, y≈973)。
- 00:11:24 奖励弹窗中断按 ESC 两次后，00:11:25 仍看到「日常活跃」，00:11:27 起看不到「周常活跃」，00:11:56 快照变成 3D 家园 → 页面被 ESC 关闭。**修 interrupt：ESC 必须先确认只关了弹窗，不能连按；若关闭后离开活跃页，应重开 F5 再识别。**

## 2. 模板/OCR 实测分数（真实帧）

### PvP 段
| 目标/模板 | 真实帧 | 最佳分 | 位置 | 结论 |
|---|---|---|---|---|
| pvp_practice | `logs/real/pvp_multi.png` | **0.999** | (1735,810) | 模板准确，保留；日志里 00:10:07 由 OCR「练习赛」点击成功 |
| pvp_start_match | `pvp_multi.png` 等 | 0.463（无 team 页帧） | — | 缺乏「开始匹配」训练页真实帧；00:10:11 OCR「开始匹配」成功。建议补截 team 页重裁；当前 OCR 为主 |
| pvp_exit_btn | 所有今日帧 | 0.474~0.555（无退出页帧） | — | 00:11:01 OCR「退出挑战」点中；没有页面级帧验证模板；但失败是确认时机错，不是模板。建议补截退出挑战页 |
| pvp_abandon_btn | pvp_region/pvp_multi | 0.852/0.826（非对话框页，疑似误匹配） | (1602,174)/(1252,174) | 无放弃对决对话框真实帧；00:10:57 用的是确认区 OCR「放弃对决」成功。不要降阈值（会误匹配），保持 OCR 优先 |
| pvp_pause | 无 battle HUD 帧 | 0.30~0.41（非战斗页） | — | 00:10:56 日志 `点击模板 pvp_pause (1866,54)` 成功打开放弃框；但今日帧没有战斗 HUD 画面可验证分数，建议补截 PvP 战斗帧 |

### F5 活跃段
| 目标/模板 | 真实帧 | 最佳分 | 结论 |
|---|---|---|---|
| activity_weekly_tab | `logs/real/activity_weekly80.png` / `activity_weekly_claimed.png` | **0.999** | 周常选中态自匹配好；日常页 0.619（期望）——只能当周常选中后的复核，不用于找未选中的周常 tab |
| activity_claim | `activity_daily100.png` / `activity_weekly80.png` | **0.998 / 0.927** | 有效；`activity_weekly_claimed.png` 0.405（无领取按钮，正常） |
| activity_close | `activity_daily100.png` / `screen_001117.png` / weekly80 | **0.994 / 0.994 / 0.917** | 模板可靠，可保留 |
| activity_page | `activity_daily100.png` / `activity_weekly80.png` | **1.000 / 0.778** | 日常页好；周常页低（阈值 0.88 不够）——周常页应以 OCR「周常活跃」为主，或把 weekly 模板并入候选；不能单靠 activity_page |
| 活跃盒子亮/灰（find_bright_targets） | `activity_daily100.png`：12 个亮块，但底部 y≈980 无命中（全灰）；`activity_weekly80.png`：y≈987 命中 4 个 (797/1007/1218/1428)；`screen_001117.png`：y≈973 命中 5 个 (818/1029/1239/1449/1659) | — | 颜色能分辨亮/灰；但全屏有 12 个亮块干扰，必须限定底部盒子区域/按 y 带过滤 |
| 活跃盒子灰盒校验 | `activity_daily100.png`（全灰） | 底部 0 亮块 | 灰盒不误判，可继续用颜色多候选并配 OCR 20/40/60/80/100 数字定位 |

## 3. 需要重裁/降阈值/换方法的清单
1. `pvp_practice`：0.999 保留，不需重裁。
2. `pvp_start_match`、`pvp_exit_btn`、`pvp_pause`、`pvp_abandon_btn`：**缺对应 PvP 页面真实帧**（team / battle HUD / abandon dialog / exit）；当前靠 OCR 或运行时模板命中。下次实机请保存这 4 个画面整屏（含按钮/对话框），再决定重裁；不要盲目降阈值（pvp_abandon 在其它页面已有 0.85 误匹配）。
3. `activity_weekly_tab`：模板是周常选中态，保留做确认；找未选中的周常 tab 必须用 OCR「周常活跃/周常活」（全屏），不要用该模板阈值判断。
4. `activity_page`：日常页 1.0、周常页 0.778；周常页不要用 activity_page 模板判决，用 OCR「周常活跃」+ 周常内容。
5. `activity_claim` / `activity_close`：分数高，保留模板/OCR 并列。
6. 活跃盒子亮/灰：继续用 `find_bright_targets`（颜色），但加底部 y 带/OCR 数字附近过滤（全屏 12 个亮块里只有底部那几个是盒子）；灰盒帧底部 0 个已验证。
7. `weekly_tab` 真正故障：奖励弹窗 ESC 中断连按 2 次把活跃页退到家园；修 interrupt（ESC 只关弹窗、确认页面仍在；离开后重开 F5），不是重裁模板。
8. `pvp_phase` 退出挑战：点击已生效但确认目标超时/页面延迟，重找目标 3 次时目标已消失；应把「离开挑战页/回大世界」纳入成功确认，避免重复找退出按钮（非模板问题）。
