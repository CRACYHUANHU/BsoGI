"""领取类任务（B服实测流程）：邮件 + 活跃奖励（Flow 流程样板之二）。

流程定义在 ``configs/flows/claim_rewards.yaml``：
ESC 菜单 → 邮件 → 全部领取（OCR 点提示文字关奖励弹窗）→ ESC 回菜单 → 活跃 → 逐个领「领取」
（每点一次确认按钮消失/弹窗关闭；重试仍不行跳过并记日志）→ ESC → 回主界面。

所有点击只认模板或 OCR 命中的中心；**没有坐标兜底**（旧版点 (960,900) 关弹窗已改为
点 OCR 命中的「点击下方空白处关闭 / 获得」文字框中心并确认弹窗消失）。
"""
from __future__ import annotations

import os

from ..base import Task, TaskContext, TaskResult
from ..common.ui import back_to_main
from . import get_actions
from .activity_daily import box_center, pick_text_box

# 菜单打开时可见的锚点（顶部信封图标）
MENU_ANCHOR = "menu_btn_mail"
# 「获得」弹窗（中心标题 + 提示文字）
REWARD_REGION = (520, 220, 880, 260)
REWARD_TEXTS = ("点击下方空白处关闭", "获得", "恭喜获得")


class ClaimRewardsTask(Task):
    name = "claim_rewards"
    label = "领取邮件活跃"
    description = "邮件全部领取 / 每日活跃奖励领取"
    default_interval = 4 * 3600
    default_enabled = True

    def __init__(self, config=None):
        super().__init__(config)
        self.max_rounds = int(self.config.get("max_rounds", 12))
        self.confirm_wait = float(self.config.get("confirm_wait", 0.5))
        self._claimed = 0

    # ── 小工具 ────────────────────────────────────────────────────────
    def _ensure_menu(self, ctx: TaskContext) -> bool:
        """确保处在 ESC 菜单（能看到信封图标）。每次 ESC 后都确认菜单出现。"""
        if ctx.has(MENU_ANCHOR, threshold=0.82):
            return True
        for attempt in range(2):
            if ctx.should_stop():
                return False
            get_actions().press(ctx, "escape")
            ctx.sleep(1.0)
            ctx.invalidate() if hasattr(ctx, "invalidate") else None
            if ctx.has(MENU_ANCHOR, threshold=0.82):
                return True
            ctx.log.warn("[未确认] 按 ESC 后没看到 ESC 菜单（%s）（第%d次）",
                         MENU_ANCHOR, attempt + 1)
        return False

    def _dismiss_reward_popup(self, ctx: TaskContext, max_rounds: int = 3) -> int:
        """关掉「获得」奖励弹窗：OCR 命中提示文字 → 点文字框中心 → 确认弹窗消失。"""
        closed = 0
        for _ in range(max(1, max_rounds)):
            try:
                items = list(ctx.read_text(REWARD_REGION, min_conf=0.4) or [])
            except Exception:  # noqa: BLE001
                items = []
            box = pick_text_box(items, REWARD_TEXTS)
            if box is None:
                break
            text = next((str(getattr(x, "text", "") or "") for x in items
                         if str(getattr(x, "text", "") or "") in REWARD_TEXTS), "获得")
            cx, cy = box_center(box)
            ctx.log.action("奖励弹窗：点提示文字「%s」(%d,%d) 关闭", text, cx, cy)
            ctx.click(cx, cy)
            ctx.sleep(0.8)
            if hasattr(ctx, "invalidate"):
                ctx.invalidate()
            closed += 1
        if closed:
            try:
                still = pick_text_box(
                    list(ctx.read_text(REWARD_REGION, min_conf=0.4) or []), REWARD_TEXTS)
            except Exception:  # noqa: BLE001
                still = None
            if still is not None:
                ctx.log.warn("[未确认] 奖励弹窗点了 %d 次后仍看到提示文字", closed)
        return closed

    def _find_button(self, ctx: TaskContext, name: str, region=None):
        try:
            return ctx.find(name, threshold=0.82, region=region)
        except Exception:  # noqa: BLE001
            return None

    def _click_and_confirm_button(self, ctx: TaskContext, btn: str, label: str,
                                  region=None) -> bool:
        """点一个模板按钮；点后关奖励弹窗并确认同一位置的按钮已消失（重试 3 次）。"""
        for attempt in range(3):
            if ctx.should_stop():
                return False
            m = self._find_button(ctx, btn, region=region)
            if m is None:
                ctx.sleep(0.3)
                if hasattr(ctx, "invalidate"):
                    ctx.invalidate()
                continue
            cx, cy = int(m.center[0]), int(m.center[1])
            ctx.log.action("点击 %s (%.2f)", btn, float(getattr(m, "score", 0.0) or 0.0))
            ctx.click_match(m)
            ctx.sleep(0.9)
            if hasattr(ctx, "invalidate"):
                ctx.invalidate()
            self._dismiss_reward_popup(ctx)
            ctx.sleep(self.confirm_wait)
            if hasattr(ctx, "invalidate"):
                ctx.invalidate()
            # 同一位置附近再找同模板 → 还在 = 点击没生效，重试
            near = self._find_button(ctx, btn, region=(cx - 90, cy - 60, 180, 120))
            if near is None:
                ctx.log.info("[确认] 点%s → 「%s」按钮已消失", label, btn)
                return True
            ctx.log.warn("[未确认] 点%s后「%s」按钮仍在 (%d,%d)，重试第%d次",
                         label, btn, cx, cy, attempt + 1)
            ctx.sleep(0.4)
        ctx.log.warn("[未确认] %s：%s 重试 3 次仍在，跳过", label, btn)
        return False

    def _claim_loop(self, ctx: TaskContext, buttons: list[str], label: str) -> int:
        n = 0
        for _ in range(self.max_rounds):
            if ctx.should_stop():
                break
            hit = False
            for btn in buttons:
                if self._click_and_confirm_button(ctx, btn, label):
                    hit = True
                    n += 1
                    break
            if not hit:
                ctx.sleep(0.5)
                if hasattr(ctx, "invalidate"):
                    ctx.invalidate()
                still = any(self._find_button(ctx, b) is not None for b in buttons)
                if not still:
                    break
        ctx.log.info("%s: 领取 %d 次", label, n)
        return n

    def _claim_mail(self, ctx: TaskContext) -> int:
        """邮件页：点一次「全部领取」并确认（模板 mail_claim_all）。"""
        if not self._click_and_confirm_button(ctx, "mail_claim_all", "邮件全部领取"):
            return 0
        return 1

    # ── Flow 回调 ─────────────────────────────────────────────────────
    def _cb_ensure_menu(self, ctx: TaskContext, step) -> dict:
        ok = self._ensure_menu(ctx)
        return {"ok": ok, "message": "ESC 菜单已打开" if ok else "无法打开 ESC 菜单"}

    def _wait_page(self, ctx: TaskContext, names, ocr_pairs=(), timeout: float = 3.0) -> bool:
        import time
        deadline = time.time() + max(0.1, timeout)
        while time.time() < deadline:
            if ctx.should_stop():
                return False
            if hasattr(ctx, "invalidate"):
                ctx.invalidate()
            for n in names:
                try:
                    if ctx.has(n, threshold=0.82):
                        return True
                except Exception:  # noqa: BLE001
                    pass
            for region, kws in ocr_pairs:
                try:
                    items = list(ctx.read_text(region, min_conf=0.4) or [])
                    if pick_text_box(items, kws) is not None:
                        return True
                except Exception:  # noqa: BLE001
                    pass
            ctx.sleep(0.4)
        return False

    def _cb_mail(self, ctx: TaskContext, step) -> dict:
        m = self._find_button(ctx, MENU_ANCHOR)
        if m is None:
            return {"ok": False, "message": "ESC 菜单里找不到信封入口 menu_btn_mail"}
        ctx.log.action("点菜单「邮件」")
        ctx.click_match(m)
        ctx.sleep(1.2)
        if hasattr(ctx, "invalidate"):
            ctx.invalidate()
        if not self._wait_page(ctx, ("mail_claim_all",)):
            get_actions().press(ctx, "escape")
            ctx.sleep(0.8)
            self._ensure_menu(ctx)
            return {"ok": False, "message": "点信封后没进入邮件页（没看到 mail_claim_all）"}
        n = self._claim_mail(ctx)
        self._claimed += n
        get_actions().press(ctx, "escape")
        ctx.sleep(0.8)
        if hasattr(ctx, "invalidate"):
            ctx.invalidate()
        if not self._wait_page(ctx, (MENU_ANCHOR,), timeout=2.0):
            if not self._ensure_menu(ctx):
                return {"ok": False, "message": "关邮件后回不到 ESC 菜单"}
        return {"ok": True, "value": "已点全部领取" if n else "点击失败",
                "message": f"邮件领取 {n} 次"}

    def _cb_activity(self, ctx: TaskContext, step) -> dict:
        m = self._find_button(ctx, "menu_btn_activity")
        if m is None:
            return {"ok": False, "message": "ESC 菜单里找不到活跃入口 menu_btn_activity"}
        ctx.log.action("点菜单「活跃」")
        ctx.click_match(m)
        ctx.sleep(1.2)
        if hasattr(ctx, "invalidate"):
            ctx.invalidate()
        if not self._wait_page(ctx, ("activity_page",)):
            get_actions().press(ctx, "escape")
            ctx.sleep(0.8)
            return {"ok": False, "message": "点活跃入口后没进入活跃页（没看到 activity_page）"}
        n = self._claim_loop(ctx, ["activity_claim"], "活跃")
        self._claimed += n
        get_actions().press(ctx, "escape")
        ctx.sleep(0.8)
        try:
            back_to_main(ctx, anchor="hud_minimap")
        except Exception:  # noqa: BLE001
            pass
        return {"ok": True, "value": f"领取 {n} 次", "message": f"活跃领取 {n} 次"}

    @staticmethod
    def _flow_path() -> str:
        try:
            from ...config import CONFIG_DIR
            from ...paths import BUNDLE_DIR
        except Exception:  # noqa: BLE001
            return ""
        for p in (os.path.join(CONFIG_DIR, "flows", "claim_rewards.yaml"),
                  os.path.join(BUNDLE_DIR, "configs", "flows", "claim_rewards.yaml")):
            if os.path.exists(p):
                return p
        return ""

    # ── 主流程（Flow 引擎）────────────────────────────────────────────
    def run(self, ctx: TaskContext) -> TaskResult:
        self._claimed = 0
        path = self._flow_path()
        if not path:
            return TaskResult.defer(600, "找不到流程定义 configs/flows/claim_rewards.yaml")
        try:
            from ...flow import load_flow, run_flow
            flow = load_flow(path)
        except Exception as e:  # noqa: BLE001
            return TaskResult.defer(600, f"加载领取流程失败: {e}")
        res = run_flow(ctx, flow, callbacks={
            "ensure_menu": self._cb_ensure_menu,
            "claim_mail": self._cb_mail,
            "claim_mail_flow": self._cb_mail,   # 兼容旧 YAML 名称
            "claim_activity": self._cb_activity,
        })
        if res.verb.value != "done":
            if ctx.should_stop():
                res.message = "被中断"
                res.reason = "cancelled"
            return res
        if self._claimed == 0:
            res.message = "没有可领取的奖励（或入口模板未采集）"
        else:
            res.message = f"共领取 {self._claimed} 次"
        return res
