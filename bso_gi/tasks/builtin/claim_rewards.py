"""领取类任务：邮件、每日签到、活跃奖励、返场礼包。

蓝色星原的界面细节随时会调整，所以这里不写死坐标，靠模板驱动：
每个"领取入口"由一组模板名描述，模板出现就点，点完等下一个。
模板缺失时跳过该项并在日志里记一笔，不会卡死整个任务。
"""
from __future__ import annotations

import time

from ..base import Task, TaskContext, TaskResult, Verb
from ..common.ui import back_to_main, click_if_found, dismiss_popups

DEFAULT_POPUPS = ("popup_close", "popup_confirm", "popup_ok")


class ClaimRewardsTask(Task):
    name = "claim_rewards"
    label = "领取邮件签到"
    description = "邮件 / 每日签到 / 活跃奖励 / 商城免费礼包"
    default_interval = 4 * 3600
    default_enabled = True

    def __init__(self, config=None):
        super().__init__(config)
        # 每个条目：(显示名, 入口按钮模板, 领取按钮模板列表, 退出 ESC 次数)
        self.steps: list[dict] = self.config.get(
            "steps",
            [
                {"label": "邮件", "entry": "menu_btn_mail", "buttons": ["mail_claim_all", "mail_confirm"],
                 "exit_esc": 1},
                {"label": "每日签到", "entry": "menu_btn_signin", "buttons": ["signin_claim"],
                 "exit_esc": 1},
                {"label": "活跃奖励", "entry": "menu_btn_activity", "buttons": ["activity_claim"],
                 "exit_esc": 1},
                {"label": "免费礼包", "entry": "menu_btn_shop", "buttons": ["shop_free_gift"],
                 "exit_esc": 2},
            ],
        )
        self.max_rounds = int(self.config.get("max_rounds", 12))

    def run(self, ctx: TaskContext) -> TaskResult:
        results: dict[str, str] = {}
        claimed = 0
        missing = 0

        for step in self.steps:
            if ctx.should_stop():
                return TaskResult.defer(60, "被中断", claimed=claimed)
            label = step["label"]
            entry = step["entry"]
            if not ctx.has(entry, threshold=0.82):
                ctx.log.debug("跳过 %s（入口 %s 不存在）", label, entry)
                missing += 1
                results[label] = "跳过（无入口模板）"
                continue

            if not click_if_found(ctx, entry, threshold=0.82):
                results[label] = "入口点击失败"
                continue
            ctx.sleep(1.0)

            n = 0
            for _ in range(self.max_rounds):
                if ctx.should_stop():
                    break
                popup_closed = dismiss_popups(ctx, DEFAULT_POPUPS, max_rounds=2)
                hit = False
                for btn in step["buttons"]:
                    if click_if_found(ctx, btn, threshold=0.82):
                        hit = True
                        n += 1
                        ctx.sleep(0.9)
                        break
                if not hit:
                    # 有可能点了还会冒新的"领取"按钮，再等一轮
                    ctx.sleep(0.6)
                    still = any(ctx.has(b, threshold=0.82) for b in step["buttons"])
                    if not still:
                        break
                if popup_closed:
                    ctx.sleep(0.3)

            claimed += n
            results[label] = f"领取 {n} 次"
            ctx.log.info("%s: 领取 %d 次", label, n)
            for _ in range(int(step.get("exit_esc", 1))):
                ctx.key(0x1B)
                ctx.sleep(0.5)

        back_to_main(ctx)

        note = f"共领取 {claimed} 次"
        if missing and claimed == 0:
            return TaskResult.done(
                f"{note}；{missing} 个入口没有模板（还没有采集），在 templates/ 里补上即可",
                **results,
            )
        return TaskResult.done(note, **results)
