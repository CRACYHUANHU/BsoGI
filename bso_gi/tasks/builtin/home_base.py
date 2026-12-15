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


class HomeBaseTask(Task):
    name = "home_base"
    label = "家园收取"
    description = "声明式流程：家园中枢→两个小篮子→货品出售/订单看板→耕作小屋宝箱→种子管理(优先高星+一键添加)"
    default_interval = 4 * 3600
    default_enabled = True

    def __init__(self, config=None):
        super().__init__(config)
        self.feed_enabled = bool(self.config.get("feed_enabled", False))

    # ── 状态机（进入家园中枢）────────────────────────────────────────────
    @staticmethod
    def _at_hub(ctx: TaskContext) -> bool:
        try:
            return bool(ctx.has("home_hub_title", threshold=0.82))
        except Exception:  # noqa: BLE001
            return False

    def _wait_hub(self, ctx: TaskContext, polls: int = 8, interval: float = 0.5) -> bool:
        for i in range(max(1, int(polls))):
            if ctx.should_stop():
                return False
            ctx.invalidate()
            if self._at_hub(ctx):
                return True
            if i + 1 < int(polls):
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

    def _goto_hub(self, ctx: TaskContext, max_loops: int = 20) -> bool:
        """确保进入「家园中枢」：加载中等待 / 大世界 ESC 开菜单 / 菜单点「家园中枢」/ 等标题。"""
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
                menu_open = bool(
                    ctx.has("menu_btn_mail", threshold=0.85)
                    or ctx.has("menu_btn_hub", threshold=0.82)
                    or ctx.has("menu_btn_home", threshold=0.85)
                )
            except Exception:  # noqa: BLE001
                menu_open = False
            if menu_open:
                if menu_clicks >= 4:
                    break
                menu_clicks += 1
                if self._click_menu_hub(ctx):
                    ctx.sleep(1.5)
                    ctx.invalidate()
                    if self._wait_hub(ctx, polls=8, interval=0.5):
                        ctx.log.info("[家园] 进入家园中枢成功")
                        return True
                    ctx.log.warn("[家园] 点了菜单「家园中枢」但没看到 home_hub_title（第%d次）",
                                 menu_clicks)
                else:
                    ctx.sleep(0.6)
                    ctx.invalidate()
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
        ctx.log.warn("[家园] 没能进入家园中枢（ESC×%d，菜单尝试×%d）；可能还在加载或不在大世界",
                     esc_count, menu_clicks)
        return False

    # ── Flow 回调 ─────────────────────────────────────────────────────────
    def _cb_goto_hub(self, ctx: TaskContext, step) -> bool:
        return self._goto_hub(ctx)

    def _cb_order_board(self, ctx: TaskContext, step):
        from .order_board import OrderBoardTask

        res = OrderBoardTask(self.config).run(ctx)
        if getattr(res, "verb", None) is not Verb.DONE:
            ctx.log.warn("[家园] 订单看板未完成：%s", getattr(res, "message", res))
            return res
        if not self._goto_hub(ctx):
            ctx.log.warn("[家园] 订单看板后没能回到家园中枢")
            return False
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
