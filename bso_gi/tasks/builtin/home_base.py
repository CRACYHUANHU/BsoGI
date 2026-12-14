"""家园任务：一键收取、耕作补种、投喂。

同样走模板驱动。流程按"进门 → 收一轮 → 检查建筑 → 出门"，
每一步都允许失败（家园系统复杂，某些子模块没模板时跳过即可）。
"""
from __future__ import annotations

import time

from ..base import Task, TaskContext, TaskResult
from ..common.ui import back_to_main, click_if_found, dismiss_popups

DEFAULT_POPUPS = ("popup_close", "popup_confirm", "popup_ok")


class HomeBaseTask(Task):
    name = "home_base"
    label = "家园收菜"
    description = "一键收取 / 耕地补种 / 投喂 / 建筑产出"
    default_interval = 4 * 3600
    default_enabled = True

    def __init__(self, config=None):
        super().__init__(config)
        self.entry = self.config.get("entry", "menu_btn_home")
        self.max_rounds = int(self.config.get("max_rounds", 8))
        self.steps: list[dict] = self.config.get(
            "steps",
            [
                {"label": "一键收取", "buttons": ["home_collect_all"], "exit_esc": 0},
                {"label": "耕地补种", "buttons": ["home_farm_harvest", "home_farm_plant"], "exit_esc": 0},
                {"label": "投喂", "buttons": ["home_feed"], "exit_esc": 0},
                {"label": "炉灶/工作台", "buttons": ["home_craft_collect"], "exit_esc": 0},
            ],
        )

    def run(self, ctx: TaskContext) -> TaskResult:
        if not ctx.has(self.entry, threshold=0.82):
            return TaskResult.defer(3600, f"找不到家园入口模板 {self.entry}")
        ctx.log.action("进入家园")
        if not click_if_found(ctx, self.entry, threshold=0.82, wait=10):
            return TaskResult.retry(300, "家园入口点击失败")
        ctx.sleep(2.5)

        done: dict[str, str] = {}
        for step in self.steps:
            if ctx.should_stop():
                return TaskResult.defer(60, "被中断", **done)
            label = step["label"]
            n = 0
            for _ in range(self.max_rounds):
                popup = dismiss_popups(ctx, DEFAULT_POPUPS, max_rounds=1)
                hit = False
                for btn in step["buttons"]:
                    if click_if_found(ctx, btn, threshold=0.82):
                        hit = True
                        n += 1
                        ctx.sleep(1.0)
                        break
                if not hit and not popup:
                    break
            done[label] = f"{n} 次"
            ctx.log.info("%s: %d 次", label, n)
            for _ in range(int(step.get("exit_esc", 0))):
                ctx.key(0x1B)
                ctx.sleep(0.4)

        back_to_main(ctx)
        total = sum(int(v.split()[0]) for v in done.values() if v.split()[0].isdigit())
        return TaskResult.done(f"家园操作 {total} 次", **done)
