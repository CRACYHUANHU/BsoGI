"""家园日常（B服实测流程）：进入家园 → 家园中枢 → 耕作小屋「一键收取」。

流程（1920x1080 实测坐标/模板）：
    ESC 打开菜单 → 「家园」→ 确认弹窗「是否要进入家园？」→ 确认
    → 家园 3D 场景 → 按 G 打开「家园中枢」→ 点「耕作小屋」
    → 点「一键收取」→ 弹出「收获物品」→ 点右上角 X 关闭
    → ESC 回家园中枢

奇波餐桌（喂食）是**可选**的：配置里 ``feed_enabled: true`` 才做。
默认**不喂**（``feed_enabled: false``）；即使打开喂食，``feed_golden: false``
时也不点「一键添加」——那个按钮会优先消耗金色（高饱腹值）食物。
"""
from __future__ import annotations

from ..base import Task, TaskContext, TaskResult
from ..common.ui import back_to_main, click_if_found

VK_ESC = 0x1B
VK_G = 0x47      # 家园中枢
VK_H = 0x48      # 离开家园


class HomeBaseTask(Task):
    name = "home_base"
    label = "家园收菜"
    description = "进入家园 → 耕作小屋一键收取；奇波餐桌可选（默认不喂）"
    default_interval = 4 * 3600
    default_enabled = True

    def __init__(self, config=None):
        super().__init__(config)
        self.feed_enabled = bool(self.config.get("feed_enabled", False))
        self.feed_golden = bool(self.config.get("feed_golden", False))
        self.load_timeout = float(self.config.get("load_timeout", 60))

    # ── 小工具 ────────────────────────────────────────────────────────
    def _find(self, ctx: TaskContext, name: str, timeout: float = 6.0,
              threshold: float = 0.82):
        return ctx.wait(name, timeout=timeout, threshold=threshold)

    def _back_to_hud(self, ctx: TaskContext) -> bool:
        """回到游戏主画面：先按 H 离开家园，找不到 hud 再兜底 ESC。"""
        for _ in range(3):
            if ctx.has("hud_minimap", threshold=0.82):
                return True
            ctx.key(VK_H)
            ctx.sleep(2.5)
        return back_to_main(ctx, anchor="hud_minimap")

    # ── 主流程 ────────────────────────────────────────────────────────
    def run(self, ctx: TaskContext) -> TaskResult:
        details: dict[str, str] = {}

        # 0) 已在主画面时先回一次主画面，确保 ESC 行为可预期
        if not ctx.has("hud_minimap", threshold=0.82):
            back_to_main(ctx, anchor="hud_minimap")

        # 1) 进入家园：ESC 菜单 → 家园 → 确认
        if not self._enter_home(ctx):
            return TaskResult.defer(120, "进不了家园（菜单/确认按钮没出现）")

        # 2) 等加载完，按 G 打开家园中枢
        if not self._open_hub(ctx):
            return TaskResult.done("进入家园了，但没找到家园中枢按钮", **details)

        # 3) 耕作小屋 → 一键收取 → 关闭收获弹窗
        n = self._collect_farm(ctx)
        details["耕作小屋"] = f"收取 {n} 次" if n else "没有可收取的"

        # 4) 奇波餐桌（可选，默认关）
        if self.feed_enabled:
            details["奇波餐桌"] = self._feed(ctx)
        else:
            details["奇波餐桌"] = "跳过（开关关闭）"

        # 5) 回家园中枢 → 离开家园
        ctx.key(VK_ESC)
        ctx.sleep(1.0)
        self._back_to_hud(ctx)
        return TaskResult.done("家园日常完成", **details)

    def _enter_home(self, ctx: TaskContext) -> bool:
        """ESC → 菜单 → 家园 → 确认弹窗。"""
        for _ in range(3):
            if ctx.should_stop():
                return False
            if ctx.has("menu_btn_mail", threshold=0.82):
                break
            ctx.key(VK_ESC)
            ctx.sleep(1.0)
        else:
            return False
        if not click_if_found(ctx, "menu_btn_home", threshold=0.82):
            return False
        ctx.sleep(1.5)
        if not click_if_found(ctx, "home_enter_confirm", threshold=0.82):
            return False
        ctx.sleep(2.0)
        return True

    def _open_hub(self, ctx: TaskContext) -> bool:
        """等家园加载完 → 按 G → 等家园中枢标题。"""
        import time

        # 先等离开家园的 HUD 出现（确认已经进了家园），最多 load_timeout 秒
        t0 = time.time()
        while time.time() - t0 < self.load_timeout:
            if ctx.should_stop():
                return False
            # 家园内 3D 场景：HUD 还在，但家园中枢标题还没出现
            ctx.key(VK_G)
            ctx.sleep(1.5)
            if ctx.has("home_hub_title", threshold=0.82):
                return True
            ctx.sleep(1.0)
        return False

    def _collect_farm(self, ctx: TaskContext) -> int:
        """家园中枢 → 耕作小屋 → 一键收取 → 关「收获物品」弹窗。"""
        if not ctx.has("home_hub_title", threshold=0.82):
            return 0
        if not click_if_found(ctx, "home_hub_farm", threshold=0.82):
            return 0
        ctx.sleep(2.0)
        if not ctx.has("home_collect_all", threshold=0.82):
            return 0
        n = 0
        for _ in range(3):
            if not click_if_found(ctx, "home_collect_all", threshold=0.82):
                break
            n += 1
            ctx.sleep(1.5)
            if ctx.has("harvest_popup_close", threshold=0.82):
                click_if_found(ctx, "harvest_popup_close", threshold=0.82)
                ctx.sleep(1.2)
            else:
                break
        # 关闭后可能还在耕作小屋
        return n

    def _feed(self, ctx: TaskContext) -> str:
        """奇波餐桌（可选）。默认不动——一键添加会消耗金色食物。"""
        if not self.feed_golden:
            return "开关打开，但默认不喂金色食物（feed_golden=false）"
        # 回家园中枢 → 奇波餐桌 → 一键添加
        ctx.key(VK_ESC)
        ctx.sleep(1.0)
        if not ctx.has("home_hub_title", threshold=0.82):
            return "没回到家园中枢"
        if not click_if_found(ctx, "home_feed_btn", threshold=0.82):
            return "没找到奇波餐桌按钮"
        ctx.sleep(2.0)
        if click_if_found(ctx, "home_feed_add", threshold=0.82):
            ctx.sleep(1.5)
            return "已一键添加"
        return "没找到一键添加按钮"
