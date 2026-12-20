"""任务插件示例 —— 复制这个文件改改就能用。

放在 ``bso_gi/tasks/plugins/`` 下，文件名任意（不要以下划线开头），
里面定义一个继承 ``Task`` 的类，类属性 ``name`` 唯一即可，
注册表会在启动时自动发现它。

规则：
1. 类必须有 ``name`` / ``label``，``run(ctx)`` 返回 ``TaskResult``
2. 不能 import game 相关的东西，一切通过 ``ctx`` 拿
3. 长流程每步查 ``ctx.should_stop()``
4. 找不到模板时返回 ``defer`` 而不是抛异常（界面还没采集齐是常态）
"""
from __future__ import annotations

import time

from ..base import ParamSpec, Task, TaskContext, TaskResult
from ..common.ui import back_to_main, click_if_found, dismiss_popups

DEFAULT_POPUPS = ("popup_close", "popup_confirm", "popup_ok")


class ExampleTask(Task):
    """示例：进某个界面 → 点几次按钮 → 退出。"""

    name = "example"
    label = "示例任务"
    description = "复制本文件改写成你自己的任务"
    default_interval = 3600
    # 默认不启用，免得干扰正式任务
    default_enabled = False
    hide_in_task_list = True
    param_schema = (
        ParamSpec("entry", "入口模板", "text"),
        ParamSpec("buttons", "按钮序列（逗号分隔）", "csv"),
        ParamSpec("max_rounds", "最多轮数", "int", minimum=1),
    )

    def __init__(self, config=None):
        super().__init__(config)
        self.entry = self.config.get("entry", "menu_btn_activity")
        self.buttons = self.config.get("buttons", ["activity_claim"])
        self.max_rounds = int(self.config.get("max_rounds", 5))

    def run(self, ctx: TaskContext) -> TaskResult:
        # ① 前置检查
        if not ctx.has(self.entry, threshold=0.82):
            return TaskResult.defer(3600, f"找不到入口模板 {self.entry}，先采集")

        # ② 进入
        ctx.log.action("进入界面 %s", self.entry)
        if not click_if_found(ctx, self.entry, threshold=0.82, wait=8):
            return TaskResult.retry(300, "入口点击失败")
        ctx.sleep(1.2)

        # ③ 主循环
        n = 0
        for _ in range(self.max_rounds):
            if ctx.should_stop():
                return TaskResult.defer(60, "被中断", clicks=n)
            dismiss_popups(ctx, DEFAULT_POPUPS, max_rounds=2)
            hit = False
            for btn in self.buttons:
                if click_if_found(ctx, btn, threshold=0.82):
                    hit = True
                    n += 1
                    ctx.sleep(0.9)
                    break
            if not hit:
                break

        # ④ 收尾：一定回主界面，否则下一个任务会卡在子界面里
        back_to_main(ctx)
        return TaskResult.done(f"点了 {n} 次", clicks=n)
