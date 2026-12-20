"""战斗任务：把 :class:`CombatController` 包成可调度的任务。

默认关闭。原因：战斗参数（技能栏坐标、血条位置）必须先在实机上标定，
否则控制器会对着空白处发技能。

开启前先做两件事：
1. ``python tools/combat_calib.py`` 量坐标，填进 ``configs/tasks/combat.yaml``
2. ``start.bat run --task combat --once`` 看一遍日志，确认它真的在按技能
"""
from __future__ import annotations

import time

from ..base import ParamSpec, Task, TaskContext, TaskResult
from ..combat import CombatConfig, CombatController


class CombatTask(Task):
    name = "combat"
    label = "战斗控制"
    description = "按技能图标亮暗自己打（需先标定技能栏坐标）"
    default_interval = 1800
    default_enabled = False
    hide_in_task_list = False
    param_schema = (
        ParamSpec("timeout", "战斗超时（秒）", "int", minimum=10),
        ParamSpec("low_hp_ratio", "低血量比例", "float", minimum=0.0, maximum=1.0),
    )

    def __init__(self, config=None):
        super().__init__(config)
        cfg = CombatConfig()
        if self.config.get("skill_slots"):
            cfg.skill_slots = [tuple(s) for s in self.config["skill_slots"]]
        if self.config.get("ultimate"):
            cfg.ultimate = tuple(self.config["ultimate"])
        if self.config.get("dodge"):
            cfg.dodge = tuple(self.config["dodge"])
        if self.config.get("self_hp_bar"):
            cfg.self_hp_bar = tuple(self.config["self_hp_bar"])
        if self.config.get("enemy_hp_bar"):
            cfg.enemy_hp_bar = tuple(self.config["enemy_hp_bar"])
        cfg.low_hp_ratio = float(self.config.get("low_hp_ratio", cfg.low_hp_ratio))
        self.combat_cfg = cfg
        self.timeout = float(self.config.get("timeout", 300))

    def run(self, ctx: TaskContext) -> TaskResult:
        ctrl = CombatController(ctx, self.combat_cfg)

        # 结束条件：结算按钮出现，或结果页出现
        def finished() -> bool:
            return ctx.has("battle_settle", threshold=0.82) or ctx.has("battle_result", threshold=0.82)

        if finished():
            return TaskResult.done("已经在结算界面，不用打")

        ctx.log.action("开始战斗控制（超时 %.0fs）", self.timeout)
        outcome = ctrl.fight(timeout=self.timeout, finish_check=finished)

        stats = {
            "actions": ctrl.actions,
            "skills": ctrl.skills_used,
            "ultimate": ctrl.ult_used,
            "dodges": ctrl.dodges,
        }
        if outcome == "finished":
            ctx.log.info("战斗结束，共 %d 个动作", ctrl.actions)
            return TaskResult.done(f"战斗结束（{ctrl.actions} 个动作）", **stats)
        if outcome == "timeout":
            snap = ctx.snapshot("combat-timeout")
            return TaskResult.defer(
                300, f"战斗超时（{self.timeout:.0f}s），截图 {snap}", **stats
            )
        return TaskResult.defer(60, "被中断", **stats)
