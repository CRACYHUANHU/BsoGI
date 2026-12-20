"""家园基础流程 —— 声明式 Flow 样板任务。

流程定义在 ``configs/flows/home_base.yaml``，由 :mod:`bso_gi.flow` 引擎执行：
每步「抓新帧 → 轮询识别（模板/OCR）→ 点击 → expect 确认上一步 → 下一步」，
没命中/没确认会等待重试并打 ``[没找到]/[未确认]/[确认]/[流]`` 日志，最终失败返回
``defer`` 并写明步骤 —— 不再靠写死坐标兜底，也不再假 done。

保留在 Python 里的复杂逻辑（用 ``call`` 回调）：
- ``goto_hub``：进入家园中枢的状态机（等加载 / 识别 ESC 菜单「家园中枢」/ 等 home_hub_title）；
  菜单按钮只认模板 ``menu_btn_hub`` 或 OCR「家园中枢」，不点固定坐标。
- ``order_board_and_back``：嵌入 :class:`OrderBoardTask` 子流程并回到家园中枢。

用户指定顺序（YAML）：
    家园中枢 → 两个小篮子收取 → 货品出售 → 订单看板
    → 回中枢 → 耕作小屋 → 一键收取 → 种子管理 → 一键添加 → 关种子仓库
奇波餐桌默认不做。
"""
from __future__ import annotations

import os
import re

from ..base import ParamSpec, Task, TaskContext, TaskResult, Verb
from . import get_actions
from .activity_daily import box_center, pick_text_box

#: ESC 菜单底部「家园中枢」按钮（logs/lead_menu.png 实测文字框约 (515,992,130,27)）
MENU_HUB_TEXT_REGION = (450, 900, 350, 150)
MENU_HUB_TEXTS = ("家园中枢",)
MENU_ENVELOPE_REGION = (200, 75, 420, 80)
MENU_TEXTS = ("任务", "成就", "背包", "家园中枢", "邮件")
HUB_TITLE_REGION = (0, 0, 900, 150)
# 种子仓库 12 个槽（初始全空是「待添加」，已添加后是种子数量 + 最后 1 个「待添加」空槽）
SEED_WAREHOUSE_REGION = (500, 440, 900, 260)
# 耕作小屋 3 个收获箱计数（0/100）：实测 212008 帧 (785,647)/(1381,580)/(1044,464)
HARVEST_COUNT_REGION = (700, 380, 1000, 340)


class HomeBaseTask(Task):
    name = "home_base"
    label = "家园收取"
    description = "声明式流程：家园中枢→两个小篮子→货品出售/订单看板→耕作小屋宝箱→种子管理(优先高星+一键添加)"
    default_interval = 4 * 3600
    default_enabled = True
    hide_in_task_list = False
    param_schema = (
        ParamSpec("load_timeout", "加载超时（秒）", "int", minimum=1),
        ParamSpec("feed_enabled", "喂食奇波（feed_enabled）", "bool"),
        ParamSpec("feed_golden", "金色食物优先（feed_golden）", "bool"),
    )

    def __init__(self, config=None):
        super().__init__(config)
        self.feed_enabled = bool(self.config.get("feed_enabled", False))
        self.page_timeout = float(self.config.get("page_timeout", 25.0))

    # ── 状态机（进入家园中枢）────────────────────────────────────────────
    @staticmethod
    def _at_hub(ctx: TaskContext) -> bool:
        """是否在家园中枢：标题模板 / OCR「家园中枢」/ 中枢篮子模板，任一确认即可。"""
        for name in ("home_hub_title",):
            try:
                if ctx.has(name, threshold=0.82):
                    return True
            except Exception:  # noqa: BLE001
                pass
        try:
            items = list(ctx.read_text(HUB_TITLE_REGION, min_conf=0.3) or [])
            if pick_text_box(items, ("家园中枢", "家园中")) is not None:
                return True
        except Exception:  # noqa: BLE001
            pass
        for name in ("home_hub_basket_buildings", "home_hub_basket_ranch"):
            try:
                if ctx.has(name, threshold=0.82):
                    return True
            except Exception:  # noqa: BLE001
                pass
        return False

    @staticmethod
    def _menu_open(ctx: TaskContext) -> bool:
        """是否在 ESC 菜单：模板 / 信封形状 / OCR 菜单文字，任一确认即可。"""
        for name, thr in (("menu_btn_mail", 0.85), ("menu_btn_hub", 0.82),
                          ("menu_btn_home", 0.85)):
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

    @staticmethod
    def _in_world(ctx: TaskContext) -> bool:
        """是否在大世界：小地图 / 技能栏 / 任务追踪任一 HUD 模板命中。"""
        for name, thr in (("hud_minimap", 0.80), ("hud_skillbar", 0.80),
                          ("hud_quest_tracker", 0.80)):
            try:
                if ctx.has(name, threshold=thr):
                    return True
            except Exception:  # noqa: BLE001
                pass
        return False

    def _wait_hub(self, ctx: TaskContext, timeout=None) -> bool:
        """轮询等家园中枢出现（可配 page_timeout，默认 25s，不靠一次固定 sleep 判页面）。"""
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

    def _click_menu_hub(self, ctx: TaskContext) -> bool:
        """点 ESC 菜单的「家园中枢」：模板 menu_btn_hub → OCR「家园中枢」，都没有就等待重试。"""
        m = None
        try:
            m = ctx.wait("menu_btn_hub", timeout=0.8, threshold=0.82)
        except Exception:  # noqa: BLE001
            m = None
        if m is not None:
            ctx.log.action("[家园] 菜单点「家园中枢」模板 (%.2f)", float(getattr(m, "score", 0.0)))
            ctx.click_match(m)
            return True
        # 模板没命中：用 OCR 在菜单底部区域找「家园中枢」（不点坐标）
        try:
            items = list(ctx.read_text(MENU_HUB_TEXT_REGION, min_conf=0.45) or [])
        except Exception:  # noqa: BLE001
            items = []
        box = pick_text_box(items, MENU_HUB_TEXTS)
        if box is not None:
            cx, cy = box_center(box)
            ctx.log.action("[家园] 菜单点「家园中枢」OCR (%d,%d)", cx, cy)
            ctx.click(cx, cy)
            return True
        ctx.log.warn("[没找到] 菜单「家园中枢」，等待重试")
        return False

    @staticmethod
    def _at_sell_board(ctx: TaskContext) -> bool:
        """是否在货品出售/订单看板页（含订单看板标题、订单上限、总刷新次数、提交材料、行商手记等）。"""
        try:
            items = list(ctx.read_text((0, 0, 1920, 1080), min_conf=0.3) or [])
        except Exception:  # noqa: BLE001
            return False
        joined = " ".join(str(getattr(t, "text", "") or "") for t in items)
        return any(k in joined for k in ("订单看板", "订单上限", "总刷新次数",
                                         "提交材料", "行商手记", "货品出售"))

    def _goto_hub(self, ctx: TaskContext) -> bool:
        """确保进入「家园中枢」：先认画面（中枢/菜单/大世界/其它），再决定点哪里或按 ESC。

        ESC 只在确认过大世界或菜单时才按，整个进入过程最多 2 次（未知状态另有 1 次上限）；
        每按一次都轮询等画面变化，绝不盲按。
        """
        if self._at_hub(ctx):
            ctx.log.info("[家园] 已在家园中枢")
            return True
        esc_count = 0
        menu_clicks = 0
        unknown_esc = 0
        board_esc = 0
        idle_logged = False
        interval = 0.5
        polls = max(1, int(round(self.page_timeout / interval)))
        for loop in range(polls):
            if ctx.should_stop():
                return False
            if hasattr(ctx, "invalidate"):
                ctx.invalidate()
            if self._at_hub(ctx):
                ctx.log.info("[家园] 已进入家园中枢（第 %d 次探测）", loop + 1)
                return True
            if self._menu_open(ctx):
                if menu_clicks >= 3:
                    break
                menu_clicks += 1
                if self._click_menu_hub(ctx):
                    if self._wait_hub(ctx):
                        ctx.log.info("[家园] 进入家园中枢成功")
                        return True
                    ctx.log.warn("[家园] 点了菜单「家园中枢」但没看到中枢标题（第%d次）",
                                 menu_clicks)
                else:
                    ctx.sleep(0.5)
                    ctx.invalidate()
                continue
            if self._in_world(ctx):
                if esc_count >= 2:
                    ctx.log.warn("[家园] 大世界画面按过 2 次 ESC 仍没打开菜单，等待重试")
                    ctx.sleep(interval)
                    continue
                get_actions().press(ctx, "escape")
                esc_count += 1
                ctx.log.action("[家园] 大世界画面 → 按 ESC 打开菜单（第%d次）", esc_count)
                ctx.sleep(1.0)
                ctx.invalidate()
                continue
            # 货品出售/订单看板页：按 ESC 回 ESC 菜单，再点「家园中枢」（最多 2 次，不在看板乱点）
            if self._at_sell_board(ctx):
                if board_esc >= 2:
                    if not idle_logged:
                        ctx.log.warn("[家园] 货品出售/订单看板页按过 2 次 ESC 仍没回到菜单/中枢，等待重试")
                        idle_logged = True
                    ctx.sleep(interval)
                    continue
                board_esc += 1
                get_actions().press(ctx, "escape")
                ctx.log.action("[家园] 当前在货品出售/订单看板页 → 按 ESC 回菜单再进家园中枢（第%d次）",
                               board_esc)
                ctx.sleep(1.0)
                if hasattr(ctx, "invalidate"):
                    ctx.invalidate()
                continue
            # 看不到中枢/菜单/大世界（加载中或未知弹窗）：最多按一次 ESC，之后只等待与重查
            if unknown_esc == 0:
                unknown_esc += 1
                esc_count += 1
                get_actions().press(ctx, "escape")
                ctx.log.action("[家园] 画面不在中枢/菜单/大世界，按一次 ESC 试试（限 1 次）")
                ctx.sleep(1.0)
                ctx.invalidate()
                continue
            if not idle_logged:
                ctx.log.info("[家园] 还看不到大世界/ESC 菜单/家园中枢（可能加载中），等待…")
                idle_logged = True
            ctx.sleep(interval)
        ctx.log.warn("[家园] 没能进入家园中枢（ESC×%d，菜单尝试×%d）；可能还在加载或不在大世界",
                     esc_count, menu_clicks)
        return False

    # ── Flow 回调 ─────────────────────────────────────────────────────────
    def _cb_goto_hub(self, ctx: TaskContext, step) -> bool:
        return self._goto_hub(ctx)

    def _cb_order_board(self, ctx: TaskContext, step):
        from .order_board import OrderBoardTask

        res = OrderBoardTask(self.config).run(ctx)
        ok = getattr(res, "verb", None) is Verb.DONE
        if not ok:
            ctx.log.warn("[家园] 订单看板未完成（记录后继续后面的步骤）：%s",
                         getattr(res, "message", res))
        # 不管订单看板成没成，都回到家园中枢：后面的 耕作小屋/种子 步骤要在这里继续
        if not self._goto_hub(ctx):
            ctx.log.warn("[家园] 订单看板后没能回到家园中枢")
            if not ok:
                return res
            return False
        if not ok:
            ctx.log.info("[家园] 订单看板未完成，已回到家园中枢 → 继续后面的步骤")
            return res
        return res

    # ── 收获箱计数检查（空箱跳过一键收取）──────────────────────────────
    def _cb_collect_check(self, ctx: TaskContext, step) -> dict:
        """一键收取前看收获箱计数（3 个箱子 0/100）：全是 0 → 已收完，跳过收取与弹窗。

        212008 快照：3 个箱子计数都是 0/100，点「一键收取」不会弹「收获物品」→ 不能等弹窗/
        重试/fail。OCR 全部读到的计数都是 0 → 返回 skip（流程跳到 seed_manage → seed_add）；
        有非 0 计数或读不到计数 → 正常走 collect 点击 + 等收获弹窗。
        """
        try:
            items = list(ctx.read_text(HARVEST_COUNT_REGION, min_conf=0.3) or [])
        except Exception:  # noqa: BLE001
            items = []
        counts = []
        for it in items:
            t = str(getattr(it, "text", "") or "").replace(" ", "")
            m = re.search(r"(\d+)/(\d+)", t)
            if m:
                counts.append((int(m.group(1)), int(m.group(2))))
        if counts and all(n == 0 for n, _total in counts):
            txt = "、".join(f"{n}/{total}" for n, total in counts)
            ctx.log.info("[跳过] 收获箱计数全是 0（%s，%d 个箱子）→ 已收完，不点「一键收取」、"
                         "不等收获弹窗，直接去种子管理", txt, len(counts))
            return {"ok": True, "skip": True, "value": "已空",
                    "message": f"收获箱计数全是 0（{txt}）→ 已收完跳过"}
        if counts:
            ctx.log.info("收获箱计数：%s → 正常点「一键收取」等收获弹窗",
                         "、".join(f"{n}/{total}" for n, total in counts))
        else:
            ctx.log.info("读不到收获箱计数 → 正常点「一键收取」等收获弹窗")
        return {"ok": True, "message": "收获箱有产物/未确认空箱 → 正常收取"}

    # ── 种子仓库「一键添加」────────────────────────────────────────────
    @staticmethod
    def _seed_page(ctx: TaskContext) -> bool:
        """是否在种子仓库页：模板 home_seed_add 或 OCR 种子仓库/优先播种高星种子。"""
        try:
            if ctx.has("home_seed_add", threshold=0.95):
                return True
        except Exception:  # noqa: BLE001
            pass
        try:
            items = list(ctx.read_text((0, 0, 1920, 1080), min_conf=0.3) or [])
        except Exception:  # noqa: BLE001
            return False
        txt = " ".join(str(getattr(x, "text", "") or "") for x in items)
        return "种子仓库" in txt or "优先播种高星种子" in txt

    @staticmethod
    def _seed_warehouse_state(ctx: TaskContext):
        """种子仓库槽的 OCR 快照：(待添加/空槽数, 槽内种子数字集合)。

        全空（没播进去）：槽区是一排「待添加/寺添加/…」（≥5 个），没有种子数字；
        已添加：槽内是种子数量（如 609/…），只剩最后 1 个「待添加」空槽。
        """
        try:
            items = list(ctx.read_text(SEED_WAREHOUSE_REGION, min_conf=0.3) or [])
        except Exception:  # noqa: BLE001
            items = []
        empty = 0
        nums = set()
        for it in items:
            t = str(getattr(it, "text", "") or "").replace(" ", "").strip()
            if "添" in t:
                empty += 1
            elif t.isdigit():
                nums.add(t)
        return empty, nums

    def _seed_add_point(self, ctx: TaskContext):
        """「一键添加」点击点：OCR 按钮文字框中心 → 模板 home_seed_add → 黄色圆钮质心细化。

        实机：模板 home_seed_add 中心 (1696,949) 在黄色圆钮内但偏上约 18px（圆钮中心≈(1695,967)）；
        颜色找圆钮质心更居中（18:23 同点点击曾生效，20:34 无效是仓库已填满 → 点击无变化）。
        """
        point = None
        try:
            m = ctx.find("home_seed_add", threshold=0.95)
            if m is not None and getattr(m, "center", None) is not None:
                point = (int(m.center[0]), int(m.center[1]))
        except Exception:  # noqa: BLE001
            point = None
        if point is None:
            try:
                m = ctx.wait("home_seed_add", timeout=0.6, threshold=0.95)
                if m is not None and getattr(m, "center", None) is not None:
                    point = (int(m.center[0]), int(m.center[1]))
            except Exception:  # noqa: BLE001
                point = None
        try:
            items = list(ctx.read_text((1500, 850, 300, 220), min_conf=0.3) or [])
            box = pick_text_box(items, ("一键添加", "一键添", "键添加", "添"),
                                exclude=("待添加", "种子仓库"))
            if box is not None:
                point = box_center(box)
        except Exception:  # noqa: BLE001
            pass
        if point is None:
            return None
        try:
            import cv2 as _cv2
            frame = None
            try:
                frame = ctx.frame(force=True)
            except Exception:  # noqa: BLE001
                frame = None
            if frame is None:
                frame = ctx.grab_or_none()
            img = getattr(frame, "image", None) if frame is not None else None
            if img is not None and len(getattr(img, "shape", ())) >= 2:
                h, w = int(img.shape[0]), int(img.shape[1])
                sc = h / 1080.0
                cx, cy = point
                x0 = max(0, int(cx - 110 * sc))
                y0 = max(0, int(cy - 110 * sc))
                x1 = min(w, int(cx + 110 * sc))
                y1 = min(h, int(cy + 110 * sc))
                roi = img[y0:y1, x0:x1, :3]
                if roi.size:
                    hsv = _cv2.cvtColor(roi, _cv2.COLOR_BGR2HSV)
                    mask = ((hsv[:, :, 0] >= 15) & (hsv[:, :, 0] <= 40)
                            & (hsv[:, :, 1] >= 90) & (hsv[:, :, 2] >= 170)).astype("uint8")
                    n, _lab, stats, cent = _cv2.connectedComponentsWithStats(mask, 8)
                    best = None
                    for i in range(1, n):
                        area = int(stats[i][4])
                        if area < 1500:
                            continue
                        if best is None or area > best[0]:
                            best = (area, float(cent[i][0]), float(cent[i][1]))
                    if best is not None:
                        point = (int(round(x0 + best[1])), int(round(y0 + best[2])))
        except Exception:  # noqa: BLE001
            pass
        return point

    def _cb_seed_add(self, ctx: TaskContext, step) -> dict:
        """种子仓库「一键添加」：点按钮 → 抓新帧按 OCR 确认待添加槽/种子数字变化。

        - 点前记录槽状态（待添加/空槽数、槽内种子数字）；
        - 点后 1.2s 抓新帧：空槽减少 / 种子数字变多 → 成功；点前就已有种子（仓库已填满、
          一键添加本身不再改变画面）→ 按已添加确认通过；
        - 都没变化 → 重新识别按钮再点（最多 2 次）；仍空着 → 返回失败（流程 defer）。
        """
        if not self._seed_page(ctx):
            return {"ok": False, "message": "不在种子仓库页（看不到 种子仓库/优先播种高星种子/一键添加）"}
        empty0, nums0 = self._seed_warehouse_state(ctx)
        ctx.log.info("[家园] 种子仓库：待添加/空槽 %d 个，槽内种子数字 %s", empty0, sorted(nums0) or "无")
        clicks = 0
        for attempt in range(1, 3):
            if ctx.should_stop():
                return {"ok": False, "message": "被中断"}
            pt = self._seed_add_point(ctx)
            if pt is None:
                ctx.log.warn("[没找到] 「一键添加」按钮（模板 home_seed_add / OCR 都没命中），等待重试")
                ctx.sleep(0.6)
                if hasattr(ctx, "invalidate"):
                    ctx.invalidate()
                continue
            clicks += 1
            ctx.log.action("[家园] 点「一键添加」(%d,%d)（第%d/2次）", pt[0], pt[1], clicks)
            ctx.click(pt[0], pt[1])
            ctx.sleep(1.2)
            if hasattr(ctx, "invalidate"):
                ctx.invalidate()
            empty1, nums1 = self._seed_warehouse_state(ctx)
            ctx.log.info("[复核] 第%d次点「一键添加」后：待添加/空槽 %d 个（点前 %d），槽内种子数字 %s",
                         clicks, empty1, empty0, sorted(nums1) or "无")
            if empty1 < empty0 or len(nums1) > len(nums0) or (nums1 - nums0):
                ctx.log.info("[确认] 点「一键添加」→ 待添加槽已填入种子（空槽 %d→%d，种子数字 %s）",
                             empty0, empty1, sorted(nums1) or "无")
                return {"ok": True, "value": "✓", "message": "种子仓库一键添加成功（待添加槽已填）"}
            if empty1 <= 2 or nums1:
                ctx.log.info("[确认] 点「一键添加」后画面没变，但种子仓库已有种子（空槽 %d、种子数字 %s）"
                             "→ 已添加过，按完成", empty1, sorted(nums1) or "无")
                return {"ok": True, "value": "✓", "message": "种子仓库已有种子（一键添加无变化，按已添加确认）"}
            ctx.log.warn("[未确认] 点「一键添加」后待添加槽没变化（仍 %d 个空槽）%s",
                         empty1, "→ 重新识别按钮再点" if attempt < 2 else "")
        return {"ok": False, "value": "×",
                "message": f"「一键添加」点了 {clicks} 次后种子仓库待添加槽仍空着（没播进去）"}

    @staticmethod
    def _flow_path() -> str:
        try:
            from ...config import CONFIG_DIR
            from ...paths import BUNDLE_DIR
        except Exception:  # noqa: BLE001
            return ""
        for p in (os.path.join(CONFIG_DIR, "flows", "home_base.yaml"),
                  os.path.join(BUNDLE_DIR, "configs", "flows", "home_base.yaml")):
            if os.path.exists(p):
                return p
        return ""

    # ── 主流程（交给 Flow 引擎）──────────────────────────────────────────
    def run(self, ctx: TaskContext) -> TaskResult:
        path = self._flow_path()
        if not path:
            return TaskResult.defer(600, "找不到流程定义 configs/flows/home_base.yaml")
        try:
            from ...flow import load_flow, run_flow
            flow = load_flow(path)
        except Exception as e:  # noqa: BLE001
            return TaskResult.defer(600, f"加载家园流程失败: {e}")
        return run_flow(
            ctx, flow,
            callbacks={"goto_hub": self._cb_goto_hub,
                       "order_board_and_back": self._cb_order_board,
                       "collect_check": self._cb_collect_check,
                       "seed_add": self._cb_seed_add},
        )
