"""家园基础流程（B服 1920x1080 实测，按用户指定的顺序）：

    进家园 → G 打开「家园中枢」
      ① 两个小篮子一键收取：建筑管理右边一个、奇波牧场上方一个
      ② 货品出售 → 订单看板（交给 OrderBoardTask：提交 / 按需生产 / 领取 / 刷新）
      ③ 回中枢 → 耕作小屋 → 宝箱「一键收取」→ 关闭收获弹窗
      ④ 种子管理 → 默认「优先播种高星种子」+ 点「一键添加」
    最后按 H 离开家园回到大世界

奇波餐桌（饱腹值）默认不做：feed_enabled=false。
"""
from __future__ import annotations

import time

from ..base import Task, TaskContext, TaskResult
from ..common.ui import back_to_main, click_if_found

VK_ESC = 0x1B
VK_G = 0x47      # 家园中枢
VK_H = 0x48      # 离开家园


class HomeBaseTask(Task):
    name = "home_base"
    label = "家园日常"
    description = "家园基础流程：收篮×2 → 订单看板 → 耕作小屋宝箱一键收取 → 种子管理(优先高星+一键添加)"
    default_interval = 4 * 3600
    default_enabled = True

    def __init__(self, config=None):
        super().__init__(config)
        self.feed_enabled = bool(self.config.get("feed_enabled", False))
        self.load_timeout = float(self.config.get("load_timeout", 60))

    # ── 通用 ──────────────────────────────────────────────────────────
    def _to_hub(self, ctx: TaskContext, tries: int = 5) -> bool:
        for _ in range(tries):
            if ctx.has("home_hub_title", threshold=0.82):
                return True
            ctx.key(VK_ESC)
            ctx.sleep(1.0)
            ctx.invalidate()
        return ctx.has("home_hub_title", threshold=0.82)

    def _close_popups(self, ctx: TaskContext) -> None:
        for _ in range(2):
            if ctx.has("harvest_popup_close", threshold=0.85):
                click_if_found(ctx, "harvest_popup_close", threshold=0.85)
                ctx.sleep(1.0)
                ctx.invalidate()
            else:
                break

    # ── ① 两个收取篮 ──────────────────────────────────────────────────
    def _collect_baskets(self, ctx: TaskContext) -> int:
        n = 0
        for name in ("home_hub_basket_buildings", "home_hub_basket_ranch"):
            if click_if_found(ctx, name, threshold=0.82):
                ctx.sleep(1.5)
                ctx.invalidate()
                self._close_popups(ctx)
                n += 1
        return n

    # ── ② 订单看板（复用 OrderBoardTask）──────────────────────────────
    def _run_orders(self, ctx: TaskContext) -> str:
        try:
            from .order_board import OrderBoardTask
            res = OrderBoardTask(self.config).run(ctx)
            return getattr(res, "message", "")
        except Exception as exc:  # noqa: BLE001
            return f"订单看板出错: {exc}"

    # ── ③ 耕作小屋：宝箱一键收取 ───────────────────────────────────────
    def _collect_farm(self, ctx: TaskContext) -> int:
        if not ctx.has("home_hub_title", threshold=0.82):
            self._to_hub(ctx)
        if not click_if_found(ctx, "home_hub_farm", threshold=0.82):
            return 0
        ctx.sleep(2.0)
        ctx.invalidate()
        if not ctx.has("home_collect_all", threshold=0.82):
            return 0
        n = 0
        if click_if_found(ctx, "home_collect_all", threshold=0.82):
            n = 1
            ctx.sleep(1.5)
            ctx.invalidate()
            self._close_popups(ctx)
        return n

    # ── ④ 种子管理：优先高星种子 + 一键添加 ──────────────────────────────
    def _seed_manage(self, ctx: TaskContext) -> str:
        if not ctx.has("home_collect_all", threshold=0.82):
            return "不在耕作小屋页"
        if not click_if_found(ctx, "home_seed_manage", threshold=0.82):
            return "没点到种子管理"
        ctx.sleep(1.8)
        ctx.invalidate()
        # 优先播种高星种子：界面上默认已勾选（显示 ✓）→ 这里只确认文字存在
        texts = []
        try:
            texts = ctx.read_text((0, 0, 1920, 1080), min_conf=0.4)
        except Exception:  # noqa: BLE001
            pass
        names = [getattr(t, "text", "") for t in texts]
        has_star = any("优先播种" in s for s in names)
        btn = next((t for t in texts if "一键添加" in getattr(t, "text", "")), None)
        if btn is None:
            return f"种子仓库已开，但没识别到一键添加（优先高星文字={has_star}）"
        b = getattr(btn, "box", None)
        if not b:
            return "一键添加没框"
        ctx.click(b[0] + b[2] // 2, b[1] + b[3] // 2)
        ctx.sleep(1.5)
        ctx.invalidate()
        ctx.key(VK_ESC)      # 关种子仓库
        ctx.sleep(1.0)
        ctx.invalidate()
        return f"已一键添加（优先高星={has_star}）"

    # ── 收尾：回大世界 ─────────────────────────────────────────────────
    def _leave_to_hud(self, ctx: TaskContext) -> bool:
        for _ in range(3):
            if ctx.has("hud_minimap", threshold=0.82):
                return True
            ctx.key(VK_ESC)
            ctx.sleep(1.0)
            ctx.invalidate()
            if ctx.has("menu_btn_mail", threshold=0.82):
                break
        for _ in range(3):
            if ctx.has("hud_minimap", threshold=0.82):
                return True
            ctx.key(VK_H)
            ctx.sleep(2.5)
            ctx.invalidate()
        return back_to_main(ctx, anchor="hud_minimap")

    # ── 主流程 ────────────────────────────────────────────────────────
    def run(self, ctx: TaskContext) -> TaskResult:
        details: dict[str, str] = {}

        if not ctx.has("hud_minimap", threshold=0.82):
            back_to_main(ctx, anchor="hud_minimap")

        # 进家园（ESC 菜单 → 家园 → 确认）
        if not self._enter_home(ctx):
            return TaskResult.defer(120, "进不了家园（菜单/确认按钮没出现）")

        # 等加载 + G → 家园中枢
        if not self._open_hub(ctx):
            return TaskResult.done("进入家园了，但没找到家园中枢按钮", **details)

        # ① 两个收取篮
        nb = self._collect_baskets(ctx)
        details["收取篮"] = f"{nb} 个" if nb else "没点到"

        # ② 订单看板
        details["订单看板"] = self._run_orders(ctx)
        self._to_hub(ctx)     # 从订单看板回中枢

        # ③ 耕作小屋 一键收取
        n = self._collect_farm(ctx)
        details["耕作小屋"] = f"收取 {n} 次" if n else "没有可收取的"

        # ④ 种子管理
        details["种子"] = self._seed_manage(ctx)

        # 离开家园
        self._leave_to_hud(ctx)
        return TaskResult.done("家园基础流程完成", **details)

    # ── 进家园 ────────────────────────────────────────────────────────
    def _enter_home(self, ctx: TaskContext) -> bool:
        for _ in range(3):
            if ctx.should_stop():
                return False
            if ctx.has("menu_btn_mail", threshold=0.82):
                break
            ctx.key(VK_ESC)
            ctx.sleep(1.0)
            ctx.invalidate()
        else:
            return False
        if not click_if_found(ctx, "menu_btn_home", threshold=0.82):
            return False
        ctx.sleep(1.5)
        ctx.invalidate()
        if not click_if_found(ctx, "home_enter_confirm", threshold=0.82):
            return False
        ctx.sleep(2.0)
        ctx.invalidate()
        return True

    def _open_hub(self, ctx: TaskContext) -> bool:
        t0 = time.time()
        while time.time() - t0 < self.load_timeout:
            if ctx.should_stop():
                return False
            ctx.key(VK_G)
            ctx.sleep(1.5)
            ctx.invalidate()
            if ctx.has("home_hub_title", threshold=0.82):
                return True
            ctx.sleep(1.0)
        return False
