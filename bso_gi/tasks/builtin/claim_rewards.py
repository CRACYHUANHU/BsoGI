"""领取类任务（B服实测流程）：邮件 + 活跃奖励（Flow 流程样板之二）。

流程定义在 ``configs/flows/claim_rewards.yaml``：
ESC 菜单 → 邮件 → 全部领取（OCR 点提示文字关奖励弹窗）→ ESC 回菜单 → 活跃 → 逐个领「领取」
（每点一次确认按钮消失/弹窗关闭；重试仍不行跳过并记日志）→ ESC → 回主界面。

所有点击只认模板或 OCR 命中的中心；**没有坐标兜底**（旧版点 (960,900) 关弹窗已改为
点 OCR 命中的「点击下方空白处关闭 / 获得」文字框中心并确认弹窗消失）。
"""
from __future__ import annotations

import os
from types import SimpleNamespace

from ..base import ParamSpec, Task, TaskContext, TaskResult
from ..common.ui import back_to_main
from . import get_actions
from .activity_daily import box_center, pick_text_box

# 菜单打开时可见的锚点（顶部信封图标）
MENU_ANCHOR = "menu_btn_mail"
MENU_ENVELOPE_REGION = (200, 75, 420, 80)
MENU_TEXTS = ("任务", "成就", "背包", "家园中枢", "邮件")
# 「获得」弹窗（中心标题 + 提示文字）
REWARD_REGION = (520, 220, 880, 260)
REWARD_TEXTS = ("点击下方空白处关闭", "获得", "恭喜获得")
# 邮件页左侧分类栏（全部邮件/未读邮件/收藏邮件）与「未读邮件 0」的 0 字形模板
MAIL_SIDEBAR_REGION = (180, 230, 260, 460)
MAIL_UNREAD_ZERO_TPL = "mail_unread_zero.png"


class ClaimRewardsTask(Task):
    name = "claim_rewards"
    label = "领取邮件"
    description = "邮件全部领取（暂时不进活动页）"
    default_interval = 4 * 3600
    default_enabled = True
    hide_in_task_list = False
    param_schema = (
        ParamSpec("max_rounds", "活跃领取最多轮数", "int", minimum=1),
    )

    def __init__(self, config=None):
        super().__init__(config)
        self.max_rounds = int(self.config.get("max_rounds", 12))
        self.confirm_wait = float(self.config.get("confirm_wait", 0.5))
        self.page_timeout = float(self.config.get("page_timeout", 25.0))
        self.poll_interval = float(self.config.get("poll_interval", 0.5))
        self._claimed = 0
        self._unread_zero_seen = False

    # ── 小工具 ────────────────────────────────────────────────────────
    def _menu_visible(self, ctx: TaskContext) -> bool:
        """当前画面是不是 ESC 菜单：模板 / 信封形状 / OCR 菜单文字，任一命中即可。"""
        for name, thr in (("menu_btn_mail", 0.82), ("menu_btn_hub", 0.82),
                          ("menu_btn_home", 0.82)):
            try:
                if ctx.has(name, threshold=thr):
                    return True
            except Exception:  # noqa: BLE001
                pass
        try:
            frame = ctx.grab_or_none()
            if frame is not None and getattr(frame, "image", None) is not None:
                from ...vision.shapes import find_envelope
                if find_envelope(frame, region=MENU_ENVELOPE_REGION) is not None:
                    return True
        except Exception:  # noqa: BLE001
            pass
        try:
            items = list(ctx.read_text((400, 940, 1480, 110), min_conf=0.4) or [])
            if pick_text_box(items, MENU_TEXTS) is not None:
                return True
        except Exception:  # noqa: BLE001
            pass
        return False

    def _wait_menu(self, ctx: TaskContext, timeout=None) -> bool:
        """轮询等 ESC 菜单出现（不靠一次固定 sleep 判页面）。"""
        total = float(self.page_timeout if timeout is None else timeout)
        interval = max(0.05, float(self.poll_interval))
        polls = max(1, int(round(total / interval)))
        for _ in range(polls):
            if ctx.should_stop():
                return False
            if hasattr(ctx, "invalidate"):
                ctx.invalidate()
            if self._menu_visible(ctx):
                return True
            ctx.sleep(interval)
        return False

    def _ensure_menu(self, ctx: TaskContext) -> bool:
        """确保处在 ESC 菜单：先看画面，没有才按 ESC（最多 2 次），每次按完轮询等菜单出现。"""
        if self._menu_visible(ctx):
            return True
        for attempt in range(2):
            if ctx.should_stop():
                return False
            get_actions().press(ctx, "escape")
            if self._wait_menu(ctx):
                return True
            ctx.log.warn("[未确认] 按 ESC 后没看到 ESC 菜单（第%d次）", attempt + 1)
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
        """找按钮：模板命中，或 OCR 读到文字按钮（文字按钮 OCR 优先，模板失配换手段复核）。"""
        try:
            m = ctx.find(name, threshold=0.82, region=region)
        except Exception:  # noqa: BLE001
            m = None
        if m is not None:
            return m
        keywords = {"mail_claim_all": ("全部领取", "全部领")}.get(name)
        if not keywords:
            return None
        try:
            items = list(ctx.read_text(region or (0, 0, 1920, 1080), min_conf=0.4) or [])
        except Exception:  # noqa: BLE001
            return None
        box = pick_text_box(items, keywords, exclude=("已领取",))
        if box is None:
            return None
        cx, cy = box_center(box)
        return SimpleNamespace(name=name, center=(cx, cy), score=0.9, box=box)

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

    def _reward_popup_box(self, ctx: TaskContext):
        """找奖励弹窗提示文字框：先中心区（REWARD_REGION），没有再看全屏（只认专属字样）。"""
        try:
            items = list(ctx.read_text(REWARD_REGION, min_conf=0.4) or [])
        except Exception:  # noqa: BLE001
            items = []
        box = pick_text_box(items, REWARD_TEXTS)
        if box is not None:
            text = next((str(getattr(x, "text", "") or "") for x in items
                         if str(getattr(x, "text", "") or "") in REWARD_TEXTS), "获得")
            return box, text
        try:
            items = list(ctx.read_text((0, 0, 1920, 1080), min_conf=0.4) or [])
        except Exception:  # noqa: BLE001
            items = []
        box = pick_text_box(items, ("点击下方空白处关闭", "恭喜获得"))
        if box is not None:
            text = next((str(getattr(x, "text", "") or "") for x in items
                         if "点击下方空白处关闭" in str(getattr(x, "text", "") or "")
                         or "恭喜获得" in str(getattr(x, "text", "") or "")), "恭喜获得")
            return box, text
        return None, ""

    def _reward_popup_present(self, ctx: TaskContext) -> bool:
        """画面里有没有「获得」奖励弹窗（OCR 提示文字：点击下方空白处关闭/获得/恭喜获得）。"""
        return self._reward_popup_box(ctx)[0] is not None

    def _close_reward_popup(self, ctx: TaskContext) -> int:
        """关「获得」奖励弹窗：OCR 提示文字（中心区/全屏）点掉，仍显示再用形状 close_x 兜底。"""
        closed = 0
        shape_tried = False
        for _ in range(5):
            box, text = self._reward_popup_box(ctx)
            if box is not None:
                cx, cy = box_center(box)
                ctx.log.action("奖励弹窗：点提示文字「%s」(%d,%d) 关闭", text, cx, cy)
                ctx.click(cx, cy)
                ctx.sleep(0.8)
                if hasattr(ctx, "invalidate"):
                    ctx.invalidate()
                closed += 1
                continue
            if shape_tried:
                break
            shape_tried = True
            hit = None
            try:
                from ...vision.shapes import find_close_x
                frame = None
                try:
                    frame = ctx.frame(force=True)
                except Exception:  # noqa: BLE001
                    frame = None
                if frame is None:
                    frame = ctx.grab_or_none()
                img = getattr(frame, "image", None) if frame is not None else None
                if img is not None:
                    hit = find_close_x(img)
            except Exception:  # noqa: BLE001
                hit = None
            if hit is None or getattr(hit, "center", None) is None:
                break
            cx, cy = int(hit.center[0]), int(hit.center[1])
            ctx.log.action("奖励弹窗：点形状 close_x (%d,%d) 关闭", cx, cy)
            ctx.click(cx, cy)
            ctx.sleep(0.8)
            if hasattr(ctx, "invalidate"):
                ctx.invalidate()
            closed += 1
        if closed and self._reward_popup_present(ctx):
            ctx.log.warn("[未确认] 奖励弹窗点了 %d 次后仍看到提示文字", closed)
        return closed

    @staticmethod
    def _snapshot_mail_change(ctx: TaskContext, tag: str = "claim-mail-changed") -> None:
        """存下邮件领取后的变化帧（失败时画面不被 ESC 菜单掩盖）。"""
        try:
            path = ctx.snapshot(tag)
            ctx.log.info("[截图] 邮件领取变化帧已保存：%s", path)
        except Exception:  # noqa: BLE001
            pass

    def _mail_page_texts(self, ctx: TaskContext) -> list[str]:
        """邮件页 OCR 文本（排序后的列表，用来比较点前/点后差在哪）。"""
        try:
            items = list(ctx.read_text((0, 0, 1920, 1080), min_conf=0.4) or [])
        except Exception:  # noqa: BLE001
            return []
        return sorted(str(getattr(x, "text", "") or "") for x in items)

    def _dismiss_mail_prompt(self, ctx: TaskContext, items=None) -> bool:
        """邮件领取后的确认/提示框：按 OCR 点按钮（确认/确定/知道了/关闭/取消），不按 ESC。"""
        if items is None:
            try:
                items = list(ctx.read_text((0, 0, 1920, 1080), min_conf=0.35) or [])
            except Exception:  # noqa: BLE001
                items = []
        for kws in (("确认领取", "确认", "确定", "知道了", "关闭"), ("取消",)):
            box = pick_text_box(items, kws,
                                exclude=("全部领取", "全部领", "已领取", "删除", "返回"))
            if box is not None:
                cx, cy = box_center(box)
                text = next((str(getattr(x, "text", "") or "") for x in (items or [])
                             if any(k in str(getattr(x, "text", "") or "") for k in kws)), kws[0])
                ctx.log.action("邮件领取确认/提示框：按 OCR 点「%s」(%d,%d)（不按 ESC）", text, cx, cy)
                ctx.click(cx, cy)
                return True
        return False

    def _mail_page_signature(self, ctx: TaskContext) -> str:
        """邮件页 OCR 文本快照（判断「点了以后画面有没有变」，不做像素差）。"""
        try:
            items = list(ctx.read_text((0, 0, 1920, 1080), min_conf=0.4) or [])
        except Exception:  # noqa: BLE001
            return ""
        return "|".join(sorted(str(getattr(x, "text", "") or "") for x in items))

    @staticmethod
    def _texts_delta(before, after, ratio=0.75):
        """OCR 文本前后差异（可容忍抖动）：完全相同先抵消；近似文本（相似度≥ratio）配对忽略。"""
        from difflib import SequenceMatcher
        removed = list(before or [])
        added = list(after or [])
        for t in list(added):
            if t in removed:
                removed.remove(t)
                added.remove(t)
        i = 0
        while i < len(removed):
            best_j, best_r = -1, 0.0
            for j, a in enumerate(added):
                r = SequenceMatcher(None, removed[i], a).ratio()
                if r > best_r:
                    best_j, best_r = j, r
            if best_j >= 0 and best_r >= ratio:
                del removed[i]
                del added[best_j]
            else:
                i += 1
        return added, removed

    def _mail_unread_is_zero(self, ctx: TaskContext) -> bool:
        """截图确认邮件页侧栏「未读邮件 0」：OCR 定位标签 → 模板匹配标签下方计数里的单个『0』。"""
        try:
            items = list(ctx.read_text(MAIL_SIDEBAR_REGION, min_conf=0.3) or [])
        except Exception:  # noqa: BLE001
            return False
        box = None
        for it in items:
            if "未读邮件" in str(getattr(it, "text", "") or ""):
                b = getattr(it, "box", None)
                if b is not None and len(b) >= 4:
                    box = tuple(b[:4])
                    break
        if box is None:
            return False
        try:
            frame = None
            try:
                frame = ctx.frame(force=True)
            except Exception:  # noqa: BLE001
                frame = None
            if frame is None:
                frame = ctx.grab_or_none()
            img = getattr(frame, "image", None) if frame is not None else None
            if img is None:
                return False
            import cv2
            gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) if getattr(img, "ndim", 2) == 3 else img
            h, w = gray.shape[:2]
            sx, sy = w / 1920.0, h / 1080.0
            bx, by, bw, bh = [float(v) for v in box]
            x0 = int(max(0, round((bx - 15) * sx)))
            x1 = int(min(w, round((bx + bw + 15) * sx)))
            y0 = int(max(0, round((by + bh + 2) * sy)))
            y1 = int(min(h, round((by + bh + 34) * sy)))
            roi = gray[y0:y1, x0:x1]
            if roi.size == 0:
                return False
            ys, xs = (roi > 90).nonzero()
            if len(xs) < 15 or len(xs) > 80:
                return False
            gw = int(xs.max() - xs.min() + 1)
            gh = int(ys.max() - ys.min() + 1)
            if gw > round(12 * sx) or not (round(6 * sy) <= gh <= round(16 * sy)):
                return False
            from ...paths import TEMPLATE_DIR
            tpl = cv2.imread(os.path.join(TEMPLATE_DIR, MAIL_UNREAD_ZERO_TPL), cv2.IMREAD_GRAYSCALE)
            if tpl is None:
                return False
            if abs(sx - 1.0) > 0.03 or abs(sy - 1.0) > 0.03:
                tpl = cv2.resize(tpl, (max(1, round(tpl.shape[1] * sx)),
                                       max(1, round(tpl.shape[0] * sy))),
                                 interpolation=cv2.INTER_AREA)
            if tpl.shape[0] > roi.shape[0] or tpl.shape[1] > roi.shape[1]:
                return False
            res = cv2.matchTemplate(roi, tpl, cv2.TM_CCOEFF_NORMED)
            score = float(res.max()) if res.size else 0.0
            return score >= 0.80
        except Exception:  # noqa: BLE001
            return False

    def _claim_mail(self, ctx: TaskContext) -> int:
        """邮件页「全部领取」：点后先抓新帧看奖励弹窗/确认框，最多点 2 次，不连点。

        - 点前有奖励弹窗 → 先关；
        - 点后先看「获得」奖励弹窗 → 有关掉（OCR 文字/形状 close_x），关完按钮消失=成功；
        - 没弹窗、按钮仍在：
          * OCR 文本没变 → 才允许再点（最多 2 次）；
          * OCR 文本变了 → 先存帧 ctx.snapshot("claim-mail-changed")，把前后文本差异写日志；
            若是确认/提示框（确认/确定/知道了/关闭/取消）→ 按 OCR 点掉（不按 ESC），再确认按钮；
            不是提示框 → 存帧 + 写差异后不重点，defer；
        - 2 次后仍没确认 → 返回 0（调用方存帧后 ESC 回菜单、defer）。
        """
        clicks = 0
        while clicks < 2:
            if ctx.should_stop():
                return 0
            if self._reward_popup_present(ctx):
                closed = self._close_reward_popup(ctx)
                ctx.log.info("邮件页：点前先关奖励弹窗 %d 次", closed)
                ctx.sleep(self.confirm_wait)
                if hasattr(ctx, "invalidate"):
                    ctx.invalidate()
            m = self._find_button(ctx, "mail_claim_all")
            if m is None:
                if clicks:
                    ctx.log.info("[确认] 点「全部领取」→ 按钮已消失（%d 次点击内成功）", clicks)
                    return 1
                ctx.log.debug("邮件页没有「全部领取」按钮")
                return 0
            before = self._mail_page_texts(ctx)
            cx, cy = int(m.center[0]), int(m.center[1])
            clicks += 1
            ctx.log.action("点击 mail_claim_all (%.2f) @(%d,%d)（第%d/2次）",
                           float(getattr(m, "score", 0.0) or 0.0), cx, cy, clicks)
            ctx.click_match(m)
            ctx.sleep(0.9)
            if hasattr(ctx, "invalidate"):
                ctx.invalidate()
            # 点后第一件事：抓新帧看有没有「获得」奖励弹窗（有弹窗就绝不点按钮）
            if self._reward_popup_present(ctx):
                ctx.log.info("邮件页：点「全部领取」后出现「获得」奖励弹窗 → 先关弹窗（不再点按钮）")
                closed = self._close_reward_popup(ctx)
                ctx.sleep(self.confirm_wait)
                if hasattr(ctx, "invalidate"):
                    ctx.invalidate()
                if self._reward_popup_present(ctx):
                    ctx.log.warn("[未确认] 奖励弹窗没关掉（关了 %d 次）→ 不再点「全部领取」", closed)
                    return 0
                if self._find_button(ctx, "mail_claim_all") is None:
                    ctx.log.info("[确认] 点「全部领取」出现奖励弹窗并已关闭 → 按钮消失，领取成功")
                    return 1
                ctx.log.warn("[未确认] 奖励弹窗已关但「全部领取」按钮仍在（第%d/2次）", clicks)
                if clicks >= 2:
                    break
                ctx.sleep(0.4)
                continue
            ctx.sleep(self.confirm_wait)
            if hasattr(ctx, "invalidate"):
                ctx.invalidate()
            if self._find_button(ctx, "mail_claim_all") is None:
                ctx.log.info("[确认] 点「全部领取」→ 按钮消失（没有奖励弹窗），领取成功")
                return 1
            after = self._mail_page_texts(ctx)
            added, removed = self._texts_delta(before, after) if after != before else ([], [])
            if after != before and not added and not removed:
                ctx.log.info("邮件页：点「全部领取」后 OCR 文本差异只是抖动（近似文本配对后无实质变化）→ 视为画面没变")
            if added or removed:
                ctx.log.info("邮件页：点「全部领取」后按钮仍在、OCR 文本变了 → 新增 %s；消失 %s"
                             "（点前 %d 条 → 点后 %d 条）",
                             added or "无", removed or "无", len(before), len(after))
                self._snapshot_mail_change(ctx, "claim-mail-changed")
                try:
                    full_items = list(ctx.read_text((0, 0, 1920, 1080), min_conf=0.35) or [])
                except Exception:  # noqa: BLE001
                    full_items = []
                if self._dismiss_mail_prompt(ctx, full_items):
                    ctx.sleep(self.confirm_wait)
                    if hasattr(ctx, "invalidate"):
                        ctx.invalidate()
                    if self._reward_popup_present(ctx):
                        self._close_reward_popup(ctx)
                        ctx.sleep(self.confirm_wait)
                        if hasattr(ctx, "invalidate"):
                            ctx.invalidate()
                    if self._find_button(ctx, "mail_claim_all") is None:
                        ctx.log.info("[确认] 点掉邮件确认/提示框后「全部领取」按钮消失 → 领取成功")
                        return 1
                    ctx.log.warn("[未确认] 点掉确认/提示框后「全部领取」按钮仍在（第%d/2次）%s",
                                 clicks, "→ 再点一次" if clicks < 2 else "")
                    if clicks >= 2:
                        break
                    ctx.sleep(0.4)
                    continue
                ctx.log.warn("[未确认] 点「全部领取」后没有奖励弹窗/确认提示框，但 OCR 文本变了"
                             "（新增 %s；消失 %s）→ 已存帧 claim-mail-changed，不重点，defer",
                             added or "无", removed or "无")
                return 0
            ctx.log.warn("[未确认] 点「全部领取」后没有奖励弹窗、OCR 画面也没变、按钮仍在"
                         "（第%d/2次）%s", clicks, "→ 再点一次" if clicks < 2 else "")
            if self._mail_unread_is_zero(ctx):
                ctx.log.info("[确认] 邮件页侧栏「未读邮件 0」→ 没有可领取的邮件，不再点「全部领取」")
                self._unread_zero_seen = True
                return 0
            if clicks >= 2:
                break
            ctx.sleep(0.4)
        ctx.log.warn("[未确认] 「全部领取」点了 %d 次仍没确认到领取成功（无弹窗/按钮仍在）→ 不再点，defer",
                     clicks)
        return 0

    def _cb_ensure_menu(self, ctx: TaskContext, step) -> dict:
        ok = self._ensure_menu(ctx)
        return {"ok": ok, "message": "ESC 菜单已打开" if ok else "无法打开 ESC 菜单"}

    def _cb_claim_mail(self, ctx: TaskContext, step) -> dict:
        """已在邮件页（YAML 的 open_mail 已确认 mail_claim_all）：全部领取 + ESC 回菜单。"""
        n = self._claim_mail(ctx)
        self._claimed += n
        nothing = n <= 0 and self._unread_zero_seen
        if n <= 0 and not nothing:
            # 按 ESC 回菜单前先存帧：失败时画面不被 ESC 菜单掩盖
            self._snapshot_mail_change(ctx, "claim-mail-changed")
        get_actions().press(ctx, "escape")
        if not self._wait_menu(ctx):
            if not self._ensure_menu(ctx):
                return {"ok": False, "message": "关邮件后回不到 ESC 菜单",
                        "value": f"领取 {n} 次"}
        if nothing:
            return {"ok": True, "value": "无未读邮件", "message": "未读邮件 0，没有可领取的邮件"}
        if n <= 0:
            return {"ok": False, "value": 0,
                    "message": "点了「全部领取」但没确认到领取成功（按钮仍在/没找到按钮）"}
        return {"ok": True, "value": f"领取 {n} 次", "message": f"邮件领取 {n} 次"}

    def _cb_claim_activity(self, ctx: TaskContext, step) -> dict:
        """已在活跃页（YAML 的 open_activity 已确认）：逐个领取 → ESC → 回主界面。"""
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
        self._unread_zero_seen = False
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
            "claim_mail": self._cb_claim_mail,
            "claim_mail_flow": self._cb_claim_mail,   # 兼容旧 YAML 名称
            "claim_activity": self._cb_claim_activity,
        })
        if res.verb.value != "done":
            if ctx.should_stop():
                res.message = "被中断"
                res.reason = "cancelled"
            return res
        if self._claimed == 0 and not self._unread_zero_seen:
            # 0 次领取不能判完成：入口/按钮/确认任一处没对上都要写明步骤，交回 defer
            return TaskResult.defer(
                1800.0, "邮件领取未完成：一次领取都没确认到"
                        "（没找到「全部领取」或点后按钮没消失），不判完成", **res.stats)
        res.message = ("没有可领取的邮件（未读邮件 0）" if self._claimed == 0
                       else f"共领取 {self._claimed} 次")
        return res
