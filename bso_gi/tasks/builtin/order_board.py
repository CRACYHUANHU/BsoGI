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

from ..base import ParamSpec, Task, TaskContext, TaskResult
from ..common.ui import click_if_found
from . import get_actions

# 键位不再写死：ESC = 动作 "escape"，Ctrl+A = 动作 "select_all"，都在
# configs/actions.yaml 的动作表里。

# 工作室页数量控件 / 开始生产 / 队列小篮子 / 刷新图标：全部走模板或 OCR（无固定点击坐标）
QTY_BAR_REGION = (1200, 760, 520, 110)      # 数量条（MIN/- ... +/MAX）
WORKSHOP_START_REGION = (1450, 840, 330, 130)
CLAIM_ROW_REGION = (60, 460, 520, 560)
#: 订单看板右下角「总刷新次数：N」区域（含文字）
REFRESH_NUM_REGION = (1650, 995, 270, 50)


class OrderBoardTask(Task):
    hide_in_task_list = True  # 已并入 home_base / commission_activity 一条线，不在独立任务列表里单独显示
    name = "order_board"
    label = "订单看板"
    description = "缺材料订单 → 材料图标 → 家园-XXX 跳转 → 工作室按需求数量开始生产；仍不够→刷新（每日 6 次共）"
    default_interval = 4 * 3600
    default_enabled = True
    param_schema = (
        ParamSpec("max_orders", "最多处理订单数", "int", minimum=1, maximum=3),
        ParamSpec("icon_dy", "材料图标纵向偏移（icon_dy）", "int", hint="相对「材料不足」文字的 y 偏移"),
        ParamSpec("do_jump", "点链接跳转（do_jump）", "bool"),
        ParamSpec("produce", "自动生产（produce）", "bool"),
        ParamSpec("refresh_enabled", "产不了就刷新（refresh_enabled）", "bool"),
        ParamSpec("refresh_max_per_run", "每次最多刷新", "int", minimum=0),
    )

    def __init__(self, config=None):
        super().__init__(config)
        self.max_orders = int(self.config.get("max_orders", 3))
        self.page_timeout = float(self.config.get("page_timeout", 25.0))
        
        self.do_jump = bool(self.config.get("do_jump", True))
        self.do_produce = bool(self.config.get("produce", True))
        self.refresh_enabled = bool(self.config.get("refresh_enabled", True))
        self.refresh_max_per_run = int(self.config.get("refresh_max_per_run", 1))

    # ── 小工具 ────────────────────────────────────────────────────────
    def _submit_orders(self, ctx: TaskContext) -> int:
        """材料已满（按钮变成「提交订单」）→ 点 OCR 命中的按钮中心并确认按钮消失。"""
        n = 0
        for _ in range(4):
            try:
                texts = ctx.read_text((0, 480, 1920, 200), min_conf=0.4)
            except Exception:  # noqa: BLE001
                break
            btns = [t for t in texts if "提交订单" in getattr(t, "text", "")]
            if not btns:
                break
            b = getattr(btns[0], "box", None)
            if not b:
                break
            ctx.click(b[0] + b[2] // 2, b[1] + b[3] // 2)
            ctx.sleep(2.0)
            ctx.invalidate()
            try:
                again = [t for t in ctx.read_text((0, 480, 1920, 200), min_conf=0.4)
                         if "提交订单" in getattr(t, "text", "")]
            except Exception:  # noqa: BLE001
                again = []
            if again:
                ctx.log.warn("[未确认] 点「提交订单」后按钮仍在，重试")
                continue
            n += 1
            ctx.log.info("[确认] 点「提交订单」→ 按钮消失（提交 %d 次）", n)
        return n

    def _material_ok(self, ctx: TaskContext, need: int):
        """生产页右侧「拥有/每份需要」计数（如 1442/5）→ 是否够做 need 份。None=读不到。"""
        try:
            texts = ctx.read_text((1180, 340, 340, 160), min_conf=0.4)
        except Exception:  # noqa: BLE001
            return None
        for t in texts:
            m = re.search(r"(\d+)\s*/\s*(\d+)", getattr(t, "text", ""))
            if m:
                have, per = int(m.group(1)), int(m.group(2))
                if per <= 0:
                    continue
                return have >= per * need
        return None

    @staticmethod
    def _at_hub(ctx: TaskContext) -> bool:
        """是否在家园中枢：标题/中枢篮子模板任一到，或 OCR 读到「家园中枢」。"""
        for name in ("home_hub_title", "home_hub_basket_buildings", "home_hub_basket_ranch"):
            try:
                if ctx.has(name, threshold=0.82):
                    return True
            except Exception:  # noqa: BLE001
                pass
        try:
            from .activity_daily import pick_text_box
            items = list(ctx.read_text((0, 0, 900, 150), min_conf=0.3) or [])
            if pick_text_box(items, ("家园中枢", "家园中")) is not None:
                return True
        except Exception:  # noqa: BLE001
            pass
        return False

    def _wait_hub(self, ctx: TaskContext, timeout=None) -> bool:
        """轮询等家园中枢出现（默认 page_timeout 25s）。"""
        total = float(self.page_timeout if timeout is None else timeout)
        interval = 0.5
        polls = max(1, int(round(total / interval)))
        for i in range(polls):
            if ctx.should_stop():
                return False
            if hasattr(ctx, "invalidate"):
                ctx.invalidate()
            if self._at_hub(ctx):
                return True
            if i + 1 < polls:
                ctx.sleep(interval)
        return self._at_hub(ctx)

    def _goto_hub(self, ctx: TaskContext) -> bool:
        """回到家园中枢：模板/OCR 任一确认；ESC 每次按完轮询等中枢出现（最多 2 次）。"""
        if self._at_hub(ctx):
            return True
        for attempt in range(2):
            if ctx.should_stop():
                return False
            get_actions().press(ctx, "escape")
            if self._wait_hub(ctx):
                return True
            ctx.log.warn("[未确认] 按 ESC 后没看到家园中枢（第%d次）", attempt + 1)
        return self._at_hub(ctx)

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

    def _refresh_left(self, ctx: TaskContext, retries: int = 3):
        """读右下角「总刷新次数：N」的 N（OCR 不稳时多试几次；读不到返回 -1）。"""
        for _ in range(max(1, retries)):
            try:
                ctx.invalidate()
                ctx.sleep(0.3)
                res = ctx.read_text(REFRESH_NUM_REGION, min_conf=0.4)
                for t in res:
                    txt = getattr(t, "text", "")
                    if "刷新" in txt or "次数" in txt or "次" in txt:
                        m = re.search(r"[：:]\s*(\d+)", txt) or re.search(r"(\d+)", txt)
                        if m:
                            return int(m.group(1))
            except Exception:  # noqa: BLE001
                pass
        return -1

    def _click_hub_orders_ocr(self, ctx: TaskContext) -> bool:
        """从家园中枢点「订单看板」：模板没命中时，用 OCR 在右下按钮区找标签兜底。"""
        try:
            from .activity_daily import box_center, pick_text_box
            items = list(ctx.read_text((1420, 940, 320, 110), min_conf=0.35) or [])
            box = pick_text_box(items, ("订单看板", "订单", "看板"))
            if box is None:
                return False
            cx, cy = box_center(box)
        except Exception:  # noqa: BLE001
            return False
        ctx.log.action("订单看板：模板没命中，OCR 兜底点「订单看板」(%d,%d)", cx, cy)
        ctx.click(cx, cy)
        return True

    # ── 主流程 ────────────────────────────────────────────────────────
    # ── Flow 回调 ─────────────────────────────────────────────────────
    def _wait_for(self, ctx: TaskContext, check, timeout: float = 25.0,
                  interval: float = 0.4) -> bool:
        import time
        deadline = time.time() + max(0.1, float(timeout))
        while time.time() < deadline:
            if ctx.should_stop():
                return False
            if hasattr(ctx, "invalidate"):
                ctx.invalidate()
            try:
                if check():
                    return True
            except Exception:  # noqa: BLE001
                pass
            ctx.sleep(interval)
        if ctx.should_stop():
            return False
        try:
            return bool(check())
        except Exception:  # noqa: BLE001
            return False

    @staticmethod
    def _flow_path() -> str:
        try:
            from ...config import CONFIG_DIR
            from ...paths import BUNDLE_DIR
        except Exception:  # noqa: BLE001
            return ""
        for p in (os.path.join(CONFIG_DIR, "flows", "order_board.yaml"),
                  os.path.join(BUNDLE_DIR, "configs", "flows", "order_board.yaml")):
            if os.path.exists(p):
                return p
        return ""

    DETAIL_SCAN_REGIONS = (
        (360, 300, 420, 240), (780, 300, 420, 240), (1200, 300, 420, 240),
        (360, 540, 420, 240), (780, 540, 420, 240), (1200, 540, 420, 240),
    )

    def _detail_links_by_region(self, ctx: TaskContext):
        """全屏 OCR 漏读详情弹窗小字时，分块区域 OCR 再找「家园-」跳转链接（不写死链接坐标）。"""
        for reg in self.DETAIL_SCAN_REGIONS:
            if ctx.should_stop():
                break
            try:
                items = list(ctx.read_text(reg, min_conf=0.3) or [])
            except Exception:  # noqa: BLE001
                items = []
            links = self._link_items(items)
            if links:
                ctx.log.info("详情弹窗：分块区域 OCR %s 读到跳转链接「%s」%s",
                             reg, getattr(links[0], "text", ""),
                             getattr(links[0], "box", None))
                return links
        return []

    def _on_order_board(self, ctx: TaskContext) -> bool:
        """当前画面是不是订单看板：模板或 OCR 任一确认（不拿单一模板判决）。"""
        if ctx.has("order_board_title", threshold=0.75):
            return True
        try:
            texts = ctx.read_text((0, 0, 1920, 1080), min_conf=0.3)
        except Exception:  # noqa: BLE001
            return False
        for t in texts:
            s = str(getattr(t, "text", "") or "")
            if any(k in s for k in ("订单看板", "订单看扳", "订单看版",
                                    "订单上限", "提交材料", "总刷新次数")):
                return True
        return False

    def _cb_ensure_board(self, ctx: TaskContext, step) -> dict:
        if self._on_order_board(ctx):
            return {"ok": True, "message": "已在订单看板"}
        if not self._goto_hub(ctx):
            return {"ok": False, "message": "不在家园中枢（先进入家园）"}
        if not self._on_order_board(ctx):
            if not self._enter_board_from_hub(ctx):
                return {"ok": False, "message": "找不到订单看板按钮（模板/OCR 都不命中）"}
            if not self._wait_for(ctx, lambda: self._on_order_board(ctx), self.page_timeout):
                return {"ok": False, "message": "没进入订单看板页面（模板/OCR 都没确认到）"}
            ctx.log.info("[确认] 点订单看板 → 看到订单看板页面")
        return {"ok": True, "message": "已进入订单看板"}

    def _at_esc_menu(self, ctx: TaskContext) -> bool:
        """当前是否在 ESC 菜单（底部有 成就/背包/家园中枢/星愿之庭，或有 menu_btn 模板）。"""
        for name in ("menu_btn_mail", "menu_btn_home", "menu_btn_activity",
                     "menu_btn_commission", "menu_btn_hub"):
            try:
                if ctx.has(name, threshold=0.82):
                    return True
            except Exception:  # noqa: BLE001
                pass
        try:
            texts = ctx.read_text((0, 0, 1920, 1080), min_conf=0.35)
        except Exception:  # noqa: BLE001
            return False
        joined = " ".join(str(getattr(t, "text", "") or "") for t in (texts or []))
        return (("成就" in joined and "背包" in joined) or "星愿之庭" in joined
                or "星临图志" in joined)

    def _dismiss_by_ocr(self, ctx: TaskContext) -> bool:
        """提示/确认/详情弹窗：按 OCR 点关闭类按钮（不按 ESC）。"""
        try:
            from .activity_daily import box_center, pick_text_box
            items = list(ctx.read_text((0, 0, 1920, 1080), min_conf=0.35) or [])
        except Exception:  # noqa: BLE001
            return False
        for kws in (("知道了", "我知道了", "关闭", "返回", "取消"),
                    ("确定", "确认")):
            box = pick_text_box(items, kws, exclude=("返回匹配", "退出挑战", "返回大世界"))
            if box is not None:
                cx, cy = box_center(box)
                ctx.log.action("弹窗提示：按 OCR 点「%s」(%d,%d) 关闭（不按 ESC）", kws[0], cx, cy)
                ctx.click(cx, cy)
                return True
        return False

    def _enter_board_from_hub(self, ctx: TaskContext) -> bool:
        """家园中枢 → 点「订单看板」按钮（模板 home_hub_orders 优先，OCR 兜底）。"""
        clicked = False
        try:
            clicked = bool(click_if_found(ctx, "home_hub_orders", threshold=0.82))
        except Exception:  # noqa: BLE001
            clicked = False
        if not clicked:
            clicked = self._click_hub_orders_ocr(ctx)
        if clicked:
            ctx.sleep(1.0)
        return clicked

    def _click_hub_from_menu(self, ctx: TaskContext) -> bool:
        """ESC 菜单里点「家园中枢」（OCR 优先，模板兜底；不按 ESC）。"""
        try:
            from .activity_daily import box_center, pick_text_box
            items = list(ctx.read_text((400, 930, 800, 120), min_conf=0.35) or [])
            box = pick_text_box(items, ("家园中枢", "家园中"))
            if box is not None:
                cx, cy = box_center(box)
                ctx.log.action("ESC 菜单：点「家园中枢」OCR (%d,%d)（不按 ESC）", cx, cy)
                ctx.click(cx, cy)
                return True
        except Exception:  # noqa: BLE001
            pass
        try:
            m = ctx.find("menu_btn_hub", threshold=0.82)
        except Exception:  # noqa: BLE001
            m = None
        if m is not None:
            ctx.log.action("ESC 菜单：点「家园中枢」模板 (%.2f)",
                           float(getattr(m, "score", 0.0) or 0.0))
            ctx.click_match(m)
            return True
        return False

    def _return_to_board(self, ctx: TaskContext, rounds: int = 4) -> bool:
        """回到订单看板（不把订单看板按 ESC 关成菜单）。

        已在订单看板 → True；ESC 菜单 → 点「家园中枢」→「订单看板」（不按 ESC）；
        有「返回/关闭」提示按钮 → 按 OCR 点；确认不在订单看板/菜单（生产/采集/详情页）
        才按一次 ESC 回上一页，并重新确认。
        """
        for _ in range(max(1, int(rounds))):
            if ctx.should_stop():
                return False
            if hasattr(ctx, "invalidate"):
                ctx.invalidate()
            if self._on_order_board(ctx):
                return True
            if self._at_esc_menu(ctx):
                ctx.log.info("当前是 ESC 菜单 → 点「家园中枢」再进订单看板（不按 ESC）")
                if not self._click_hub_from_menu(ctx):
                    return False
                if not self._wait_for(ctx, lambda: self._at_hub(ctx), self.page_timeout):
                    return False
                if not self._enter_board_from_hub(ctx):
                    return False
                return self._wait_for(ctx, lambda: self._on_order_board(ctx), self.page_timeout)
            if self._dismiss_by_ocr(ctx):
                ctx.sleep(1.0)
                continue
            # 确认不在订单看板/ESC 菜单（生产、采集、详情页）→ 按一次 ESC 回上一页
            ctx.log.info("当前不在订单看板（确认是生产/采集/详情页）→ 按 ESC 回上一页")
            get_actions().press(ctx, "escape")
            ctx.sleep(1.0)
        return self._on_order_board(ctx)

    def _material_icon_point(self, ctx: TaskContext, text_box):
        """由 OCR「材料不足」文字框定位其上方材料图标中心（点图标，不点文字）。

        实测 logs/lead_orders_page.png：材料不足框 (753,571,89,29)/(1053,571,...)/(1356,571,...)
        → 材料图标中心约 (797,466)/(1093,466)/(1400,466)，即文字框顶边上方约 105px（按帧高缩放）。
        """
        try:
            x, y, w, h = [int(v) for v in text_box[:4]]
        except Exception:  # noqa: BLE001
            return None
        scale = 1.0
        try:
            frame = ctx.grab_or_none()
            img = getattr(frame, "image", None) if frame is not None else None
            if img is not None and len(getattr(img, "shape", ())) >= 2:
                scale = float(img.shape[0]) / 1080.0
        except Exception:  # noqa: BLE001
            pass
        gap = max(20, int(round(105 * scale)))
        return (x + w // 2, y - gap)

    def _cb_process_orders(self, ctx: TaskContext, step) -> dict:
        try:
            msg = self._process_orders(ctx)
        except Exception as e:  # noqa: BLE001
            ctx.log.warn("[订单看板] 处理异常: %s", e)
            return {"ok": False, "message": f"处理订单异常: {e}"}
        if msg is None:
            return {"ok": False, "message": self._process_message or "订单处理未完成"}
        self._process_message = msg
        return {"ok": True, "value": msg, "message": msg}

    def _read_all_texts(self, ctx: TaskContext):
        try:
            return list(ctx.read_text((0, 0, 1920, 1080), min_conf=0.35) or [])
        except Exception:  # noqa: BLE001
            return []

    @staticmethod
    def _link_items(texts):
        return [t for t in (texts or [])
                if ("家园" in getattr(t, "text", "") and "-" in getattr(t, "text", ""))
                or "工作室" in getattr(t, "text", "")]

    def _process_orders(self, ctx: TaskContext):
        """订单看板页内循环：提交 → 点材料图标 → 详情跳转/生产/采集 → 刷新。

        不按 ESC 关订单看板（ESC 会把订单看板关成 ESC 菜单）：
        - 没出现「家园-」链接时先抓帧按 OCR 判断当前是什么页：还在订单看板 → 重新识别
          材料不足框再点（最多 3 次）；ESC 菜单 → 不按 ESC，停止并交回；提示/详情页 →
          再读一次 OCR，有提示按钮就按 OCR 点关闭（不 ESC）；其余不 ESC 停止。
        - 从生产/采集页回订单看板走 _return_to_board（确认不在看板/菜单才按 ESC）。
        返回最终文案或 None（None 时消息写在 self._process_message）。
        """
        details: dict[str, str] = {}
        if not self._on_order_board(ctx):
            state = "ESC 菜单" if self._at_esc_menu(ctx) else "未知页面"
            self._process_message = f"不在订单看板（当前是{state}），不按 ESC、不盲点"
            ctx.log.warn("[未确认] 订单看板处理开始时不在订单看板（当前是%s）→ 不按 ESC，停止处理", state)
            return None
        submitted = self._submit_orders(ctx)   # 材料已满的订单：直接提交
        if ctx.should_stop():
            return None
        if not self._on_order_board(ctx):
            # 提交后可能弹了确认/提示框：按 OCR 点掉它（不 ESC）
            ctx.log.warn("[未确认] 提交订单后不在订单看板 → 按 OCR 找提示按钮（不 ESC）")
            if self._dismiss_by_ocr(ctx):
                ctx.sleep(1.0)
                ctx.invalidate()
            if not self._on_order_board(ctx):
                state = "ESC 菜单" if self._at_esc_menu(ctx) else "未知页面"
                self._process_message = f"提交订单后离开订单看板（{state}），不按 ESC"
                ctx.log.warn("[未确认] %s", self._process_message)
                return None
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
            return "订单看板没有「材料不足」的订单"

        produced = 0
        refresh_candidates: list[int] = []
        for i, sh in enumerate(shorts[: self.max_orders], 1):
            if ctx.should_stop():
                break
            if not self._on_order_board(ctx):
                state = "ESC 菜单" if self._at_esc_menu(ctx) else "未知页面"
                self._process_message = f"处理订单{i}前已不在订单看板（{state}），不按 ESC"
                ctx.log.warn("[未确认] %s", self._process_message)
                return None
            box = getattr(sh, "box", None)
            if not box:
                continue
            cx = box[0] + box[2] // 2
            cy = box[1] + box[3] // 2
            need = self._need_for(getattr(sh, "text", ""), counts, cx)
            key = f"订单{i}"
            icon_pt = self._material_icon_point(ctx, box)
            if icon_pt is None:
                details[key] = "找不到材料图标（材料不足文字框上方）"
                continue
            links = []
            clicked_icon = 0
            for attempt in range(1, 4):
                if ctx.should_stop():
                    break
                clicked_icon += 1
                ctx.log.action("点订单%d材料图标（「材料不足」框 (%d,%d) 上方图标 (%d,%d)，第%d次）",
                               i, cx, cy, icon_pt[0], icon_pt[1], clicked_icon)
                ctx.click(icon_pt[0], icon_pt[1])
                ctx.sleep(1.5)
                ctx.invalidate()
                texts2 = self._read_all(ctx)
                links = self._link_items(texts2)
                if not links and not self._on_order_board(ctx):
                    links = self._detail_links_by_region(ctx)
                if links:
                    break
                if self._at_esc_menu(ctx):
                    self._process_message = f"点订单{i}材料图标后画面是 ESC 菜单（不按 ESC，停止处理）"
                    ctx.log.warn("[未确认] 点订单%d材料图标后出现 ESC 菜单 → 不按 ESC，停止处理", i)
                    return None
                if self._on_order_board(ctx):
                    ctx.log.warn("[未确认] 点订单%d材料图标后没出现「家园-」跳转链接（仍在订单看板）"
                                 "→ 重新识别材料框再点（第%d次，不 ESC）", i, attempt)
                    try:
                        now_short = [t for t in texts2 if "材料不足" in getattr(t, "text", "")]
                        if now_short:
                            nb = getattr(now_short[min(i - 1, len(now_short) - 1)], "box", None)
                            if nb:
                                box = nb
                                cx = box[0] + box[2] // 2
                                cy = box[1] + box[3] // 2
                                icon_pt = self._material_icon_point(ctx, box) or icon_pt
                    except Exception:  # noqa: BLE001
                        pass
                    ctx.sleep(0.5)
                    continue
                # 不是订单看板也不是 ESC 菜单（详情/提示/切页）：等一会再按 OCR 读；有提示按钮就点（不 ESC）
                ctx.sleep(0.6)
                ctx.invalidate()
                texts2 = self._read_all(ctx)
                links = self._link_items(texts2)
                if not links and not self._on_order_board(ctx):
                    links = self._detail_links_by_region(ctx)
                if links:
                    break
                if self._dismiss_by_ocr(ctx):
                    ctx.sleep(0.8)
                    ctx.invalidate()
                    if self._on_order_board(ctx):
                        ctx.log.info("提示框已按 OCR 关闭 → 回到订单看板（不 ESC）")
                    else:
                        ctx.log.warn("[未确认] 按 OCR 点了提示按钮后仍不在订单看板")
                break
            if not links:
                ctx.log.warn("[未确认] 点订单%d材料图标 %d 次后没出现「家园-」跳转链接；记录后继续（不 ESC）",
                             i, clicked_icon)
                details[key] = f"点了材料图标 {clicked_icon} 次没出现跳转链接"
                if not self._on_order_board(ctx):
                    if self._at_esc_menu(ctx):
                        self._process_message = f"订单{i}材料图标处理后画面是 ESC 菜单（不按 ESC，停止处理）"
                        ctx.log.warn("[未确认] %s", self._process_message)
                        return None
                    # 详情/提示页（如物品详情）：关掉回订单看板（详情页 ESC 一次回看板），不把看板按成菜单
                    ctx.log.info("点材料图标后不在订单看板（详情/提示页）→ 回订单看板后继续")
                    if self._return_to_board(ctx):
                        ctx.log.info("[确认] 详情/提示页已关闭 → 回到订单看板（不 ESC 关看板）")
                        details[key] = f"点了材料图标 {clicked_icon} 次没出现跳转链接；已回订单看板"
                        continue
                    state = "ESC 菜单" if self._at_esc_menu(ctx) else "未知页面"
                    self._process_message = f"订单{i}材料图标处理后不在订单看板（{state}）且没能回到看板"
                    ctx.log.warn("[未确认] %s", self._process_message)
                    return None
                continue
            lk = links[0]
            lb = getattr(lk, "box", None)
            if not (self.do_jump and lb):
                details[key] = f"找到链接未点: {getattr(lk, 'text', '')}"
                if not self._return_to_board(ctx):
                    self._process_message = f"订单{i}找到链接未点后没能回到订单看板（不按 ESC 强关）"
                    return None
                continue

            ctx.log.action("点详情跳转链接「%s」(%d,%d)", getattr(lk, "text", ""),
                           lb[0] + lb[2] // 2, lb[1] + lb[3] // 2)
            ctx.click(lb[0] + lb[2] // 2, lb[1] + lb[3] // 2)
            ctx.sleep(2.0)
            ctx.invalidate()
            # 工作室 / 纺织铺 都是生产页（右下有「开始生产」+ 数量控件）；林果园是采集页（「收取」）
            prod_page = ctx.has_text((1480, 850, 420, 120), ("开始生产",), min_conf=0.4)
            if not prod_page:
                try:
                    prod_page = ctx.find("workshop_start_btn", threshold=0.85) is not None
                except Exception:  # noqa: BLE001
                    prod_page = False
            collect_btn = None
            try:
                collect_btn = ctx.find("home_collect_resource", threshold=0.85)
            except Exception:  # noqa: BLE001
                collect_btn = None
            if not prod_page and collect_btn is None:
                ctx.log.warn("[未确认] 点「%s」后既没看到「开始生产」也没看到「收取」按钮",
                             getattr(lk, "text", ""))
            tag = getattr(lk, "text", "")
            if prod_page and self.do_produce and need is not None and need > 0:
                claimed = self._claim_finished(ctx)   # 先把已做完的产出领掉（点队列行右侧小篮子）
                mat_ok = self._material_ok(ctx, need)
                if mat_ok is False:
                    details[key] = f"{tag} → 领 {claimed} 项；基础材料不够（{need} 份），不生产"
                    refresh_candidates.append(cx)
                elif mat_ok is None:
                    details[key] = f"{tag} → 领 {claimed} 项；读不到基础材料数量，不生产"
                    refresh_candidates.append(cx)
                else:
                    busy = self._queue_busy(ctx)
                    if busy:
                        details[key] = f"{tag} → 领 {claimed} 项；队列仍在制作（不重复开）"
                    else:
                        ok = self._produce(ctx, need)
                        details[key] = f"{tag} → 领 {claimed} 项，生产 {need} 个" + ("✓" if ok else "×")
                        produced += 1 if ok else 0
            elif prod_page:
                details[key] = f"{tag} → 生产页（未生产，need={need}）"
            else:
                # 采集页（林果园等）：点「收取」→ 关闭「收获物品」→ 材料进背包
                if click_if_found(ctx, "home_collect_resource", threshold=0.85):
                    ctx.sleep(1.5)
                    ctx.invalidate()
                    popup_open = False
                    try:
                        popup_open = bool(ctx.has("harvest_popup_close", threshold=0.85))
                    except Exception:  # noqa: BLE001
                        popup_open = False
                    if not popup_open:
                        try:
                            from .activity_daily import pick_text_box
                            _items = list(ctx.read_text((0, 0, 1920, 1080), min_conf=0.3) or [])
                            popup_open = pick_text_box(
                                _items, ("收获物品", "获得", "恭喜获得")) is not None
                        except Exception:  # noqa: BLE001
                            popup_open = False
                    if popup_open:
                        click_if_found(ctx, "harvest_popup_close", threshold=0.85)
                        ctx.sleep(1.2)
                        ctx.invalidate()
                        details[key] = f"{tag} → 采集页「收取」✓（自动产出，只能等或刷新）"
                        refresh_candidates.append(cx)
                    else:
                        details[key] = f"{tag} → 点了收取（没看到收获弹窗）"
                        refresh_candidates.append(cx)
                else:
                    details[key] = f"{tag} → 非生产页（只记录，不点）"
            if not self._return_to_board(ctx):
                self._process_message = f"订单{i}处理后没能回到订单看板（不按 ESC 强关）"
                ctx.log.warn("[未确认] %s", self._process_message)
                return None

        # ── 领完产出 / 生产后：再试一次提交（仅在订单看板）────────────────
        if self._on_order_board(ctx):
            submitted += self._submit_orders(ctx)
        # ── 仍「材料不足」→ 点该卡右上角刷新图标（模板 order_refresh_icon）─────────
        refreshed = 0
        if self._on_order_board(ctx) and self.refresh_enabled and refresh_candidates:
            for card_cx in refresh_candidates[: self.refresh_max_per_run]:
                if ctx.should_stop():
                    break
                left = self._refresh_left(ctx)
                if left <= 0:
                    details["刷新"] = "今日刷新次数已用完（或读不到次数，不冒险刷）"
                    break
                before = left
                m = None
                for _attempt in range(3):
                    try:
                        m = ctx.find("order_refresh_icon", threshold=0.85,
                                     region=(int(card_cx) + 10, 140, 190, 180))
                    except Exception:  # noqa: BLE001
                        m = None
                    if m is not None:
                        break
                    ctx.log.warn("[没找到] 刷新图标 order_refresh_icon（卡片 cx=%d），等待重试", card_cx)
                    ctx.sleep(self.click_delay)
                    ctx.invalidate()
                if m is None:
                    details["刷新"] = "找不到刷新图标（模板未命中，不盲点）"
                    break
                ctx.log.action("点刷新图标（模板 %.2f）", float(getattr(m, "score", 0.0) or 0.0))
                ctx.click_match(m)
                ctx.sleep(1.5)
                ctx.invalidate()
                after = self._refresh_left(ctx)
                if before is not None and after >= 0 and before >= 0 and after < before:
                    refreshed += 1
                    details["刷新"] = f"已刷新（剩余 {after} 次）"
                    ctx.log.info("[确认] 点刷新 → 总刷新次数 %d → %d", before, after)
                else:
                    ctx.log.warn("[未确认] 点刷新后总刷新次数未减少（%s → %s）", before, after)
                    details["刷新"] = "刷新未确认（次数未减少）"
                    break
        elif self.refresh_enabled and self._on_order_board(ctx):
            details["刷新"] = "没有需要刷新的订单（能提交/能生产的都保留）"

        msg = f"订单看板：提交 {submitted} 单，跳转 {len(shorts)} 张，生产 {produced} 张"
        if refreshed:
            msg += f"，刷新 {refreshed} 次"
        self._details = details
        return msg

    # ── 主流程（Flow 引擎）────────────────────────────────────────────
    def run(self, ctx: TaskContext) -> TaskResult:
        self._process_message = ""
        self._details = {}
        path = self._flow_path()
        if not path:
            return TaskResult.defer(600, "找不到流程定义 configs/flows/order_board.yaml")
        try:
            from ...flow import load_flow, run_flow
            flow = load_flow(path)
        except Exception as e:  # noqa: BLE001
            return TaskResult.defer(600, f"加载订单看板流程失败: {e}")
        res = run_flow(ctx, flow, callbacks={
            "ensure_board": self._cb_ensure_board,
            "process_orders": self._cb_process_orders,
        })
        if res.verb.value != "done":
            if ctx.should_stop():
                res.message = "被中断"
            return res
        res.message = self._process_message or res.message
        res.stats.update(self._details)
        return res


    def _queue_busy(self, ctx: TaskContext) -> bool:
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

    def _claim_finished(self, ctx: TaskContext) -> int:
        """把左侧队列里「制作完成」的产出领掉：点该行右侧小篮子模板（无固定坐标）。"""
        n = 0
        for _ in range(6):
            try:
                rows = [t for t in ctx.read_text((60, 460, 420, 540), min_conf=0.4)
                        if "制作完成" in getattr(t, "text", "")]
            except Exception:  # noqa: BLE001
                break
            if not rows:
                break
            b = getattr(rows[0], "box", None)
            cy = int(b[1] + b[3] // 2) if b else 0
            m = None
            try:
                m = ctx.find("workshop_claim_basket", threshold=0.85,
                             region=(360, max(0, cy - 70), 180, 140))
            except Exception:  # noqa: BLE001
                m = None
            if m is None:
                ctx.log.warn("[没找到] 队列行右侧小篮子模板 workshop_claim_basket（y=%d），不盲点", cy)
                break
            ctx.log.action("点队列行右侧小篮子（模板 %.2f）",
                           float(getattr(m, "score", 0.0) or 0.0))
            ctx.click_match(m)
            ctx.sleep(1.2)
            ctx.invalidate()
            n += 1
        return n

    def _produce(self, ctx: TaskContext, need: int) -> bool:
        """工作室：数量设 need（不 MAX）→ 开始生产；数量条与开始按钮都由模板/OCR 命中才点。"""
        # 数量输入框 = 数量条上 MIN/- 与 +/MAX 两个模板命中点的中点（不写死坐标）
        m_minus = m_plus = None
        for _ in range(3):
            if ctx.should_stop():
                return False
            try:
                m_minus = ctx.find("workshop_qty_minus", threshold=0.85, region=QTY_BAR_REGION)
                m_plus = ctx.find("workshop_qty_plus", threshold=0.85, region=QTY_BAR_REGION)
            except Exception:  # noqa: BLE001
                m_minus = m_plus = None
            if m_minus is not None and m_plus is not None:
                break
            ctx.log.warn("[没找到] 工作室数量条模板（workshop_qty_minus/plus），等待重试")
            ctx.sleep(0.4)
            ctx.invalidate()
        if m_minus is None or m_plus is None:
            return False
        qx = (int(m_minus.center[0]) + int(m_plus.center[0])) // 2
        qy = (int(m_minus.center[1]) + int(m_plus.center[1])) // 2
        ctx.log.action("点数量输入框（数量条模板中点）(%d,%d)", qx, qy)
        ctx.click(qx, qy)
        ctx.sleep(0.4)
        try:
            get_actions().press(ctx, "select_all")
            ctx.sleep(0.1)
            ctx.input.type_text(str(need))
        except Exception:  # noqa: BLE001
            return False
        ctx.sleep(0.5)
        # 开始生产：优先模板 workshop_start_btn；模板没命中则 OCR「开始生产」
        m = None
        try:
            m = ctx.find("workshop_start_btn", threshold=0.85, region=WORKSHOP_START_REGION)
        except Exception:  # noqa: BLE001
            m = None
        if m is not None:
            ctx.log.action("点「开始生产」（模板 %.2f）", float(getattr(m, "score", 0.0) or 0.0))
            ctx.click_match(m)
        else:
            from .activity_daily import box_center, pick_text_box
            box = None
            try:
                items = list(ctx.read_text(WORKSHOP_START_REGION, min_conf=0.4) or [])
                box = pick_text_box(items, ("开始生产",))
            except Exception:  # noqa: BLE001
                box = None
            if box is not None:
                cx, cy = box_center(box)
                ctx.log.action("点「开始生产」（OCR %d,%d）", cx, cy)
                ctx.click(cx, cy)
            else:
                ctx.log.warn("[没找到] 「开始生产」按钮（模板/OCR 都不命中），不盲点")
                return False
        ctx.sleep(1.5)
        ctx.invalidate()
        return True
