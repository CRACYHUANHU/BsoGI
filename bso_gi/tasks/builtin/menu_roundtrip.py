"""一个最小的「跟随」任务：适合验证完整链路。

流程：
1. 检查是否在主界面（hud_minimap）
2. 按 ESC 呼出菜单（menu_panel_bg）
3. 再按 ESC 关闭
4. 回主界面复核

全程只用 ESC 和画面识别，不点任何东西，所以**不会误操作游戏**，
但足以验证：抓图 → 识别 → 按键 → 画面变化这条链。

要采集的模板只要 2 个：`hud_minimap`、`menu_panel_bg`。
"""
from __future__ import annotations

import time

from ..base import ParamSpec, Task, TaskContext, TaskResult
from . import get_actions

# 键位在 configs/actions.yaml 的动作表里：ESC = 动作 "escape"（不再写死 VK）。


class MenuRoundTripTask(Task):
    name = "menu_roundtrip"
    label = "菜单往返验证"
    description = "ESC 开菜单再关掉，只靠画面识别，用来验证整条链路"
    default_interval = 3600
    default_enabled = True
    hide_in_task_list = True  # 隐藏的前置任务，一条龙全局默认运行
    param_schema = (
        ParamSpec("hud", "主界面锚点", "text", hint="模板名"),
        ParamSpec("menu", "菜单锚点", "text", hint="模板名"),
        ParamSpec("threshold", "匹配阈值", "float", minimum=0.0, maximum=1.0),
    )

    def __init__(self, config=None):
        super().__init__(config)
        self.hud = self.config.get("hud", "hud_minimap")
        self.menu = self.config.get("menu", "menu_panel_bg")
        self.threshold = float(self.config.get("threshold", 0.82))

    def run(self, ctx: TaskContext) -> TaskResult:
        # ① 在主界面吗
        if not ctx.has(self.hud, threshold=self.threshold):
            return TaskResult.defer(
                600,
                f"不在主界面（找不到 {self.hud}）；先采集这个模板，"
                "或先手动回到大世界",
            )
        ctx.log.info("确认在主界面")

        # ② 打开菜单
        ctx.log.action("按 ESC 打开菜单")
        get_actions().press(ctx, "escape")
        ctx.sleep(1.0)

        opened = ctx.wait(self.menu, timeout=4.0, threshold=self.threshold)
        if opened is None:
            # 有时候 ESC 会先关掉别的东西，再按一次
            ctx.log.info("菜单没出现，再按一次 ESC")
            get_actions().press(ctx, "escape")
            ctx.sleep(1.0)
            opened = ctx.wait(self.menu, timeout=4.0, threshold=self.threshold)

        if opened is None:
            snap = ctx.snapshot("menu-not-open")
            return TaskResult.defer(
                1800,
                f"按了 ESC 但没识别到菜单（{self.menu}）。"
                f"可能模板还没采集，或者这个键被别的东西吃掉了。截图: {snap}",
            )

        ctx.log.info("菜单已打开 (score=%.2f)", opened.score)

        # ③ 关掉
        ctx.log.action("按 ESC 关闭菜单")
        get_actions().press(ctx, "escape")
        ctx.sleep(1.0)

        closed = ctx.wait(self.hud, timeout=5.0, threshold=self.threshold)
        if closed is None:
            snap = ctx.snapshot("menu-not-closed")
            return TaskResult.defer(
                1800,
                f"菜单关不掉（回不到主界面）。截图: {snap}",
            )

        return TaskResult.done(
            "ESC 往返成功：抓图、识别、按键、画面回读 全部正常",
            opened_score=round(opened.score, 3),
        )
