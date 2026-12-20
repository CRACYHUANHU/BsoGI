"""日常委托任务：进委托界面 → 选关 → 自动战斗 → 领奖 → 连刷。

难度分层处理，任何一层失败都往下退，最终一定能返回主界面：
1. 进委托界面（蓝图 entry 或直接找入口按钮）
2. 挑能够刷的关（优先已勾选、体力够的）
3. 开战：能自动战斗就等结算，不能就打（这里只做"等/跳过"）
4. 结算确认 → 再挑战 / 退出

**重要**：这个任务不直接下战斗指令。战斗交给游戏自带的自动战斗，
我们只负责把流程推过去。真要打手动战斗是另一个任务的活（combat_controller）。
"""
from __future__ import annotations

import time

from ..base import ParamSpec, Task, TaskContext, TaskResult
from ..common.ui import back_to_main, click_if_found, dismiss_popups

DEFAULT_POPUPS = ("popup_close", "popup_confirm", "popup_ok", "energy_insufficient")


class DailyCommissionTask(Task):
    name = "daily_commission"
    label = "日常委托（清体力）"
    description = "进委托、选关、自动战斗、领奖、连刷直到体力不足"
    default_interval = 30 * 60
    default_enabled = True
    hide_in_task_list = False
    param_schema = (
        ParamSpec("max_runs", "最多连刷次数", "int", minimum=1),
        ParamSpec("battle_timeout", "战斗超时（秒）", "int", minimum=10),
        ParamSpec("loop_delay", "每轮间隔（秒）", "float", minimum=0.0),
        ParamSpec("entry", "委托入口模板", "text"),
        ParamSpec("start_button", "开始按钮模板", "text"),
        ParamSpec("repeat_button", "再次挑战模板", "text"),
        ParamSpec("settle_button", "结算按钮模板", "text"),
        ParamSpec("ocr.enabled", "OCR 判断体力", "bool"),
        ParamSpec("ocr.min_stamina", "最低体力", "int", minimum=0),
    )

    def __init__(self, config=None):
        super().__init__(config)
        self.entry = self.config.get("entry", "menu_btn_commission")
        self.max_runs = int(self.config.get("max_runs", 20))
        self.battle_timeout = float(self.config.get("battle_timeout", 300))
        self.loop_delay = float(self.config.get("loop_delay", 2.0))
        self.repeat_button = self.config.get("repeat_button", "battle_retry")
        self.settle_button = self.config.get("settle_button", "battle_settle")
        ocr_cfg = self.config.get("ocr") or {}
        self.ocr_enabled = bool(ocr_cfg.get("enabled", True))
        self.stamina_region = ocr_cfg.get("stamina_region")
        self.tip_region = ocr_cfg.get("tip_region")
        self.min_stamina = float(ocr_cfg.get("min_stamina", 20))

    # ── 体力判断（模板 + OCR 双保险）────────────────────────────────────
    def _out_of_stamina(self, ctx: TaskContext) -> tuple[bool, str]:
        frame = ctx.grab_or_none()
        if frame is None:
            return False, ""

        # ① 模板：体力不足提示
        try:
            if ctx.find_on(frame, "energy_insufficient", threshold=0.8) is not None:
                return True, "体力不足（模板命中）"
        except FileNotFoundError:
            pass

        # ② OCR：读体力数字
        if self.ocr_enabled and self.stamina_region and ctx.ocr.is_real:
            try:
                v = ctx.ocr.read_number(frame, tuple(self.stamina_region), default=-1.0)
            except Exception as e:  # noqa: BLE001
                ctx.log.debug("读体力失败: %s", e)
                v = -1.0
            if v >= 0 and v < self.min_stamina:
                return True, f"体力 {v:.0f} 低于阈值 {self.min_stamina:.0f}"

        # ③ OCR：提示文本
        if self.ocr_enabled and self.tip_region and ctx.ocr.is_real:
            try:
                hit = ctx.ocr.contains(frame, tuple(self.tip_region),
                                       ("体力不足", "体力不够", "已用完"))
            except Exception:  # noqa: BLE001
                hit = None
            if hit:
                return True, f"提示「{hit}」"

        return False, ""

    def run(self, ctx: TaskContext) -> TaskResult:
        if not ctx.has(self.entry, threshold=0.82):
            return TaskResult.defer(
                1800,
                f"找不到委托入口模板 {self.entry}（还没采集，或界面改了）",
            )

        ctx.log.action("进入委托界面")
        if not click_if_found(ctx, self.entry, threshold=0.82, wait=10):
            return TaskResult.retry(300, "委托入口点击失败")
        ctx.sleep(1.5)

        runs = 0
        while runs < self.max_runs:
            if ctx.should_stop():
                return TaskResult.defer(60, "被中断", runs=runs)

            dismiss_popups(ctx, DEFAULT_POPUPS, max_rounds=3)

            out, why = self._out_of_stamina(ctx)
            if out:
                ctx.log.info("停止：%s", why)
                back_to_main(ctx)
                return TaskResult.defer(1800, why, runs=runs)

            # 有没有"开始挑战/出击"按钮
            if ctx.has("battle_start", threshold=0.82):
                ctx.log.action("开始战斗")
                click_if_found(ctx, "battle_start", threshold=0.82)
                ctx.sleep(2.0)
                res = self._wait_battle_end(ctx)
                if res == "no_more":
                    break
                runs += 1
                ctx.log.info("完成第 %d 轮", runs)
                if not click_if_found(ctx, self.repeat_button, threshold=0.82, wait=3):
                    ctx.log.info("没有再次挑战按钮，退出委托界面")
                    break
                ctx.sleep(self.loop_delay)
                continue

            # 选择关卡（不同关卡按钮模板名是 level_slot_1..N）
            picked = False
            for i in range(1, 10):
                if click_if_found(ctx, f"level_slot_{i}", threshold=0.83):
                    picked = True
                    ctx.sleep(1.2)
                    break
            if not picked:
                ctx.log.info("没有可选关卡")
                break
            ctx.sleep(0.5)

        back_to_main(ctx)
        if runs == 0:
            return TaskResult.defer(1800, "一轮都没跑成（关卡按钮模板缺失？）")
        return TaskResult.done(f"跑了 {runs} 轮", runs=runs)

    def _wait_battle_end(self, ctx: TaskContext) -> str:
        """等战斗结束。返回 'ok' / 'timeout' / 'no_more'。"""
        deadline = time.time() + self.battle_timeout
        while time.time() < deadline:
            if ctx.should_stop():
                return "timeout"
            if ctx.has(self.settle_button, threshold=0.82) or ctx.has("battle_result", threshold=0.82):
                ctx.log.info("战斗结束")
                click_if_found(ctx, self.settle_button, threshold=0.82)
                ctx.sleep(1.2)
                dismiss_popups(ctx, DEFAULT_POPUPS, max_rounds=2)
                return "ok"
            if ctx.has("energy_insufficient", threshold=0.8):
                return "no_more"
            # 战斗中存在"跳过/自动"按钮，点一下加速
            click_if_found(ctx, "battle_auto", threshold=0.8)
            ctx.sleep(1.5)
        ctx.log.warn("战斗超时未结束（%.0fs）", self.battle_timeout)
        return "timeout"
