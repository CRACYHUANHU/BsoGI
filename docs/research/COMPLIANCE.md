# AGENTS.md 合规核对（COMPLIANCE）

> 2026-12-16 06:45（Asia/Shanghai）｜researcher｜只读核对，不改代码、不提交
> 当前基线：`HEAD 3d8ee27`（06:13:34）**+ 未提交 WIP**。WIP 涉及 [configs/flows/*](../../configs/flows)、[bso_gi/flow/engine.py](../../bso_gi/flow/engine.py)、[bso_gi/flow/loaders.py](../../bso_gi/flow/loaders.py)、[bso_gi/flow/schema.py](../../bso_gi/flow/schema.py)、[tests/test_flow.py](../../tests/test_flow.py) 等；`bso_gi/vision/shapes.py`、`tests/test_shapes.py` 尚未纳入 git。**vision-dev 在 06:31→06:46 仍在改，本报告行号按 06:44 快照；若之后又改需复核。**
> 依据：[AGENTS.md](../../AGENTS.md)（行号见各条）。方法：逐行读上述 WIP 与活跃任务代码、流程 YAML、回调与测试；对 5 张真实帧做离线形状/OCR 复核（不启动游戏、不写日志、不跑测试）。
> 判定：✅ 符合；⚠️ 部分符合或有明确风险；❌ 违反（当前实现会做出与要求相反的事）。

---

## 0. 关键违反项（先看）

1. **WIP 新引入的点击路径仍是固定坐标盲点**（违反 AGENTS §三 52/54）：
   - `click_shape` 找不到目标形状时按 `x_ratio/y_ratio` 点（[engine.py:820-862](../../bso_gi/flow/engine.py#L820-L862)，兜底日志在 [L853](../../bso_gi/flow/engine.py#L853)）；`close_popup` 找不到 X 时按 `(0.97w, 0.23h)` 点（[engine.py:864-890](../../bso_gi/flow/engine.py#L864-L890)，[L887](../../bso_gi/flow/engine.py#L887)）；`click_ratio` 仍是纯比例点击（[engine.py:796-809](../../bso_gi/flow/engine.py#L796-L809)）。
   - `home_base` 的两个篮子是 `recognize: always` + `click_shape kind: bright` + 固定 ratio（[home_base.yaml:32-39](../../configs/flows/home_base.yaml#L32-L39)、[106-113](../../configs/flows/home_base.yaml#L106-L113)）；`claim_rewards` 的邮件入口是 OCR 命中菜单任意键（含 `任务/成就`）后 `click_shape kind: envelope` + 固定 ratio（[claim_rewards.yaml:35-44](../../configs/flows/claim_rewards.yaml#L35-L44)）。**先用截图的形状是进步，但"找不到就按坐标点"仍是硬编码兜底。**
   - 实测当前 `find_bright_targets` 在 [lead_home_center_1.png](../../logs/lead_home_center_1.png) 上对篮 1 目标 `(385,730)` 的最近亮块是 `(152,752)`（相距 234px，没有距离上限）；`click_shape` 会把它当成目标点击。篮 2 的最近亮块 `(1664,873)` 距 `(1675,870)` 11px，正常。
   - [tests/test_flow.py:1002-1006](../../tests/test_flow.py#L1002-L1006) 直接把 `(385,730)/(0.2005×0.6759…)` 与 `(1862,248)`（`close_popup` 几何兜底）写进"每次点击都来自识别中心"的期望值；[L896-899](../../tests/test_flow.py#L896-L899) 只检查 YAML 里有没有 `point/fallback` 字样，检查不到 `x_ratio`/`click_shape`。**测试在替违反项背书。**
2. **WIP 把模板从 6 个 flow YAML 全部删除（0 个 `type: template`）**，改由 OCR-only / shape-only 单手段定位；但多处标签 OCR 读不出、`添加` 会命中 `待添加`；另一方面 Python 回调仍然大量**模板-only** 判页/点击。这是从一个极端（模板当判决）跳到另一个极端（单一 OCR/形状当判决），同样违反 AGENTS §三 51-53 的"OCR、颜色、状态、模板任一确认；失配换手段，不得判没有"。
3. **假确认 / 假 done 仍存在**：
   - `claim_rewards` 0 次领取也返回 done，消息直接写"没有可领取的奖励（或入口模板未采集）"（[claim_rewards.py:242-244](../../bso_gi/tasks/builtin/claim_rewards.py#L242-L244)）；`_cb_claim_mail` 0 次也报 `ok`（[L181-193](../../bso_gi/tasks/builtin/claim_rewards.py#L181-L193)）。
   - `activity_daily` 的领取/开盒回调不管有没有真领到都返回 `ok:true`（[L732-750](../../bso_gi/tasks/builtin/activity_daily.py#L732-L750)），最后 0 项也 done（[L801-805](../../bso_gi/tasks/builtin/activity_daily.py#L801-L805)）。
   - `home_base` 篮子/出售/看板步骤的 expect 含**当前页也会有的词**（`家园中枢`/`订单看板`/`看板`），点击没生效也能通过（[home_base.yaml:40-58](../../configs/flows/home_base.yaml#L40-L58)、[193-215](../../configs/flows/home_base.yaml#L193-L215)、[244-260](../../configs/flows/home_base.yaml#L244-L260)）；`seed_add` 的 expect 是 `always` + `delay:1.5`（[L476-505](../../configs/flows/home_base.yaml#L476-L505)）——无画面确认。
4. **等待时间大量低于"切页 25–40 秒"**：见 §1.1 R8 的例子（`_ensure_menu` 2×1s、`_wait_page` 2–3s、`order_board._goto_hub` 4×1s、`_wait_for` 2–6s、`_switch_weekly` 约 3s 等）。
5. **nudge / fallback 被整体关闭**（[_common.yaml:1-12](../../configs/flows/_common.yaml#L1-L12)），用户明确要求的"页面不跳转就点一下空白再试（限制次数、写日志）"在流程引擎里不生效；当前用"形状找不到就按 ratio 点"替代。ESC 也有多处没有画面前提的循环/兜底（见 R7）。
6. **已修好的部分**（避免误报）：`commission_difficulty_2` 已在 05:37 重裁为 50×52、II 字形居中（实测在当前 LV.80 帧命中 `(97,270)`，[templates/commission_difficulty_2.png](../../templates/commission_difficulty_2.png)）；订单看板页判定已支持模板+OCR多词（[order_board.py:195-208](../../bso_gi/tasks/builtin/order_board.py#L195-L208)）；引擎每轮取新帧（[engine.py:72-94](../../bso_gi/flow/engine.py#L72-L94)）；形状 X/信封在新帧上实测可用（`find_close_x` 0.97@(1856,265)，`find_envelope` 1.0@(281,116)）。

---

## 1. 逐条核对

> 说明：固定的 OCR/模板 **ROI 区域本身**不自动算违规——它仍在读当前截图；本次标 ❌ 的"固定坐标/区域"专指**没有识别到目标时，按固定/比例坐标点击**，以及用该坐标作为唯一判据。门内文字才点、画面没有就等待/失败。

### 1.1 识别 / 点击 / 确认 / 等待

| # | 要求（AGENTS 行） | 现状（判定 + 证据） | 整改建议 | 状态（07:19 复核） |
|---|---|---|---|---|
| **R1** | 每一步先抓当前截图，看画面里实际有什么（51-52） | ⚠️ 引擎框架符合：`_fresh_frame()` 每轮 invalidate+force 抓新帧（[engine.py:72-94](../../bso_gi/flow/engine.py#L72-L94)），识别和 expect 都走新帧（[engine.py:1153-1213](../../bso_gi/flow/engine.py#L1153-L1213)）。但 WIP 在"没识别到目标"时仍按 ratio 点（R3），`basket1/2` 的 `recognize: always` 等于没看画面就先点（[home_base.yaml:32-39](../../configs/flows/home_base.yaml#L32-L39)）。 | 目标识别必须在点击前成功；没看到就等待/重试/defer。把"先抓帧"升级为"先认目标再点"。 | ⚠️ 07:19 未变 |
| **R2** | 模板只作辅助；OCR/颜色/多结果/状态/模板任一确认；模板失配换手段复核，不能判没有（51-53） | ❌ 两端都单手段：<br>① WIP flow 层 0 个 `type: template`（activity 29 / claim 11 / commission 19 / home 61 / order 6 个 `ocr_text`）；`种子管理`/`一键添加`/`一键收取` 在 11 张 real 全图 OCR 未读出，`seed_add` 的 OCR 词含泛词 `添加`（[home_base.yaml:480-486](../../configs/flows/home_base.yaml#L480-L486)），会先命中"待添加"。<br>② 回调仍模板-only：[home_base.py:44-59](../../bso_gi/tasks/builtin/home_base.py#L44-L59) `_at_hub`/`_wait_hub`、[order_board.py:98-105](../../bso_gi/tasks/builtin/order_board.py#L98-L105) `_goto_hub`、[claim_rewards.py:42-54](../../bso_gi/tasks/builtin/claim_rewards.py#L42-L54)、[92-123](../../bso_gi/tasks/builtin/claim_rewards.py#L92-L123)、[157-179](../../bso_gi/tasks/builtin/claim_rewards.py#L157-L179)、[activity_daily.py:504-558](../../bso_gi/tasks/builtin/activity_daily.py#L504-L558)（领取按钮只找 `activity_claim` 模板）。<br>③ 好例子：`order_board._on_order_board` 模板+OCR（[195-208](../../bso_gi/tasks/builtin/order_board.py#L195-L208)）、`commission_activity._at_*` 模板+OCR（[349-370](../../bso_gi/tasks/builtin/commission_activity.py#L349-L370)）、引擎 any 的 OCR 优先顺序（[engine.py:261-274](../../bso_gi/flow/engine.py#L261-L274)）。 | 模板资产恢复为并列手段，不删；每个目标至少 OCR + 模板/形状/颜色/状态中的两路，任一命中即确认；单路失配必须换手段复核后才能判"没有"；逐帧验证，不把模板/OCR 分数当判决。 | ❌ 07:19 未关闭 |
| **R3** | 不许硬编码坐标兜底、不许盲点；不能写死坐标（52,54；lead"无固定坐标/区域"） | ❌ 见 §0.1：`click_ratio`（[engine.py:796-809](../../bso_gi/flow/engine.py#L796-L809)）、`click_shape` 未命中按 ratio（[L820-862](../../bso_gi/flow/engine.py#L820-L862)）、`close_popup` 按弹窗几何 (0.97w,0.23h)（[L864-890](../../bso_gi/flow/engine.py#L864-L890)）、`_blank_xy` 无帧时退回 1920×1080 的 (0.5,0.86)（[L589-598](../../bso_gi/flow/engine.py#L589-L598)）；home 篮子固定比率（[32-39](../../configs/flows/home_base.yaml#L32-L39)、[106-113](../../configs/flows/home_base.yaml#L106-L113)）、claim 信封固定比率（[claim_rewards.yaml:41-44](../../configs/flows/claim_rewards.yaml#L41-L44)）；`order_board` 材料图标靠 `icon_dy=-125` 固定偏移点（[order_board.py:47](../../bso_gi/tasks/builtin/order_board.py#L47)、[274](../../bso_gi/tasks/builtin/order_board.py#L274)）。 | 删除全部固定点兜底；形状/模板/OCR 没命中时返回失败并等待重试（有明确状态时再 nudge），不要"退到坐标"。形状匹配要按**目标类别**（篮子/信封/关闭X/亮盒）确认且给最大距离/唯一性校验，不能只按离硬编码 ratio 最近。order_board 材料图标改用识别到的图标/模板，不用固定 dy。 | ❌ 07:19 未关闭 |
| **R4** | 文字按钮 OCR 优先（53） | ✅ 引擎 `any` 把 OCR 子项排前面（[engine.py:263-267](../../bso_gi/flow/engine.py#L263-L267)）；`commission_activity._click_text_or_template` 先 OCR 后模板（[257-281](../../bso_gi/tasks/builtin/commission_activity.py#L257-L281)）；`_submit_orders` 用 OCR 找「提交订单」（[54-81](../../bso_gi/tasks/builtin/order_board.py#L54-L81)）。 | 保持；新形状识别不能取代文字按钮的 OCR 通道；文字按钮命中结果要再核同屏上下文。 | ✅ 07:19 未变 |
| **R5** | 每一步点完必须抓新帧确认画面变成下一步；没确认就重试/失败，不假 done（46,52） | ❌ 框架有 expect/失败帧（[engine.py:1153-1213](../../bso_gi/flow/engine.py#L1153-L1213)、[L1111-1119](../../bso_gi/flow/engine.py#L1111-L1119)），但当前流程的确认多处无效：<br>① 篮子 expect 含当前页「家园中枢」（[home_base.yaml:40-58](../../configs/flows/home_base.yaml#L40-L58)）；`sell` 的 expect 含「订单看板/看板」（[193-215](../../configs/flows/home_base.yaml#L193-L215)），hub 底栏就有；`sell_orders` 的 expect 含同一组词（[244-260](../../configs/flows/home_base.yaml#L244-L260)），出售页自身就有——点击没跳也会"确认成功"。<br>② `seed_add` expect `always` + `delay:1.5`（[476-505](../../configs/flows/home_base.yaml#L476-L505)）没有任何画面确认，下一步 `seed_close` 直接 ESC（[506-511](../../configs/flows/home_base.yaml#L506-L511)）。<br>③ `order_board._produce` 点"开始生产"后只 `sleep(1.5)` 返回 True（[473-530](../../bso_gi/tasks/builtin/order_board.py#L473-L530)）；`_claim_finished` 点小篮子后只 `sleep(1.2)` 即计数（[443-469](../../bso_gi/tasks/builtin/order_board.py#L443-L469)）——无新帧确认。<br>④ 反面好例子：`claim_rewards._click_and_confirm_button` 复查同模板消失（[92-123](../../bso_gi/tasks/builtin/claim_rewards.py#L92-L123)）；activity 领取有重截图确认（[470-558](../../bso_gi/tasks/builtin/activity_daily.py#L470-L558)）。 | 每个 expect 只放"下一页/结果独有"的锚点；跳转类步骤不得用当前页也有的词；一键收取/添加、生产开始、领取小篮子、种子页关闭都要用新帧验证结果（弹窗出现/消失、按钮/列表/数量变化）；无法验证即 defer 并写明步骤。 | ❌ 07:19 未关闭 |
| **R6** | 失败后要重新识别再点；不能重复点旧坐标（46,52） | ⚠️ 引擎重试每次都重跑 recognize（[engine.py:1153-1213](../../bso_gi/flow/engine.py#L1153-L1213)）✅；`claim_rewards._click_and_confirm_button` 每次重新找模板（[92-123](../../bso_gi/tasks/builtin/claim_rewards.py#L92-L123)）✅；`commission_activity._select_stage` 在等不到目标行时重新找难度模板点击（[586-603](../../bso_gi/tasks/builtin/commission_activity.py#L586-L603)）✅。但：`activity_daily._claim_milestones` 重试仍点同一 `x,y`（[575-649](../../bso_gi/tasks/builtin/activity_daily.py#L575-L649)）；`commission_activity._wait_stats_and_return` 把第一次的 `stats_center` 缓存后连续点（[938-960](../../bso_gi/tasks/builtin/commission_activity.py#L938-L960)）；WIP 的 `click_shape` 未命中仍会点 ratio（R3）。 | 每次重试先重新抓帧识别当前目标（文字/形状/模板）；对"已知位置"的连续点击（如战斗统计）每轮至少确认中心仍有目标/按钮；缓存中心不得用于盲点。 | ⚠️ 07:19 未变 |
| **R7** | 不盲按 ESC；未知弹窗可按一次 ESC，都要限制次数并写日志（45；lead 补充） | ⚠️ 有画面条件的 ESC 可用（`_common` 的月度/报刊/奖励弹窗中断、`_ensure_menu` 后验菜单）。但存在无前提/重复 ESC：`home_base._goto_hub` 在 world/unknown 分支最多 ESC 6/4 次（[home_base.py:126-151](../../bso_gi/tasks/builtin/home_base.py#L126-L151)）；`[common/ui.py:94-125](../../bso_gi/tasks/common/ui.py#L94-L125)` `back_to_main` 在锚点模板文件缺失时直接返回 True（[L106-109](../../bso_gi/tasks/common/ui.py#L106-L109)）；`commission_activity._wait_stats_and_return` 见「总伤害/首领伤害」即 ESC（[922-928](../../bso_gi/tasks/builtin/commission_activity.py#L922-L928)）；`_back_to_world` 5+次 ESC（[971-987](../../bso_gi/tasks/builtin/commission_activity.py#L971-L987)）；`home_base.yaml:506-511` 的 `seed_close` 为 `recognize: always` + ESC；`_common` 的 reward_popup 用 ESC 最多 30 次（[42-44](../../configs/flows/_common.yaml#L42-L44)）。 | ESC 前确认截图状态（菜单/特定弹窗）；ESC 后抓新帧确认关闭成功；未知弹窗按一次、限次（例如 1–2 次/步骤）、写日志；去掉"模板缺失就返回成功"的捷径；不要用 ESC 代替识别不到目标的失败处理。 | ⚠️ 07:19 未变 |
| **R8** | 等待不能太短：切页 25–40 秒，点击没反应重试多次（47） | ❌ 多处低于要求（不完整列举）：flow 默认超时 `home 8s`（[home_base.yaml:7](../../configs/flows/home_base.yaml#L7)）、claim 默认 20s/菜单 15s/领取 20s（[claim_rewards.yaml:7](../../configs/flows/claim_rewards.yaml#L7)、[33](../../configs/flows/claim_rewards.yaml#L33)、[100](../../configs/flows/claim_rewards.yaml#L100)）、弹窗 step 2s（[home_base.yaml:88](../../configs/flows/home_base.yaml#L88)、[159](../../configs/flows/home_base.yaml#L159)、[430](../../configs/flows/home_base.yaml#L430)）；`home_base._wait_hub` 共 4s（[50-59](../../bso_gi/tasks/builtin/home_base.py#L50-L59)）、`_click_menu_hub` 模板 wait 0.8s（[65](../../bso_gi/tasks/builtin/home_base.py#L65)）；`claim_rewards._ensure_menu` 2 次×1s（[44-53](../../bso_gi/tasks/builtin/claim_rewards.py#L44-L53)）、`_wait_page` 3s/2s（[157-179](../../bso_gi/tasks/builtin/claim_rewards.py#L157-L179)、[189](../../bso_gi/tasks/builtin/claim_rewards.py#L189)）；`order_board._goto_hub` 4 次×1s（[98-105](../../bso_gi/tasks/builtin/order_board.py#L98-L105)）、`_wait_for` 2–6s（[160-179](../../bso_gi/tasks/builtin/order_board.py#L160-L179)、[226](../../bso_gi/tasks/builtin/order_board.py#L226)、[352](../../bso_gi/tasks/builtin/order_board.py#L352)）、多处 sleep 1.5–2s（[275](../../bso_gi/tasks/builtin/order_board.py#L275)、[301](../../bso_gi/tasks/builtin/order_board.py#L301)）；`activity_daily._switch_weekly` 文档写"最多约 3s"（[651-692](../../bso_gi/tasks/builtin/activity_daily.py#L651-L692)）、`_close_page` 0.8s×3（[694-720](../../bso_gi/tasks/builtin/activity_daily.py#L694-L720)）；`commission_activity` 的 `giveup_timeout=12s`、`pvp_abandon_timeout=15s`（[201](../../bso_gi/tasks/builtin/commission_activity.py#L201)、[206](../../bso_gi/tasks/builtin/commission_activity.py#L206)）；引擎默认 8s（[engine.py:22](../../bso_gi/flow/engine.py#L22)）。✅ 有的已按 30s：[commission_activity.py:181-182](../../bso_gi/tasks/builtin/commission_activity.py#L181-L182)、[activity_daily.py:778-781](../../bso_gi/tasks/builtin/activity_daily.py#L778-L781)。 | 页面切换/返回主界面等全部统一为配置化的 25–40s **轮询到目标出现**；短超时仅用于同页按钮/弹窗等小确认；不要靠固定 sleep 判断页面完成；确保 retry 次数与总等待时长都满足要求。 | ❌ 07:19 未关闭 |
| **R9** | 超时/兜底规则：轻推空白、未知弹窗一次 ESC、限次、写日志、失败 defer 写明步骤（45-47） | ❌ [`_common.yaml:1-12`](../../configs/flows/_common.yaml#L1-L12) 把 nudge 和 fallback 都设为 disabled，引擎的 nudge 不会触发（[engine.py:1127-1134](../../bso_gi/flow/engine.py#L1127-L1134)）；"页面不跳转就点一下空白处再试"的规则没有落地。WIP 改用"形状找不到按 ratio 点"作兜底（R3），仍未识别且无日志级状态。✅ 中断弹窗已覆盖家园升级/月卡/报刊/奖励（[_common.yaml:14-82](../../configs/flows/_common.yaml#L14-L82)）；引擎超时会保存失败帧并返回 defer（[engine.py:767-769](../../bso_gi/flow/engine.py#L767-L769)、[1327-1331](../../bso_gi/flow/engine.py#L1327-L1331)）。 | 打开安全 nudge（仅 expect 超时；点当前画面确认的空白点；限 1–2 次；新帧复核；记录日志）；未知弹窗一次 ESC 后重新抓帧确认；全部兜底限次并说明最终 defer 步骤；不要全局关闭兜底，也不要用固定坐标冒充兜底。 | ❌ 07:19 未关闭 |
| **R10** | 绝不假 done；没确认到就重试，仍不行 defer 并写明步骤（46,52） | ❌ `claim_rewards` 0 次领取仍 done 且消息暴露"入口模板未采集"（[claim_rewards.py:242-244](../../bso_gi/tasks/builtin/claim_rewards.py#L242-L244)）；`_cb_claim_mail` 0 次也 ok（[181-193](../../bso_gi/tasks/builtin/claim_rewards.py#L181-L193)）。`activity_daily` 的日常/周常/盒子回调都固定返回 `ok:true`（[732-750](../../bso_gi/tasks/builtin/activity_daily.py#L732-L750)），最后总数为 0 也 done（[796-805](../../bso_gi/tasks/builtin/activity_daily.py#L796-L805)）。`home_base` 的弱 expect（R5）可让空点也变 `✓`。`_do_call` 对返回 `None` 的回调按成功（[engine.py:1062-1082](../../bso_gi/flow/engine.py#L1062-L1082)）。✅ 引擎流程失败会 defer 并带步骤（[engine.py:1153-1217](../../bso_gi/flow/engine.py#L1153-L1217)、[1327-1331](../../bso_gi/flow/engine.py#L1327-L1331)）；commission 阶段失败也会 defer（[commission_activity.py:1319-1324](../../bso_gi/tasks/builtin/commission_activity.py#L1319-L1324)）。 | 仅当"确认到领取/收取/添加/生产的结果"才 done；0 项结果必须先用画面区分"确实无可领"与"识别失败"；不能确认、入口识别失败、按钮一直不消失 → defer 并写步骤；回调要显式 `ok:false`（引擎不要默认 None=成功）。 | ❌ 07:19 未关闭 |

### 1.2 流程与结果

| # | 要求（AGENTS 行） | 现状（判定 + 证据） | 整改建议 | 状态（07:19 复核） |
|---|---|---|---|---|
| **B1** | 一条龙顺序 + 合并 + claim 只领邮件（22-25） | ✅ 实际启用的顺序是 `open_game → self_check → claim_rewards → home_base → commission_activity`（[onedragon.yaml:14-32](../../configs/onedragon.yaml#L14-L32) 中 daily_commission/combat/menu_roundtrip/order_board/activity_daily disabled）；`order_board`、`activity_daily` 都 `hide_in_task_list=True`（[order_board.py:37](../../bso_gi/tasks/builtin/order_board.py#L37)、[activity_daily.py:307](../../bso_gi/tasks/builtin/activity_daily.py#L307)）；home 内嵌 OrderBoardTask（[home_base.py:160-170](../../bso_gi/tasks/builtin/home_base.py#L160-L170)）；commission 末尾追加 activity 步骤（[commission_activity.py:1287-1299](../../bso_gi/tasks/builtin/commission_activity.py#L1287-L1299)）；claim flow 只有邮件（[claim_rewards.yaml](../../configs/flows/claim_rewards.yaml)）。 | 保持；可顺手把停用任务从 order 列表移走避免误解，但不是功能问题。 | ✅ 07:19 未变 |
| **B2** | 家园顺序与细节（28-31） | ⚠️ 顺序符合：两篮→货品出售→订单看板→(回中枢)→耕作小屋→一键收取→种子管理→一键添加→关种子页（[home_base.yaml:11-528](../../configs/flows/home_base.yaml#L11-L528)）；feed 默认关（[home_base.py:40](../../bso_gi/tasks/builtin/home_base.py#L40)、[configs/tasks/home_base.yaml](../../configs/tasks/home_base.yaml)）；订单看板先提交、只对产不了的缺料单刷新并校验总次数（[order_board.py:242-260](../../bso_gi/tasks/builtin/order_board.py#L242-L260)、[355-398](../../bso_gi/tasks/builtin/order_board.py#L355-L398)）。❌「一键收取/一键添加/种子管理收取完确认」未落实（R5）；`_click` 的目标在 collect/seed 段是 OCR-only，`种子管理`/`一键添加` OCR 读不到（§0.2）。`order_board.py:20-24` 的旧红线注释"不点…提交材料"与现在提交订单直接矛盾，需清理。 | 见 R2/R5；补确认；删除旧注释；collect/seed 用 OCR+模板+形状多手段；不写死点击。 | ⚠️ 07:19 未变 |
| **B3** | 活跃一条线（34-39） | ⚠️ 顺序基本齐：危机讨伐→难度 II→被阻截的路线→单人挑战→开始委托→自动战斗→不领取结算→确认→统计→返回→再进委托→奇波对决→练习赛→匹配→PvP→退出→F5（[commission_activity.py:1177-1234](../../bso_gi/tasks/builtin/commission_activity.py#L1177-L1234)、[1242-1251](../../bso_gi/tasks/builtin/commission_activity.py#L1242-L1251)、[1087-1149](../../bso_gi/tasks/builtin/commission_activity.py#L1087-L1149)、[1262-1274](../../bso_gi/tasks/builtin/commission_activity.py#L1262-L1274)）。难度 II 由模板（已重裁居中）+ OCR 兜底并确认单人挑战；「不领取结算」模板/OCR 只认该词（[681-693](../../bso_gi/tasks/builtin/commission_activity.py#L681-L693)）；确认框 OCR（[809-903](../../bso_gi/tasks/builtin/commission_activity.py#L809-L903)）；统计点击多次（[905-969](../../bso_gi/tasks/builtin/commission_activity.py#L905-L969)）。风险：自动战斗**点击**只认 `battle_auto_off` 模板（[739-749](../../bso_gi/tasks/builtin/commission_activity.py#L739-L749)），OCR 判定 OFF 但模板没中就不点；统计后续点击复用首次 `stats_center`（[938-960](../../bso_gi/tasks/builtin/commission_activity.py#L938-L960)）；`_wait_stats` 已改为在顶部 ROI (700,0,1300,100) 检测「总伤害/首领伤害」（06:51 收紧，P1 帧 061141 可证面板），但仍按 ESC 关闭、不点右上 X（见 R7）。 | 自动战斗按钮加 OCR/形状/位置多手段并点后复核 ON；统计每次先识别或至少确认按钮在当前帧；确认框实机帧见 §5.1，补上 `giveup_confirm` 模板；统计面板按 §5.2 加 `stats_close` 模板，勿盲按 ESC 关面板。 | ⚠️ 07:19 部分改善（统计面板 ROI 收紧） |
| **B4** | F5 活跃领取：先列表后盒子、已领取跳过、只点亮盒、点后确认（39,62） | ⚠️ 顺序正确（每日领取→每日盒子→切周常→周常领取→周常盒子，[activity_daily.yaml:41-234](../../configs/flows/activity_daily.yaml#L41-L234)；行先于盒子）；已领取用 OCR/颜色跳过（[activity_daily.py:470-558](../../bso_gi/tasks/builtin/activity_daily.py#L470-L558)）✅；领取按钮模板 `activity_claim` 在 real 帧命中 ✅。但盒子判定：`milestone_box_lit` 在 12-16 的 [activity_weekly_claimed.png](../../logs/real/activity_weekly_claimed.png) 等真实帧上把**已领/不可领**的盒位也判 True（0.29–0.38，旧阈值 0.02，[L176-212](../../bso_gi/tasks/builtin/activity_daily.py#L176-L212)）；`milestone_color_points` 有额外误检；`milestone_click_points` 只认精确 `20/40/60/80/100`，OCR 会读成 `L00/TO0/S0/0`（[151-174](../../bso_gi/tasks/builtin/activity_daily.py#L151-L174)、[575-649](../../bso_gi/tasks/builtin/activity_daily.py#L575-L649)）→ 可能点已领盒/错位置或漏盒。领取按钮只有模板回退缺失（R2），失败仍 done（R10）。 | 用真实帧重标盒子可领条件（当前是白亮环+红点，已领是金褐/浅蓝平盒；参考 [UI_COVERAGE.md §3 G6/G7](UI_COVERAGE.md)）；盒子数字做 OCR 放大/变体归一与槽位核验，不能读不到就盲点；每次点后确认真的是领取结果；领取按钮加 OCR 文本兜底；0 项/失败要 defer。 | ⚠️ 07:19 未变 |
| **B5** | 意外弹窗（家园升级/月卡/报刊/未知）（42-45） | ⚠️ 中断表覆盖：家园升级点空白、月卡 OCR「领取」、报刊点空白、奖励弹窗 ESC（[_common.yaml:14-82](../../configs/flows/_common.yaml#L14-L82)）；但 nudge/fallback 关闭（R9）、奖励弹窗 ESC 最多 30 次且没确认消失（R7）、点空白/领取没有分别确认成功；`_do_close_popup` 旧实现（template/OCR X/blank）仍在，但新 `close_popup` 不再调用它，改成了 shape+固定几何（R3）。 | 每个中断动作后重新抓帧确认弹窗消失/领取成功；限次+日志；空白点用当前画面的空白区域；`close_popup` 统一用真实 X/模板/OCR，不兜底几何。 | ⚠️ 07:19 未变 |
| **B6** | 输入默认、启动/就绪、遮罩、任务显示、中文标题（5,12,57-61） | ✅ 静态检查基本符合：input.backend=sendinput（[configs/app.yaml:11](../../configs/app.yaml#L11)）；`launch.start_with_bot:false`（[app.yaml:59](../../configs/app.yaml#L59)），界面复选框"暂未接入，置灰"（[tools/gui_tk.py:1154-1160](../../tools/gui_tk.py#L1154-L1160)）；游戏未就绪（title/loading/unknown）不开始任务（[bso_gi/tasks/coordinator.py:48-49](../../bso_gi/tasks/coordinator.py#L48-L49)、[709-762](../../bso_gi/tasks/coordinator.py#L709-L762)、[968-982](../../bso_gi/tasks/coordinator.py#L968-L982)）；默认不画识别框（[tools/gui_tk.py:2982-2985](../../tools/gui_tk.py#L2982-L2985)）；子任务隐藏、中文 label 符合（见 B1）。 | 保持；`bso_gi/config.py` 内 `input_backend` 默认仍是 `auto`（配置会覆盖为 sendinput），建议代码默认也收紧到 sendinput，避免配置文件丢失时走探测。 | ✅ 07:19 未变 |
| **B7** | 不修改游戏内设置 / 红线（9,28-31） | ⚠️ 静态未见点击出售/管理/餐桌；订单看板只点提交/生产/收取（允许），餐桌不启用。但 **无识别兜底点击**（R3）可能落在未知按钮（尤其 basket1 的最近亮块偏差 234px）；这类盲点有触碰红线界面的风险。 | 先修 R3/R5；任何点击都必须先确认目标是白名单元素；对禁止界面只识别/避让不点击。 | ⚠️ 07:19 未变 |
| **B8** | 测试/自检要求（68） | ⚠️ 本轮只读未跑测试。WIP 把 [tests/test_flow.py:976-1006](../../tests/test_flow.py#L976-L1006) 改成 OCR-only 场景并断言 `(385,730)/(1675,870)/(1862,248)` 等固定点击；[L896-899](../../tests/test_flow.py#L896-L899) 的"无坐标兜底"检查只查 `point/fallback` 字符串，不查 `x_ratio/click_shape/close_popup`；`tests/test_shapes.py` 为新形状代码提供单测（覆盖 close_x/bright/envelope）。这些测试会为"固定比例兜底"放行，且没有真实帧的篮子形状验证。 | 测试改为断言"未识别到目标时不发生点击，且流程 defer"、点击坐标必须来自目标识别结果；加入 `lead_home_center_1` 篮子形状用例；跑 `devtools/replay_flow.py / check_templates.py / diagnose_logs.py` 与 `tools/all_checks.py --no-ui --fast` 后再交付。 | ⚠️ 07:19 未变（test_shapes 已入 all_checks） |

---

## 2. WIP 专项（当前改动本身）

- **flow 全部去模板**：`type: template` 计数全为 0（home 61 个 `ocr_text`、activity 29、commission 19、claim 11、order 6、common 6；由 06:44 快照统计）。文字按钮 OCR 优先是符合的，但**把模板完全删掉**使 `种子管理`/`一键添加`/`一键收取` 等 `OCR 读不出` 的标签失去兜底，且 `添加` 会命中 `待添加`（[seed_warehouse.png](../../logs/real/seed_warehouse.png) 全图 OCR 实测：`待添加` 多处、无 `一键添加`）。至少应保留模板/放大 OCR/颜色作为并列手段。
- **形状 + 固定 ratio**：`click_shape` 用 shape 定位后再以固定 ratio 做"最近邻选目标"和"未命中兜底"；这仍是硬编码坐标，并且当前篮 1 的最近亮块实测错误。`close_popup` 同理。保留 `shapes.py` 的检测（实测信封/X 正确），但**不能把 ratio 当失败兜底**。
- **测试在固化 WIP**：见 §0.1 / B8；`tests/test_flow.py` 期望值含几何点击 `1862,248`，应同步整改。
- **WIP 依赖未入库文件**：`bso_gi/vision/shapes.py`、`tests/test_shapes.py` 目前 untracked；如果保留，需一起提交（不是合规问题，是交付完整性问题）。
- **已修复/可保留**：难度 II 模板已重裁居中（50×52，当前 LV.80 帧命中中心 (97,270)）；订单看板页锚点已加 OCR 多词；`_fresh_frame` 框架正确；`shapes.find_close_x`/`find_envelope` 在当前真实帧匹配正确；`_common` 的 home_level_up/monthly_card/newspaper 中断方向正确。 

---

## 3. 建议整改顺序

1. **P0（先停掉盲点）**：删掉 `click_ratio`、`click_shape`/`close_popup` 的 ratio/几何兜底；找不到目标改 `ActionOutcome(False)` → 重试/等待/defer；`basket1/2` 不用 `recognize: always` + 固定比率，改为目标识别后由识别结果给中心；`claim_rewards` 邮件入口同样。同步改 [tests/test_flow.py](../../tests/test_flow.py) 期望值，不允许坐标兜底。
2. **P0（假确认/假 done）**：修 `home_base` 的 expect（去掉当前页通用词，换成「我的背包」「订单上限」「种子仓库」等独有锚点）；`seed_add` 不要 `expect: always`，要点后截图确认；`claim_rewards`/`activity_daily` 在 0 项时区分"识别失败"与"确实无可领"，前者 defer、后者才 done；`_do_call` 不允许 None 静默成功。
3. **P0/P1（识别多手段）**：恢复模板/形状/颜色/OCR 的并列确认，不把模板删光；`_at_hub`/`_wait_hub`/`_goto_hub`/`_ensure_menu`/`_click_and_confirm_button`/`_wait_page`/`_claim_tab` 等模板-only 检查都加 OCR/截图复核；`seed`/`collect` 不要只靠 OCR 读不到的标签。
4. **P1（等待/兜底）**：把切页等待统一到 25–40s polling；`_common` 重新启用安全 nudge；清理无状态的 ESC 循环与 `back_to_main` 的"锚点缺失直接 True"；限制并记录每次 ESC/空白点击。
5. **P1（活跃盒子）**：用 [UI_COVERAGE.md](UI_COVERAGE.md) 的 12-16 真实帧重新校准盒子可领判据（亮环/红点 + OCR 数字规范化 + 点击后确认），`activity_daily` 的 `milestone_box_lit/click_points` 现在会在已领盒上判 True、数字 OCR 漏读。
6. **P1（自动战斗/确认框/统计）**：自动战斗按钮加多手段；确认框/统计面板按用户要求的"两手准备 + 多点几下"保留，但不要用无证据的 ESC；每次操作仍要重新取帧。 
7. **P2（清理）**：去掉 order_board 文档中"不点提交材料"等过时红线注释；把 onedragon 中停用任务从 order 列表移出或注明；把 0 模板 flow 的重复 OCR 条目去重（home 61 条含大量重复）。

---

## 4. 参考

- [AGENTS.md](../../AGENTS.md)（要求原文与行号）
- [UI_COVERAGE.md](UI_COVERAGE.md)（UI/目标覆盖、盒子颜色/OCR/后续证据缺口）
- WIP：[bso_gi/flow/engine.py](../../bso_gi/flow/engine.py)、[bso_gi/flow/loaders.py](../../bso_gi/flow/loaders.py)、[bso_gi/flow/schema.py](../../bso_gi/flow/schema.py)、[bso_gi/vision/shapes.py](../../bso_gi/vision/shapes.py)、[configs/flows](../../configs/flows)、[tests/test_flow.py](../../tests/test_flow.py)、[tests/test_shapes.py](../../tests/test_shapes.py)
- 任务：[home_base.py](../../bso_gi/tasks/builtin/home_base.py)、[order_board.py](../../bso_gi/tasks/builtin/order_board.py)、[claim_rewards.py](../../bso_gi/tasks/builtin/claim_rewards.py)、[activity_daily.py](../../bso_gi/tasks/builtin/activity_daily.py)、[commission_activity.py](../../bso_gi/tasks/builtin/commission_activity.py)、[common/ui.py](../../bso_gi/tasks/common/ui.py)
- 配置/界面：[onedragon.yaml](../../configs/onedragon.yaml)、[app.yaml](../../configs/app.yaml)、[gui_tk.py](../../tools/gui_tk.py)、[coordinator.py](../../bso_gi/tasks/coordinator.py)
- 真实帧证据：[lead_home_center_1.png](../../logs/lead_home_center_1.png)、[seed_warehouse.png](../../logs/real/seed_warehouse.png)、[activity_weekly_claimed.png](../../logs/real/activity_weekly_claimed.png)、[harvest_popup.png](../../logs/real/harvest_popup.png)、[lead_menu.png](../../logs/lead_menu.png)

---

## 5. P1 证据整理（06:50 快照）

> 范围：`logs/real`（12 张，含 06:18 新加的 [harvest_popup2.png](../../logs/real/harvest_popup2.png)）、`logs/rec/v3`（77 帧）、`logs/rec/v4`（38 帧）、`logs/frames`（52 张）共 **179 帧**；全图 OCR + 目视关键帧。OCR 为本机 PP-OCR（项目 `Ocr().read()`），坐标均为 1920×1080 客户区，`(x,y,w,h)`。
> 结论：**二次确认框、战斗统计面板已找到可用帧；活跃获得弹窗、当前邮件页/点全部领取后 仍无可用帧。**

| 目标 | 可用帧 | 判定 | 关键判据（详见下文） |
|---|---|---|---|
| 二次确认框 | [055752.png](../../logs/frames/scheduler-flow-fail-commission_activity-crisis_phase-055752.png) | ✅ 找到完整弹窗 | 正文 OCR「是否放弃领取奖励并结算?」0.974；取消 0.871；确认文字 OCR 不稳；右下深色胶囊按钮（两枚） |
| 战斗统计面板 | [061141.png](../../logs/frames/scheduler-flow-fail-commission_activity-crisis_phase-061141.png) | ✅ 找到面板打开态 | 顶部 tab OCR「总伤害」0.987/「首领伤害」0.997（y≈42）；白色选中胶囊 (738,37,296,50)；右上 X 白叉 (1852..1876,40..65) |
| 活跃获得弹窗 | — | ❌ 179 帧内没有 | 无「恭喜获得」「点击下方空白处关闭」「空白处关闭」；v3 活跃页 f_195–228 只有可领按钮，未点 |
| 当前邮件页 / 点全部领取后 | — | ❌ 179 帧内没有 | 无「邮箱」「全部邮件」「未读邮件」「全部领取」；旧 logs/b_mail_1/2 是 12-15 11:09，不是当前 |

### 5.1 二次确认框 — `055752.png`（05:57:52，1920×1080，失败帧）

- 画面：暗背景 + 居中白色圆角弹窗；左上「提示」，正文「是否放弃领取奖励并结算?」，底部左侧「取消」、右侧「确认」（右按钮带绿色勾图标）；右上角有 X。鼠标指针在按钮下方。
- 全图 OCR（置信度 / 框 / 中心）：
  - `提示` 0.998 `(493,409,108,49)` → `(547,433)`
  - `是否放弃领取奖励并结算?` 0.974 `(842,518,226,31)` → `(955,533)`
  - `取消` 0.871 `(933,644,53,33)` → `(959,660)`
  - **全图 OCR 没有「确认」**；把 (1050,610,400,110) 放大 2× 只读到 `认` 0.94，把右按钮裁切放大 2.5× 读到 `认以` 0.62 —— **不要把 OCR「确认」作为唯一判据**。
- 几何/颜色（实测）：
  - 两枚按钮是深色胶囊，y 638–687：左按钮 `(834,638,240,49)`（取消，中心约 (954,662)）；右按钮 `(1097,638,297,49)`（确认，中心约 (1246,662)）。
  - 颜色样本：弹窗底 `(241,241,242)`；按钮底约 `(56,56,59)` / `(61,65,58)`；弹窗外的暗化背景约 `(14,17,13)`；右按钮内左侧有绿色勾（视觉；可用颜色/模板，不要只靠 OCR 文本）。
  - 对话框右上 X 的白色笔画约在 (1419..1440,414..435)，中心约 (1430,424)（可选关闭路径）。
- 当前代码的兜底：`_pick_giveup_confirm_box` 找不到「确认」时会用「取消」位置右移 200px 估算 (约 x 1186..1446, y 635..685, 中心 (1316,660))，落在本帧右按钮内——这份帧可验证该兜底有效，但仍建议模板化。
- 建议给 vision-dev 的裁切（可直接做模板）：
  - `giveup_confirm.png`：从 `(1090,632,305,61)` 裁（含绿勾 + 确认文字，鼠标不在内）；
  - `giveup_cancel.png`：从 `(828,632,252,61)` 裁；
  - 可选 `giveup_x.png`：`(1408,395,56,56)`；
  - 判定：正文 OCR（区域 160,140,1600,800）命中完整句后，用模板/右侧深色按钮定位确认；点击后确认弹窗消失再继续。

### 5.2 战斗统计面板 — `061141.png`（06:11:41，1920×1080，失败帧）

- 画面：全屏暗色统计面板。顶部居中两个 tab：左侧「总伤害」（白色选中胶囊）、右侧「首领伤害」（暗色未选）；下方 `1P 宵宫 MVP` 标题与伤害/角色/奇波列表（兰香子 7041、米蒂 12917、未音 54734、音霸蛙、库库尔克、电锯螳等）；右上角 X；底部没有「返回」。
- 全图 OCR（部分）：`总伤害` 0.987 `(848,42,76,35)`；`首领伤害` 0.997 `(1100,41,95,36)`；`1P宵宫` 0.948 `(303,154,95,29)`；`7041` 0.996 `(664,222,57,28)`；`12917` 0.999 `(655,317,69,28)`；`54734` 0.937 `(655,412,69,28)`；`库库尔克` 0.999 `(1110,298,98,42)`；`电锯螳` 0.837 `(1117,397,72,40)`；`MVP` 全图未识别（把 (250,120,500,90) 放大 2× 得到 `-MVP` 0.61，位置约 (480,152,75,26)）。
- 几何/颜色：
  - 选中 tab 的白色胶囊连通域 `(738,37,296,50)`；样本色 (800,60) = `(243,242,243)`；未选 tab (1100,60) = `(8,13,17)`；面板顶 (300,20) = `(24,32,39)`；行白条 (700,260) = `(255,255,255)`。
  - 右上关闭 X 的白色笔画 `(1852..1876, 40..65)`，中心约 `(1864,52)`；当前 `shapes.find_close_x` 在这帧返回 **None**（它不是收获弹窗那种深色圆底 X），不要拿 `find_close_x` 当本面板的关闭判据。
  - **重要歧义**：`总伤害`/`首领伤害` 在战斗 HUD 也出现（v3 f_51: (76,331,60,27)/(206,329,66,22)；f_54/f_57/f_60/…同，y≈331）。面板帧在顶部 y≈42、x≈848/1100；因此判面板要用**顶部区域**（如 x 700–1300, y 0–100）+ 白色选中胶囊/`1P`/`MVP`/右上 X，不能只做全屏两个词。
- 建议给 vision-dev：
  - `stats_close.png`：从 `(1836,24,56,56)` 裁右上 X；`stats_tab_total.png` 可裁 `(738,37,296,50)`（或就用 OCR 顶部 ROI）；可以加 `stats_mvp` 参考模板/只作辅助。
  - 面板判定：OCR 在顶部 ROI 同时见 `总伤害`+`首领伤害`（容忍「总伤售」等读法；HUD 位置不同）或检测选中白胶囊 + `1P/MVP` 行；随后用右上 X 或 ESC 关闭，再确认回到结算页（`战斗统计`+`返回`，见 v3 [f_150](../../logs/rec/v3/f_150.png)）。
  - 当前 `_wait_stats_and_return`（[commission_activity.py:905-969](../../bso_gi/tasks/builtin/commission_activity.py#L905-L969)）在 **06:51 已把面板判定从全屏收窄为顶部 ROI (700,0,1300,100)**（[L922-925](../../bso_gi/tasks/builtin/commission_activity.py#L922-L925)，P1 帧 061141 可证）；仍按 ESC 关闭、未用右上 X，也没有在 ESC 后确认面板已关——建议用 `stats_close` 模板点 X 或 ESC 一次后抓新帧确认。

### 5.3 活跃获得弹窗 — 未找到

- 179 帧中没有任何 `恭喜获得`、`点击下方空白处关闭`、`空白处关闭`（以及单独的 `点击下方`）；`获得` 只出现在「可能获得」/「今日已领取」/旧日志等非弹窗文本。
- 现有相关帧：v3 f_195–f_228 是 F5 活跃页，只显示可领按钮（f_228 还在显示列表/按钮），没有点「领取」后的画面；`logs/g5_claim_try.png` 是工作室页而非 F5；旧 `logs/b_f5.png`（12-15）只是旧 F5 页，没有弹窗。**不能当获得弹窗证据。**
- 需要补拍：F5 页先点一个「领取」→ 立刻抓 1–2 张；再点下方亮盒子后抓 1 张。届时核对：弹窗标题/提示文字（`获得`/`恭喜获得`/`点击下方空白处关闭`）、ROI（当前代码用 (420,160,1100,520)）、关闭方式、颜色（弹窗外是否暗化；按钮/关闭X）。
- 已有代码线索（未验证）：[activity_daily.py:416-450](../../bso_gi/tasks/builtin/activity_daily.py#L416-L450) `_dismiss_reward_popup` 按 `点击下方空白处关闭`/`获得` 文字框中心点；[_common.yaml:28-45](../../configs/flows/_common.yaml#L28-L45) 对「获得」用 ESC；都不能当已验证。

### 5.4 当前邮件页 / 点全部领取后 — 未找到

- 179 帧内 `邮箱`、`全部邮件`、`未读邮件`、`全部领取`、`全部删除` 全部 0 命中。
- 旧参考（**范围外、非当前 UI，仅用于临时写定位逻辑**）：[b_mail_1.png](../../logs/b_mail_1.png)、[b_mail_2.png](../../logs/b_mail_2.png)（12-15 11:09）。b_mail_1 全图 OCR：`全部领取` 1.0 `(687,807,80,29)` 中心 (727,821)；`全部删除` 1.0 `(455,806,79,35)`；`未读邮件` 0.98 `(278,407,67,22)`；`收藏邮件` 1.0 `(275,521,73,34)`；`邮箱` 未被 OCR 识别。当前 `menu_btn_mail` 2026-12-15 模板命中 (286,116)，mail_claim_all 模板命中 (725,820)（与旧图一致），但这只是日志，不是当前截图。
- 当前 05:17:53–05:18:07 日志：`menu_btn_mail` 1.00 @(286,116)、`mail_claim_all` 1.00 @(725,820)，点了 3 次按钮仍在 (725,820)，0 次领取；没有「获得/确认」弹窗的 OCR 记录。旧图 `未读邮件 0`，**可能本来就没有可领邮件**，不能据此判断点击失败或确认框。
- 需要补拍：当前 ESC 菜单（含邮件信封）、当前邮件页（未读邮件数）、点击「全部领取」后 1–2 秒（含是否出现确认/奖励弹窗、按钮是否变灰/消失、`未读邮件` 是否变化）。成功判据不能只用按钮消失；`mail_confirm` 模板至今没有；若实机有确认框，按 5.1 同样采模板。

### 5.5 误命中词（不要当目标证据）

- `确认`：危机讨伐列表的 `已确认目标`（如 050045/051849），不是确认框。
- `取消`：v4 f_27–f_48 的 `取消匹配`，不是确认框。
- `获得`：`可能获得`（副本奖励预览），不是活跃奖励弹窗。
- `总伤害`/`首领伤害`：战斗 HUD 也显示（y≈331），不等于战斗统计面板。
- `提示`：标题画面/备案文本里的 `适龄提示`；面板的 `提示` 也需正文句子配合。
- 旧 `logs/g5_claim_try.png`（工作室）、`logs/b_f5.png`（旧 F5）、`logs/b_mail_*`（旧邮件）都不是当前目标帧。

---

## 6. 复核记录（只读，每 10 分钟）

> §1.1/§1.2 最后一列是最近一次复核状态；每次复核追加一行。行号以当次快照为准；WIP 还在变。

| 时间 | 工作树变化 | 复核结果 |
|---|---|---|
| 06:44（报告基线） | HEAD 3d8ee27 + WIP；flows 06:31–06:42、engine 06:41、shapes 06:43 | 初版 R1–R10/B1–B8 状态见各表「现状」与状态列 |
| 06:49 | 无新 commit；engine 06:47（+行；`click_shape`/`close_popup` ratio 兜底仍在）、shapes 06:48（新增 `find_icon_shape`/`near`，engine/flows 未接入）、home/claim flow 未变（06:42/06:41）、test_flow 未变（06:40）、claim/activity/home 任务未变 | **R2、R3、R5、R8、R9、R10 仍未关闭**；R1/R6/R7 同；B2/B3/B4/B5/B7/B8 同；B1/B6 仍符合。本轮无状态变化 |
| 06:59 | 无新 commit；06:50–06:52 的改动：commission_activity 统计面板 OCR 区域从全屏收紧到顶部 ROI (700,0,1300,100)（06:50:54）、tools/all_checks.py 把 test_shapes 加入检查（06:52:28）；evidence 目录无新帧（real 12 / v3 77 / v4 38 / frames 52）；engine/flow/tasks 其余未变 | **B3 部分改善**（统计面板 ROI；仍 ESC 关面板）；R2/R3/R5/R8/R9/R10 仍未关闭；R1/R6/R7 同；B2/B4/B5/B7/B8 同；B1/B6 仍符合。P1 新增证据见 §5 |
| 07:09 | 自查 06:59 后无新 commit、无文件改动；engine 06:47 fallback 仍在、6 个 flow 仍 0 模板；tasks/claim/activity/home 未变；evidence 目录无新帧（real 12/v3 77/v4 38/frames 52） | 与 06:59 同：**R2/R3/R5/R8/R9/R10 仍未关闭**；R1/R6/R7 同；B3 部分改善（统计面板 ROI 收紧）；B2/B4/B5/B7/B8 同；B1/B6 仍符合 |
| 07:19 | 自查 07:09 后无新 commit、无文件改动；engine fallback 仍在、6 个 flow 仍 0 模板；tasks/tests 无变化；evidence 目录无新帧 | 与 06:59/07:09 相同：**R2/R3/R5/R8/R9/R10 仍未关闭**；B3 部分改善（统计面板 ROI 收紧）；其余同前 |

> 边界：本报告覆盖 AGENTS.md 二、三、四中与识别/点击/流程/超时/兜底相关的条款，并静态抽查产品/输入/启动默认项；未做 GUI 视觉验收、打包、依赖隐私、BetterGI 源码参考的逐条翻查，也未执行测试（只读任务）。WIP 在核对期间仍在变（06:31→06:49），最终改动后应重新跑此清单。
