"""领取类任务（B服实测流程）：邮件 + 活跃奖励。

游戏界面（B服 1920x1080）实际情况：
- 邮件入口在 **ESC 菜单** 顶部（信封图标，menu_btn_mail）；
- 活跃入口也在 ESC 菜单顶部（menu_btn_activity，快捷键 F5）；
- 邮件页有「全部领取」（mail_claim_all）；
- 活跃页有若干「领取」按钮（activity_claim），领完会弹出「获得」奖励窗，
  需要点下方空白处关闭（用 OCR 读「获得」）。
所以流程里多了「先开菜单 / 领完关弹窗 / ESC 回主界面」这几步。
"""
from __future__ import annotations

from ..base import Task, TaskContext, TaskResult
from ..common.ui import back_to_main, click_if_found, dismiss_popups
from . import get_actions

# 菜单打开时可见的锚点（顶部信封图标）
MENU_ANCHOR = "menu_btn_mail"
# 「获得」弹窗（中心标题），以及它下面的提示文字
REWARD_TEXTS = ("获得", "点击下方空白处关闭")


class ClaimRewardsTask(Task):
    name = "claim_rewards"
    label = "领取邮件活跃"
    description = "邮件全部领取 / 每日活跃奖励领取"
    default_interval = 4 * 3600
    default_enabled = True

    def __init__(self, config=None):
        super().__init__(config)
        self.max_rounds = int(self.config.get("max_rounds", 12))

    # ── 小工具 ────────────────────────────────────────────────────────
    def _ensure_menu(self, ctx: TaskContext) -> bool:
        """确保处在 ESC 菜单（能看到信封图标）。"""
        if ctx.has(MENU_ANCHOR, threshold=0.82):
            return True
        for _ in range(2):
            if ctx.should_stop():
                return False
            get_actions().press(ctx, "escape")      # ESC
            ctx.sleep(1.0)
            if ctx.has(MENU_ANCHOR, threshold=0.82):
                return True
        return False

    def _dismiss_reward_popup(self, ctx: TaskContext) -> bool:
        """关掉「获得」奖励弹窗（点下方空白）。"""
        try:
            hit = ctx.has_text((520, 220, 880, 260), REWARD_TEXTS, min_conf=0.4)
        except Exception:  # noqa: BLE001
            hit = None
        if not hit:
            return False
        ctx.click(960, 900)
        ctx.sleep(0.8)
        return True

    def _claim_loop(self, ctx: TaskContext, buttons: list[str], label: str) -> int:
        n = 0
        for _ in range(self.max_rounds):
            if ctx.should_stop():
                break
            hit = False
            for btn in buttons:
                if click_if_found(ctx, btn, threshold=0.82):
                    hit = True
                    n += 1
                    ctx.sleep(0.9)
                    break
            self._dismiss_reward_popup(ctx)
            if not hit:
                ctx.sleep(0.5)
                still = any(ctx.has(b, threshold=0.82) for b in buttons)
                if not still:
                    break
        ctx.log.info("%s: 领取 %d 次", label, n)
        return n

    def _claim_mail(self, ctx: TaskContext) -> int:
        """邮件页：点一次「全部领取」，关掉奖励弹窗。"""
        if not click_if_found(ctx, "mail_claim_all", threshold=0.82):
            return 0
        ctx.sleep(1.0)
        for _ in range(3):
            if not self._dismiss_reward_popup(ctx):
                break
        return 1

    # ── 主流程 ────────────────────────────────────────────────────────
    def run(self, ctx: TaskContext) -> TaskResult:
        claimed = 0
        details: dict[str, str] = {}

        # 1) 邮件（ESC 菜单 → 信封 → 全部领取一次）
        if self._ensure_menu(ctx):
            if click_if_found(ctx, MENU_ANCHOR, threshold=0.82):
                ctx.sleep(1.2)
                if ctx.has("mail_claim_all", threshold=0.82):
                    n = self._claim_mail(ctx)
                    claimed += n
                    details["邮件"] = "已点全部领取" if n else "点击失败"
                else:
                    details["邮件"] = "未进入邮件页"
                get_actions().press(ctx, "escape")     # 关邮件
                ctx.sleep(0.8)
            else:
                details["邮件"] = "信封点击失败"
        else:
            details["邮件"] = "无法打开 ESC 菜单"

        # 2) 活跃（ESC 菜单 → 活跃 → 逐个领「领取」）
        if self._ensure_menu(ctx):
            if click_if_found(ctx, "menu_btn_activity", threshold=0.82):
                ctx.sleep(1.2)
                if ctx.has("activity_page", threshold=0.82):
                    n = self._claim_loop(ctx, ["activity_claim"], "活跃")
                    claimed += n
                    details["活跃"] = f"领取 {n} 次"
                else:
                    details["活跃"] = "未进入活跃页"
                get_actions().press(ctx, "escape")
                ctx.sleep(0.8)
            else:
                details["活跃"] = "活跃入口点击失败"
        else:
            details["活跃"] = "无法打开 ESC 菜单"

        back_to_main(ctx, anchor="hud_minimap")

        if claimed == 0:
            msg = "没有可领取的奖励（或入口模板未采集）"
        else:
            msg = f"共领取 {claimed} 次"
        return TaskResult.done(msg, **details)
