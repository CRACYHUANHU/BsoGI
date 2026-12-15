"""家园基础流程 —— 固定脚本（点哪里、等多久以实机录像/模板为准，但每一步都带校验与日志）。

用户指定的顺序：
    家园中枢 → 两个小篮子一键收取（建筑管理右侧 / 奇波牧场上方）
    → 货品出售 → 订单看板
    → 回中枢 → 耕作小屋 → 宝箱「一键收取」→ 关收获弹窗
    → 种子管理 → 确认「优先播种高星种子」→「一键添加」→ 关
奇波餐桌默认不做。

2026-12-16 实机修复（v5 录屏 + 00:40 日志）：
- 旧版开局「盲按 ESC + 点 (578,1006)」：刚 open_game 完游戏还在加载 / ESC 菜单没开时
  点空，后面两个篮子、货品出售、订单看板全找不到，`_tap` 又不打日志，最后还报 done。
  现在 `_goto_hub()` 先判定：已在中枢 → 直接用；ESC 菜单可见（`menu_btn_home`/`menu_btn_mail`）
  → 点「家园」并等 `home_hub_title`；大世界（`hud_minimap`）→ ESC 开菜单；加载中 → 等，
  最多约 20s，并打 `[家园]` 日志。
- 模板和实机 UI 背景有差异的按钮（`home_hub_farm` / `home_hub_orders` / `home_hub_sell` /
  `home_collect_all`）：模板没命中时走 OCR 兜底（归一化后按标签文字点），再退到实机坐标兜底；
  每一步都有 `[家园]` 点击/失败日志。
- 种子页「一键添加」在实机 OCR 会被读成「添加 / 寺添加 / 专添力口」，改为在右下按钮区域
  低阈值 OCR 找「添加」，仍读不到才点实测坐标。
- 任一关键步骤失败 → 返回 `defer`（不再把失败的流程报 done），文案列出未完成步骤。
"""
from __future__ import annotations

from ..base import Task, TaskContext, TaskResult, Verb
from ..common.ui import click_if_found
from . import get_actions
from .activity_daily import box_center, pick_text_box

# 键位不再写死在这里：ESC / G(家园中枢) / H(进入·离开家园) 的 VK 码在
# configs/actions.yaml 的动作表里（escape / home_hub / home_leave）。
# 本流程目前走「ESC 开菜单 → 点家园中枢」，不直接按 G/H。

# 菜单底部「家园中枢」按钮（1920x1080 实测）
MENU_HUB = (578, 1006)

# ── 兜底区域 / 坐标（按 1920x1080；来自 v5 录屏 f_105/f_108/f_114 与实机日志）────
#: 家园中枢底部「耕作小屋 / 奇波餐桌 / 订单看板 / 奇波牧场 / 奇波管理」这一行
HUB_FARM_REGION = (1180, 940, 260, 110)
HUB_FARM_TEXTS = ("耕作小屋", "进作小屋", "作小屋", "小屋")
HUB_FARM_FALLBACK = (1292, 1000)
HUB_ORDERS_REGION = (1420, 940, 320, 110)
HUB_ORDERS_TEXTS = ("订单看板", "订单", "看板")
HUB_ORDERS_FALLBACK = (1541, 1004)
HUB_SELL_REGION = (120, 760, 450, 140)
HUB_SELL_TEXTS = ("货品出售", "货品", "出售")
HUB_SELL_FALLBACK = (315, 842)

#: 耕作小屋页「一键收取」：文字约 (1402,879)，宝箱约 (1385,930)
FARM_COLLECT_REGION = (1250, 800, 400, 220)
FARM_COLLECT_TEXTS = ("一键收取", "收取")
FARM_COLLECT_FALLBACK = (1385, 930)

#: 种子仓库右下黄色圆按钮「一键添加」：实机 OCR 常只读成「添加 / 寺添加 / 专添力口 /
#: 滋加 / 漆加」（低置信），全屏 OCR 易漏；在右下按钮区域（v5 f_114 实测可读到「添加」）
#: 用 min_conf=0.2 找；区域里只有这个按钮，关键词放宽到含「加」也不会误点别处
SEED_ADD_REGION = (1500, 820, 400, 230)
SEED_ADD_TEXTS = ("一键添加", "添加", "添力口", "汤加", "滋加", "漆加", "加")
SEED_ADD_FALLBACK = (1697, 977)


class HomeBaseTask(Task):
    name = "home_base"
    label = "家园收取"
    description = "固定脚本：家园中枢→两个小篮子→货品出售/订单看板→耕作小屋宝箱→种子管理(优先高星+一键添加)"
    default_interval = 4 * 3600
    default_enabled = True

    def __init__(self, config=None):
        super().__init__(config)
        self.feed_enabled = bool(self.config.get("feed_enabled", False))

    # ── 状态 / 日志辅助 ──────────────────────────────────────────────────
    @staticmethod
    def _at_hub(ctx: TaskContext) -> bool:
        try:
            return bool(ctx.has("home_hub_title", threshold=0.82))
        except Exception:  # noqa: BLE001
            return False

    def _wait_hub(self, ctx: TaskContext, polls: int = 8, interval: float = 0.5) -> bool:
        """轮询等 home_hub_title 出现（每次都用新帧）。"""
        for i in range(max(1, int(polls))):
            if ctx.should_stop():
                return False
            ctx.invalidate()
            if self._at_hub(ctx):
                return True
            if i + 1 < int(polls):
                ctx.sleep(interval)
        return self._at_hub(ctx)

    def _goto_hub(self, ctx: TaskContext, max_loops: int = 20) -> bool:
        """确保进入「家园中枢」（加载等待 / ESC 菜单 / 3D 场景 / 子页都能回到这里）。"""
        if self._at_hub(ctx):
            ctx.log.info("[家园] 已在家园中枢")
            return True
        esc_count = 0
        menu_clicks = 0
        idle_logged = False
        for loop in range(max(1, int(max_loops))):
            if ctx.should_stop():
                return False
            ctx.invalidate()
            if self._at_hub(ctx):
                ctx.log.info("[家园] 已进入家园中枢（第 %d 次探测）", loop + 1)
                return True
            menu_open = False
            try:
                menu_open = bool(ctx.has("menu_btn_home", threshold=0.80)
                                 or ctx.has("menu_btn_mail", threshold=0.80))
            except Exception:  # noqa: BLE001
                menu_open = False
            if menu_open:
                if menu_clicks >= 3:
                    break
                menu_clicks += 1
                hit = click_if_found(ctx, "menu_btn_home", threshold=0.80)
                if hit:
                    ctx.log.action("[家园] 菜单点「家园」（第%d次）→ 等家园中枢", menu_clicks)
                else:
                    ctx.log.action("[家园] 菜单没匹配到 menu_btn_home，点兜底 (%d,%d)（第%d次）",
                                   MENU_HUB[0], MENU_HUB[1], menu_clicks)
                    ctx.click(MENU_HUB[0], MENU_HUB[1])
                ctx.sleep(2.2)
                ctx.invalidate()
                if self._wait_hub(ctx, polls=8, interval=0.5):
                    ctx.log.info("[家园] 进入家园中枢成功")
                    return True
                ctx.log.warn("[家园] 点了菜单「家园」但没看到家园中枢标题（第%d次）", menu_clicks)
                continue
            world = False
            try:
                world = bool(ctx.has("hud_minimap", threshold=0.80))
            except Exception:  # noqa: BLE001
                world = False
            if world:
                if esc_count >= 6:
                    break
                get_actions().press(ctx, "escape")
                esc_count += 1
                ctx.sleep(1.0)
                ctx.invalidate()
                continue
            # 既不在中枢、看不到 ESC 菜单、也看不到大世界 HUD：多半还在加载
            # （open_game 刚点完「开始旅程」）→ 等一会儿；偶尔按 ESC 退出未知子页
            if not idle_logged:
                ctx.log.info("[家园] 还看不到大世界/ESC 菜单/家园中枢（可能加载中），等待…")
                idle_logged = True
            ctx.sleep(0.8)
            ctx.invalidate()
            if self._at_hub(ctx):
                ctx.log.info("[家园] 已进入家园中枢")
                return True
            if esc_count < 4:
                get_actions().press(ctx, "escape")
                esc_count += 1
                ctx.sleep(1.0)
                ctx.invalidate()
        ctx.log.warn("[家园] 没能进入家园中枢（ESC×%d，菜单点击×%d）；可能还在加载或不在大世界",
                     esc_count, menu_clicks)
        return False

    # ── OCR / 点击辅助 ───────────────────────────────────────────────────
    def _pick_ocr(self, ctx: TaskContext, region, keywords, min_conf: float = 0.35):
        """OCR 区域找关键字，返回 ((x,y,w,h), 文本) 或 None。"""
        try:
            items = list(ctx.read_text(region, min_conf=min_conf) or [])
        except Exception as e:  # noqa: BLE001
            ctx.log.warn("[家园] OCR 读取失败 region=%s: %s", region, e)
            return None
        hit = pick_text_box(items, keywords, min_conf=min_conf)
        if hit is None:
            return None
        text = ""
        for it in items:
            t = str(getattr(it, "text", "") or "")
            if any(k in t for k in keywords):
                text = t
                break
        return hit, (text or str(keywords[0]))

    def _tap(self, ctx: TaskContext, name: str, wait: float, threshold: float = 0.82, *,
             region=None, timeout: float = 1.2,
             ocr_keywords=(), ocr_region=None, ocr_min_conf: float = 0.35,
             ocr_retries: int = 1, fallback=None) -> bool:
        """模板 → OCR 兜底 → 坐标兜底；命中/失败都打 `[家园]` 日志；点后 sleep + invalidate。"""
        kwargs = {"threshold": threshold}
        if region is not None:
            kwargs["region"] = region
        m = None
        try:
            m = ctx.wait(name, timeout=timeout, **kwargs) if timeout > 0 else ctx.find(name, **kwargs)
        except Exception as e:  # noqa: BLE001
            ctx.log.warn("[家园] 模板 %s 查找异常: %s", name, e)
        if m is not None:
            try:
                score = float(getattr(m, "score", 0.0))
            except (TypeError, ValueError):
                score = 0.0
            ctx.log.action("[家园] 点模板 %s (%.2f)", name, score)
            ctx.click_match(m)
            ctx.sleep(wait)
            ctx.invalidate()
            return True
        if ocr_keywords:
            for attempt in range(max(1, int(ocr_retries))):
                got = self._pick_ocr(ctx, ocr_region or region or (0, 0, 1920, 1080),
                                     ocr_keywords, ocr_min_conf)
                if got is not None:
                    box, text = got
                    cx, cy = box_center(box)
                    ctx.log.action("[家园] %s 模板没命中，OCR 兜底点「%s」(%d,%d)",
                                   name, text, cx, cy)
                    ctx.click(cx, cy)
                    ctx.sleep(wait)
                    ctx.invalidate()
                    return True
                if attempt + 1 < max(1, int(ocr_retries)):
                    ctx.sleep(0.5)
                    ctx.invalidate()
        if fallback is not None:
            ctx.log.action("[家园] %s 模板/OCR 都没命中，点兜底坐标 (%d,%d)",
                           name, int(fallback[0]), int(fallback[1]))
            ctx.click(int(fallback[0]), int(fallback[1]))
            ctx.sleep(wait)
            ctx.invalidate()
            return True
        ctx.log.warn("[家园] 没找到 %s（阈值 %.2f%s%s），该步骤失败", name, threshold,
                     f"，区域 {region}" if region else "",
                     f"，OCR 也没读到 {'/'.join(ocr_keywords)}" if ocr_keywords else "")
        return False

    def _close_harvest(self, ctx: TaskContext) -> None:
        m = None
        try:
            m = ctx.wait("harvest_popup_close", timeout=1.0, threshold=0.85)
        except Exception:  # noqa: BLE001
            m = None
        if m is not None:
            ctx.log.action("[家园] 关闭收获弹窗 (%.2f)", float(getattr(m, "score", 0.0)))
            try:
                ctx.click_match(m)
            except Exception:  # noqa: BLE001
                pass
        else:
            ctx.log.debug("[家园] 没看到收获弹窗（空篮/已自动关）")
        ctx.sleep(1.2)
        ctx.invalidate()

    def _click_seed_add(self, ctx: TaskContext) -> bool:
        """种子仓库：右下「一键添加」（OCR 低阈值 + 归一化，读不到再坐标兜底）。"""
        for attempt in range(3):
            if ctx.should_stop():
                return False
            got = self._pick_ocr(ctx, SEED_ADD_REGION, SEED_ADD_TEXTS, min_conf=0.2)
            if got is not None:
                box, text = got
                cx, cy = box_center(box)
                ctx.log.action("[家园] 种子管理点「一键添加」(%d,%d)（OCR「%s」）", cx, cy, text)
                ctx.click(cx, cy)
                ctx.sleep(1.5)
                ctx.invalidate()
                return True
            ctx.sleep(0.6)
            ctx.invalidate()
        cx, cy = SEED_ADD_FALLBACK
        ctx.log.warn("[家园] 种子页 OCR 没读到「一键添加」，点兜底坐标 (%d,%d)", cx, cy)
        ctx.click(cx, cy)
        ctx.sleep(1.5)
        ctx.invalidate()
        return True

    # ── 主流程（线性 + 每步校验）──────────────────────────────────────────
    def run(self, ctx: TaskContext) -> TaskResult:
        d: dict[str, str] = {
            "篮1": "×", "篮2": "×", "货品出售": "×", "订单看板": "×",
            "耕作小屋": "×", "一键收取": "×", "种子管理": "×", "一键添加": "×",
        }

        # 0) 进入家园中枢（先确认状态，不再盲按 ESC + 盲点坐标）
        ctx.log.info("[家园] 开始：准备进入家园中枢")
        if not self._goto_hub(ctx):
            if ctx.should_stop():
                return TaskResult.defer(60, "被中断", **d)
            return TaskResult.defer(
                600, "没进入家园中枢（可能还在加载 / ESC 菜单没打开），未执行家园步骤", **d)

        # ① 两个小篮子一键收取
        for key, anchor in (("篮1", "home_hub_basket_buildings"),
                            ("篮2", "home_hub_basket_ranch")):
            ok = self._tap(ctx, anchor, 1.8, timeout=1.5)
            d[key] = "✓" if ok else "×"
            if not ok and not self._at_hub(ctx):
                ctx.log.warn("[家园] 点 %s 时不在家园中枢，尝试回到中枢", anchor)
                self._goto_hub(ctx)
            self._close_harvest(ctx)

        # ② 货品出售 → 页面左下角「订单看板」；点不到就改从家园中枢直接开订单看板
        sell_ok = self._tap(
            ctx, "home_hub_sell", 2.5, timeout=1.5,
            ocr_keywords=HUB_SELL_TEXTS, ocr_region=HUB_SELL_REGION, ocr_min_conf=0.35,
            fallback=HUB_SELL_FALLBACK,
        )
        d["货品出售"] = "✓" if sell_ok else "×"
        if sell_ok:
            ctx.click(93, 1038)      # 货品出售页左下角「订单看板」
            ctx.sleep(3.0)
            ctx.invalidate()
        else:
            ctx.log.warn("[家园] 货品出售没点到，跳过 (93,1038)；直接从家园中枢点「订单看板」")
            self._tap(
                ctx, "home_hub_orders", 2.0, timeout=1.0,
                ocr_keywords=HUB_ORDERS_TEXTS, ocr_region=HUB_ORDERS_REGION, ocr_min_conf=0.35,
                fallback=HUB_ORDERS_FALLBACK,
            )

        # 订单看板也是一条线：进来后直接跑订单看板任务（提交/按需生产/领取/刷新）
        order_ok = False
        try:
            from .order_board import OrderBoardTask
            _ob = OrderBoardTask(self.config).run(ctx)
            d["订单看板"] = getattr(_ob, "message", "✓")
            order_ok = getattr(_ob, "verb", None) is Verb.DONE
            if not order_ok:
                ctx.log.warn("[家园] 订单看板未完成：%s", d["订单看板"])
        except Exception as exc:  # noqa: BLE001
            d["订单看板"] = f"出错: {exc}"
            ctx.log.warn("[家园] 订单看板异常: %s", exc)

        # ③ 回中枢 → 耕作小屋
        if not self._goto_hub(ctx):
            if ctx.should_stop():
                return TaskResult.defer(60, "被中断", **d)
            return TaskResult.defer(
                600, "订单看板后没回到家园中枢，未执行耕作小屋/种子管理", **d)
        farm_ok = self._tap(
            ctx, "home_hub_farm", 3.0, timeout=1.5,
            ocr_keywords=HUB_FARM_TEXTS, ocr_region=HUB_FARM_REGION, ocr_min_conf=0.30,
            fallback=HUB_FARM_FALLBACK,
        )
        d["耕作小屋"] = "✓" if farm_ok else "×"

        if not farm_ok:
            ctx.log.warn("[家园] 没进入耕作小屋，跳过「一键收取」与「种子管理」")
        else:
            # ④ 宝箱「一键收取」→ 关收获弹窗（模板 0.709 左右，区域内放宽阈值 + OCR 兜底）
            collect_ok = self._tap(
                ctx, "home_collect_all", 2.0, threshold=0.66, timeout=1.0,
                region=FARM_COLLECT_REGION,
                ocr_keywords=FARM_COLLECT_TEXTS, ocr_region=FARM_COLLECT_REGION,
                ocr_min_conf=0.30, fallback=FARM_COLLECT_FALLBACK,
            )
            d["一键收取"] = "✓" if collect_ok else "×"
            self._close_harvest(ctx)

            # ⑤ 种子管理 → 「优先播种高星种子」默认已勾 → 点「一键添加」
            seed_ok = self._tap(ctx, "home_seed_manage", 2.0, timeout=1.5)
            d["种子管理"] = "✓" if seed_ok else "×"
            if seed_ok:
                d["一键添加"] = "✓" if self._click_seed_add(ctx) else "×"
            else:
                d["一键添加"] = "×"

            # ⑥ 关闭种子仓库
            get_actions().press(ctx, "escape")
            ctx.sleep(1.0)

        failures = [k for k in ("篮1", "篮2", "货品出售", "耕作小屋", "一键收取",
                                "种子管理", "一键添加") if d.get(k) != "✓"]
        if not order_ok:
            failures.append("订单看板")
        if failures:
            msg = "家园流程未完成：" + "、".join(failures) + "（见日志 [家园]）"
            ctx.log.warn("[家园] %s", msg)
            return TaskResult.defer(600, msg, **d)
        return TaskResult.done("家园基础流程完成", **d)
