"""家园基础流程 —— 固定机械脚本（点哪里、等多久都写死，不做现场判断）。

用户指定的顺序：
    家园中枢 → 两个小篮子一键收取（建筑管理右侧 / 奇波牧场上方）
    → 货品出售 → 订单看板
    → 回中枢 → 耕作小屋 → 宝箱「一键收取」→ 关收获弹窗
    → 种子管理 → 确认「优先播种高星种子」→「一键添加」→ 关
奇波餐桌默认不做。
"""
from __future__ import annotations

from ..base import Task, TaskContext, TaskResult
from ..common.ui import click_if_found
from . import get_actions

# 键位不再写死在这里：ESC / G(家园中枢) / H(进入·离开家园) 的 VK 码在
# configs/actions.yaml 的动作表里（escape / home_hub / home_leave）。
# 本流程目前走「ESC 开菜单 → 点家园中枢」，不直接按 G/H。

# 菜单底部「家园中枢」按钮（1920x1080 实测）
MENU_HUB = (578, 1006)


class HomeBaseTask(Task):
    name = "home_base"
    label = "家园收取"
    description = "固定脚本：家园中枢→两个小篮子→货品出售/订单看板→耕作小屋宝箱→种子管理(优先高星+一键添加)"
    default_interval = 4 * 3600
    default_enabled = True

    def __init__(self, config=None):
        super().__init__(config)
        self.feed_enabled = bool(self.config.get("feed_enabled", False))

    # ── 固定动作 ──────────────────────────────────────────────────────
    def _tap(self, ctx: TaskContext, name: str, wait: float, threshold: float = 0.82) -> bool:
        ok = click_if_found(ctx, name, threshold=threshold)
        ctx.sleep(wait)
        ctx.invalidate()
        return ok

    def _close_harvest(self, ctx: TaskContext) -> None:
        click_if_found(ctx, "harvest_popup_close", threshold=0.85)
        ctx.sleep(1.2)
        ctx.invalidate()

    # ── 主流程（线性，不判断）──────────────────────────────────────────
    def run(self, ctx: TaskContext) -> TaskResult:
        d: dict[str, str] = {}

        # 0) 打开家园中枢：ESC → 菜单 → 点「家园中枢」→ 等 2.5s
        get_actions().press(ctx, "escape")
        ctx.sleep(1.2)
        ctx.invalidate()
        ctx.click(MENU_HUB[0], MENU_HUB[1])
        ctx.sleep(2.5)
        ctx.invalidate()

        # ① 两个小篮子一键收取
        for key, anchor in (("篮1", "home_hub_basket_buildings"), ("篮2", "home_hub_basket_ranch")):
            d[key] = "✓" if self._tap(ctx, anchor, 1.8) else "×"
            self._close_harvest(ctx)

        # ② 货品出售 → 页面左下角「订单看板」
        d["货品出售"] = "✓" if self._tap(ctx, "home_hub_sell", 2.5) else "×"
        ctx.click(93, 1038)      # 货品出售页左下角「订单看板」
        ctx.sleep(3.0)
        ctx.invalidate()
        # 订单看板也是一条线：进来后直接跑订单看板任务（提交/按需生产/领取/刷新）
        try:
            from .order_board import OrderBoardTask
            _ob = OrderBoardTask(self.config).run(ctx)
            d["订单看板"] = getattr(_ob, "message", "✓")
        except Exception as exc:  # noqa: BLE001
            d["订单看板"] = f"出错: {exc}"

        # ③ 回中枢：ESC → 点菜单底部「家园中枢」（不在家园时也能点它）→ 耕作小屋
        get_actions().press(ctx, "escape")
        ctx.sleep(1.2)
        ctx.invalidate()
        ctx.click(MENU_HUB[0], MENU_HUB[1])
        ctx.sleep(2.5)
        ctx.invalidate()
        d["耕作小屋"] = "✓" if self._tap(ctx, "home_hub_farm", 3.0) else "×"

        # ④ 宝箱「一键收取」→ 关收获弹窗
        d["一键收取"] = "✓" if self._tap(ctx, "home_collect_all", 2.0) else "×"
        self._close_harvest(ctx)

        # ⑤ 种子管理 → 「优先播种高星种子」默认已勾 → 点「一键添加」
        d["种子管理"] = "✓" if self._tap(ctx, "home_seed_manage", 2.0) else "×"
        texts = []
        try:
            texts = ctx.read_text((0, 0, 1920, 1080), min_conf=0.4)
        except Exception:  # noqa: BLE001
            pass
        btn = next((t for t in texts if "一键添加" in getattr(t, "text", "")), None)
        if btn is not None and getattr(btn, "box", None):
            b = btn.box
            ctx.click(b[0] + b[2] // 2, b[1] + b[3] // 2)
            ctx.sleep(1.5)
            ctx.invalidate()
            d["一键添加"] = "✓"
        else:
            d["一键添加"] = "×"

        # ⑥ 关闭种子仓库，结束（不做离开家园，不再多按 ESC）
        get_actions().press(ctx, "escape")
        ctx.sleep(1.0)

        return TaskResult.done("家园基础流程完成", **d)
