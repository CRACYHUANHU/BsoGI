"""每日活跃 / 周常活跃 领取任务（F5）。

依据用户示范录屏（``logs/rec/v3/f_*.png``，客户区 1918x1056）与
``docs/research/ACTIVITY.md``。

流程：
1. 不在 F5 活跃页 → 按动作 ``activity``（F5）；没出来再 ESC 关掉当前面板后重试；
2. 「日常活跃」tab：列表滚到顶 → 反复找右侧「领取」按钮（模板 ``activity_claim``，
   最多 ``max_claims`` 个）逐个点击 → 关「获得」弹窗（OCR 找「获得 / 点击下方空白处关闭」，
   点下方空白）→ 当前屏没有「领取」时向下滚一屏继续，直到到底（``max_scroll_pages``）或达到上限；
3. 点顶部「周常活跃」tab（OCR 优先，坐标兜底）→ 同样领取；
4. 点右上角 X（模板 ``activity_close``；ESC 兜底）关闭活跃页。

红线：只点「领取」按钮、奖励弹窗空白处、tab 与关闭 X；
**绝不点「前往 >」「进行中」或任何其它按钮**。
"""
from __future__ import annotations

import os
import time
from typing import Any, Iterable, Optional

from ..base import ParamSpec, Task, TaskContext, TaskResult
from . import get_actions

# ── 1920x1080 客户区坐标（录屏帧 1918x1056 按 1920/1918、1080/1056 换算）────────
#: 顶部两个 tab 的区域（日常活跃 / 周常活跃）
TAB_REGION = (690, 8, 570, 76)
#: 奖励行右侧按钮列（领取 / 前往> / 进行中 都在这一列；只用模板找「领取」）
CLAIM_REGION = (1540, 120, 360, 820)
#: 奖励弹窗中心区域（OCR 找「获得」）
REWARD_REGION = (420, 160, 1100, 520)
REWARD_TEXTS = ("获得", "点击下方空白处关闭", "恭喜获得")
#: 列表区滚动点 & 每页滚动格数（clicks < 0 = 向下滚；只是滚轮落点，不是点击目标）
SCROLL_POINT = (1300, 620)
SCROLL_CLICKS = 3
#: 底部活跃度里程碑盒子（20/40/60/80/100）：数字 OCR 区域 / 数字→盒子 y 偏移。
#: 只认 OCR 命中的数字（数字中心正上方 offset_y 即盒子）；OCR 没读到的档位**不盲点**。
MILESTONE_NUMBERS = ("20", "40", "60", "80", "100")
MILESTONE_REGION = (650, 975, 1220, 105)
# 宝箱图标所在横带（颜色探针只扫这里，排除底部角落的时钟/星形 UI 误报）
MILESTONE_ICON_REGION = (650, 950, 1220, 72)
# 可领取高亮判据：红色提醒角标像素 / 星芒+白圈强亮高饱和像素（已领取/未达成盒两者都接近 0）
MILESTONE_LIT_HALF = 34
MILESTONE_LIT_MIN_RED = 10
MILESTONE_LIT_MIN_GLOW = 100
MILESTONE_OFFSET_Y = 36
#: 盒子亮起（可领）判定：ROI 内高饱和像素占比（录屏实测亮起的 20 号盒 302–480 像素；灰盒 0）
MILESTONE_LIT_MIN_RATIO = 0.02
#: 左下角「日活跃度 x/100」显示区（点完盒子后记日志用）
ACTIVITY_VALUE_REGION = (300, 920, 560, 120)
#: 同一「领取」按钮位置判定容差（重试/去重）
CLAIM_SAME_TOL = 30
#: 已领取状态：按钮列 OCR 区域（灰底 + 绿色✓ +「已领取」字样）
CLAIM_TEXT_REGION = CLAIM_REGION
CLAIMED_TEXTS = ("已领取",)
#: 已领取文字与候选「领取」按钮同一行的 y 容差
CLAIMED_ROW_TOL = 45
#: 新模板默认缩放序列（录屏 1918x1056 ↔ 游戏 1920x1080）
DEFAULT_SCALES = (0.95, 0.98, 1.0, 1.02, 1.05)
DEFAULT_THRESHOLD = 0.86
#: 每个模板的匹配阈值（与 templates/anchors.yaml 保持一致；settlement_claim 特意高一点，
#: 避免把「不领取结算」当成「领取结算」）
TEMPLATE_THRESHOLDS = {
    "activity_claim": 0.86,
    "activity_page": 0.88,
    "activity_close": 0.88,
    "activity_weekly_tab": 0.85,
    "menu_btn_commission": 0.85,
    "commission_page": 0.86,
    "commission_crisis": 0.82,
    "commission_crisis_title": 0.88,
    "commission_single": 0.88,
    "commission_go": 0.85,
    "commission_return": 0.85,
    "settlement_decline": 0.94,
    "battle_stats_btn": 0.88,
    "battle_auto_off": 0.82,
    "pvp_center_card": 0.88,
    "pvp_pause": 0.85,
    "pvp_abandon_btn": 0.90,
    "pvp_start_match": 0.86,
    "pvp_practice": 0.88,
}


# ── 纯函数（测试直接调）────────────────────────────────────────────────────
def pick_text_box(items: Iterable[Any], keywords: Iterable[str], *,
                  exclude: Iterable[str] = (), min_conf: float = 0.0
                  ) -> Optional[tuple[int, int, int, int]]:
    """从 OCR 结果里挑第一个命中关键字的框。

    ``keywords`` 任一子串命中即可（OCR 会把长文本拆开）；``exclude`` 任一子串命中则跳过
    （例如「不领取结算」要排除掉，不能当成「领取结算」）。返回 ``(x, y, w, h)`` 或 None。
    """
    kws = tuple(str(k) for k in keywords if str(k))
    exs = tuple(str(e) for e in exclude if str(e))
    for item in items or []:
        text = str(getattr(item, "text", "") or "")
        if not text:
            continue
        try:
            conf = float(getattr(item, "confidence", 1.0) or 0.0)
        except (TypeError, ValueError):
            conf = 1.0
        if conf < float(min_conf):
            continue
        if any(ex in text for ex in exs):
            continue
        if not any(k in text for k in kws):
            continue
        box = getattr(item, "box", None)
        if box is not None and len(box) >= 4:
            return (int(box[0]), int(box[1]), int(box[2]), int(box[3]))
        x, y = getattr(item, "x", None), getattr(item, "y", None)
        w, h = getattr(item, "w", None), getattr(item, "h", None)
        if None not in (x, y, w, h):
            return (int(x), int(y), int(w), int(h))
    return None


def box_center(box: tuple[int, int, int, int]) -> tuple[int, int]:
    x, y, w, h = box
    return int(x + w // 2), int(y + h // 2)


def same_point(cx: int, cy: int, points: Iterable[tuple[int, int]],
               tol: int = CLAIM_SAME_TOL) -> bool:
    """坐标 (cx,cy) 是否落在 points 中任一点附近（容差 tol）。"""
    for px, py in points or []:
        if abs(int(cx) - int(px)) <= tol and abs(int(cy) - int(py)) <= tol:
            return True
    return False


def claimed_row_ys(items: Iterable[Any]) -> list[int]:
    """从右侧按钮列的 OCR 结果里找「已领取」文字，返回它们的中心 y 列表。"""
    ys: list[int] = []
    for item in items or []:
        text = str(getattr(item, "text", "") or "")
        if not any(k in text for k in CLAIMED_TEXTS):
            continue
        box = getattr(item, "box", None)
        if box is not None and len(box) >= 4:
            ys.append(int(box[1]) + int(box[3]) // 2)
        else:
            try:
                ys.append(int(getattr(item, "y", 0)) + int(getattr(item, "h", 0)) // 2)
            except (TypeError, ValueError):
                pass
    return ys


def near_claimed_y(cy: int, ys: Iterable[int], tol: int = CLAIMED_ROW_TOL) -> bool:
    """候选按钮中心 y 是否与某个「已领取」行在同一行（容差 tol）。"""
    return any(abs(int(cy) - int(y)) <= int(tol) for y in ys or [])


def milestone_click_points(items: Iterable[Any], *,
                           offset_y: int = MILESTONE_OFFSET_Y) -> list[tuple[str, int, int, str]]:
    """底部 20/40/60/80/100 盒子的点击点。

    只用 OCR 数字的框中心往上减 ``offset_y``（数字在盒子正下方）；OCR 没读到的档位
    **不返回、不盲点**（等待/重试或跳过）。返回 ``[(数字, x, y, "ocr")]``，顺序 20→100。
    """
    by_num: dict[str, tuple[int, int]] = {}
    for item in items or []:
        text = str(getattr(item, "text", "") or "").strip()
        if text not in MILESTONE_NUMBERS or text in by_num:
            continue
        box = getattr(item, "box", None)
        if box is not None and len(box) >= 4:
            by_num[text] = box_center((int(box[0]), int(box[1]), int(box[2]), int(box[3])))
    out: list[tuple[str, int, int, str]] = []
    for num in MILESTONE_NUMBERS:
        if num in by_num:
            nx, ny = by_num[num]
            out.append((num, int(nx), max(0, int(ny) - int(offset_y)), "ocr"))
    return out


def milestone_box_lit(image: Any, cx: int, cy: int) -> bool:
    """盒子图标是否「可领取」高亮态（星芒/白圈 + 红色提醒角标）。

    已领取/未达成是暗淡的同色系盒子（周常橙金、日常蓝灰），饱和像素仍有 0.16~0.39，
    只看高饱和会把已领取盒误判成亮盒（13:49 weeklyfail_134944、dailyfail_023011）。
    用实拍帧校准：
      可领取：红色提醒角标（R>150,G<120,B<120,R-G>55）≥10 或 强亮高饱和像素
              （max>228 且 max-min>70）≥100；b_act_after1 的 20 号盒 red=94/glow=373、
              activity_weekly_claimed 的 100 号盒 red=78/glow=1073；
      已领取/未达成：red=0，glow≤7（134944/weekly80/daily100/dailyfail 全盒）。
    无图/图太小返回 False。
    """
    if image is None:
        return False
    try:
        import numpy as np

        h, w = image.shape[:2]
    except Exception:  # noqa: BLE001
        return False
    if w < 200 or h < 200:
        return False
    half = MILESTONE_LIT_HALF
    x0 = int(round((cx - half) * w / 1920.0))
    x1 = int(round((cx + half) * w / 1920.0))
    y0 = int(round((cy - half) * h / 1080.0))
    y1 = int(round((cy + half) * h / 1080.0))
    x0, y0 = max(0, x0), max(0, y0)
    x1, y1 = min(w, max(x0 + 1, x1)), min(h, max(y0 + 1, y1))
    try:
        roi = np.asarray(image[y0:y1, x0:x1]).astype(int)
        if roi.ndim != 3 or roi.shape[2] < 3:
            return False
        b, g, r = roi[:, :, 0], roi[:, :, 1], roi[:, :, 2]
        mx = roi[:, :, :3].max(axis=2)
        diff = mx - roi[:, :, :3].min(axis=2)
        red = int(((r > 150) & (g < 120) & (b < 120) & ((r - g) > 55)).sum())
        glow = int(((mx > 228) & (diff > 70)).sum())
        return red >= MILESTONE_LIT_MIN_RED or glow >= MILESTONE_LIT_MIN_GLOW
    except Exception:  # noqa: BLE001
        return False

def milestone_color_points(image: Any) -> list[tuple[str, int, int, str]]:
    """颜色识别亮起的活跃度盒子（多结果）：ROI 内高饱和亮色连通域 → 1920 坐标中心。

    OCR 数字读不到或漏读时用它兜底/补全；灰盒（已领/未达成）不是高饱和亮色，不会返回。
    """
    if image is None:
        return []
    try:
        h, w = image.shape[:2]
    except Exception:  # noqa: BLE001
        return []
    if w < 100 or h < 100:
        return []
    try:
        from ...vision.color import find_color
        from ...capture.frame import Frame
    except Exception:  # noqa: BLE001
        return []
    sx, sy = w / 1920.0, h / 1080.0
    rx, ry, rw, rh = MILESTONE_ICON_REGION
    region = (max(0, int(rx * sx)), max(0, int(ry * sy)),
              max(1, int(rw * sx)), max(1, int(rh * sy)))
    min_area = max(4, int(24 * sx * sy))
    # 用与 milestone_box_lit 相同的「高饱和/高亮」判据（bright），v2/f_0 实测
    # 0.02 占比的两个亮块中心约 (1028,1030)/(1242,1017)，对应 OCR 40/60 盒位置附近；
    # 灰盒/白底不返回。hsv 模式对这类暖色图标容易漏检，故以 bright 为主。
    matches = find_color(Frame(image=image), {
        "region": region, "name": "milestone_lit",
        "rgb_mode": "bright",
        "min_ratio": 0.0002, "min_area": min_area, "max_results": 10,
    })
    # 去掉坏噪点：横线/碎块（高度 < 8）与底部角落 UI（x 不在宝箱列 700~1720 内）
    matches = [m for m in matches
               if (m.h / sy) >= 8 and (m.w / sx) >= 12
               and 700 <= (m.center[0] / sx) <= 1720]
    out: list[tuple[str, int, int, str]] = []
    for i, m in enumerate(matches, 1):
        cx = int(round(m.center[0] / sx))
        cy = int(round(m.center[1] / sy))
        if not milestone_box_lit(image, cx, cy):
            continue
        out.append((f"色{i}", cx, cy, f"color {m.score:.3f}"))
    return out


def claim_button_claimed_color(image: Any, cx: int, cy: int) -> bool:
    """领取按钮颜色判定「已领取」：灰底（低饱和）+ 绿勾（绿色像素占比）双信号。

    与 OCR「已领取」互相独立，任一命中都跳过不点。无图/图太小返回 False。
    """
    if image is None:
        return False
    try:
        h, w = image.shape[:2]
    except Exception:  # noqa: BLE001
        return False
    if w < 100 or h < 100:
        return False
    sx, sy = w / 1920.0, h / 1080.0
    x0, x1 = int((cx - 72) * sx), int((cx + 72) * sx)
    y0, y1 = int((cy - 26) * sy), int((cy + 26) * sy)
    x0, y0 = max(0, x0), max(0, y0)
    x1, y1 = min(w, max(x0 + 1, x1)), min(h, max(y0 + 1, y1))
    try:
        import numpy as np
        roi = np.asarray(image[y0:y1, x0:x1]).astype(int)
        if roi.ndim != 3 or roi.shape[2] < 3:
            return False
        b, g, r = roi[:, :, 0], roi[:, :, 1], roi[:, :, 2]
        total = max(1, roi.shape[0] * roi.shape[1])
        green = int(((g > r + 20) & (g > b + 10) & (g > 90)).sum()) / total
        mx = roi.max(axis=2)
        mn = roi.min(axis=2)
        gray = int((((mx - mn) < 25) & (mx > 70) & (mx < 225)).sum()) / total
        return green >= 0.008 or gray >= 0.55
    except Exception:  # noqa: BLE001
        return False


def pick_claim_match(matches: Iterable[Any]) -> Optional[Any]:
    """多个「领取」匹配里挑一个：分数最高优先，同分取最上面（y 最小）。"""
    best = None
    best_key = None
    for m in matches or []:
        try:
            score = float(getattr(m, "score", 0.0) or 0.0)
            c = getattr(m, "center", (0, 0))
            cy = int(c[1])
        except Exception:  # noqa: BLE001
            continue
        key = (score, -cy)
        if best_key is None or key > best_key:
            best, best_key = m, key
    return best


class ActivityDailyTask(Task):
    hide_in_task_list = True  # 已并入 home_base / commission_activity 一条线，不在独立任务列表里单独显示
    name = "activity_daily"
    label = "每日活跃"
    description = "F5 活跃页：日常活跃 / 周常活跃 逐项领取（不点前往/进行中）"
    default_interval = 6 * 3600
    default_enabled = True
    param_schema = (
        ParamSpec("max_claims", "每页最多领取项数", "int", minimum=1),
        ParamSpec("scroll", "列表滚动领取", "bool"),
        ParamSpec("claim_retries", "领取重试次数", "int", minimum=0, maximum=5),
    )

    def __init__(self, config=None):
        super().__init__(config)
        self.threshold = float(self.config.get("threshold", DEFAULT_THRESHOLD))
        self.thresholds = dict(TEMPLATE_THRESHOLDS)
        self.thresholds.update(self.config.get("thresholds", {}) or {})
        self.scales = tuple(self.config.get("scales", DEFAULT_SCALES))
        self.max_claims_per_tab = int(self.config.get("max_claims", 12))
        self.max_scroll_pages = int(self.config.get("max_scroll_pages", 4))
        self.scroll_enabled = bool(self.config.get("scroll", True))
        self.click_delay = float(self.config.get("click_delay", 0.8))
        self.popup_wait = float(self.config.get("popup_wait", 0.6))
        self.open_timeout = float(self.config.get("open_timeout", 30.0))
        self.poll_interval = float(self.config.get("poll_interval", 0.4))
        # 领取确认：点完重新截图看按钮/盒子状态；没变就重试，仍不行就跳过并记日志
        self.claim_retries = max(0, int(self.config.get("claim_retries", 2)))
        self.confirm_wait = float(self.config.get("confirm_wait", 0.5))
        self._last_claim: dict = {}
        self._last_milestone: dict = {}

    # ── 识别小工具 ────────────────────────────────────────────────────
    def _find_all(self, ctx: TaskContext, name: str, region=None) -> list:
        """找一个模板的所有匹配（优先 ctx.find_all（测试可注入），否则用 vision.match.find_all）。"""
        thr = float(self.thresholds.get(name, self.threshold))
        find_all_fn = getattr(ctx, "find_all", None)
        if callable(find_all_fn):
            try:
                return list(find_all_fn(name, threshold=thr, region=region,
                                        scales=self.scales, limit=16) or [])
            except FileNotFoundError:
                return []
            except TypeError:
                try:
                    return list(find_all_fn(name, threshold=thr) or [])
                except Exception:  # noqa: BLE001
                    return []
            except Exception:  # noqa: BLE001
                return []
        try:
            from ...vision.match import find_all

            spec = ctx.template(name, scales=self.scales, threshold=thr,
                                region=region)
            try:
                spec.image()
            except FileNotFoundError:
                return []
            frame = ctx.grab_or_none()
            if frame is None:
                return []
            return list(find_all(frame, spec, limit=16) or [])
        except FileNotFoundError:
            return []
        except Exception:  # noqa: BLE001
            return []

    def _read_text(self, ctx: TaskContext, region) -> list:
        try:
            return list(ctx.read_text(region, min_conf=0.4) or [])
        except Exception:  # noqa: BLE001
            return []

    def _is_activity_page(self, ctx: TaskContext) -> bool:
        """是否在 F5 活跃页（日常活跃 tab 模板 / 顶部 OCR 文字任一命中）。"""
        if self._find_all(ctx, "activity_page", region=TAB_REGION):
            return True
        try:
            hit = ctx.has_text(TAB_REGION, ("日常活跃", "周常活跃"), min_conf=0.4)
            if hit:
                return True
        except Exception:  # noqa: BLE001
            pass
        try:
            items = ctx.read_text(TAB_REGION, min_conf=0.4) or []
            if pick_text_box(items, ("日常活跃", "周常活跃")) is not None:
                return True
        except Exception:  # noqa: BLE001
            pass
        return False

    # ── 页面操作 ──────────────────────────────────────────────────────
    def _open_activity(self, ctx: TaskContext) -> bool:
        """打不开就 F5；再不行 ESC 关掉挡着的面板后再 F5。"""
        if self._is_activity_page(ctx):
            return True
        actions = get_actions()
        for attempt in range(2):
            if ctx.should_stop():
                return False
            ctx.log.action("按 F5 打开活跃页")
            actions.press(ctx, "activity")
            ctx.sleep(1.2)
            deadline = time.time() + max(0.1, self.open_timeout)
            while time.time() < deadline:
                if self._is_activity_page(ctx):
                    return True
                if ctx.should_stop():
                    return False
                ctx.sleep(self.poll_interval)
            if attempt == 0:
                ctx.log.info("F5 没打开活跃页，按 ESC 关掉可能挡着的面板后重试")
                actions.press(ctx, "escape")
                ctx.sleep(0.6)
        return self._is_activity_page(ctx)

    def _dismiss_reward_popup(self, ctx: TaskContext, max_rounds: int = 3) -> int:
        """关「获得」奖励弹窗：OCR 命中提示文字后点文字框中心（绝不点固定坐标）。

        每次点击后重新 OCR 确认弹窗文字消失；仍看到就重试，最多 max_rounds 次。
        """
        closed = 0
        for _ in range(max(1, int(max_rounds))):
            items = self._read_text(ctx, REWARD_REGION)
            # 优先点「点击下方空白处关闭」提示文字；没有再看「获得 / 恭喜获得」
            box = pick_text_box(items, ("点击下方空白处关闭",))
            text = "点击下方空白处关闭"
            if box is None:
                box = pick_text_box(items, REWARD_TEXTS)
                text = next((str(getattr(x, "text", "") or "") for x in items
                             if str(getattr(x, "text", "") or "") in REWARD_TEXTS), "获得")
            if box is None:
                break
            cx, cy = box_center(box)
            ctx.log.action("发现奖励弹窗（%s），点提示文字 (%d,%d) 关闭", text, cx, cy)
            ctx.click(cx, cy)
            ctx.sleep(self.popup_wait)
            ctx.invalidate()
            closed += 1
        if closed > 0:
            still = pick_text_box(self._read_text(ctx, REWARD_REGION), REWARD_TEXTS)
            if still is not None:
                ctx.log.warn("[未确认] 奖励弹窗点了 %d 次仍在；OCR 仍看到提示文字", closed)
        return closed

    def _scroll_list(self, ctx: TaskContext, *, up: bool, pages: int = 1) -> bool:
        """在列表区滚轮滚动（up=True 向上滚到顶，False 向下）。没有 scroll 能力返回 False。"""
        scroll = getattr(getattr(ctx, "input", None), "scroll", None)
        if not callable(scroll):
            return False
        clicks = SCROLL_CLICKS if up else -SCROLL_CLICKS
        try:
            for _ in range(max(1, int(pages))):
                scroll(clicks, SCROLL_POINT[0], SCROLL_POINT[1])
                ctx.sleep(0.15)
            return True
        except Exception as e:  # noqa: BLE001
            ctx.log.debug("滚动失败（忽略）: %s", e)
            return False

    def _grab_image(self, ctx: TaskContext):
        """重新截一张图（返回 ndarray 或 None）。"""
        try:
            frame = ctx.grab_or_none()
        except Exception:  # noqa: BLE001
            frame = None
        if frame is None:
            return None
        return getattr(frame, "image", None)

    def _claimed_ys(self, ctx: TaskContext) -> list[int]:
        """右侧按钮列里 OCR 到的「已领取」行 y 坐标（灰底 + 绿色✓ + 已领取）。"""
        return claimed_row_ys(self._read_text(ctx, CLAIM_TEXT_REGION))

    def _confirm_claim_gone(self, ctx: TaskContext, label: str, x: int, y: int) -> bool:
        """点完「领取」后重新截图确认：出现「已领取」或按钮消失/变灰；没变化重试/跳过记日志。"""
        for attempt in range(self.claim_retries + 1):
            ctx.sleep(self.confirm_wait)
            if near_claimed_y(y, self._claimed_ys(ctx)):
                return True
            img = self._grab_image(ctx)
            if img is not None and claim_button_claimed_color(img, x, y):
                ctx.log.info("活跃[%s] 领取后颜色判定已领取（灰底/绿勾），确认 (%d,%d)",
                             label, x, y)
                return True
            matches = self._find_all(ctx, "activity_claim", region=CLAIM_REGION)
            still = any(
                abs(int(getattr(m, "center", (0, 0))[0]) - int(x)) <= CLAIM_SAME_TOL
                and abs(int(getattr(m, "center", (0, 0))[1]) - int(y)) <= CLAIM_SAME_TOL
                for m in matches
            )
            if not still:
                return True
            if attempt >= self.claim_retries:
                ctx.log.warn("活跃[%s] 领取按钮重试 %d 次后仍在 (%d,%d)，跳过并记日志",
                             label, self.claim_retries, x, y)
                return False
            # 重新识别按钮位置再点（截图点击：新帧 → 重新找目标 → 点）
            hit = None
            for m in matches:
                mx = int(getattr(m, "center", (0, 0))[0])
                my = int(getattr(m, "center", (0, 0))[1])
                if abs(mx - int(x)) <= CLAIM_SAME_TOL and abs(my - int(y)) <= CLAIM_SAME_TOL:
                    if hit is None or abs(mx - x) + abs(my - y) < abs(hit[0] - x) + abs(hit[1] - y):
                        hit = (mx, my)
            rx, ry = hit if hit is not None else (int(x), int(y))
            ctx.log.warn("活跃[%s] 领取后按钮仍在 (%d,%d) → 重新识别再点 (%d,%d)，重试第 %d 次",
                         label, x, y, rx, ry, attempt + 1)
            ctx.click(rx, ry)
            ctx.sleep(self.click_delay)
            self._dismiss_reward_popup(ctx)
        return False

    def _claim_tab(self, ctx: TaskContext, label: str) -> int:
        """领取当前 tab 的全部「领取」按钮（只点 activity_claim；不碰前往/进行中）。

        每点一个都重新截图确认按钮消失/变灰；次数 = 确认成功数（重试/跳过不计数）。
        """
        claimed = 0
        skipped = 0
        tried: list[tuple[int, int]] = []
        if self.scroll_enabled:
            self._scroll_list(ctx, up=True, pages=self.max_scroll_pages + 1)
        already_ys = self._claimed_ys(ctx)
        if already_ys:
            ctx.log.info("活跃[%s] 识别到 %d 个「已领取」行（灰底+✓），跳过不点",
                         label, len(already_ys))
        pages = 0
        while (claimed + skipped) < self.max_claims_per_tab and not ctx.should_stop():
            while (claimed + skipped) < self.max_claims_per_tab:
                if ctx.should_stop():
                    break
                claimed_ys = self._claimed_ys(ctx)
                matches = self._find_all(ctx, "activity_claim", region=CLAIM_REGION)
                # 已领取（灰底 + 绿色✓ +「已领取」）的行一律跳过，绝不重复点
                claim_img = self._grab_image(ctx)
                fresh = []
                for m in matches:
                    mx, my = int(getattr(m, "center", (0, 0))[0]), int(getattr(m, "center", (0, 0))[1])
                    if near_claimed_y(my, claimed_ys):
                        continue
                    if claim_img is not None and claim_button_claimed_color(claim_img, mx, my):
                        ctx.log.info("活跃[%s] 领取按钮 (%d,%d) 颜色判定已领取（灰底/绿勾），跳过",
                                     label, mx, my)
                        continue
                    if same_point(mx, my, tried):
                        continue
                    fresh.append(m)
                matches = fresh
                m = pick_claim_match(matches)
                if m is None:
                    break
                cx, cy = int(m.center[0]), int(m.center[1])
                ctx.log.action("活跃[%s] 点领取 (score=%.2f)", label,
                               float(getattr(m, "score", 0.0) or 0.0))
                ctx.click_match(m)
                ctx.sleep(self.click_delay)
                self._dismiss_reward_popup(ctx)
                if self._confirm_claim_gone(ctx, label, cx, cy):
                    claimed += 1
                else:
                    skipped += 1
                tried.append((cx, cy))
                ctx.sleep(0.2)
            if (claimed + skipped) >= self.max_claims_per_tab or not self.scroll_enabled:
                break
            if pages >= self.max_scroll_pages:
                break
            self._scroll_list(ctx, up=False, pages=1)
            ctx.sleep(0.5)
            pages += 1
        self._last_claim = {"label": label, "claimed": claimed, "skipped": skipped,
                            "tried": len(tried)}
        ctx.log.info("活跃[%s] 确认领取 %d 项（跳过 %d 项）", label, claimed, skipped)
        return claimed

    def _log_activity_value(self, ctx: TaskContext, label: str) -> None:
        """点完盒子后 OCR 一下左下角活跃度数值，记日志（只读，不参与判定）。"""
        try:
            items = ctx.read_text(ACTIVITY_VALUE_REGION, min_conf=0.4) or []
        except Exception:  # noqa: BLE001
            return
        text = " ".join(str(getattr(x, "text", "") or "") for x in items).strip()
        if text:
            ctx.log.info("活跃[%s] 当前活跃度显示：%s", label, text)

    def _claim_milestones(self, ctx: TaskContext, label: str) -> int:
        """点底部 20/40/60/80/100 活跃度盒子（一次性领取，不连点）。

        每个盒子：先截图看是否亮起（亮=可领；已领/未达成是灰的，跳过不点）→ 点一次 →
        关「获得」弹窗 → 再截图确认盒子由亮变灰；没变就重试（最多 claim_retries 次），
        仍不行跳过并记日志。返回确认领取成功的盒子数。
        """
        points: list[tuple[str, int, int, str]] = []
        for _attempt in range(3):
            if ctx.should_stop():
                break
            points = milestone_click_points(self._read_text(ctx, MILESTONE_REGION))
            if points:
                break
            ctx.sleep(self.poll_interval)
            ctx.invalidate()
        if not points:
            ctx.log.warn("[没找到] 活跃度宝箱数字 OCR（区域 %s），改用颜色亮/灰识别",
                         MILESTONE_REGION)
        # 颜色多结果：亮起的盒子（高饱和）才点；OCR 已读到的按 x 去重补全
        try:
            _img0 = self._grab_image(ctx)
            color_pts = [cp for cp in milestone_color_points(_img0)
                         if milestone_box_lit(_img0, cp[1], cp[2])]
            added = []
            for cp in color_pts:
                if all(abs(cp[1] - p[1]) > 45 for p in points):
                    added.append(cp)
            if added:
                points = points + added
                ctx.log.info("[颜色] 活跃度宝箱亮起色块 %d 个（%s）",
                             len(added), "、".join(f"{c[0]}@{c[1]},{c[2]}" for c in added))
        except Exception:  # noqa: BLE001
            pass
        if not points:
            ctx.log.warn("[没找到] 活跃度宝箱数字/颜色亮块，本轮不点宝箱（不盲点）",
                         MILESTONE_REGION)
        confirmed = 0
        unconfirmed = 0
        no_image = 0
        for num, x, y, source in points:
            if ctx.should_stop():
                break
            img = self._grab_image(ctx)
            if img is None:
                no_image += 1
                ctx.log.warn("活跃[%s] 宝箱 %s：拿不到截图，跳过", label, num)
                continue
            if not milestone_box_lit(img, x, y):
                ctx.log.debug("活跃[%s] 宝箱 %s 未亮起（已领/未达成），跳过", label, num)
                continue
            ok = False
            for attempt in range(self.claim_retries + 1):
                if ctx.should_stop():
                    break
                ctx.log.action("活跃[%s] 点活跃度宝箱 %s (%d,%d，%s；一次领完不连点)",
                               label, num, x, y, source)
                ctx.click(int(x), int(y))
                ctx.sleep(self.click_delay)
                self._dismiss_reward_popup(ctx)
                ctx.sleep(self.confirm_wait)
                img2 = self._grab_image(ctx)
                if img2 is None:
                    ctx.log.warn("活跃[%s] 宝箱 %s 点后拿不到截图确认，跳过", label, num)
                    break
                if not milestone_box_lit(img2, x, y):
                    ok = True
                    break
                if attempt < self.claim_retries:
                    ctx.log.warn("活跃[%s] 宝箱 %s 点后仍亮着，重试第 %d 次",
                                 label, num, attempt + 1)
                else:
                    ctx.log.warn("活跃[%s] 宝箱 %s 重试 %d 次后仍亮着，跳过并记日志",
                                 label, num, self.claim_retries)
            if ok:
                confirmed += 1
                self._log_activity_value(ctx, label)
            elif not ctx.should_stop():
                unconfirmed += 1
        self._last_milestone = {"label": label, "recognized": bool(points),
                                "confirmed": confirmed, "unconfirmed": unconfirmed,
                                "no_image": no_image}
        ctx.log.info("活跃[%s] 活跃度宝箱确认领取 %d 个", label, confirmed)
        return confirmed

    def _switch_weekly(self, ctx: TaskContext) -> bool:
        """切到「周常活跃」tab：模板/OCR 命中才点；点后确认日常 tab 不再选中，失败等待重试。

        轮询等待用 open_timeout（默认 30s，切页等待在 25–40s）；点周常 tab 最多 3 次，
        确认到日常 tab 不再选中才返回 True（调用方 defer），绝不盲点坐标。
        """
        deadline = time.time() + max(0.1, self.open_timeout)
        clicks = 0
        poll = max(0.05, self.poll_interval)
        while time.time() < deadline and not ctx.should_stop():
            m = None
            try:
                m = ctx.find("activity_weekly_tab",
                             threshold=float(self.thresholds.get("activity_weekly_tab", 0.85)),
                             region=TAB_REGION, scales=self.scales)
            except Exception:  # noqa: BLE001
                m = None
            if m is not None:
                if clicks >= 3:
                    ctx.log.warn("[未确认] 周常活跃 tab 点了 3 次仍未切过去")
                    return False
                clicks += 1
                ctx.log.action("切到周常活跃 tab（模板 %.2f）",
                               float(getattr(m, "score", 0.0) or 0.0))
                ctx.click_match(m)
            else:
                items = self._read_text(ctx, TAB_REGION)
                box = pick_text_box(items, ("周常活跃",), exclude=("日常活跃",))
                if box is not None:
                    if clicks >= 3:
                        ctx.log.warn("[未确认] 周常活跃 tab 点了 3 次仍未切过去")
                        return False
                    clicks += 1
                    cx, cy = box_center(box)
                    ctx.log.action("切到周常活跃 tab（OCR %d,%d）", cx, cy)
                    ctx.click(cx, cy)
                else:
                    ctx.log.warn("[没找到] 周常活跃 tab（模板/OCR 都没命中），等待重试")
            ctx.sleep(1.0)
            ctx.invalidate()
            # 确认：日常活跃选中态模板（activity_page）已消失；仍命中 = 还没切过去 → 重试
            still_daily = bool(self._find_all(ctx, "activity_page", region=TAB_REGION))
            if not still_daily:
                return True
            ctx.log.warn("[未确认] 点周常活跃后日常 tab 仍选中，等待重试")
            ctx.sleep(poll)
            ctx.invalidate()
        ctx.log.warn("[未确认] 切不到周常活跃 tab（日常 tab 仍选中 / 没找到入口）")
        return False

    def _close_page(self, ctx: TaskContext) -> bool:
        """关活跃页：模板 activity_close 或 OCR 右上角 X；都没有才按 ESC（限 2 次，每次都确认页面已关）。"""
        if not self._is_activity_page(ctx):
            ctx.log.info("当前不在活跃页 → 无需关闭（不按 ESC）")
            return True
        esc_used = 0
        for attempt in range(3):
            if ctx.should_stop():
                return False
            try:
                m = ctx.find("activity_close",
                             threshold=float(self.thresholds.get("activity_close", self.threshold)),
                             region=(1760, 0, 160, 110), scales=self.scales)
            except Exception:  # noqa: BLE001
                m = None
            if m is not None:
                ctx.log.action("关闭活跃页（右上角 X，模板 %.2f）",
                               float(getattr(m, "score", 0.0) or 0.0))
                ctx.click_match(m)
            else:
                box = pick_text_box(self._read_text(ctx, (1760, 0, 160, 110)),
                                    ("X", "×", "✕", "╳"))
                if box is not None:
                    cx, cy = box_center(box)
                    ctx.log.action("关闭活跃页（右上角 OCR X %d,%d）", cx, cy)
                    ctx.click(cx, cy)
                elif esc_used < 2:
                    esc_used += 1
                    ctx.log.info("没找到活跃页关闭 X，按 ESC 关闭（第%d次，限 2 次）", esc_used)
                    try:
                        get_actions().press(ctx, "escape")
                    except Exception:  # noqa: BLE001
                        pass
                else:
                    ctx.log.warn("[未确认] 找不到活跃页关闭入口（模板/OCR 都没命中），不再盲按 ESC")
                    return False
            ctx.sleep(0.8)
            ctx.invalidate()
            if not self._is_activity_page(ctx):
                return True
            ctx.log.warn("[未确认] 关活跃页后仍在活跃页，重试第 %d 次", attempt + 1)
        ctx.log.warn("[未确认] 关活跃页失败（仍在活跃页）")
        return False

    # ── 页面恢复（中途回到大世界 → 重新按 F5 打开活跃页）─────────────────
    def _ensure_activity_page(self, ctx: TaskContext) -> bool:
        """不在活跃页（例如被误关回大世界）→ 重新按 F5 / 打开活跃页再继续。"""
        if self._is_activity_page(ctx):
            return True
        ctx.log.warn("当前不在活跃页（可能回到大世界）→ 重新按 F5 打开活跃页")
        ok = self._open_activity(ctx)
        if ok:
            ctx.log.info("[确认] 重新打开活跃页成功")
        else:
            ctx.log.warn("[未确认] 重新按 F5 没打开活跃页")
        return ok

    def _ensure_weekly_page(self, ctx: TaskContext) -> bool:
        """不在活跃页 → 重新打开并切到周常 tab；在活跃页但还在日常 tab → 切周常。"""
        if not self._is_activity_page(ctx):
            ctx.log.warn("当前不在活跃页（可能回到大世界）→ 重新按 F5 打开活跃页")
            if not self._open_activity(ctx):
                ctx.log.warn("[未确认] 重新按 F5 没打开活跃页")
                return False
            ctx.log.info("[确认] 重新打开活跃页成功")
            if not self._switch_weekly(ctx):
                ctx.log.warn("重新打开活跃页后没切到周常活跃 tab")
                return False
            return True
        try:
            daily_selected = bool(self._find_all(ctx, "activity_page", region=TAB_REGION))
        except Exception:  # noqa: BLE001
            daily_selected = False
        if daily_selected:
            return self._switch_weekly(ctx)
        return True

    # ── Flow 回调 / 主流程 ────────────────────────────────────────────
    def _cb_open(self, ctx: TaskContext, step) -> dict:
        ok = self._open_activity(ctx)
        if not ok:
            try:
                ctx.snapshot("activity-open-fail")
            except Exception:  # noqa: BLE001
                pass
        return {"ok": ok, "message": "已打开 F5 活跃页" if ok else "打不开 F5 活跃页"}

    def _claim_result(self, ctx: TaskContext, label: str, n: int) -> dict:
        """领取回调结果：0 项必须先区分「确实无可领」和「识别/确认失败」，后者 ok=False。"""
        st = dict(getattr(self, "_last_claim", {}) or {})
        if n > 0:
            return {"ok": True, "value": n, "message": f"{label}领取 {n} 项"}
        if not self._is_activity_page(ctx):
            return {"ok": False, "value": 0,
                    "message": f"{label}：没确认到活跃页（模板/OCR 都没命中），不判完成"}
        if int(st.get("tried") or 0) > 0:
            return {"ok": False, "value": 0,
                    "message": f"{label}：看到 {st.get('tried')} 个领取按钮但都没确认领取成功，不判完成"}
        return {"ok": True, "value": 0,
                "message": f"{label}：已确认在活跃页，没有看到可领取按钮（确实无可领）"}

    def _milestone_result(self, ctx: TaskContext, label: str, n: int) -> dict:
        """宝箱回调结果：没识别到数字/亮块、拿不到截图、点了没确认，都不是「无可领」。"""
        st = dict(getattr(self, "_last_milestone", {}) or {})
        if n > 0:
            return {"ok": True, "value": n, "message": f"{label}宝箱 {n} 个"}
        if not st.get("recognized"):
            return {"ok": False, "value": 0,
                    "message": f"{label}：活跃度宝箱数字/亮块都没识别到，无法确认，不判完成"}
        if int(st.get("no_image") or 0) > 0:
            return {"ok": False, "value": 0,
                    "message": f"{label}：拿不到截图确认宝箱亮/灰，不判完成"}
        if int(st.get("unconfirmed") or 0) > 0:
            return {"ok": False, "value": 0,
                    "message": f"{label}：宝箱点了 {st.get('unconfirmed')} 个但都没确认领取成功，不判完成"}
        return {"ok": True, "value": 0,
                "message": f"{label}：已确认宝箱都不亮（已领/未达成），没有可领取的宝箱"}

    def _cb_daily(self, ctx: TaskContext, step) -> dict:
        if not self._ensure_activity_page(ctx):
            return {"ok": False, "value": 0, "message": "不在活跃页且重新按 F5 打开失败"}
        n = self._claim_tab(ctx, "daily")
        return self._claim_result(ctx, "日常", n)

    def _cb_daily_boxes(self, ctx: TaskContext, step) -> dict:
        if not self._ensure_activity_page(ctx):
            return {"ok": False, "value": 0, "message": "不在活跃页且重新按 F5 打开失败"}
        n = self._claim_milestones(ctx, "daily")
        return self._milestone_result(ctx, "日常", n)

    def _cb_weekly_tab(self, ctx: TaskContext, step) -> dict:
        if not self._ensure_activity_page(ctx):
            return {"ok": False, "message": "不在活跃页且重新按 F5 打开失败"}
        ok = self._switch_weekly(ctx)
        return {"ok": ok, "message": "已切到周常活跃" if ok else "切不到周常活跃 tab"}

    def _cb_weekly(self, ctx: TaskContext, step) -> dict:
        if not self._ensure_weekly_page(ctx):
            return {"ok": False, "value": 0,
                    "message": "不在周常活跃页（重新打开/切周常失败）"}
        n = self._claim_tab(ctx, "weekly")
        return self._claim_result(ctx, "周常", n)

    def _cb_weekly_boxes(self, ctx: TaskContext, step) -> dict:
        if not self._ensure_weekly_page(ctx):
            return {"ok": False, "value": 0,
                    "message": "不在周常活跃页（重新打开/切周常失败）"}
        n = self._claim_milestones(ctx, "weekly")
        return self._milestone_result(ctx, "周常", n)

    def _cb_close(self, ctx: TaskContext, step) -> dict:
        ok = self._close_page(ctx)
        return {"ok": ok, "message": "活跃页已关闭" if ok else "活跃页没关掉"}

    @staticmethod
    def _flow_path() -> str:
        try:
            from ...config import CONFIG_DIR
            from ...paths import BUNDLE_DIR
        except Exception:  # noqa: BLE001
            return ""
        for p in (os.path.join(CONFIG_DIR, "flows", "activity_daily.yaml"),
                  os.path.join(BUNDLE_DIR, "configs", "flows", "activity_daily.yaml")):
            if os.path.exists(p):
                return p
        return ""

    def run(self, ctx: TaskContext) -> TaskResult:
        path = self._flow_path()
        if not path:
            return TaskResult.defer(600, "找不到流程定义 configs/flows/activity_daily.yaml")
        try:
            from ...flow import load_flow, run_flow
            flow = load_flow(path)
        except Exception as e:  # noqa: BLE001
            return TaskResult.defer(600, f"加载活跃流程失败: {e}")
        # open 步骤的 expect 等待沿用 open_timeout（便于测试/配置）
        for s in flow.steps:
            # 页面进入/切页等待统一沿用 open_timeout（默认 30s，可配；测试用短值）
            s.timeout = max(0.05, float(self.open_timeout))
        res = run_flow(ctx, flow, callbacks={
            "open_activity": self._cb_open,
            "claim_daily": self._cb_daily,
            "claim_daily_boxes": self._cb_daily_boxes,
            "switch_weekly": self._cb_weekly_tab,
            "claim_weekly": self._cb_weekly,
            "claim_weekly_boxes": self._cb_weekly_boxes,
            "close_page": self._cb_close,
        })
        if res.verb.value != "done":
            if ctx.should_stop():
                res.message = "被中断"
                res.reason = "cancelled"
            return res
        daily = int(res.stats.get("daily") or 0)
        weekly = int(res.stats.get("weekly") or 0)
        daily_boxes = int(res.stats.get("daily_boxes") or 0)
        weekly_boxes = int(res.stats.get("weekly_boxes") or 0)
        total = daily + weekly + daily_boxes + weekly_boxes
        if total == 0:
            res.message = "没有可领取的活跃奖励（已确认页面与宝箱都不亮/无领取按钮）"
        else:
            res.message = (f"活跃领取完成：日常 {daily} 项 + 宝箱 {daily_boxes} 个 / "
                           f"周常 {weekly} 项 + 宝箱 {weekly_boxes} 个")
        return res
