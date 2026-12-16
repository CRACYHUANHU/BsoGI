"""家园基础流程 —— 声明式 Flow 样板任务。

流程定义在 ``configs/flows/home_base.yaml``，由 :mod:`bso_gi.flow` 引擎执行：
每步「抓新帧 → 轮询识别（模板/OCR）→ 点击 → expect 确认上一步 → 下一步」，
没命中/没确认会等待重试并打 ``[没找到]/[未确认]/[确认]/[流]`` 日志，最终失败返回
``defer`` 并写明步骤 —— 不再靠写死坐标兜底，也不再假 done。

保留在 Python 里的复杂逻辑（用 ``call`` 回调）：
- ``goto_hub``：进入家园中枢的状态机（等加载 / 识别 ESC 菜单「家园中枢」/ 等 home_hub_title）；
  菜单按钮只认模板 ``menu_btn_hub`` 或 OCR「家园中枢」，不点固定坐标。
- ``order_board_and_back``：嵌入 :class:`OrderBoardTask` 子流程并回到家园中枢。

用户指定顺序（YAML）：
    家园中枢 → 两个小篮子收取 → 货品出售 → 订单看板
    → 回中枢 → 耕作小屋 → 一键收取 → 种子管理 → 一键添加 → 关种子仓库
奇波餐桌默认不做。
"""
from __future__ import annotations

import os

from ..base import Task, TaskContext, TaskResult, Verb
from . import get_actions
from .activity_daily import box_center, pick_text_box

#: ESC 菜单底部「家园中枢」按钮（logs/lead_menu.png 实测文字框约 (515,992,130,27)）
MENU_HUB_TEXT_REGION = (450, 900, 350, 150)
MENU_HUB_TEXTS = ("家园中枢",)
MENU_ENVELOPE_REGION = (200, 75, 420, 80)
MENU_TEXTS = ("任务", "成就", "背包", "家园中枢", "邮件")
HUB_TITLE_REGION = (0, 0, 900, 150)


class HomeBaseTask(Task):
    name = "home_base"
    label = "家园收取"
    description = "声明式流程：家园中枢→两个小篮子→货品出售/订单看板→耕作小屋宝箱→种子管理(优先高星+一键添加)"
    default_interval = 4 * 3600
    default_enabled = True

    def __init__(self, config=None):
        super().__init__(config)
        self.feed_enabled = bool(self.config.get("feed_enabled", False))
        self.page_timeout = float(self.config.get("page_timeout", 25.0))

    # ── 状态机（进入家园中枢）────────────────────────────────────────────
    @staticmethod
    def _at_hub(ctx: TaskContext) -> bool:
        """是否在家园中枢：标题模板 / OCR「家园中枢」/ 中枢篮子模板，任一确认即可。"""
        for name in ("home_hub_title",):
            try:
                if ctx.has(name, threshold=0.82):
                    return True
            except Exception:  # noqa: BLE001
                pass
        try:
            items = list(ctx.read_text(HUB_TITLE_REGION, min_conf=0.3) or [])
            if pick_text_box(items, ("家园中枢", "家园中")) is not None:
                return True
        except Exception:  # noqa: BLE001
            pass
        for name in ("home_hub_basket_buildings", "home_hub_basket_ranch"):
            try:
                if ctx.has(name, threshold=0.82):
                    return True
            except Exception:  # noqa: BLE001
                pass
        return False

    @staticmethod
    def _menu_open(ctx: TaskContext) -> bool:
        """是否在 ESC 菜单：模板 / 信封形状 / OCR 菜单文字，任一确认即可。"""
        for name, thr in (("menu_btn_mail", 0.85), ("menu_btn_hub", 0.82),
                          ("menu_btn_home", 0.85)):
            try:
                if ctx.has(name, threshold=thr):
                    return True
            except Exception:  # noqa: BLE001
                pass
        try:
            frame = ctx.grab_or_none()
            if frame is not None and getattr(frame, "image", None) is not None:
                from ...vision.shapes import find_envelope
                if find_envelope(frame, region=MENU_ENVELOPE_REGION) is not None:
                    return True
        except Exception:  # noqa: BLE001
            pass
        try:
            items = list(ctx.read_text((400, 940, 1480, 110), min_conf=0.4) or [])
            if pick_text_box(items, MENU_TEXTS) is not None:
                return True
        except Exception:  # noqa: BLE001
            pass
        return False

    @staticmethod
    def _in_world(ctx: TaskContext) -> bool:
        """是否在大世界：小地图 / 技能栏 / 任务追踪任一 HUD 模板命中。"""
        for name, thr in (("hud_minimap", 0.80), ("hud_skillbar", 0.80),
                          ("hud_quest_tracker", 0.80)):
            try:
                if ctx.has(name, threshold=thr):
                    return True
            except Exception:  # noqa: BLE001
                pass
        return False

    def _wait_hub(self, ctx: TaskContext, timeout=None) -> bool:
        """轮询等家园中枢出现（可配 page_timeout，默认 25s，不靠一次固定 sleep 判页面）。"""
        total = float(self.page_timeout if timeout is None else timeout)
        interval = 0.5
        polls = max(1, int(round(total / interval)))
        for i in range(polls):
            if ctx.should_stop():
                return False
            if hasattr(ctx, "invalidate"):
                ctx.invalidate()
            if self._at_hub(ctx):
                return True
            if i + 1 < polls:
                ctx.sleep(interval)
        return self._at_hub(ctx)

    def _click_menu_hub(self, ctx: TaskContext) -> bool:
        """点 ESC 菜单的「家园中枢」：模板 menu_btn_hub → OCR「家园中枢」，都没有就等待重试。"""
        m = None
        try:
            m = ctx.wait("menu_btn_hub", timeout=0.8, threshold=0.82)
        except Exception:  # noqa: BLE001
            m = None
        if m is not None:
            ctx.log.action("[家园] 菜单点「家园中枢」模板 (%.2f)", float(getattr(m, "score", 0.0)))
            ctx.click_match(m)
            return True
        # 模板没命中：用 OCR 在菜单底部区域找「家园中枢」（不点坐标）
        try:
            items = list(ctx.read_text(MENU_HUB_TEXT_REGION, min_conf=0.45) or [])
        except Exception:  # noqa: BLE001
            items = []
        box = pick_text_box(items, MENU_HUB_TEXTS)
        if box is not None:
            cx, cy = box_center(box)
            ctx.log.action("[家园] 菜单点「家园中枢」OCR (%d,%d)", cx, cy)
            ctx.click(cx, cy)
            return True
        ctx.log.warn("[没找到] 菜单「家园中枢」，等待重试")
        return False

    def _goto_hub(self, ctx: TaskContext) -> bool:
        """确保进入「家园中枢」：先认画面（中枢/菜单/大世界/其它），再决定点哪里或按 ESC。

        ESC 只在确认过大世界或菜单时才按，整个进入过程最多 2 次（未知状态另有 1 次上限）；
        每按一次都轮询等画面变化，绝不盲按。
        """
        if self._at_hub(ctx):
            ctx.log.info("[家园] 已在家园中枢")
            return True
        esc_count = 0
        menu_clicks = 0
        unknown_esc = 0
        idle_logged = False
        interval = 0.5
        polls = max(1, int(round(self.page_timeout / interval)))
        for loop in range(polls):
            if ctx.should_stop():
                return False
            if hasattr(ctx, "invalidate"):
                ctx.invalidate()
            if self._at_hub(ctx):
                ctx.log.info("[家园] 已进入家园中枢（第 %d 次探测）", loop + 1)
                return True
            if self._menu_open(ctx):
                if menu_clicks >= 3:
                    break
                menu_clicks += 1
                if self._click_menu_hub(ctx):
                    if self._wait_hub(ctx):
                        ctx.log.info("[家园] 进入家园中枢成功")
                        return True
                    ctx.log.warn("[家园] 点了菜单「家园中枢」但没看到中枢标题（第%d次）",
                                 menu_clicks)
                else:
                    ctx.sleep(0.5)
                    ctx.invalidate()
                continue
            if self._in_world(ctx):
                if esc_count >= 2:
                    ctx.log.warn("[家园] 大世界画面按过 2 次 ESC 仍没打开菜单，等待重试")
                    ctx.sleep(interval)
                    continue
                get_actions().press(ctx, "escape")
                esc_count += 1
                ctx.log.action("[家园] 大世界画面 → 按 ESC 打开菜单（第%d次）", esc_count)
                ctx.sleep(1.0)
                ctx.invalidate()
                continue
            # 看不到中枢/菜单/大世界（加载中或未知弹窗）：最多按一次 ESC，之后只等待与重查
            if unknown_esc == 0:
                unknown_esc += 1
                esc_count += 1
                get_actions().press(ctx, "escape")
                ctx.log.action("[家园] 画面不在中枢/菜单/大世界，按一次 ESC 试试（限 1 次）")
                ctx.sleep(1.0)
                ctx.invalidate()
                continue
            if not idle_logged:
                ctx.log.info("[家园] 还看不到大世界/ESC 菜单/家园中枢（可能加载中），等待…")
                idle_logged = True
            ctx.sleep(interval)
        ctx.log.warn("[家园] 没能进入家园中枢（ESC×%d，菜单尝试×%d）；可能还在加载或不在大世界",
                     esc_count, menu_clicks)
        return False

    # ── Flow 回调 ─────────────────────────────────────────────────────────
    def _cb_goto_hub(self, ctx: TaskContext, step) -> bool:
        return self._goto_hub(ctx)

    def _cb_order_board(self, ctx: TaskContext, step):
        from .order_board import OrderBoardTask

        res = OrderBoardTask(self.config).run(ctx)
        ok = getattr(res, "verb", None) is Verb.DONE
        if not ok:
            ctx.log.warn("[家园] 订单看板未完成（记录后继续后面的步骤）：%s",
                         getattr(res, "message", res))
        # 不管订单看板成没成，都回到家园中枢：后面的 耕作小屋/种子 步骤要在这里继续
        if not self._goto_hub(ctx):
            ctx.log.warn("[家园] 订单看板后没能回到家园中枢")
            if not ok:
                return res
            return False
        if not ok:
            ctx.log.info("[家园] 订单看板未完成，已回到家园中枢 → 继续后面的步骤")
            return res
        return res

    @staticmethod
    def _flow_path() -> str:
        try:
            from ...config import CONFIG_DIR
            from ...paths import BUNDLE_DIR
        except Exception:  # noqa: BLE001
            return ""
        for p in (os.path.join(CONFIG_DIR, "flows", "home_base.yaml"),
                  os.path.join(BUNDLE_DIR, "configs", "flows", "home_base.yaml")):
            if os.path.exists(p):
                return p
        return ""

    # ── 主流程（交给 Flow 引擎）──────────────────────────────────────────
    def run(self, ctx: TaskContext) -> TaskResult:
        path = self._flow_path()
        if not path:
            return TaskResult.defer(600, "找不到流程定义 configs/flows/home_base.yaml")
        try:
            from ...flow import load_flow, run_flow
            flow = load_flow(path)
        except Exception as e:  # noqa: BLE001
            return TaskResult.defer(600, f"加载家园流程失败: {e}")
        return run_flow(
            ctx, flow,
            callbacks={"goto_hub": self._cb_goto_hub,
                       "order_board_and_back": self._cb_order_board},
        )
