"""订单看板：缺材料订单 → 材料图标 → 物品详情 → 家园-XXX 跳转 → 按需求数量开始生产。

完整链路（B服 1920x1080 实测）：
    家园中枢（home_hub_title）→「订单看板」（home_hub_orders）
    → 每张「材料不足」的订单：点它上方的材料图标
    → 物品详情弹窗 → 点含「家园-」的跳转链接（家园-工作室 / 家园-林果园 / 家园-纺织铺）
    → 跳过去：
        · 工作室（workshop_title）→ 把数量设成订单「还差的数量」（x/y → y-x，**不点 MAX**）
          → 点「开始生产」
        · 其它采集页（林果园/纺织铺…）→ 只记录，不点任何东西
    → ESC 回订单看板，处理下一张
    → 仍有「材料不足」→ 点该卡右上角刷新图标（**每日所有订单共用 6 次**，读页面右下「总刷新次数：N」）

用户红线：只做这一条链，不点其它东西（种子管理 / 餐桌 / 管理 / 出售 / 提交材料等）。
"""
from __future__ import annotations

import os
import re

from ..base import Task, TaskContext, TaskResult
from ..common.ui import click_if_found

VK_ESC = 0x1B
VK_CTRL = 0x11
VK_A = 0x41

# 工作室页数量控件 / 按钮（1920x1080 实测）
QTY_FIELD = (1460, 828)      # 数量数字
BTN_START = (1576, 903)      # 开始生产
#: 订单看板右下角「总刷新次数：N」区域（含文字）
REFRESH_NUM_REGION = (1650, 995, 270, 50)


class OrderBoardTask(Task):
    name = "order_board"
    label = "订单看板"
    description = "缺材料订单 → 材料图标 → 家园-XXX 跳转 → 工作室按需求数量开始生产；仍不够→刷新（每日 6 次共）"
    default_interval = 4 * 3600
    default_enabled = True

    def __init__(self, config=None):
        super().__init__(config)
        self.max_orders = int(self.config.get("max_orders", 3))
        self.icon_dy = int(self.config.get("icon_dy", -125))
        self.do_jump = bool(self.config.get("do_jump", True))
        self.do_produce = bool(self.config.get("produce", True))
        self.refresh_enabled = bool(self.config.get("refresh_enabled", True))
        self.refresh_max_per_run = int(self.config.get("refresh_max_per_run", 1))

    # ── 小工具 ────────────────────────────────────────────────────────
    def _goto_hub(self, ctx: TaskContext) -> bool:
        for _ in range(4):
            if ctx.has("home_hub_title", threshold=0.82):
                return True
            ctx.key(VK_ESC)
            ctx.sleep(1.0)
            ctx.invalidate()
        return ctx.has("home_hub_title", threshold=0.82)

    def _read_all(self, ctx: TaskContext):
        try:
            return ctx.ocr.read(ctx.frame(force=True), None, min_conf=0.4)
        except Exception:  # noqa: BLE001
            return []

    @staticmethod
    def _need_for(shorts_text, count_boxes, cx):
        """按 x 坐标就近匹配：订单的 x/y 计数 → 还差多少（y-x）。"""
        best = None
        for (bx, by, bw, bh, have, need) in count_boxes:
            d = abs((bx + bw // 2) - cx)
            if best is None or d < best[0]:
                best = (d, have, need)
        if best is None or best[0] > 140:
            return None
        have, need = best[1], best[2]
        return max(0, need - have)

    def _refresh_left(self, ctx: TaskContext):
        """读右下角「总刷新次数：N」的 N（OCR 区域含文字，正则取冒号后的数字）。"""
        try:
            res = ctx.read_text(REFRESH_NUM_REGION, min_conf=0.4)
            for t in res:
                txt = getattr(t, "text", "")
                m = re.search(r"[：:]\s*(\d+)", txt) or re.search(r"(\d+)\s*$", txt)
                if m:
                    return int(m.group(1))
        except Exception:  # noqa: BLE001
            pass
        return -1

    # ── 主流程 ────────────────────────────────────────────────────────
    def run(self, ctx: TaskContext) -> TaskResult:
        details: dict[str, str] = {}

        if not self._goto_hub(ctx):
            return TaskResult.defer(120, "不在家园中枢（先进入家园）")

        if not ctx.has("order_board_title", threshold=0.82):
            if not click_if_found(ctx, "home_hub_orders", threshold=0.82):
                return TaskResult.defer(120, "找不到订单看板按钮")
            ctx.sleep(1.5)
            ctx.invalidate()
        if not ctx.has("order_board_title", threshold=0.82):
            return TaskResult.defer(120, "没进入订单看板页面")

        texts = self._read_all(ctx)
        shorts = [t for t in texts if "材料不足" in getattr(t, "text", "")]
        counts = []
        for t in texts:
            txt = getattr(t, "text", "").replace(" ", "")
            m = re.match(r"^(\d+)/(\d+)$", txt)
            if m:
                b = getattr(t, "box", None)
                if b:
                    counts.append((b[0], b[1], b[2], b[3], int(m.group(1)), int(m.group(2))))
        if not shorts:
            return TaskResult.done("订单看板没有「材料不足」的订单", **details)

        produced = 0
        for i, sh in enumerate(shorts[: self.max_orders], 1):
            if ctx.should_stop():
                break
            box = getattr(sh, "box", None)
            if not box:
                continue
            cx = box[0] + box[2] // 2
            cy = box[1] + box[3] // 2
            need = self._need_for(getattr(sh, "text", ""), counts, cx)
            key = f"订单{i}"
            ctx.click(cx, cy + self.icon_dy)
            ctx.sleep(1.5)
            ctx.invalidate()

            texts2 = self._read_all(ctx)
            links = [t for t in texts2
                     if ("家园" in getattr(t, "text", "") and "-" in getattr(t, "text", ""))
                     or "工作室" in getattr(t, "text", "")]
            if not links:
                details[key] = "材料图标点了，但没找到跳转链接"
                ctx.key(VK_ESC)
                ctx.sleep(1.0)
                ctx.invalidate()
                continue
            lk = links[0]
            lb = getattr(lk, "box", None)
            if not (self.do_jump and lb):
                details[key] = f"找到链接未点: {getattr(lk, 'text', '')}"
                ctx.key(VK_ESC)
                ctx.sleep(1.0)
                ctx.invalidate()
                continue

            ctx.click(lb[0] + lb[2] // 2, lb[1] + lb[3] // 2)
            ctx.sleep(2.0)
            ctx.invalidate()
            # 工作室 / 纺织铺 都是生产页（右下有「开始生产」+ 数量控件）；林果园是采集页（「收取」）
            prod_page = ctx.has_text((1480, 850, 420, 120), ("开始生产",), min_conf=0.4)
            tag = getattr(lk, "text", "")
            if prod_page and self.do_produce and need is not None and need > 0:
                busy = self._queue_busy(ctx)
                if busy:
                    details[key] = f"{tag} → 生产队列已有任务在制作（不重复开）"
                else:
                    ok = self._produce(ctx, need)
                    details[key] = f"{tag} → 生产 {need} 个" + ("✓" if ok else "×")
                    produced += 1 if ok else 0
            elif prod_page:
                details[key] = f"{tag} → 生产页（未生产，need={need}）"
            else:
                details[key] = f"{tag} → 非生产页（只记录，不点）"
            ctx.key(VK_ESC)
            ctx.sleep(1.2)
            ctx.invalidate()

        # ── 仍「材料不足」→ 点该卡右上角刷新图标（每天共 6 次）─────────
        refreshed = 0
        if self.refresh_enabled and refreshed < self.refresh_max_per_run:
            for _ in range(self.refresh_max_per_run):
                if ctx.should_stop():
                    break
                left = self._refresh_left(ctx)
                if left == 0:
                    details["刷新"] = "今日刷新次数已用完"
                    break
                m = ctx.find("order_refresh_icon", threshold=0.85)
                if m is None:
                    break
                # 只在还有「材料不足」订单时才刷新
                texts3 = self._read_all(ctx)
                if not any("材料不足" in getattr(t, "text", "") for t in texts3):
                    break
                cx, cy = m.center
                ctx.click(int(cx), int(cy))
                ctx.sleep(1.5)
                ctx.invalidate()
                refreshed += 1
                details["刷新"] = f"已刷新（剩余 {self._refresh_left(ctx)} 次）"

        msg = f"订单看板：跳转 {len(shorts)} 张，生产 {produced} 张"
        if refreshed:
            msg += f"，刷新 {refreshed} 次"
        return TaskResult.done(msg, **details)

    def _queue_busy(self, ctx: TaskContext) -> bool:
        """生产页左侧队列有没有「正在制作」的任务（OCR 到 xxx分xx秒 / xx秒）。"""
        try:
            for t in ctx.read_text((60, 460, 420, 520), min_conf=0.4):
                txt = getattr(t, "text", "")
                if "分" in txt and "秒" in txt:
                    return True
                if txt.strip().endswith("秒") and any(ch.isdigit() for ch in txt):
                    return True
        except Exception:  # noqa: BLE001
            pass
        return False

    def _produce(self, ctx: TaskContext, need: int) -> bool:
        """工作室：数量设 need（不 MAX）→ 开始生产。"""
        ctx.click(QTY_FIELD[0], QTY_FIELD[1])
        ctx.sleep(0.4)
        try:
            ctx.input.hotkey(VK_CTRL, VK_A)
            ctx.sleep(0.1)
            ctx.input.type_text(str(need))
        except Exception:  # noqa: BLE001
            return False
        ctx.sleep(0.5)
        ctx.click(BTN_START[0], BTN_START[1])
        ctx.sleep(1.5)
        ctx.invalidate()
        return True
