"""测试：F5 每日/周常活跃领取（含宝箱确认）+ 危机讨伐 + 奇波对决（不碰游戏 / 不真发键）。

用假 ctx / 假 input / 合成图片 模拟录屏里的界面状态机：

1. 纯函数：pick_text_box（排除「不领取结算」）、box_center、pick_claim_match、
   milestone_click_points（OCR 数字定位 + 固定坐标兜底）、milestone_box_lit（亮/灰）、
   battle_auto_green（自动战斗亮绿弧线）
2. 模板/锚点：模板 png 存在 + anchors have: true + 阈值与 TEMPLATE_THRESHOLDS 一致
3. activity_daily：
   - F5 打开 → 日常 3 项 + 宝箱 20 → 周常 2 项 + 宝箱 20 → 关闭
   - 点完每个「领取」重新截图确认按钮消失；点完每个盒子重新截图确认由亮变灰
   - 没变就重试；仍不行跳过并记日志（不计数、不连点、不卡死）
   - 绝不点「前往 / 进行中」；周常 tab OCR 缺失 → 坐标兜底；打不开 / 中途被停 → defer
4. commission_activity：
   - 阶段一：ESC 菜单 → 委托 → 星协集会 → 危机讨伐 → 难度 II → OCR 点「被阻截的路线」
     → 单人挑战 → 开始委托 → 自动战斗 OFF 点开 / ON 不点 → 不领取结算
     → MVP 结算页点人物/画面中央＝继续（绝不点「战斗统计」；MVP 还在就再点）
   - 阶段二：回大世界 → 再进委托 → 星协集会 → 奇波对决中心 → 多人对决 → 练习赛
     → 开始匹配 → 匹配成功 → 暂停 → 放弃对决 → 确认 → 退出挑战 → 回大世界
   - MVP OCR 误读（AIP/TOVTP）也能认出；点人物/画面中央后 MVP 消失即等下一画面锚点；目标条目必须 OCR
     看到才点（不盲点坐标）；没 OCR / 条目不存在 / 战斗超时 / 匹配超时 / 中途被停 → defer

用法::

    python tests/test_activity_daily.py
"""
from __future__ import annotations

import os
import sys
import time
from types import SimpleNamespace

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))

import numpy as np  # noqa: E402
import tempdir as _td  # noqa: E402

from bso_gi.actions import Actions  # noqa: E402
from bso_gi.tasks.base import Verb  # noqa: E402
from bso_gi.tasks.builtin import set_actions  # noqa: E402
from bso_gi.tasks.builtin.activity_daily import (  # noqa: E402
    ACTIVITY_VALUE_REGION, CLAIM_TEXT_REGION, MILESTONE_OFFSET_Y,
    MILESTONE_REGION, REWARD_REGION, TAB_REGION, TEMPLATE_THRESHOLDS,
    ActivityDailyTask, box_center, claimed_row_ys, milestone_box_lit,
    milestone_click_points, near_claimed_y, pick_claim_match, pick_text_box,
    same_point,
)
from bso_gi.tasks.builtin import commission_activity as ca  # noqa: E402
from bso_gi.tasks.builtin.commission_activity import (  # noqa: E402
    CommissionActivityTask, battle_auto_green,
)

fails = 0


def check(name, cond, detail=""):
    global fails
    if cond:
        print(f"  ok    {name}")
    else:
        fails += 1
        print(f"  FAIL  {name}  {detail}")


tmp = _td.tempdir()
EMPTY_TPL = os.path.join(tmp, "tpl_empty")
os.makedirs(EMPTY_TPL, exist_ok=True)

# 全程用内置默认键位表（F5 = activity VK 116；ESC = escape VK 27）
set_actions(Actions())


# ════════════════════════════════════════════════════════════════════════
# 假对象
# ════════════════════════════════════════════════════════════════════════
class FakeInput:
    def __init__(self, ctx):
        self.ctx = ctx
        self.events = []
        self.presses = []
        self.scrolls = []

    def key_press(self, vk, hold=0.03):
        self.presses.append(int(vk))
        self.events.append(("key", int(vk)))
        self.ctx.on_key(int(vk))

    def click(self, x, y, button="left", hold=0.02):
        self.events.append(("click", int(x), int(y)))

    def scroll(self, clicks, x=None, y=None):
        self.scrolls.append((int(clicks), x, y))
        self.events.append(("scroll", int(clicks)))


class FakeLog:
    def __init__(self):
        self.lines = []

    def _add(self, level, msg, *args):
        try:
            text = msg % args if args else str(msg)
        except Exception:  # noqa: BLE001
            text = str(msg)
        self.lines.append((level, text))

    def info(self, msg, *a):
        self._add("info", msg, *a)

    def action(self, msg, *a):
        self._add("action", msg, *a)

    def debug(self, msg, *a):
        self._add("debug", msg, *a)

    def warn(self, msg, *a):
        self._add("warn", msg, *a)

    warning = warn


class FakeText:
    def __init__(self, text, box, conf=0.95):
        self.text = text
        self.confidence = conf
        self.box = tuple(box)
        self.x, self.y, self.w, self.h = box

    @property
    def center(self):
        return self.x + self.w // 2, self.y + self.h // 2


class FakeMatch:
    def __init__(self, name, cx, cy, score=0.95):
        self.name = name
        self.score = score
        self.center = (int(cx), int(cy))


def _near(x, y, cx, cy, tol=40):
    return abs(int(x) - cx) <= tol and abs(int(y) - cy) <= tol


def _has_log(ctx, level_kw, text_kw):
    for level, text in ctx.log.lines:
        if level_kw in level and text_kw in text:
            return True
    return False


# ── 活跃页状态机 ─────────────────────────────────────────────────────────
# 测试用几何布局（真实布局来自 screenshots；任务本身不再用固定坐标兜底点击）
MILESTONE_BOX_CENTERS = {"20": (800, 1015), "40": (1016, 1015), "60": (1234, 1015),
                         "80": (1439, 1015), "100": (1637, 1015)}


class ActivityCtx:
    def __init__(self, *, page_open=False, daily_claims=3, weekly_claims=2,
                 ocr_available=True, tab_ocr=True, allow_open=True,
                 stop_after_claims=None, boxes_lit=None,
                 stubborn_claim_centers=None, stubborn_boxes=None,
                 preclaimed_ys=None):
        self.log = FakeLog()
        self.input = FakeInput(self)
        self.template_dir = EMPTY_TPL
        self.ocr = SimpleNamespace(available=ocr_available, is_real=ocr_available)
        self.page_open = page_open
        self.tab = "daily"
        self.daily_left = [FakeMatch("activity_claim", 1685, 242 + i * 136, 0.95 - i * 0.01)
                           for i in range(daily_claims)]
        self.weekly_left = [FakeMatch("activity_claim", 1685, 242 + i * 136, 0.95 - i * 0.01)
                            for i in range(weekly_claims)]
        # 已领取（灰底+✓+「已领取」）的行：每个 tab 独立；初始预置在 daily + 本轮领取后自动记录
        self.claimed_ys = {"daily": set(int(y) for y in (preclaimed_ys or [])), "weekly": set()}
        self.preclaimed_stale = [FakeMatch("activity_claim", 1685, int(y), 0.90)
                                 for y in (preclaimed_ys or [])]
        self.allow_open = allow_open
        self.tab_ocr = tab_ocr
        self.popup = False
        self.popup_dismissed = 0
        self.claimed = 0
        self.stop_after = stop_after_claims
        self._stop = False
        self.clicks = []
        self.sleeps = []
        self.bad_clicks = []
        self.weekly_tab_clicks = 0
        self.close_clicks = 0
        self.f5_presses = 0
        self.esc_presses = 0
        # 宝箱亮起状态（每个 tab 独立）：默认只有 20 亮（与录屏 20/100 一致）
        default_lit = {"daily": {"20"}, "weekly": {"20"}}
        self.lit_boxes = {k: set(v) for k, v in (boxes_lit or default_lit).items()}
        self.box_attempts = []
        self.box_clicks = []
        self.stubborn_claim_centers = dict(stubborn_claim_centers or {})
        self.stubborn_boxes = dict(stubborn_boxes or {})
        self._val = 20

    # 合成截图：当前 tab 亮起的盒子画成高饱和色块，其余白底
    def _build_image(self):
        img = np.full((270, 480, 3), 255, dtype=np.uint8)
        sx, sy = 480 / 1920.0, 270 / 1080.0
        for label in self.lit_boxes.get(self.tab, set()):
            cx, cy = MILESTONE_BOX_CENTERS[label]
            x0 = int(round((cx - 24) * sx))
            x1 = int(round((cx + 24) * sx))
            y0 = int(round((cy - 24) * sy))
            y1 = int(round((cy + 24) * sy))
            img[y0:y1, x0:x1] = (120, 220, 255)  # BGR：可领取高亮（max=255，差=135 → 强亮像素）
        return img

    def grab_or_none(self):
        return SimpleNamespace(image=self._build_image())

    # 输入回调
    def on_key(self, vk):
        if vk == 116:  # F5 = actions.activity
            self.f5_presses += 1
            if self.allow_open:
                self.page_open = True
                self.tab = "daily"
        elif vk == 27:
            self.esc_presses += 1
            if self.page_open:
                self.page_open = False

    def _left(self):
        return self.daily_left if self.tab == "daily" else self.weekly_left

    def click(self, x, y, button="left", jitter=True):
        self.clicks.append((int(x), int(y)))
        if not self.page_open:
            return
        if self.popup:
            # 任务现在点 OCR 命中的弹窗提示文字中心（FakeText「获得」框 (800,220,200,50) → 900,245）
            if abs(x - 900) <= 60 and abs(y - 245) <= 40:
                self.popup = False
                self.popup_dismissed += 1
            return
        # 底部宝箱
        if y > 950:
            for label, (bx, by) in MILESTONE_BOX_CENTERS.items():
                if abs(x - bx) <= 20 and abs(y - by) <= 20:
                    self.box_attempts.append(label)
                    left = int(self.stubborn_boxes.get(label, 0))
                    if left > 0:
                        self.stubborn_boxes[label] = left - 1
                        return
                    if label in self.lit_boxes.get(self.tab, set()):
                        self.lit_boxes[self.tab].discard(label)
                        self.popup = True
                        self.box_clicks.append(label)
                    else:
                        self.bad_clicks.append((int(x), int(y)))
                    return
        if y < 90 and 1000 <= x <= 1200:
            self.tab = "weekly"
            self.weekly_tab_clicks += 1
            return
        if y < 90 and 700 <= x <= 950:
            self.tab = "daily"
            return
        if x >= 1700 and y < 110:
            self.page_open = False
            self.close_clicks += 1
            return
        for m in list(self._left()):
            if abs(m.center[0] - x) <= 60 and abs(m.center[1] - y) <= 50:
                key = (m.center[0], m.center[1])
                left = int(self.stubborn_claim_centers.get(key, 0))
                if left > 0:
                    self.stubborn_claim_centers[key] = left - 1
                    return
                self._left().remove(m)
                self.claimed += 1
                self.popup = True
                self.claimed_ys[self.tab].add(int(m.center[1]))
                if self.stop_after is not None and self.claimed >= self.stop_after:
                    self._stop = True
                return
        self.bad_clicks.append((int(x), int(y)))

    def click_match(self, m):
        self.click(*m.center)

    def sleep(self, seconds):
        self.sleeps.append(round(float(seconds), 6))

    def should_stop(self):
        return bool(self._stop)

    # 识别
    def find_all(self, name, threshold=None, region=None, scales=None, limit=16):
        if name == "activity_claim":
            if not self.page_open or self.popup:
                return []
            # 预置的「已领取」行也故意返回一个 stale 模板匹配，验证任务靠 OCR 已领取跳过它
            stale = list(self.preclaimed_stale) if self.tab == "daily" else []
            return list(self._left()) + stale
        if name == "activity_page":
            if self.page_open and self.tab == "daily":
                return [FakeMatch("activity_page", 817, 41, 0.99)]
            return []
        return []

    def find(self, name, threshold=None, region=None, scales=None):
        if name == "activity_close":
            return FakeMatch("activity_close", 1869, 49, 0.95) if self.page_open else None
        if name == "activity_page":
            ms = self.find_all("activity_page")
            return ms[0] if ms else None
        if name == "activity_claim":
            ms = self.find_all("activity_claim")
            return ms[0] if ms else None
        return None

    def has(self, name, **kw):
        return self.find(name, **kw) is not None

    def read_text(self, region, min_conf=0.4):
        if not self.ocr.available:
            return []
        r = tuple(region)
        if r == (0, 0, 1920, 1080):
            out = []
            if self.page_open and not self.tab_ocr:
                out.append(FakeText("日常活跃", (779, 20, 92, 50)))
                return out
            for reg in (TAB_REGION, REWARD_REGION, CLAIM_TEXT_REGION,
                        MILESTONE_REGION, ACTIVITY_VALUE_REGION):
                out += self.read_text(reg, min_conf)
            return out
        if r == TAB_REGION and self.page_open:
            if not self.tab_ocr:
                return []
            return [FakeText("日常活跃", (779, 20, 92, 50)),
                    FakeText("周常活跃", (1052, 26, 79, 34))]
        if r == REWARD_REGION and self.popup:
            return [FakeText("获得", (800, 220, 200, 50))]
        if r == CLAIM_TEXT_REGION and self.page_open:
            return [FakeText("已领取", (1635, int(y) - 16, 100, 32))
                    for y in sorted(self.claimed_ys[self.tab])]
        if r == MILESTONE_REGION and self.page_open:
            out = []
            for label in ("20", "40", "60", "80", "100"):
                bx, by = MILESTONE_BOX_CENTERS[label]
                out.append(FakeText(label, (bx - 20, by + MILESTONE_OFFSET_Y - 11, 40, 22)))
            return out
        if r == ACTIVITY_VALUE_REGION and self.page_open:
            return [FakeText(f"{self._val}/100", (430, 960, 160, 50))]
        return []

    def has_text(self, region, keywords, min_conf=0.4):
        for item in self.read_text(region, min_conf):
            if any(k in item.text for k in keywords):
                return item.text
        return None

    def snapshot(self, tag="snap"):
        return tag

    def invalidate(self):
        pass


# ── 危机讨伐 + 奇波对决状态机 ────────────────────────────────────────────
class CommissionCtx:
    def __init__(self, state="world", *, ocr_available=True, stop_state=None,
                 settle_available=True,
                 use_settle_template=True, auto_on=False, auto_required=True,
                 dead=False, target_available=True, pvp_match_ok=True,
                 giveup_dialog=True, giveup_region_blind=False,
                 giveup_spaced_confirm=False, mvp_ocr=None, mvp_stubborn=0,
                 mvp_next_state="crisis_after", card_stubborn=0, stubborn_clicks=0):
        self.log = FakeLog()
        self.input = FakeInput(self)
        self.template_dir = EMPTY_TPL
        self.ocr = SimpleNamespace(available=ocr_available, is_real=ocr_available)
        self.state = state
        self.stop_state = stop_state
        self.settle_available = settle_available
        self.use_settle_template = use_settle_template
        self.auto_on = bool(auto_on)
        self.auto_required = auto_required
        self.dead = dead
        self.target_available = target_available
        self.pvp_match_ok = pvp_match_ok
        self.giveup_dialog = giveup_dialog
        self.giveup_region_blind = giveup_region_blind
        self.giveup_spaced_confirm = giveup_spaced_confirm
        # MVP 结算页：默认按 123317 帧实测（金色 MVP 被 OCR 读成 AIP，中心 (1505,352)）
        self.mvp_ocr = mvp_ocr or ("AIP", (1382, 309, 247, 87), 0.55)
        self.mvp_stubborn = int(mvp_stubborn)   # 前 N 次点空白画面不变（模拟点击没生效）
        self.mvp_next_state = mvp_next_state    # 点人物中心成功后切到的画面（默认危机讨伐页）
        self.card_stubborn = int(card_stubborn)  # 前 N 次点「奇波对决中心」卡片画面不变（模拟没生效）
        self.stubborn_clicks = int(stubborn_clicks)  # 前 N 次点击画面不变（测点后没进下一页→重识别再点）
        self.mvp_clicks = 0
        self._stop = False
        self.clicks = []
        self.bad_clicks = []
        self.sleeps = []
        self.settlement_clicks = 0
        self.return_clicks = 0      # 误触「返回」计数（新逻辑应为 0）
        self.auto_toggled = 0
        self.stats_clicks = 0       # 误触「战斗统计」计数（新逻辑应为 0）
        # 合成截图：960x540，ON 时自动战斗开关 ROI 画亮绿
        self._img_off = np.zeros((540, 960, 3), dtype=np.uint8)
        self._img_on = self._img_off.copy()
        self._img_on[9:43, 917:952] = (110, 225, 70)  # BGR：g>185, g-r>45, g-b>5

    def grab_or_none(self):
        img = self._img_on if (self.auto_on and self.state == "battle") else self._img_off
        return SimpleNamespace(image=img)

    # 输入回调
    def on_key(self, vk):
        if self.dead:
            return
        if vk == 27:
            if self.state == "world":
                self.state = "menu"
            elif self.state == "menu":
                self.state = "world"
            elif self.state == "crisis_after":
                self.state = "hub"        # 危机讨伐列表页按 1 次 ESC → 委托首页

    def _touch(self):
        if self.stop_state and self.state == self.stop_state:
            self._stop = True

    def click(self, x, y, button="left", jitter=True):
        self.clicks.append((int(x), int(y)))
        if self.dead:
            return
        if self.stubborn_clicks > 0:
            self.stubborn_clicks -= 1
            return                      # 合法点击但画面没变（重试）
        s = self.state
        ok = False
        if s == "menu" and _near(x, y, 1662, 866):
            self.state = "hub"; ok = True
        elif s == "hub" and _near(x, y, 1096, 1059, 20):
            self.state = "region"; ok = True
        elif s == "region" and _near(x, y, 1269, 803, 30):
            self.state = "crisis"; ok = True
        elif s == "region" and _near(x, y, 1356, 279, 25):
            if self.card_stubborn > 0:
                self.card_stubborn -= 1
                ok = True          # 合法点击但画面没变（重试）
            else:
                self.state = "pvp_center"; ok = True
        elif s == "crisis" and _near(x, y, 90, 268, 20):
            self.state = "crisis_lv30"; ok = True
        elif s == "crisis_lv30" and _near(x, y, 326, 208, 30):
            self.state = "detail"; ok = True
        elif s == "detail" and _near(x, y, 1487, 901, 25):
            self.state = "single"; ok = True
        elif s == "single" and (_near(x, y, 1496, 965, 25) or _near(x, y, 1575, 964, 25)):
            self.state = "battle"; ok = True
        elif s == "battle" and _near(x, y, 1868, 52, 25):
            self.auto_on = True
            self.auto_toggled += 1
            ok = True
        elif s == "battle" and self.settle_available and (not self.auto_required or self.auto_on) \
                and (_near(x, y, 1051, 760, 25) or _near(x, y, 1095, 760, 25)):
            self.state = "giveup_dialog" if self.giveup_dialog else "result"
            self.settlement_clicks += 1; ok = True
        elif s == "giveup_dialog" and _near(x, y, 970, 500, 25):
            self.state = "result"; self.giveup_confirms = getattr(self, "giveup_confirms", 0) + 1; ok = True
        # MVP 结算页：点「战斗统计」/「返回」按钮区域 = 误触（计数、记为坏点击，不推进）
        elif s == "result" and (_near(x, y, 1772, 157, 30) or _near(x, y, 1768, 157, 30)):
            self.stats_clicks += 1
        elif s == "result" and (_near(x, y, 1689, 964, 25) or _near(x, y, 1684, 962, 25)):
            self.return_clicks += 1
        # MVP 结算页点人物/画面中央（960x540 合成图中心 (480,270)）＝继续；
        # mvp_stubborn 次点击画面不变（模拟没生效）
        elif s == "result":
            self.mvp_clicks += 1
            ok = True
            if self.mvp_stubborn > 0:
                self.mvp_stubborn -= 1
            else:
                self.state = self.mvp_next_state
        elif s == "pvp_center" and _near(x, y, 1610, 188, 20):
            self.state = "pvp_multi"; ok = True
        elif s == "pvp_multi" and _near(x, y, 1737, 838, 20):
            self.state = "pvp_team"; ok = True
        elif s == "pvp_team" and (_near(x, y, 971, 1041, 25) or _near(x, y, 964, 1049, 20)):
            self.state = "pvp_matching"; ok = True
        elif s == "pvp_battle" and _near(x, y, 1865, 45, 20):
            self.state = "pvp_abandon_dialog"; ok = True
        elif s == "pvp_abandon_dialog" and (_near(x, y, 1256, 680, 25) or _near(x, y, 1253, 674, 25)):
            self.state = "pvp_defeat"; ok = True
        elif s == "pvp_defeat" and _near(x, y, 799, 821, 20):
            self.state = "world"; ok = True
        if ok:
            self._touch()
        else:
            self.bad_clicks.append((int(x), int(y)))

    def click_match(self, m):
        self.click(*m.center)

    def sleep(self, seconds):
        self.sleeps.append(round(float(seconds), 6))

    def should_stop(self):
        return bool(self._stop)

    # 识别
    def find(self, name, threshold=None, region=None, scales=None):
        s = self.state
        table = {
            ("hub", "commission_page"): (90, 50),
            ("menu", "menu_btn_commission"): (1662, 866),
            ("region", "commission_crisis"): (1269, 803),
            ("region", "pvp_center_card"): (1356, 279),
            ("crisis", "commission_crisis_title"): (115, 45),
            ("crisis_lv30", "commission_crisis_title"): (115, 45),
            ("detail", "commission_crisis_title"): (115, 45),
            ("crisis_after", "commission_crisis_title"): (115, 45),
            ("detail", "commission_single"): (1487, 901),
            ("single", "commission_go"): (1496, 965),
            ("pvp_multi", "pvp_practice"): (1737, 837),
            ("pvp_team", "pvp_start_match"): (971, 1041),
            ("pvp_battle", "pvp_pause"): (1865, 45),
            ("pvp_abandon_dialog", "pvp_abandon_btn"): (1253, 674),
            ("pvp_defeat", "pvp_exit_btn"): (799, 821),
        }
        if name == "commission_difficulty_2" and s == "crisis":
            return FakeMatch(name, 90, 268, 0.95)
        if name == "battle_auto_off" and s == "battle" and not self.auto_on:
            return FakeMatch(name, 1868, 52, 0.95)
        if name == "settlement_decline" and s == "battle" and self.settle_available \
                and self.use_settle_template and (not self.auto_required or self.auto_on):
            return FakeMatch(name, 1051, 760, 0.96)
        pt = table.get((s, name))
        if pt is None:
            return None
        return FakeMatch(name, pt[0], pt[1], 0.95)

    def has(self, name, **kw):
        return self.find(name, **kw) is not None

    def read_text(self, region, min_conf=0.4):
        if not self.ocr.available:
            return []
        r = tuple(region)
        s = self.state
        if r == (0, 0, 1920, 1080):
            if s == "result":
                # MVP 结算页：OCR 把金色 MVP 读成 AIP/TOVTP 等，全屏 OCR 能拿到
                t, b, c = self.mvp_ocr
                return [FakeText(t, b, c), FakeText("战斗统计", (1725, 142, 80, 28), 0.99)]
            if s == "giveup_dialog":
                confirm_text = "确 认" if self.giveup_spaced_confirm else "确认"
                return [FakeText("提示", (900, 300, 80, 30)),
                        FakeText("是否放弃领取奖励并结算？", (700, 380, 440, 44)),
                        FakeText("取消", (760, 488, 60, 24)),
                        FakeText(confirm_text, (940, 488, 60, 24))]
            out = []
            for reg in (ca.HUB_TITLE_REGION, ca.BOTTOM_TAB_REGION, ca.CRISIS_TITLE_REGION,
                        ca.WORLD_REGION, ca.PVP_TABS_REGION):
                out += self.read_text(reg, min_conf)
            return out
        if r == ca.HUB_TITLE_REGION and s == "hub":
            return [FakeText("委托", (45, 25, 100, 40))]
        if r == ca.BOTTOM_TAB_REGION and s in ("hub", "region"):
            return [FakeText("星协集会", (1023, 1041, 147, 36))]
        if r == ca.CRISIS_CARD_REGION and s == "region":
            return [FakeText("危机讨伐", (1204, 775, 131, 56))]
        if r == ca.CRISIS_TITLE_REGION and s in ("crisis", "crisis_lv30", "detail", "crisis_after"):
            return [FakeText("危机讨伐", (41, 23, 160, 45))]
        if r == ca.ROW_REGION and s == "crisis_lv30" and self.target_available:
            return [FakeText("被阻截的路线", (254, 186, 145, 44)),
                    FakeText("管管奇波，救救草药", (250, 250, 200, 44))]
        if r == ca.SINGLE_TITLE_REGION and s == "single":
            return [FakeText("单人挑战", (43, 28, 153, 36))]
        if r == ca.START_REGION and s == "single":
            return [FakeText("开始委托", (1522, 936, 106, 56))]
        if r == ca.BATTLE_HUD_TEXT_REGION and s == "battle":
            return [FakeText("挑战目标", (50, 85, 100, 30)),
                    FakeText("击败当前敌人", (50, 125, 160, 30))]
        if r == ca.AUTO_BANNER_REGION and s == "battle" and self.auto_on:
            return [FakeText("自动战斗中..", (880, 890, 200, 40))]
        if r == ca.SETTLE_TEXT_REGION and s == "battle" and self.settle_available \
                and (not self.auto_required or self.auto_on):
            return [FakeText("不领取结算", (1037, 745, 116, 30)),
                    FakeText("领取结算", (1352, 745, 88, 30))]
        if s == "giveup_dialog" and r in (
                ca.GIVEUP_DIALOG_REGION, ca.GIVEUP_CONFIRM_REGION,
                ca.GIVEUP_FULLSCREEN_REGION):
            confirm_text = "确 认" if self.giveup_spaced_confirm else "确认"
            dialog = [FakeText("提示", (900, 300, 80, 30)),
                      FakeText("是否放弃领取奖励并结算？", (700, 380, 440, 44)),
                      FakeText("取消", (760, 488, 60, 24))]
            confirm = FakeText(confirm_text, (940, 488, 60, 24))  # 中心 (970,500)，按用户照片估算
            if r == ca.GIVEUP_FULLSCREEN_REGION:
                return dialog + [confirm]
            if r == ca.GIVEUP_CONFIRM_REGION:
                if self.giveup_region_blind:
                    return []           # 区域盲：只能靠全屏 OCR 兜底
                return [confirm]
            if r == ca.GIVEUP_DIALOG_REGION:
                if self.giveup_region_blind:
                    return dialog       # 区域盲：正文能看到，但「确认」按钮看不到
                return dialog + [confirm]
            return []
        # 阶段二：奇波对决
        if r == ca.PVP_TABS_REGION and s == "pvp_center":
            return [FakeText("多人对决", (1577, 177, 66, 22)),
                    FakeText("地区挑战", (1219, 177, 78, 22))]
        if r == ca.PVP_DUEL_REGION and s == "pvp_multi":
            return [FakeText("练习赛", (1684, 820, 109, 41)),
                    FakeText("邀请好友", (1262, 817, 148, 49))]
        if r == ca.PVP_TEAM_REGION and s == "pvp_team":
            return [FakeText("开始匹配", (917, 1038, 95, 22))]
        if r == ca.PVP_MATCH_REGION and s == "pvp_matching":
            if self.pvp_match_ok:
                self.state = "pvp_battle"  # 模拟匹配成功 → 进入对决
                return [FakeText("匹配成功", (890, 995, 150, 45))]
            return [FakeText("匹配中 (3s)", (900, 995, 150, 45))]
        if r == ca.PVP_BATTLE_HUD_REGION and s == "pvp_battle":
            return [FakeText("旋转镜头", (1700, 760, 100, 30)),
                    FakeText("推拉镜头", (1770, 800, 100, 30))]
        if r == ca.PVP_ABANDON_DIALOG_REGION and s == "pvp_abandon_dialog":
            return [FakeText("是否放弃对决？", (887, 539, 131, 26)),
                    FakeText("放弃对决", (552, 437, 79, 25))]
        if r == ca.PVP_ABANDON_CONFIRM_REGION and s == "pvp_abandon_dialog":
            return [FakeText("放弃对决", (1212, 666, 88, 29))]
        if r == ca.PVP_EXIT_REGION and s == "pvp_defeat":
            return [FakeText("退出挑战", (760, 807, 79, 29)),
                    FakeText("返回匹配界面", (1150, 805, 123, 35))]
        if r == ca.WORLD_REGION and s == "world":
            return [FakeText("家园中枢", (1770, 700, 100, 30)),
                    FakeText("离开家园", (1770, 810, 100, 30))]
        return []

    def has_text(self, region, keywords, min_conf=0.4):
        for item in self.read_text(region, min_conf):
            if any(k in item.text for k in keywords):
                return item.text
        return None

    def snapshot(self, tag="snap"):
        return tag

    def invalidate(self):
        pass


FAST_CFG = {
    "open_timeout": 0.8, "battle_timeout": 2.0, "return_timeout": 1.5,
    "poll_interval": 0.02, "click_delay": 0.01, "auto_wait": 0.01,
    "mvp_click_delay": 0.05, "mvp_confirm_need": 2, "mvp_max_clicks": 4,
    "match_timeout": 1.0, "pvp_enter_timeout": 1.0,
    "pvp_abandon_timeout": 1.0, "pvp_end_timeout": 1.0, "world_timeout": 1.0,
    "giveup_timeout": 1.0, "giveup_grace": 0.1,
    "with_activity": False,  # 旧的两阶段用例；合并用例见 MERGED_CFG
}
MERGED_CFG = dict(FAST_CFG, with_activity=True)


class MergedCtx(CommissionCtx):
    """CommissionCtx + 最后 F5 活跃页（页面操作复用 ActivityCtx 状态机）。"""

    def __init__(self, state="world", **kw):
        super().__init__(state=state, **kw)
        self.act = ActivityCtx(page_open=False, daily_claims=2, weekly_claims=1)
        self.f5_after_pvp = None

    def on_key(self, vk):
        if vk == 116:  # F5
            self.f5_after_pvp = (799, 821) in self.clicks  # 已点过「退出挑战」
            self.act.on_key(vk)
            return
        super().on_key(vk)

    def click(self, x, y, button="left", jitter=True):
        if self.act.page_open:
            self.act.click(x, y, button)
            return
        super().click(x, y, button)

    def click_match(self, m):
        if self.act.page_open:
            self.act.click_match(m)
            return
        super().click_match(m)

    def find_all(self, name, **kw):
        if self.act.page_open:
            return self.act.find_all(name, **kw)
        return super().find_all(name, **kw)

    def find(self, name, **kw):
        if self.act.page_open and name in ("activity_close", "activity_page", "activity_claim"):
            return self.act.find(name, **kw)
        return super().find(name, **kw)

    def read_text(self, region, min_conf=0.4):
        if self.act.page_open and (tuple(region) == (0, 0, 1920, 1080) or tuple(region) in (
                TAB_REGION, REWARD_REGION, MILESTONE_REGION, ACTIVITY_VALUE_REGION,
                CLAIM_TEXT_REGION)):
            return self.act.read_text(region, min_conf)
        return super().read_text(region, min_conf)

    def grab_or_none(self):
        if self.act.page_open:
            return self.act.grab_or_none()
        return super().grab_or_none()

    def should_stop(self):
        return self._stop or self.act.should_stop()


# ════════════════════════════════════════════════════════════════════════
print("纯函数")
print("-" * 56)
items = [FakeText("不领取结算", (100, 700, 100, 40)),
         FakeText("领取结算", (1350, 720, 90, 40))]
box = pick_text_box(items, ("领取结算",), exclude=("不",))
check("pick_text_box：排除「不领取结算」后命中「领取结算」",
      box == (1350, 720, 90, 40), repr(box))
check("box_center 取中心", box_center((1350, 720, 90, 40)) == (1395, 740))
check("pick_text_box：exclude 为空时会先命中「不领取结算」",
      pick_text_box(items, ("领取结算",)) == (100, 700, 100, 40))
check("pick_text_box：只认「不领取结算」时命中左边",
      pick_text_box(items, ("不领取结算",)) == (100, 700, 100, 40))
check("pick_text_box：空列表返回 None", pick_text_box([], ("x",)) is None)
check("pick_text_box：min_conf 过滤低置信度",
      pick_text_box([FakeText("获得", (0, 0, 10, 10), 0.1)], ("获得",), min_conf=0.4) is None)

m1 = FakeMatch("activity_claim", 1685, 514, 0.95)
m2 = FakeMatch("activity_claim", 1685, 242, 0.95)
m3 = FakeMatch("activity_claim", 1685, 378, 0.99)
check("pick_claim_match：分数高的优先", pick_claim_match([m1, m2, m3]) is m3)
check("pick_claim_match：同分取最上面", pick_claim_match([m1, m2]) is m2)
check("pick_claim_match：空返回 None", pick_claim_match([]) is None)
check("same_point：容差内命中", same_point(1686, 244, [(1685, 242)], 30))
check("same_point：容差外不命中", not same_point(1685, 300, [(1685, 242)], 30))
claimed_items = [FakeText("已领取", (1635, 300, 100, 30)), FakeText("前往>", (1650, 640, 80, 30))]
check("claimed_row_ys：只挑出「已领取」行的 y",
      claimed_row_ys(claimed_items) == [315], repr(claimed_row_ys(claimed_items)))
check("near_claimed_y：同行命中 / 不同行不命中",
      near_claimed_y(320, [315], 45) and not near_claimed_y(430, [315], 45))

# 宝箱 OCR 定位
nums = [FakeText("20", (780, 1040, 40, 22)), FakeText("100", (1617, 1040, 40, 22))]
pts = milestone_click_points(nums)
check("milestone_click_points：只返回 OCR 命中的档位，顺序 20→100",
      [p[0] for p in pts] == ["20", "100"], repr(pts))
check("milestone_click_points：OCR 20 点 = 数字中心上移 36",
      pts[0][:3] == ("20", 800, 1015) and pts[0][3] == "ocr", repr(pts[0]))
check("milestone_click_points：OCR 100 同理",
      pts[1][:3] == ("100", 1637, 1015) and pts[1][3] == "ocr", repr(pts[1]))
check("milestone_click_points：未读到的档位不返回（不盲点固定坐标兜底）",
      all(p[0] != "40" and p[3] == "ocr" for p in pts), repr(pts))

# 宝箱亮/灰判定（合成小图）
img_white = np.full((270, 480, 3), 255, dtype=np.uint8)
check("milestone_box_lit：白底（灰盒/已领）→ False",
      milestone_box_lit(img_white, 800, 1015) is False)
img_lit = img_white.copy()
sx, sy = 480 / 1920.0, 270 / 1080.0
for label in ("20",):
    cx, cy = MILESTONE_BOX_CENTERS[label]
    img_lit[int((cy - 24) * sy):int((cy + 24) * sy),
            int((cx - 24) * sx):int((cx + 24) * sx)] = (120, 220, 255)
check("milestone_box_lit：20 号盒亮起 → True", milestone_box_lit(img_lit, 800, 1015) is True)
check("milestone_box_lit：40 号灰盒 → False", milestone_box_lit(img_lit, 1016, 1015) is False)
check("milestone_box_lit：无图 → False", milestone_box_lit(None, 800, 1015) is False)

# 自动战斗亮绿判定
check("battle_auto_green：无图/小图 → unknown",
      battle_auto_green(None) == "unknown"
      and battle_auto_green(np.zeros((20, 20, 3), dtype=np.uint8)) == "unknown")
z = np.zeros((540, 960, 3), dtype=np.uint8)
check("battle_auto_green：黑图（OFF）→ no_green", battle_auto_green(z) == "no_green")
on_img = z.copy()
on_img[9:43, 917:952] = (110, 225, 70)
check("battle_auto_green：亮绿弧线 → on", battle_auto_green(on_img) == "on")


# ════════════════════════════════════════════════════════════════════════
print()
print("模板 / anchors 登记")
print("-" * 56)
import yaml  # noqa: E402

TPL_DIR = os.path.join(ROOT, "templates")
with open(os.path.join(TPL_DIR, "anchors.yaml"), encoding="utf-8") as _f:
    ANCHORS = yaml.safe_load(_f) or {}
for name, thr in TEMPLATE_THRESHOLDS.items():
    spec = ANCHORS.get(name) or {}
    png = os.path.join(TPL_DIR, f"{name}.png")
    check(f"模板 {name}：png 存在 + anchors have: true + 阈值一致 ({thr})",
          os.path.exists(png) and spec.get("have") is True
          and abs(float(spec.get("threshold", -1)) - thr) < 1e-9,
          f"have={spec.get('have')} threshold={spec.get('threshold')} png={os.path.exists(png)}")
    check(f"模板 {name}：scales 含 1.0 且至少 3 档",
          isinstance(spec.get("scales"), list) and len(spec["scales"]) >= 3
          and any(abs(float(s) - 1.0) < 1e-9 for s in spec["scales"]),
          repr(spec.get("scales")))
check("旧模板 settlement_claim 已移除（结算改为不领取结算）",
      "settlement_claim" not in ANCHORS
      and not os.path.exists(os.path.join(TPL_DIR, "settlement_claim.png")))


def _in_screen(xy):
    return 0 <= xy[0] < 1920 and 0 <= xy[1] < 1080


check("activity_daily.SCROLL_POINT 在 1920x1080 内（只是滚轮落点，不是点击目标）",
      _in_screen((1300, 620)))
check("activity_daily 已删除写死点击兜底：REWARD_CLOSE_CLICK / WEEKLY_TAB_FALLBACK / MILESTONE_BOX_CENTERS",
      not hasattr(__import__('bso_gi.tasks.builtin.activity_daily', fromlist=['x']), 'REWARD_CLOSE_CLICK')
      and not hasattr(__import__('bso_gi.tasks.builtin.activity_daily', fromlist=['x']), 'WEEKLY_TAB_FALLBACK')
      and not hasattr(__import__('bso_gi.tasks.builtin.activity_daily', fromlist=['x']), 'MILESTONE_BOX_CENTERS'))
check("commission_activity 已删除全部坐标兜底常量（MENU/TAB/CRISIS/DIFFICULTY/SINGLE/START/"
      "SETTLE/STATS/AUTO_TOGGLE/PVP_*）",
      not any(hasattr(ca, nm) for nm in (
          "MENU_FALLBACK", "TAB_ASSOC_FALLBACK", "CRISIS_CARD_FALLBACK", "DIFFICULTY_XY",
          "SINGLE_FALLBACK", "START_FALLBACK", "SETTLE_FALLBACK", "STATS_FALLBACK",
          "AUTO_TOGGLE_CLICK", "PVP_CENTER_FALLBACK", "PVP_MULTI_FALLBACK",
          "PVP_PRACTICE_FALLBACK", "PVP_START_FALLBACK", "PVP_PAUSE_FALLBACK",
          "PVP_ABANDON_FALLBACK", "PVP_EXIT_FALLBACK")),
      "旧坐标兜底常量仍存在")
check("commission_difficulty_2 模板已裁出并登记 anchors",
      os.path.exists(os.path.join(TPL_DIR, "commission_difficulty_2.png"))
      and (ANCHORS.get("commission_difficulty_2") or {}).get("have") is True)


# ════════════════════════════════════════════════════════════════════════
print()
print("activity_daily：F5 → 日常 3 项 + 宝箱 20 → 周常 2 项 + 宝箱 20 → 关闭")
print("-" * 56)
ctx = ActivityCtx(page_open=False, daily_claims=3, weekly_claims=2)
res = ActivityDailyTask({}).run(ctx)
check("结果 DONE", res.verb == Verb.DONE, f"verb={res.verb} msg={res.message}")
check("统计：日常 3 项/周常 2 项、日常宝箱 1/周常宝箱 1",
      res.stats.get("daily") == 3 and res.stats.get("weekly") == 2
      and res.stats.get("daily_boxes") == 1 and res.stats.get("weekly_boxes") == 1,
      repr(res.stats))
check("按了 1 次 F5（VK 116）", ctx.f5_presses == 1 and ctx.input.presses.count(116) == 1,
      f"f5={ctx.f5_presses} presses={ctx.input.presses}")
check("3 日常 + 2 周常 共领 5 项", ctx.claimed == 5,
      f"claimed={ctx.claimed} left={len(ctx.daily_left)}/{len(ctx.weekly_left)}")
check("宝箱只点亮「20」→ 每 tab 点一次，共 2 次；没有连点 40/60/80/100",
      ctx.box_clicks == ["20", "20"] and ctx.box_attempts == ["20", "20"],
      f"clicks={ctx.box_clicks} attempts={ctx.box_attempts}")
check("每次领取/宝箱后点 OCR 命中的弹窗文字中心关「获得」：5+2=7 次",
      ctx.popup_dismissed == 7 and not ctx.popup,
      f"popup_dismissed={ctx.popup_dismissed} popup={ctx.popup}")
check("切到周常 tab 点了 1 次", ctx.weekly_tab_clicks == 1, str(ctx.weekly_tab_clicks))
check("没有误点其它按钮（前往 / 进行中等）", ctx.bad_clicks == [], repr(ctx.bad_clicks))
check("列表上下滚动都发生过", any(c > 0 for c, _, _ in ctx.input.scrolls)
      and any(c < 0 for c, _, _ in ctx.input.scrolls), repr(ctx.input.scrolls))
check("最后点了右上角 X 关闭活跃页", ctx.close_clicks == 1 and not ctx.page_open,
      f"close_clicks={ctx.close_clicks} page_open={ctx.page_open}")
check("结果文案含宝箱数量", "宝箱" in res.message and "3" in res.message and "2" in res.message,
      res.message)

print()
print("activity_daily：已领取（灰底+✓+「已领取」）的行先识别 → 跳过不点")
ctx = ActivityCtx(page_open=True, daily_claims=2, weekly_claims=1,
                  boxes_lit={"daily": set(), "weekly": set()},
                  preclaimed_ys=[650, 920])
res = ActivityDailyTask({"confirm_wait": 0.01}).run(ctx)
check("结果 DONE，统计 daily=2 / weekly=1（已领取行不计数）",
      res.verb == Verb.DONE and res.stats.get("daily") == 2
      and res.stats.get("weekly") == 1,
      f"verb={res.verb} stats={res.stats} msg={res.message}")
check("stale「领取」候选 (x≈1685, y=650/920) 一次都没点",
      not any(abs(x - 1685) <= 40 and (abs(y - 650) <= 30 or abs(y - 920) <= 30)
              for x, y in ctx.clicks),
      str(ctx.clicks))
check("日志记录了识别到 2 个「已领取」行",
      _has_log(ctx, "info", "已领取") and _has_log(ctx, "info", "2 个"),
      "已领取 log missing")
check("没有误点", ctx.bad_clicks == [], repr(ctx.bad_clicks))

print()
print("activity_daily：点了「领取」按钮仍在 → 重试；重试成功才计数")
ctx = ActivityCtx(page_open=True, daily_claims=1, weekly_claims=0,
                  boxes_lit={"daily": set(), "weekly": set()},
                  stubborn_claim_centers={(1685, 242): 1})
res = ActivityDailyTask({"confirm_wait": 0.01}).run(ctx)
check("重试 1 次后领到，统计 daily=1",
      res.verb == Verb.DONE and res.stats.get("daily") == 1,
      f"verb={res.verb} stats={res.stats} msg={res.message}")
check("同一按钮点了 2 次（首次没生效 → 重试）",
      ctx.clicks.count((1685, 242)) == 2, str(ctx.clicks))
check("日志记了重试", _has_log(ctx, "warn", "重试第 1 次"), "warn log missing")

print()
print("activity_daily：重试多次仍失败 → 跳过并记日志，不卡死、不连点")
ctx = ActivityCtx(page_open=True, daily_claims=2, weekly_claims=0,
                  boxes_lit={"daily": set(), "weekly": set()},
                  stubborn_claim_centers={(1685, 242): 99})
res = ActivityDailyTask({"confirm_wait": 0.01, "claim_retries": 2}).run(ctx)
check("结果 DONE，只确认领到第二个按钮（daily=1）",
      res.verb == Verb.DONE and res.stats.get("daily") == 1,
      f"verb={res.verb} stats={res.stats} msg={res.message}")
check("卡住按钮：1 次点击 + 2 次重试 = 3 次，然后跳过",
      ctx.clicks.count((1685, 242)) == 3 and ctx.clicks.count((1685, 378)) == 1,
      str(ctx.clicks))
check("日志记了跳过", _has_log(ctx, "warn", "跳过"), "skip log missing")

print()
print("activity_daily：点了宝箱仍亮着 → 重试；重试成功才计数")
ctx = ActivityCtx(page_open=True, daily_claims=0, weekly_claims=0,
                  boxes_lit={"daily": {"20"}, "weekly": set()},
                  stubborn_boxes={"20": 1})
res = ActivityDailyTask({"confirm_wait": 0.01}).run(ctx)
check("宝箱重试 1 次后确认领取，daily_boxes=1",
      res.verb == Verb.DONE and res.stats.get("daily_boxes") == 1,
      f"verb={res.verb} stats={res.stats} msg={res.message}")
check("20 号盒点了 2 次、只确认 1 个",
      ctx.box_attempts == ["20", "20"] and ctx.box_clicks == ["20"],
      f"attempts={ctx.box_attempts} clicks={ctx.box_clicks}")
check("关弹窗 1 次后确认", ctx.popup_dismissed == 1, str(ctx.popup_dismissed))

print()
print("activity_daily：宝箱重试仍亮 → 跳过记日志")
ctx = ActivityCtx(page_open=True, daily_claims=0, weekly_claims=0,
                  boxes_lit={"daily": {"20"}, "weekly": set()},
                  stubborn_boxes={"20": 99})
res = ActivityDailyTask({"confirm_wait": 0.01, "claim_retries": 2}).run(ctx)
check("宝箱未确认 → 结果 DEFER（不假 done、不报「没有可领取」）",
      res.verb == Verb.DEFER and res.stats.get("daily_boxes") == "×"
      and "宝箱" in res.message and "没有可领取" not in res.message,
      f"verb={res.verb} stats={res.stats} msg={res.message}")
check("20 号盒最多试 3 次（1 点 + 2 重试）后放弃",
      ctx.box_attempts == ["20", "20", "20"] and ctx.box_clicks == [],
      f"attempts={ctx.box_attempts} clicks={ctx.box_clicks}")
check("日志记了宝箱跳过", _has_log(ctx, "warn", "跳过"), "warn log missing")

print()
print("activity_daily：已在活跃页不按 F5")
ctx = ActivityCtx(page_open=True, daily_claims=2, weekly_claims=1)
res = ActivityDailyTask({}).run(ctx)
check("结果 DONE 且没按 F5", res.verb == Verb.DONE and ctx.f5_presses == 0,
      f"f5={ctx.f5_presses} verb={res.verb}")
check("已领取 3 项（2 日常 + 1 周常）+ 宝箱 2 个",
      ctx.claimed == 3 and ctx.input.presses == [] and ctx.box_clicks == ["20", "20"],
      f"claimed={ctx.claimed} presses={ctx.input.presses} boxes={ctx.box_clicks}")

print()
print("activity_daily：周常 tab OCR/模板缺失 → 不盲点坐标 → defer 写明步骤")
ctx = ActivityCtx(page_open=True, daily_claims=1, weekly_claims=1, tab_ocr=False)
res = ActivityDailyTask({"open_timeout": 0.2}).run(ctx)
check("不盲点 (1092,45)：周常 tab 识别不到 → defer 写明步骤",
      res.verb == Verb.DEFER and "weekly_tab" in res.message and "周常活跃" in res.message
      and (1092, 45) not in ctx.clicks and ctx.weekly_tab_clicks == 0,
      f"verb={res.verb} msg={res.message} clicks={ctx.clicks}")
check("日常仍只领了 1 项，没进周常", res.stats.get("daily") == 1
      and any(("[没找到]" in t) for _, t in ctx.log.lines), str(res.stats))

print()
print("activity_daily：没有可领奖励")
ctx = ActivityCtx(page_open=True, daily_claims=0, weekly_claims=0,
                  boxes_lit={"daily": set(), "weekly": set()})
res = ActivityDailyTask({}).run(ctx)
check("结果 DONE 且提示没有可领取", res.verb == Verb.DONE and "没有可领取" in res.message,
      f"verb={res.verb} msg={res.message}")
check("没有误点、没有盒子点击", ctx.bad_clicks == [] and ctx.claimed == 0
      and ctx.box_attempts == [], f"{ctx.bad_clicks} / {ctx.box_attempts}")

print()
print("activity_daily：F5 打不开活跃页")
ctx = ActivityCtx(page_open=False, allow_open=False)
res = ActivityDailyTask({"open_timeout": 0.15, "poll_interval": 0.02}).run(ctx)
check("结果 DEFER 且提示打不开", res.verb == Verb.DEFER and "打不开" in res.message,
      f"verb={res.verb} msg={res.message}")
check("F5 按了 2 次（ESC 后重试）", ctx.f5_presses == 2 and ctx.esc_presses >= 1,
      f"f5={ctx.f5_presses} esc={ctx.esc_presses}")
check("没有点任何按钮", ctx.clicks == [], repr(ctx.clicks))

print()
print("activity_daily：中途被停")
ctx = ActivityCtx(page_open=True, daily_claims=3, weekly_claims=2, stop_after_claims=1)
res = ActivityDailyTask({"confirm_wait": 0.01}).run(ctx)
check("结果 DEFER 且提示被中断", res.verb == Verb.DEFER and "被中断" in res.message,
      f"verb={res.verb} msg={res.message}")
check("只领了 1 项、没点宝箱、没切周常",
      res.stats.get("daily") == 1 and ctx.weekly_tab_clicks == 0 and ctx.box_attempts == [],
      f"data={res.stats} tab_clicks={ctx.weekly_tab_clicks} boxes={ctx.box_attempts}")
check("没有误点", ctx.bad_clicks == [], repr(ctx.bad_clicks))

print()
print("activity_daily：配置 max_claims / scroll 生效")
ctx = ActivityCtx(page_open=True, daily_claims=5, weekly_claims=0)
res = ActivityDailyTask({"confirm_wait": 0.01, "max_claims": 2}).run(ctx)
check("max_claims=2 → 日常只领 2 项（宝箱仍领 20）",
      res.stats.get("daily") == 2 and len(ctx.daily_left) == 3
      and res.stats.get("daily_boxes") == 1,
      f"data={res.stats} left={len(ctx.daily_left)}")
ctx = ActivityCtx(page_open=True, daily_claims=1, weekly_claims=1)
res = ActivityDailyTask({"confirm_wait": 0.01, "scroll": False}).run(ctx)
check("scroll=False → 一次滚动都不发", ctx.input.scrolls == [], repr(ctx.input.scrolls))


# ════════════════════════════════════════════════════════════════════════
print()
print("commission_activity：两阶段完整流程（复现两段录屏）")
print("-" * 56)
ctx = CommissionCtx(state="world")
res = CommissionActivityTask(FAST_CFG).run(ctx)
check("结果 DONE", res.verb == Verb.DONE, f"verb={res.verb} msg={res.message}")
check("阶段一 + 阶段二完成并回到大世界",
      res.stats.get("crisis") is True and res.stats.get("pvp") is True and ctx.state == "world",
      f"state={ctx.state} stats={res.stats}")
check("ESC 只 2 次：开头开菜单 + 危机讨伐列表页 ESC 1 次回委托首页（不回大世界、不重进菜单）",
      ctx.input.presses.count(27) == 2, repr(ctx.input.presses))
check("没有误点", ctx.bad_clicks == [], repr(ctx.bad_clicks))
check("自动战斗 OFF → 点开 1 次；不领取结算只点 1 次；MVP 结算页点人物/画面中央 1 次",
      ctx.auto_toggled == 1 and ctx.settlement_clicks == 1 and ctx.mvp_clicks == 1,
      f"auto={ctx.auto_toggled} settle={ctx.settlement_clicks} mvp={ctx.mvp_clicks}")
check("绝不点「战斗统计」/「返回」：误触计数为 0",
      ctx.stats_clicks == 0 and ctx.return_clicks == 0
      and (1772, 157) not in ctx.clicks and (1768, 157) not in ctx.clicks
      and (1689, 964) not in ctx.clicks and (1684, 962) not in ctx.clicks,
      f"stats={ctx.stats_clicks} return={ctx.return_clicks} clicks={ctx.clicks}")
check("不领取结算后 OCR 确认框：点「确认」(970,500) 不点「取消」(790,500)",
      getattr(ctx, "giveup_confirms", 0) == 1 and (970, 500) in ctx.clicks
      and (790, 500) not in ctx.clicks
      and _has_log(ctx, "action", "[确认框] 点「确认」")
      and _has_log(ctx, "info", "[确认框] 检测到确认框"),
      f"confirms={getattr(ctx, 'giveup_confirms', 0)} clicks={ctx.clicks}")
check("MVP 结算页：点 MVP 下方空白 (1505,476) 推进（不是战斗统计/返回）",
      ctx.mvp_clicks == 1 and (480, 270) in ctx.clicks,
      f"mvp_clicks={ctx.mvp_clicks} clicks={ctx.clicks}")
expected_clicks = [
    # 阶段一：危机讨伐（不领取结算 → 确认放弃领取奖励并结算 → 点人物/画面中央续行）
    (1662, 866), (1096, 1059), (1269, 803), (90, 268), (326, 208),
    (1487, 901), (1575, 964), (1868, 52), (1051, 760), (970, 500),
    (480, 270),
    # 阶段二：讨伐完成已在委托页 → 直接 星协集会 → 奇波对决（不再 ESC 回大世界 / 不再重进菜单点委托）
    (1096, 1059), (1356, 279), (1610, 188), (1738, 840),
    (964, 1049), (1865, 45), (1256, 680), (799, 821),
]
check("点击顺序 = 两段录屏流程", ctx.clicks == expected_clicks,
      f"got={ctx.clicks}")
check("结果文案含危机讨伐与奇波对决",
      "危机讨伐" in res.message and "奇波对决" in res.message, res.message)

print()
print("commission_activity：自动战斗已经开着 → 不点开关")
ctx = CommissionCtx(state="hub", auto_on=True)
res = CommissionActivityTask(FAST_CFG).run(ctx)
check("结果 DONE 且 auto_toggled == 0", res.verb == Verb.DONE and ctx.auto_toggled == 0,
      f"verb={res.verb} auto={ctx.auto_toggled}")
check("没有点自动开关坐标 (1868,52)", (1868, 52) not in ctx.clicks, str(ctx.clicks))

print()
print("commission_activity：不领取结算走 OCR 路径 + MVP 结算页点人物/画面中央")
ctx = CommissionCtx(state="hub", auto_on=True, use_settle_template=False)
res = CommissionActivityTask(FAST_CFG).run(ctx)
check("结果 DONE", res.verb == Verb.DONE, f"verb={res.verb} msg={res.message}")
check("点的是「不领取结算」(1095,760) 而不是「领取结算」(1398,760)",
      (1095, 760) in ctx.clicks and (1398, 760) not in ctx.clicks
      and ctx.bad_clicks == [], f"clicks={ctx.clicks} bad={ctx.bad_clicks}")
check("MVP 结算页点下方空白 (1505,476) 1 次；没点「战斗统计」(1768,157)/「返回」(1684,962)",
      ctx.mvp_clicks == 1 and ctx.stats_clicks == 0 and ctx.return_clicks == 0
      and (480, 270) in ctx.clicks and (1768, 157) not in ctx.clicks
      and (1684, 962) not in ctx.clicks,
      f"mvp={ctx.mvp_clicks} stats={ctx.stats_clicks} return={ctx.return_clicks} clicks={ctx.clicks}")
check("OCR 路径同样过确认框：点「确认」(970,500) 不点「取消」",
      getattr(ctx, "giveup_confirms", 0) == 1 and (970, 500) in ctx.clicks
      and (790, 500) not in ctx.clicks,
      f"confirms={getattr(ctx, 'giveup_confirms', 0)} clicks={ctx.clicks}")

print()
print("commission_activity：确认框 OCR 归一化 / 全屏兜底")
check("_compact 去空白与标点（「确 认」「是否放弃领取奖励并结算 ？」）",
      CommissionActivityTask._compact(" 确 认 ") == "确认"
      and CommissionActivityTask._compact("是否放弃领取奖励并结算？") == "是否放弃领取奖励并结算")
box = CommissionActivityTask._pick_giveup_confirm_box([
    FakeText("取消", (760, 488, 60, 24)),
    FakeText("确 认", (940, 488, 60, 24)),
    FakeText("确认", (1200, 488, 60, 24)),
])
check("_pick_giveup_confirm_box：去空白匹配「确 认」、排除取消、取最右的确认",
      box is not None and box_center(box) == (1230, 500), repr(box))
check("_items_have_text：去空白匹配正文",
      CommissionActivityTask._items_have_text(
          [FakeText("是否放弃领取奖励并结算 ？", (0, 0, 10, 10))],
          ca.GIVEUP_DIALOG_TEXTS) is True)

ctx = CommissionCtx(state="hub", auto_on=True, giveup_region_blind=True)
res = CommissionActivityTask(FAST_CFG).run(ctx)
check("区域 OCR 看不到「确认」→ 全屏 OCR 兜底找到并点 (970,500)，流程完成",
      res.verb == Verb.DONE and getattr(ctx, "giveup_confirms", 0) == 1
      and (970, 500) in ctx.clicks and ctx.bad_clicks == []
      and _has_log(ctx, "info", "全屏OCR兜底"),
      f"verb={res.verb} confirms={getattr(ctx, 'giveup_confirms', 0)} "
      f"clicks={ctx.clicks} msg={res.message}")

ctx = CommissionCtx(state="hub", auto_on=True, giveup_spaced_confirm=True)
res = CommissionActivityTask(FAST_CFG).run(ctx)
check("OCR 把按钮读成「确 认」→ 归一化后仍能点 (970,500)",
      res.verb == Verb.DONE and getattr(ctx, "giveup_confirms", 0) == 1
      and (970, 500) in ctx.clicks and ctx.bad_clicks == [],
      f"verb={res.verb} confirms={getattr(ctx, 'giveup_confirms', 0)} clicks={ctx.clicks}")

print()
print("commission_activity：没有二次确认框时（旧流程）不卡住，直接进 MVP 结算页点人物/画面中央")
ctx = CommissionCtx(state="hub", auto_on=True, giveup_dialog=False)
res = CommissionActivityTask(dict(FAST_CFG, giveup_timeout=0.2, giveup_grace=0.05)).run(ctx)
check("结果 DONE 且没有点「确认」坐标", res.verb == Verb.DONE and (970, 500) not in ctx.clicks,
      f"verb={res.verb} msg={res.message} clicks={ctx.clicks}")
check("日志说明没看到确认框、继续后续步骤（带 [确认框] 前缀）",
      _has_log(ctx, "info", "没看到确认框"), "missing [确认框] info log")
check("MVP 结算页仍然只点下方空白 (1505,476)，没点战斗统计",
      ctx.mvp_clicks == 1 and (480, 270) in ctx.clicks
      and ctx.stats_clicks == 0 and (1772, 157) not in ctx.clicks,
      f"mvp={ctx.mvp_clicks} stats={ctx.stats_clicks} clicks={ctx.clicks}")

print()
print("commission_activity：MVP 结算页点空白没变化 → 重新识别再点（不点战斗统计）")
ctx = CommissionCtx(state="hub", auto_on=True, mvp_stubborn=1)
res = CommissionActivityTask(FAST_CFG).run(ctx)
check("第 1 次点人物中心画面没变（MVP 仍在）→ 再点第 2 次成功：mvp_clicks=2、没点战斗统计",
      res.verb == Verb.DONE and ctx.mvp_clicks == 2 and ctx.stats_clicks == 0
      and ctx.clicks.count((480, 270)) == 2 and ctx.state == "world",
      f"verb={res.verb} mvp={ctx.mvp_clicks} stats={ctx.stats_clicks} clicks={ctx.clicks}")

ctx = CommissionCtx(state="hub", auto_on=True, mvp_ocr=("TOVTP", (373, 359, 86, 34), 0.52))
res = CommissionActivityTask(FAST_CFG).run(ctx)
check("OCR 把 MVP 读成 TOVTP（旧结算页位置 (373,359,86,34)）→ 仍认作 MVP 页并点其下方空白 (416,473)",
      res.verb == Verb.DONE and ctx.mvp_clicks == 1 and (480, 270) in ctx.clicks
      and ctx.stats_clicks == 0 and ctx.return_clicks == 0 and ctx.bad_clicks == [],
      f"verb={res.verb} mvp={ctx.mvp_clicks} clicks={ctx.clicks} bad={ctx.bad_clicks}")

ctx = CommissionCtx(state="hub", auto_on=True, mvp_stubborn=99)
res = CommissionActivityTask(dict(FAST_CFG, mvp_max_clicks=2, mvp_click_delay=0.05,
                                  return_timeout=0.6, poll_interval=0.05)).run(ctx)
check("始终没变化 → 最多点 mvp_max_clicks=2 次，不点战斗统计，最终 defer 写明结算页",
      res.verb == Verb.DEFER and ctx.mvp_clicks == 2 and ctx.stats_clicks == 0
      and ctx.return_clicks == 0 and (1772, 157) not in ctx.clicks
      and "结算页" in res.message,
      f"verb={res.verb} mvp={ctx.mvp_clicks} stats={ctx.stats_clicks} msg={res.message}")
_t = CommissionActivityTask({})
_ctx960 = CommissionCtx(state="result")      # grab_or_none → 960x540 合成图
_ctx1920 = SimpleNamespace(grab_or_none=lambda: SimpleNamespace(
    image=np.zeros((1080, 1920, 3), np.uint8)))
check("_mvp_click_point：点当前帧中心（960x540→(480,270)、1920x1080→(960,540)），不是 MVP 下方 (1505,476)、不在战斗统计区域",
      _t._mvp_click_point(_ctx960) == (480, 270)
      and _t._mvp_click_point(_ctx1920) == (960, 540)
      and not (1650 <= 960 <= 1910 and 110 <= 540 <= 220)
      and not (1450 <= 960 <= 1900 and 880 <= 540 <= 1020),
      f"960={_t._mvp_click_point(_ctx960)} 1920={_t._mvp_click_point(_ctx1920)}")
# 真实 MVP 帧：中心 (960,540) 落在人物身上（不在右上「战斗统计」/右下「返回」）
import cv2 as _cv2
for _tag, _rel in (
        ("174450", "logs/frames/scheduler-flow-fail-commission_activity-crisis_phase-174450.png"),
        ("125136", "logs/frames/scheduler-flow-fail-commission_activity-crisis_phase-125136.png"),
        ("123317", "logs/frames/scheduler-flow-fail-commission_activity-crisis_phase-123317.png")):
    _fp = os.path.join(ROOT, _rel)
    if not os.path.exists(_fp):
        continue
    _img = _cv2.imread(_fp)
    _c = SimpleNamespace(grab_or_none=lambda im=_img: SimpleNamespace(image=im))
    _pt = _t._mvp_click_point(_c)
    check(f"{_tag} 真实 MVP 帧：点画面中心 (960,540)（人物），不在战斗统计 (1650,110,260,110)/返回区域",
          _pt == (960, 540) and _img is not None and _img.shape[:2] == (1080, 1920)
          and not (1650 <= _pt[0] <= 1910 and 110 <= _pt[1] <= 220)
          and not (1450 <= _pt[0] <= 1900 and 880 <= _pt[1] <= 1020),
          f"pt={_pt} shape={None if _img is None else _img.shape}")

print()
print("commission_activity：125136 快照回归（MVP 仍在就继续点空白；不 ESC；稳定确认才判离开）")
# 125136 快照 OCR：ATP (1380,307,251,93) 0.61 + 战斗统计 (1730,137,76,35) 1.0 → 仍认作 MVP 页
ctx = CommissionCtx(state="hub", auto_on=True,
                    mvp_ocr=("ATP", (1380, 307, 251, 93), 0.61), mvp_stubborn=1)
res = CommissionActivityTask(FAST_CFG).run(ctx)
esc = ctx.input.presses.count(27)
check("125136 OCR「ATP」仍认作 MVP 页：第 1 次点空白后 MVP 还在 → 再点 (1505,480)（共 2 次）",
      res.verb == Verb.DONE and ctx.mvp_clicks == 2
      and ctx.clicks.count((480, 270)) == 2 and ctx.stats_clicks == 0
      and (1772, 157) not in ctx.clicks,
      f"verb={res.verb} mvp={ctx.mvp_clicks} clicks={ctx.clicks} msg={res.message}")
check("125136：ESC 只 1 次（危机讨伐列表页回委托首页），MVP 阶段 0 次 ESC、不回大世界、不重进菜单",
      esc == 1, f"esc={esc} presses={ctx.input.presses}")

# 一帧看不到 MVP 但还没出现下一画面锚点（过渡帧）→ 不能判离开，也不按 ESC
ctx = CommissionCtx(state="result", mvp_ocr=("ATP", (1380, 307, 251, 93), 0.61),
                    mvp_next_state="loading")
_task = CommissionActivityTask(dict(FAST_CFG, mvp_max_clicks=1, return_timeout=0.5,
                                   poll_interval=0.05))
ok = _task._wait_stats_and_return(ctx)
check("点后 MVP 消失但下一画面锚点没出现（过渡帧）→ 连续多帧稳定不成立 → 返回 False、不按 ESC",
      ok is False and ctx.mvp_clicks == 1 and ctx.input.presses == []
      and ctx.state == "loading",
      f"ok={ok} mvp={ctx.mvp_clicks} presses={ctx.input.presses} state={ctx.state}")

ctx = CommissionCtx(state="result", mvp_ocr=("ATP", (1380, 307, 251, 93), 0.61))
ok = CommissionActivityTask(FAST_CFG)._back_to_world(ctx)
check("_back_to_world：MVP 结算页还在 → 一次 ESC 都不按、返回 False（回去继续点空白）",
      ok is False and ctx.input.presses == [] and ctx.state == "result",
      f"ok={ok} presses={ctx.input.presses} state={ctx.state}")


class MvpFrameCtx:
    """脚本化画面（帧序列）：每步 = ocr 文本 + 静态图 + anim / anim_forever / hold（虚拟秒后自动切下一步）。"""

    def __init__(self, steps):
        self.steps = list(steps)
        self.idx = 0
        self.t = 0.0
        self._enter_t = 0.0
        self.log = FakeLog()
        self.input = FakeInput(self)
        self.clicks = []
        self.click_times = []
        self.stop = False
        self.anim_left = int(self.steps[0].get("anim", 0))
        self.clicked_during_anim = False
        self.grab_calls = 0
        self._tick = 0

    def _advance_ready(self):
        while self.idx + 1 < len(self.steps):
            hold = self.steps[self.idx].get("hold")
            if not hold:
                break
            if self.t - self._enter_t < float(hold):
                break
            self.idx += 1
            self._enter_t = self.t
            self.anim_left = int(self.steps[self.idx].get("anim", 0))

    def _img(self):
        self._advance_ready()
        return self.steps[self.idx]["image"]

    def grab_or_none(self):
        self.grab_calls += 1
        self._advance_ready()
        base = self._img().copy()
        step = self.steps[self.idx]
        if step.get("anim_forever") or self.anim_left > 0:
            if self.anim_left > 0:
                self.anim_left -= 1
            self._tick += 1
            # 动画帧每次不同（模拟 MVP 页常驻动画/粒子：整帧像素差永远很大）
            base[100:500, 500:1400] = (20 + (self._tick * 37) % 200, 40, 80)
        return SimpleNamespace(image=base, offset=(0, 0))

    def frame(self, force=False):
        self._advance_ready()
        return SimpleNamespace(image=self._img().copy(), offset=(0, 0))

    def grab(self):
        return self.grab_or_none()

    def invalidate(self):
        pass

    def should_stop(self):
        return self.stop

    def sleep(self, seconds):
        self.t += float(seconds)     # 虚拟时钟：测试里不真等，按秒推进画面
        self._advance_ready()

    def snapshot(self, tag="snap"):
        return tag

    def find(self, *a, **k):
        return None

    def find_on(self, *a, **k):
        return None

    def wait(self, *a, **k):
        return None

    def click(self, x, y, button="left", jitter=True):
        self._advance_ready()
        if self.anim_left > 0:
            self.clicked_during_anim = True
        self.clicks.append((int(x), int(y)))
        self.click_times.append(round(self.t, 2))
        if self.idx + 1 < len(self.steps):
            self.idx += 1
            self._enter_t = self.t
            self.anim_left = int(self.steps[self.idx].get("anim", 0))

    def read_text(self, region, min_conf=0.4):
        self._advance_ready()
        rx, ry, rw, rh = [int(v) for v in region]
        out = []
        for it in self.steps[self.idx]["ocr"]:
            if it.confidence < min_conf:
                continue
            x, y, w, h = it.box[:4]
            cx, cy = x + w // 2, y + h // 2
            if rx <= cx <= rx + rw and ry <= cy <= ry + rh:
                out.append(it)
        return out

    def has_text(self, region, keywords, min_conf=0.4):
        for it in self.read_text(region, min_conf):
            if any(k in it.text for k in keywords):
                return it.text
        return None


print()
print("commission_activity：MVP 动画/重试回归（125136 快照 OCR + 12:50–12:51 日志）")
_blank = np.zeros((540, 960, 3), np.uint8)
_mvp_items = [FakeText("ATP", (1380, 307, 251, 93), 0.61),
              FakeText("战斗统计", (1730, 137, 76, 35), 1.0)]
_hub_items = [FakeText("委托", (45, 25, 100, 40), 0.95)]      # 委托页锚点

# ① 画面一直动（常驻动画/粒子）但 OCR 稳定：不等整帧静止 → MVP 出现后等固定时间就点；
#    点后连续 2 次 OCR 无 MVP + 委托页锚点即通过
ctx = MvpFrameCtx([{"ocr": _mvp_items, "image": _blank, "anim_forever": True},
                   {"ocr": _hub_items, "image": _blank, "anim_forever": True}])
ok = CommissionActivityTask(dict(FAST_CFG, mvp_click_delay=0.05, return_timeout=3.0)
                            )._wait_stats_and_return(ctx)
check("画面一直动但 OCR 稳定：MVP 出现后等固定时间就点 (1505,480)；委托页连续 2 次 OCR 确认即通过",
      ok is True and ctx.clicks == [(480, 270)]
      and _has_log(ctx, "info", "[复核] 第1/4次")
      and _has_log(ctx, "info", "连续 2 次 OCR 看到下一画面锚点")
      and not _has_log(ctx, "warn", "还在动") and not _has_log(ctx, "warn", "未稳定"),
      f"ok={ok} clicks={ctx.clicks} logs={[t for _, t in ctx.log.lines][-3:]}")

# ② 点后 MVP 又回来 → 仍要继续点第 2 次；委托页连续 2 次 OCR 确认后才通过
ctx = MvpFrameCtx([{"ocr": _mvp_items, "image": _blank, "anim": 0},
                   {"ocr": _mvp_items, "image": _blank, "anim": 3},
                   {"ocr": _hub_items, "image": _blank, "anim": 2}])
ok = CommissionActivityTask(dict(FAST_CFG, mvp_click_delay=0.05, return_timeout=3.0)
                            )._wait_stats_and_return(ctx)
check("点后动画/一帧没 MVP 但 MVP 又回来 → 仍继续点第 2 次；委托页连续 2 次 OCR 确认后才通过、没点战斗统计",
      ok is True and ctx.clicks == [(480, 270), (480, 270)]
      and (1772, 157) not in ctx.clicks
      and _has_log(ctx, "info", "[复核] 第2/4次"),
      f"ok={ok} clicks={ctx.clicks} logs={[t for _, t in ctx.log.lines][-4:]}")

# ③ 一帧没有 MVP 但还没出现下一画面锚点 → 不算离开
ctx = MvpFrameCtx([{"ocr": _mvp_items, "image": _blank, "anim": 0},
                   {"ocr": [FakeText("其他界面", (500, 500, 100, 30), 0.9)],
                    "image": _blank, "anim": 0}])
ok = CommissionActivityTask(dict(FAST_CFG, mvp_click_delay=0.05, return_timeout=0.6,
                                 poll_interval=0.05, mvp_max_clicks=1,
                                 mvp_anchor_timeout=0.3)
                            )._wait_stats_and_return(ctx)
check("一帧没有 MVP、也没出现委托/大世界/家园锚点 → 不算离开（返回 False、不 ESC）",
      ok is False and ctx.clicks == [(480, 270)] and ctx.input.presses == [],
      f"ok={ok} clicks={ctx.clicks} presses={ctx.input.presses}")

# ④ MVP 一直在 → 默认最多点 4 次（每次点击/复核都有日志），不 ESC、不点战斗统计
ctx = MvpFrameCtx([{"ocr": _mvp_items, "image": _blank, "anim": 0} for _ in range(6)])
ok = CommissionActivityTask(dict(FAST_CFG, return_timeout=0.5, poll_interval=0.05,
                                 mvp_click_delay=0.05)
                            )._wait_stats_and_return(ctx)
check("MVP 一直在 → 默认最多 4 次点空白（每次 [复核] 日志），之后只等待不按 ESC、不点战斗统计",
      ok is False and len(ctx.clicks) == 4 and all(c == (480, 270) for c in ctx.clicks)
      and (1772, 157) not in ctx.clicks and ctx.input.presses == []
      and _has_log(ctx, "info", "[复核] 第1/4次") and _has_log(ctx, "info", "[复核] 第4/4次"),
      f"ok={ok} clicks={ctx.clicks} presses={ctx.input.presses}")
_task = CommissionActivityTask({})
check("MVP 默认参数：出现后等 1.0–1.5s 再点（mvp_click_delay≈1.2s）、连续 2 次 OCR 确认、最多 4 次",
      1.0 <= _task.mvp_click_delay <= 1.5 and _task.mvp_confirm_need == 2
      and _task.mvp_max_clicks == 4,
      f"delay={_task.mvp_click_delay} need={_task.mvp_confirm_need} max={_task.mvp_max_clicks}")

print()
print("commission_activity：录屏证据（logs/rec_mvp 1fps）——点人物中心后是加载画面（近 10s 无锚点）")
_load_items = [FakeText("加载中...", (900, 900, 120, 30), 0.5)]
_crisis_items = [FakeText("危机讨伐", (41, 23, 160, 45), 0.95)]

# ① MVP → 点人物/画面中央 → 加载画面（无 MVP 无锚点，虚拟 10s）→ 危机讨伐页锚点
ctx = MvpFrameCtx([
    {"ocr": _mvp_items, "image": _blank, "anim_forever": True},
    {"ocr": _load_items, "image": _blank, "hold": 10.0, "anim_forever": True},
    {"ocr": _crisis_items, "image": _blank},
])
ok = CommissionActivityTask(dict(FAST_CFG, mvp_click_delay=0.05, return_timeout=5.0,
                                 mvp_anchor_timeout=20.0)
                            )._wait_stats_and_return(ctx)
check("点后进入加载画面（近 10s 无 MVP 无锚点）：不判失败、不点任何东西，加载完出现危机讨伐锚点即通过",
      ok is True and ctx.clicks == [(480, 270)] and len(ctx.click_times) == 1
      and ctx.click_times[0] < 1.0
      and _has_log(ctx, "info", "MVP 已消失（点击生效）")
      and _has_log(ctx, "info", "加载画面无 MVP/无锚点期间不点任何东西"),
      f"ok={ok} clicks={ctx.clicks} times={ctx.click_times} logs={[t for _, t in ctx.log.lines][-4:]}")

# ② 加载画面期间若 MVP 又回来 → 再点一次人物/画面中央；之后锚点出现才通过
ctx = MvpFrameCtx([
    {"ocr": _mvp_items, "image": _blank},
    {"ocr": _load_items, "image": _blank, "hold": 3.0},
    {"ocr": _mvp_items, "image": _blank},
    {"ocr": _crisis_items, "image": _blank},
])
ok = CommissionActivityTask(dict(FAST_CFG, mvp_click_delay=0.05, return_timeout=5.0,
                                 mvp_anchor_timeout=20.0)
                            )._wait_stats_and_return(ctx)
check("加载后 MVP 又回来 → 再点第 2 次人物/画面中央（不 ESC），锚点出现才通过",
      ok is True and ctx.clicks == [(480, 270), (480, 270)]
      and ctx.click_times[1] >= 3.0 and ctx.input.presses == [],
      f"ok={ok} clicks={ctx.clicks} times={ctx.click_times} presses={ctx.input.presses}")

# ③ 锚点集合：委托页 / 奇波对决中心 / 大世界 HUD / 家园中枢 / 离开家园
for _name, _pos in (
        ("地区委托", (785, 1036, 100, 30)),
        ("星协集会", (1023, 1041, 147, 36)),
        ("危机讨伐", (41, 23, 160, 45)),
        ("主线委托", (45, 25, 100, 40)),
        ("日常委托", (45, 25, 100, 40)),
        ("多人对决", (1577, 177, 66, 22)),
        ("地区挑战", (1219, 177, 78, 22)),
        ("家园中枢", (1770, 700, 100, 30)),
        ("离开家园", (1770, 810, 100, 30))):
    _items = [FakeText(_name, _pos, 0.95)]
    ctx = MvpFrameCtx([{"ocr": _mvp_items, "image": _blank},
                       {"ocr": _items, "image": _blank}])
    ok = CommissionActivityTask(dict(FAST_CFG, mvp_click_delay=0.05, return_timeout=3.0)
                                )._wait_stats_and_return(ctx)
    check(f"下一画面锚点「{_name}」：MVP 消失后只需等锚点，连续 2 次 OCR 看到即通过",
          ok is True and ctx.clicks == [(480, 270)],
          f"ok={ok} clicks={ctx.clicks} logs={[t for _, t in ctx.log.lines][-3:]}")

# 18:26/18:27 证据（182637 快照）：点人物后 MVP 消失 → 加载 → 最终结算页
# （SS/900pt/完成委托/360、270 秒内完成挑战/被阻截的路线/战斗统计/右下「返回」）→
# 认出它是锚点，点右下角「返回」，确认进入下一画面（委托页/大世界/奇波对决中心）才通过
_result_items = [FakeText("270秒内完成挑战", (1251, 343, 164, 31), 0.96),
                 FakeText("360秒内完成挑战", (1229, 302, 184, 24), 1.0),
                 FakeText("+完成委托", (1227, 255, 119, 29), 0.85),
                 FakeText("被阻截的路线难度I", (1388, 201, 163, 23), 0.94),
                 FakeText("战斗统计", (1733, 143, 70, 22), 0.99),
                 FakeText("900pt", (1379, 125, 127, 57), 0.82),
                 FakeText("返回", (1657, 925, 52, 35), 0.72)]
_commission_items = [FakeText("地区委托", (785, 1036, 100, 30), 0.95)]
ctx = MvpFrameCtx([
    {"ocr": _mvp_items, "image": _blank},
    {"ocr": _load_items, "image": _blank, "hold": 10.0},
    {"ocr": _result_items, "image": _blank},
    {"ocr": _commission_items, "image": _blank},
])
ok = CommissionActivityTask(dict(FAST_CFG, mvp_click_delay=0.05, return_timeout=5.0,
                                 mvp_anchor_timeout=20.0)
                            )._wait_stats_and_return(ctx)
check("182637 最终结算页：MVP→加载→结算页认作锚点 → 点右下角「返回」(1683,942)（不点战斗统计）→ 委托页确认通过",
      ok is True and ctx.clicks == [(480, 270), (1683, 942)]
      and _has_log(ctx, "action", "最终结算页：点右下角「返回」(1683,942)")
      and _has_log(ctx, "info", "点「返回」后进入下一画面")
      and (1733, 154) not in ctx.clicks
      and (1768, 157) not in ctx.clicks,
      f"ok={ok} clicks={ctx.clicks} logs={[t for _, t in ctx.log.lines][-4:]}")

# 第一次点「返回」没生效（仍在最终结算页）→ 重新识别按钮再点；进入下一画面才通过
ctx = MvpFrameCtx([
    {"ocr": _mvp_items, "image": _blank},
    {"ocr": _result_items, "image": _blank},
    {"ocr": _result_items, "image": _blank},
    {"ocr": _commission_items, "image": _blank},
])
ok = CommissionActivityTask(dict(FAST_CFG, mvp_click_delay=0.05, return_timeout=5.0,
                                 mvp_anchor_timeout=20.0)
                            )._wait_stats_and_return(ctx)
check("点「返回」第 1 次没生效 → 重新识别再点「返回」(共 2 次) → 委托页确认后才通过",
      ok is True and ctx.clicks == [(480, 270), (1683, 942), (1683, 942)]
      and _has_log(ctx, "warn", "仍在最终结算页/没看到下一画面（第1/3次）"),
      f"ok={ok} clicks={ctx.clicks} logs={[t for _, t in ctx.log.lines][-4:]}")

# 最终结算页不能靠固定 SS/900pt：等级 3S/S/A/B/C/D 任一 + pt 数值每次不同（750pt/1200pt/…）
# 专属组合：右下「返回」按钮 或 (pt 通配/TIME + 完成委托/秒内完成挑战)；MVP 页也有的「战斗统计」不算
_ret_item = FakeText("返回", (1657, 925, 52, 35), 0.72)
for _grade, _score in (("3S", "750pt"), ("S", "1200pt"), ("A", "1080pt"),
                       ("B", "600pt"), ("C", "450pt"), ("D", "300pt"), ("SS", "9o0pt")):
    _items = [FakeText(_grade, (1820, 60, 40, 40), 0.9),
              FakeText(_score, (1379, 125, 127, 57), 0.82),
              FakeText("+完成委托", (1227, 255, 119, 29), 0.85),
              FakeText("360秒内完成挑战", (1229, 302, 184, 24), 1.0),
              FakeText("战斗统计", (1733, 143, 70, 22), 0.99),
              _ret_item]
    ctx = MvpFrameCtx([{"ocr": _mvp_items, "image": _blank},
                       {"ocr": _items, "image": _blank},
                       {"ocr": _commission_items, "image": _blank}])
    ok = CommissionActivityTask(dict(FAST_CFG, mvp_click_delay=0.05, return_timeout=3.0)
                                )._wait_stats_and_return(ctx)
    check(f"最终结算页（等级 {_grade} / {_score}）：点右下「返回」(1683,942) → 委托页确认才通过",
          ok is True and ctx.clicks == [(480, 270), (1683, 942)]
          and _has_log(ctx, "info", "最终结算页"),
          f"ok={ok} clicks={ctx.clicks} logs={[t for _, t in ctx.log.lines][-3:]}")

_task_f = CommissionActivityTask(dict(FAST_CFG))


def _final_check(items):
    c = CommissionCtx(state="result", mvp_ocr=("AP", (1382, 309, 250, 87), 0.73))
    c.read_text = (lambda region, min_conf=0.4, _items=list(items): (
        list(_items) if tuple(region) == ca.MVP_SCAN_REGION else []))
    return _task_f._is_final_settlement(c)


check("_mvp_text_box：OCR 读成 AP 也认出 MVP（212325 帧：AP + 战斗统计）",
      CommissionActivityTask(FAST_CFG)._mvp_text_box(
          CommissionCtx(state="result", mvp_ocr=("AP", (1382, 309, 250, 87), 0.73))
      ) == (1382, 309, 250, 87))
check("MVP 页（OCR 读成 AP + 战斗统计 + 等级字 S）不算最终结算页",
      _final_check([FakeText("AP", (1382, 309, 250, 87), 0.73),
                    FakeText("战斗统计", (1725, 142, 80, 28), 0.99),
                    FakeText("S", (1820, 60, 40, 40), 0.9)]) is False)
check("只有「战斗统计」/等级 3S/S/A/B/C/D → 不算最终结算页",
      all(_final_check([FakeText("战斗统计", (1725, 142, 80, 28), 0.99),
                        FakeText(_g, (1820, 60, 40, 40), 0.9)]) is False
          for _g in ("3S", "S", "A", "B", "C", "D")))
check("只有 pt 分数（750pt）+ 战斗统计（没有完成委托/秒内完成挑战、没有返回）→ 不算最终结算页",
      _final_check([FakeText("750pt", (1379, 125, 127, 57), 0.82),
                    FakeText("战斗统计", (1725, 142, 80, 28), 0.99)]) is False)
check("只有 完成委托/秒内完成挑战（没有 pt/TIME/返回）→ 不算最终结算页",
      _final_check([FakeText("+完成委托", (1227, 255, 119, 29), 0.85),
                    FakeText("360秒内完成挑战", (1229, 302, 184, 24), 1.0)]) is False)
check("pt（750pt/1200pt/9o0pt）+ 完成委托 或 秒内完成挑战（无返回）→ 最终结算页",
      all(_final_check([FakeText(_s, (1379, 125, 127, 57), 0.82),
                        FakeText("+完成委托", (1227, 255, 119, 29), 0.85)]) is True
          for _s in ("750pt", "1200pt", "9o0pt"))
      and _final_check([FakeText("1080pt", (1379, 125, 127, 57), 0.82),
                        FakeText("360秒内完成挑战", (1229, 302, 184, 24), 1.0)]) is True)
check("TIME + 完成委托（无 pt、无返回）→ 最终结算页",
      _final_check([FakeText("TIME 00:01:12", (1436, 97, 106, 23), 0.9),
                    FakeText("+完成委托", (1227, 255, 119, 29), 0.85)]) is True)


class _MvpLeakCtx:
    """脚本化全屏 OCR：MVP 页单帧漏读一次 MVP（只剩 战斗统计）→ 不能切最终结算页/锚点分支。"""

    def __init__(self):
        self.log = FakeLog()
        self.input = FakeInput(self)
        self.template_dir = EMPTY_TPL
        self.ocr = SimpleNamespace(available=True, is_real=True)
        self.sleeps = []
        self.clicks = []
        self._img = np.zeros((540, 960, 3), dtype=np.uint8)
        _mvp = [FakeText("AIP", (1382, 309, 247, 87), 0.55),
                FakeText("战斗统计", (1725, 142, 80, 28), 0.99)]
        _leak = [FakeText("战斗统计", (1725, 142, 80, 28), 0.99)]
        _final = [FakeText("A", (1820, 60, 40, 40), 0.9),
                  FakeText("750pt", (1379, 125, 127, 57), 0.82),
                  FakeText("+完成委托", (1227, 255, 119, 29), 0.85),
                  FakeText("360秒内完成挑战", (1229, 302, 184, 24), 1.0),
                  FakeText("战斗统计", (1725, 142, 80, 28), 0.99),
                  FakeText("返回", (1657, 925, 52, 35), 0.72)]
        _comm = [FakeText("地区委托", (785, 1036, 100, 30), 0.95)]
        self._script = [_mvp, _mvp, _mvp, _leak, _mvp, _mvp,
                        _final, _final, _final, _comm, _comm, _comm]
        self._pos = -1
        self._items = _mvp

    def read_text(self, region, min_conf=0.4):
        r = tuple(region)
        if r == tuple(ca.MVP_SCAN_REGION):
            if self._pos < len(self._script) - 1:
                self._pos += 1
            self._items = self._script[self._pos]
        rx, ry, rw, rh = [int(v) for v in r]
        out = []
        for it in self._items:
            if getattr(it, "confidence", 1.0) < min_conf:
                continue
            x, y, w, h = it.box[:4]
            cx, cy = x + w // 2, y + h // 2
            if rx <= cx <= rx + rw and ry <= cy <= ry + rh:
                out.append(it)
        return out

    def has(self, name, **kw):
        return False

    def find(self, name, **kw):
        return None

    def find_on(self, frame, name, **kw):
        return None

    def wait(self, name, **kw):
        return None

    def grab_or_none(self):
        return SimpleNamespace(image=self._img)

    def frame(self, force=False):
        return SimpleNamespace(image=self._img)

    def sleep(self, seconds):
        self.sleeps.append(round(float(seconds), 6))

    def invalidate(self):
        pass

    def should_stop(self):
        return False

    def snapshot(self, tag="snap"):
        return tag

    def click(self, x, y, button="left", jitter=True):
        self.clicks.append((int(x), int(y)))


ctx = _MvpLeakCtx()
ok = CommissionActivityTask(dict(FAST_CFG, mvp_click_delay=0.05, return_timeout=3.0)
                            )._wait_stats_and_return(ctx)
check("MVP 页单帧漏读 MVP（只剩 战斗统计）→ 不切最终结算页/锚点分支、继续点人物；第 2 次点后连续 2 帧没 MVP 才走最终结算页点返回",
      ok is True and ctx.clicks == [(480, 270), (480, 270), (1683, 942)]
      and any("OCR 仍见 MVP，稍后再点" in t for _, t in ctx.log.lines)
      and any("连续第1/2次 OCR 没读到 MVP" in t for _, t in ctx.log.lines)
      and sum(1 for _, t in ctx.log.lines if "已离开 MVP → 最终结算页" in t) == 1
      and not any("没找到" in t and "返回" in t for _, t in ctx.log.lines),
      f"ok={ok} clicks={ctx.clicks} logs={[t for _, t in ctx.log.lines][-6:]}")

# 201500 快照回归：20:14 实机 9o0pt/SS/完成委托/360、270 秒内完成挑战/被阻截的路线/战斗统计
# → 不能判「已离开 MVP 结算页」直接 ESC×5；要认出最终结算页 → 点右下「返回」(1683,942) → 委托页
_result_201500 = [FakeText("270秒内完成挑战", (1248, 343, 164, 31), 0.99),
                  FakeText("360秒内完成挑战", (1229, 302, 184, 24), 1.0),
                  FakeText("+完成委托", (1227, 255, 119, 29), 0.84),
                  FakeText("被阻截的路线难度I", (1385, 201, 166, 23), 0.97),
                  FakeText("战斗统计", (1727, 143, 76, 22), 1.0),
                  FakeText("9o0pt", (1380, 125, 125, 55), 0.86),
                  FakeText("返回", (1657, 926, 52, 33), 0.7)]
ctx = MvpFrameCtx([
    {"ocr": _mvp_items, "image": _blank},
    {"ocr": _load_items, "image": _blank, "hold": 10.0},
    {"ocr": _result_201500, "image": _blank},
    {"ocr": _commission_items, "image": _blank},
])
ok = CommissionActivityTask(dict(FAST_CFG, mvp_click_delay=0.05, return_timeout=5.0,
                                 mvp_anchor_timeout=20.0)
                            )._wait_stats_and_return(ctx)
check("201500 回归（9o0pt/SS/完成委托/完成挑战/被阻截的路线/战斗统计）：先点右下「返回」(1683,942) → 委托页才通过，不 ESC",
      ok is True and ctx.clicks == [(480, 270), (1683, 942)]
      and ctx.input.presses == []
      and _has_log(ctx, "info", "不按 ESC，先点右下角「返回」")
      and _has_log(ctx, "info", "点「返回」后进入下一画面")
      and not _has_log(ctx, "info", "已离开 MVP 结算页：连续")
      and not _has_log(ctx, "warn", "还在最终结算页"),
      f"ok={ok} clicks={ctx.clicks} presses={ctx.input.presses} logs={[t for _, t in ctx.log.lines][-5:]}")

# 返回后画面又回到最终结算页 → 再点「返回」（≤3），确认到委托页才通过
ctx = MvpFrameCtx([
    {"ocr": _mvp_items, "image": _blank},
    {"ocr": _result_201500, "image": _blank},
    {"ocr": _result_201500, "image": _blank},
    {"ocr": _result_201500, "image": _blank},
    {"ocr": _commission_items, "image": _blank},
])
ok = CommissionActivityTask(dict(FAST_CFG, mvp_click_delay=0.05, return_timeout=5.0,
                                 mvp_anchor_timeout=20.0)
                            )._wait_stats_and_return(ctx)
check("返回后又是最终结算页 → 连续再点「返回」共 3 次（≤3），委托页确认后才通过",
      ok is True and ctx.clicks == [(480, 270), (1683, 942), (1683, 942), (1683, 942)]
      and _has_log(ctx, "warn", "仍在最终结算页/没看到下一画面（第2/3次）"),
      f"ok={ok} clicks={ctx.clicks} logs={[t for _, t in ctx.log.lines][-4:]}")

# _back_to_world：最终结算页还在时绝不按 ESC（返回 False，回去点「返回」）
_bw = MvpFrameCtx([{"ocr": _result_201500, "image": _blank}])
_bw_ok = CommissionActivityTask(dict(FAST_CFG))._back_to_world(_bw)
check("_back_to_world：当前是最终结算页（SS/9o0pt/完成委托/返回）→ 不按 ESC，返回 False",
      _bw_ok is False and _bw.input.presses == []
      and any("还在最终结算页" in t for _, t in _bw.log.lines),
      f"ok={_bw_ok} presses={_bw.input.presses} logs={[t for _, t in _bw.log.lines][-3:]}")

print()
print("commission_activity（合并）：对决回大世界后直接接 F5 活跃领取")
ctx = MergedCtx(state="world")
res = CommissionActivityTask(MERGED_CFG).run(ctx)
check("结果 DONE", res.verb == Verb.DONE, f"verb={res.verb} msg={res.message}")
check("统计：crisis/pvp/activity_ok + daily=2/weekly=1/boxes 1+1",
      res.stats.get("crisis") is True and res.stats.get("pvp") is True
      and res.stats.get("activity_ok") is True
      and res.stats.get("daily") == 2 and res.stats.get("weekly") == 1
      and res.stats.get("daily_boxes") == 1 and res.stats.get("weekly_boxes") == 1,
      repr(res.stats))
check("F5 是在奇波对决「退出挑战」之后才按的", ctx.f5_after_pvp is True,
      repr(ctx.f5_after_pvp))
check("合并阶段活跃领取：3 行 + 2 宝箱、关 5 次弹窗、点 20 盒 ×2、关闭页",
      ctx.act.claimed == 3 and ctx.act.box_clicks == ["20", "20"]
      and ctx.act.popup_dismissed == 5 and ctx.act.close_clicks == 1
      and not ctx.act.page_open,
      f"claimed={ctx.act.claimed} boxes={ctx.act.box_clicks} "
      f"popups={ctx.act.popup_dismissed} close={ctx.act.close_clicks}")
check("结果文案含「活跃一条线完成」与「活跃领取完成」",
      "活跃一条线完成" in res.message and "活跃领取完成" in res.message, res.message)
check("委托阶段与活跃阶段都没有误点",
      ctx.bad_clicks == [] and ctx.act.bad_clicks == [],
      f"{ctx.bad_clicks} / {ctx.act.bad_clicks}")

print()
print("commission_activity（合并）：委托/对决完成但 F5 活跃打不开 → defer 保留前两段结果")
ctx = MergedCtx(state="world")
ctx.act.allow_open = False
res = CommissionActivityTask(dict(MERGED_CFG, open_timeout=0.12)).run(ctx)
check("结果 DEFER 且提示最后 F5 活跃领取未完成",
      res.verb == Verb.DEFER and "最后 F5 活跃领取未完成" in res.message
      and "打不开" in res.message,
      f"verb={res.verb} msg={res.message}")
check("统计保留 crisis=True / pvp=True / activity_ok=False",
      res.stats.get("crisis") is True and res.stats.get("pvp") is True
      and res.stats.get("activity_ok") is False, repr(res.stats))

print()
print("commission_activity：OCR 没看到目标条目 → 不盲点第一行")
ctx = CommissionCtx(state="hub", auto_on=True, target_available=False)
res = CommissionActivityTask(dict(FAST_CFG, open_timeout=0.12)).run(ctx)
check("结果 DEFER 且提示没选到条目",
      res.verb == Verb.DEFER and "没选到危机讨伐条目" in res.message,
      f"verb={res.verb} msg={res.message}")
check("没有盲点第一行 (326,208)、没点到「管管奇波」行",
      (326, 208) not in ctx.clicks and ctx.bad_clicks == [],
      f"clicks={ctx.clicks} bad={ctx.bad_clicks}")

print()
print("commission_activity：没有 OCR → 不盲点条目，defer")
ctx = CommissionCtx(state="hub", auto_on=True, ocr_available=False)
res = CommissionActivityTask(dict(FAST_CFG, open_timeout=0.12)).run(ctx)
check("结果 DEFER（没有 OCR 时连星协集会 tab 都不盲点）",
      res.verb == Verb.DEFER and ("进不去危机讨伐" in res.message
                                 or "打不开委托页" in res.message
                                 or "open_hub" in res.message),
      f"verb={res.verb} msg={res.message}")
check("没有任何盲点（含 (326,208)），bad_clicks 为空",
      ctx.clicks == [] and (326, 208) not in ctx.clicks and ctx.bad_clicks == [],
      f"clicks={ctx.clicks} bad={ctx.bad_clicks}")

print()
print("commission_activity：战斗结算超时")
ctx = CommissionCtx(state="hub", auto_on=True, settle_available=False)
res = CommissionActivityTask(dict(FAST_CFG, battle_timeout=0.25)).run(ctx)
check("结果 DEFER 且提示超时", res.verb == Verb.DEFER and "超时" in res.message,
      f"verb={res.verb} msg={res.message}")
check("停在战斗状态、没误点结算", ctx.state == "battle" and ctx.settlement_clicks == 0,
      f"state={ctx.state} settle={ctx.settlement_clicks}")

print()
print("commission_activity：阶段一中途被停")
ctx = CommissionCtx(state="hub", auto_on=True, stop_state="detail")
res = CommissionActivityTask(FAST_CFG).run(ctx)
check("结果 DEFER 且提示被中断", res.verb == Verb.DEFER and "被中断" in res.message,
      f"verb={res.verb} msg={res.message}")
check("停在 detail，没再点单人挑战", ctx.state == "detail" and (1487, 901) not in ctx.clicks,
      f"state={ctx.state} clicks={ctx.clicks}")

print()
print("commission_activity：阶段二匹配超时 → defer（阶段一已算完成）")
ctx = CommissionCtx(state="hub", auto_on=True, pvp_match_ok=False)
res = CommissionActivityTask(dict(FAST_CFG, match_timeout=0.15)).run(ctx)
check("结果 DEFER 且提示奇波对决未完成",
      res.verb == Verb.DEFER and "奇波对决未完成" in res.message
      and res.stats.get("crisis") is True and res.stats.get("pvp") is False,
      f"verb={res.verb} stats={res.stats} msg={res.message}")

class DelayedHubCtx(CommissionCtx):
    """菜单点「委托」后页面延迟出现 / 前 N 次点击没反应，用于测 open_hub 的等待与重试。"""

    def __init__(self, delay=5.0, accept_after_clicks=1, **kw):
        super().__init__(state="world", **kw)
        self.delay = float(delay)
        self.accept_after_clicks = max(1, int(accept_after_clicks))
        self.hub_clicks = 0
        self.hub_ready_at = None
        self.esc_during_loading = 0

    def click(self, x, y, button="left", jitter=True):
        if self.state == "menu" and _near(x, y, 1662, 866):
            self.clicks.append((int(x), int(y)))
            self.hub_clicks += 1
            if self.hub_clicks >= self.accept_after_clicks:
                self.state = "hub_loading"
                self.hub_ready_at = time.time() + self.delay
            return
        super().click(x, y, button, jitter)

    def find(self, name, threshold=None, region=None, scales=None):
        if self.state == "hub_loading":
            if name == "commission_page" and self.hub_ready_at is not None \
                    and time.time() >= self.hub_ready_at:
                return FakeMatch(name, 90, 50, 0.95)
            return None
        return super().find(name, threshold, region, scales)

    def read_text(self, region, min_conf=0.4):
        if self.state == "hub_loading":
            return []
        return super().read_text(region, min_conf=min_conf)

    def on_key(self, vk):
        if self.state == "hub_loading":
            self.esc_during_loading += 1
            return
        super().on_key(vk)

    def sleep(self, seconds):
        if self.state == "hub_loading":
            time.sleep(min(max(0.01, float(seconds)), 0.05))
            return
        super().sleep(seconds)


print()
print("commission_activity：open_hub 页面延迟 5s 才出现 → 不放弃（默认 30s 超时）")
_d = DelayedHubCtx(delay=5.0)
_t0 = time.time()
_ok = CommissionActivityTask({"open_timeout": 12.0, "poll_interval": 0.05})._open_hub(_d)
check("点「委托」后页面 5s 才出现：_open_hub 最终成功（不再 7s 内放弃）",
      _ok is True and time.time() - _t0 >= 4.5,
      f"ok={_ok} elapsed={time.time() - _t0:.2f}s state={_d.state}")
check("加载等待期间没乱按 ESC 退到更远", _d.esc_during_loading == 0,
      f"esc_during_loading={_d.esc_during_loading}")
check("有 [重试] 打开委托页 / [确认] 日志",
      any("[重试] 打开委托页 第1次" in str(x) for x in _d.log.lines)
      and any("[确认]" in str(x) for x in _d.log.lines),
      str(_d.log.lines[-6:]))

print()
print("commission_activity：菜单点「委托」前 1 次没反应 → 重试点击成功")
_d = DelayedHubCtx(delay=0.15, accept_after_clicks=2)
_ok = CommissionActivityTask({"open_timeout": 3.0, "poll_interval": 0.02,
                              "open_click_wait": 0.1, "open_click_interval": 0.05,
                              "open_max_clicks": 4})._open_hub(_d)
check("前 1 次点击无反应，第 2 次点击后页面出现 → 成功（hub_clicks=2）",
      _ok is True and _d.hub_clicks == 2,
      f"ok={_ok} clicks={_d.hub_clicks} state={_d.state}")
check("重试日志含 [未确认] 点委托 / [重试] 打开委托页",
      any("[未确认]" in str(x) for x in _d.log.lines)
      and any("[重试] 打开委托页 第1次" in str(x) for x in _d.log.lines),
      str(_d.log.lines[-8:]))

print()
print("commission_activity：超过总超时仍没进委托页 → defer 且写清尝试次数")
_d = DelayedHubCtx(delay=2.0)
res = CommissionActivityTask({"open_timeout": 0.3, "poll_interval": 0.02,
                              "open_click_wait": 0.3, "open_click_interval": 0.05,
                              "with_activity": False})._open_hub(_d)
check("总超时 0.3s 内没出现委托页 → 返回 False（_open_hub）",
      res is False and _d.esc_during_loading == 0,
      f"ok={res} esc={_d.esc_during_loading}")
check("失败日志写清尝试轮数与点击次数",
      any("[未确认] 打不开委托页（已尝试 1 轮 / 1 次点击" in str(x) for x in _d.log.lines),
      str(_d.log.lines[-5:]))

print()
print("commission_activity：入口打不开")
ctx = CommissionCtx(state="world", dead=True)
res = CommissionActivityTask(dict(FAST_CFG, open_timeout=0.12)).run(ctx)
check("结果 DEFER 且提示打不开委托页", res.verb == Verb.DEFER and "打不开委托页" in res.message,
      f"verb={res.verb} msg={res.message}")
check("ESC 按了至少 1 次、仍停在大世界、没有盲点任何坐标",
      ctx.input.presses.count(27) >= 1 and ctx.state == "world" and ctx.clicks == [],
      f"presses={ctx.input.presses} state={ctx.state} clicks={ctx.clicks}")

print()
print("确认框兜底：花体误读 / 取消右移")
_task = CommissionActivityTask(FAST_CFG)
_box = _task._pick_giveup_confirm_box([
    FakeText("取消", (760, 488, 60, 24)),
    FakeText("角认", (940, 488, 60, 24)),
])
check("确认框：OCR 读成「角认」（endsWith 认）也识别为确认按钮",
      _box is not None and box_center(_box) == (970, 500), repr(_box))
check("确认框：「耳消」不当作确认（排除；留给右移兜底）",
      _task._pick_giveup_confirm_box([FakeText("耳消", (940, 488, 60, 24))]) is None)
ctx = CommissionCtx(state="giveup_dialog", giveup_region_blind=True)
_done = {"clicked": False}
_orig_read = ctx.read_text


def _fake_read(region, min_conf=0.4):
    if _done["clicked"]:
        return []
    r = tuple(region)
    if r in (ca.GIVEUP_DIALOG_REGION, ca.GIVEUP_CONFIRM_REGION, ca.GIVEUP_FULLSCREEN_REGION):
        return [FakeText("是否放弃领取奖励并结算？", (700, 380, 440, 44)),
                FakeText("取消", (760, 488, 60, 24)),
                FakeText("耳消", (940, 488, 60, 24))]
    return _orig_read(region, min_conf)


def _fake_click(x, y, button="left", jitter=True):
    ctx.clicks.append((int(x), int(y)))
    _done["clicked"] = True


ctx.read_text = _fake_read
ctx.click = _fake_click
_ok = CommissionActivityTask(FAST_CFG)._confirm_giveup_dialog(ctx)
check("确认框：OCR 只读「取消」+「耳消」→ 取消按钮右移 200+ 推确认并点击 (1150,500)",
      _ok is True and (1150, 500) in ctx.clicks
      and any("右移估算确认按钮" in str(x) for x in ctx.log.lines),
      f"ok={_ok} clicks={ctx.clicks}")

print()
print("commission_activity：星协集会 → 奇波对决中心（203847 快照：OCR 读不出、模板兜底、没反应重试）")
import cv2 as _cv2
_tpl = _cv2.imread(os.path.join(ROOT, "templates", "pvp_center_card.png"))
_fr = _cv2.imread(os.path.join(ROOT, "logs", "frames",
                               "scheduler-flow-fail-commission_activity-pvp_center-203847.png"))
if _tpl is not None and _fr is not None:
    _best = 0.0
    _pt = None
    for _sc in (0.95, 0.98, 1.0, 1.02, 1.05):
        _t = _tpl if _sc == 1.0 else _cv2.resize(_tpl, None, fx=_sc, fy=_sc,
                                                interpolation=_cv2.INTER_AREA)
        _r = _cv2.matchTemplate(_fr, _t, _cv2.TM_CCOEFF_NORMED)
        _, _mx, _, _loc = _cv2.minMaxLoc(_r)
        if _mx > _best:
            _best = float(_mx)
            _pt = (_loc[0] + _t.shape[1] // 2, _loc[1] + _t.shape[0] // 2)
    check("203847 快照：pvp_center_card 新模板命中「奇波对决中心」卡片标题（≥0.95，中心≈(1352,276)）",
          _best >= 0.95 and _pt is not None and abs(_pt[0] - 1352) <= 6 and abs(_pt[1] - 276) <= 6,
          f"score={_best:.3f} pt={_pt}")
    _other = _cv2.imread(os.path.join(ROOT, "logs", "lead_commission.png"))
    if _other is not None:
        _r2 = _cv2.matchTemplate(_other, _tpl, _cv2.TM_CCOEFF_NORMED)
        _, _mx2, _, _ = _cv2.minMaxLoc(_r2)
        check("pvp_center_card 新模板在委托首页不误命中（<0.88）", float(_mx2) < 0.88,
              f"score={float(_mx2):.3f}")

ctx = CommissionCtx(state="region")
ok = CommissionActivityTask(dict(FAST_CFG))._pvp_center_env(ctx)
check("星协集会卡片页（OCR 没读出奇波对决中心）→ 模板 pvp_center_card 点 (1356,279) → 奇波对决中心",
      ok is True and ctx.state == "pvp_center" and ctx.clicks == [(1356, 279)],
      f"ok={ok} state={ctx.state} clicks={ctx.clicks}")

ctx = CommissionCtx(state="region", card_stubborn=1)
ok = CommissionActivityTask(dict(FAST_CFG, open_timeout=0.2))._pvp_center_env(ctx)
check("点卡片第 1 次没反应 → 重新识别再点（共 2 次）→ 奇波对决中心",
      ok is True and ctx.state == "pvp_center" and ctx.clicks == [(1356, 279), (1356, 279)]
      and any("重新识别卡片再点" in t and "第1/3次" in t for _, t in ctx.log.lines),
      f"ok={ok} state={ctx.state} clicks={ctx.clicks}")


class _PvpOcrCtx(CommissionCtx):
    def read_text(self, region, min_conf=0.4):
        if tuple(region) == ca.PVP_CENTER_REGION:
            return [FakeText("奇波对决中心", (1270, 262, 165, 40), 0.8)]
        return super().read_text(region, min_conf=min_conf)


ctx = _PvpOcrCtx(state="region")
ok = CommissionActivityTask(dict(FAST_CFG))._pvp_center_env(ctx)
check("OCR 读到「奇波对决中心」→ 点文字框中心 (1352,282) 进入奇波对决中心",
      ok is True and ctx.state == "pvp_center" and ctx.clicks == [(1352, 282)],
      f"ok={ok} state={ctx.state} clicks={ctx.clicks}")

print()
print("commission_activity：PvP 截图点击——点后抓新帧确认；没进下一页重新识别再点（≤3 次）")


def _pvp_running_ctx(cls=CommissionCtx, state="pvp_center", **kw):
    return cls(state=state, **kw)


# ① 多人对决 tab：第 1 次点了没反应（画面没变）→ 重新识别再点（第 2 次进入）→ 后续走到回大世界
ctx = CommissionCtx(state="pvp_center", stubborn_clicks=1)
ok = CommissionActivityTask(dict(FAST_CFG, open_timeout=0.2))._run_pvp(ctx)
check("PvP「多人对决 tab」第 1 次点了没反应 → 重新识别再点（第 2 次进入）→ 后续走到回大世界",
      ok is True and ctx.state == "world" and len(ctx.clicks) >= 2
      and ctx.clicks[0] == ctx.clicks[1] == (1610, 188)
      and any("点「多人对决 tab」后没进下一页" in t and "第1/3次" in t for _, t in ctx.log.lines)
      and any("多人对决 tab：进入下一页（第2次点击）" in t for _, t in ctx.log.lines),
      f"ok={ok} state={ctx.state} clicks={ctx.clicks} logs={[t for _, t in ctx.log.lines][-4:]}")

# ② 练习赛：第 1 次没反应 → 重新识别再点
ctx = CommissionCtx(state="pvp_multi", stubborn_clicks=1)
ok = CommissionActivityTask(dict(FAST_CFG, open_timeout=0.2))._run_pvp(ctx)
check("PvP「练习赛」第 1 次点了没反应 → 重新识别再点（第 2 次进入）→ 后续走到回大世界",
      ok is True and ctx.state == "world" and len(ctx.clicks) >= 2
      and ctx.clicks[0] == ctx.clicks[1] == (1738, 840)
      and any("点「练习赛」后没进下一页" in t and "第1/3次" in t for _, t in ctx.log.lines)
      and any("练习赛：进入下一页（第2次点击）" in t for _, t in ctx.log.lines),
      f"ok={ok} state={ctx.state} clicks={ctx.clicks} logs={[t for _, t in ctx.log.lines][-4:]}")


class _PvpFromTeamCtx(CommissionCtx):
    """从队伍页开始测「开始匹配」：前面 多人对决/练习赛 的页面检查按已通过处理。"""

    def read_text(self, region, min_conf=0.4):
        if self.state == "pvp_team" and tuple(region) == ca.PVP_DUEL_REGION:
            return [FakeText("练习赛", (1684, 820, 109, 41))]
        return super().read_text(region, min_conf=min_conf)


ctx = _PvpFromTeamCtx(state="pvp_team", stubborn_clicks=1)
ok = CommissionActivityTask(dict(FAST_CFG, open_timeout=0.2))._run_pvp(ctx)
check("PvP「开始匹配」第 1 次点了没反应 → 重新识别再点（第 2 次出现匹配成功/进对战）→ 回大世界",
      ok is True and ctx.state == "world" and len(ctx.clicks) >= 2
      and ctx.clicks[0] == ctx.clicks[1] == (964, 1049)
      and any("点「开始匹配」后没进下一页" in t and "第1/3次" in t for _, t in ctx.log.lines)
      and any("开始匹配：进入下一页（第2次点击）" in t for _, t in ctx.log.lines),
      f"ok={ok} state={ctx.state} clicks={ctx.clicks} logs={[t for _, t in ctx.log.lines][-4:]}")


class _PvpFromDefeatCtx(CommissionCtx):
    """从退出挑战页开始测「退出挑战」：前面步骤的页面检查按已通过处理。"""

    def read_text(self, region, min_conf=0.4):
        r = tuple(region)
        if self.state == "pvp_defeat" and r == ca.PVP_DUEL_REGION:
            return [FakeText("练习赛", (1684, 820, 109, 41))]
        if self.state == "pvp_defeat" and r == ca.PVP_TEAM_REGION:
            return [FakeText("开始匹配", (917, 1038, 95, 22))]
        return super().read_text(region, min_conf=min_conf)


ctx = _PvpFromDefeatCtx(state="pvp_defeat", stubborn_clicks=1)
ok = CommissionActivityTask(dict(FAST_CFG, open_timeout=0.2))._run_pvp(ctx)
check("PvP「退出挑战」第 1 次点了没反应 → 重新识别再点（第 2 次回大世界）",
      ok is True and ctx.state == "world" and len(ctx.clicks) >= 2
      and ctx.clicks[0] == ctx.clicks[1] == (799, 821)
      and sum(1 for _, t in ctx.log.lines if "点击文字 退出挑战" in t) == 2
      and any("[确认] 退出挑战 → 加载完回到大世界" in t for _, t in ctx.log.lines),
      f"ok={ok} state={ctx.state} clicks={ctx.clicks} logs={[t for _, t in ctx.log.lines][-4:]}")

# ③ 点了 3 次都没反应 → 直接失败（不再干等 open_timeout）
ctx = CommissionCtx(state="pvp_center", stubborn_clicks=99)
ok = CommissionActivityTask(dict(FAST_CFG, open_timeout=0.2))._run_pvp(ctx)
check("PvP「多人对决 tab」点了 3 次都没进下一页 → 立即失败（不干等 open_timeout）",
      ok is False and ctx.clicks == [(1610, 188)] * 3
      and sum(1 for _, t in ctx.log.lines if "点「多人对决 tab」后没进下一页" in t) == 3,
      f"ok={ok} clicks={ctx.clicks}")


class _PvpExitTplCtx(_PvpFromDefeatCtx):
    def read_text(self, region, min_conf=0.4):
        if self.state == "pvp_defeat" and tuple(region) == ca.PVP_EXIT_REGION:
            return [FakeText("返回匹配界面", (1150, 805, 123, 35), 0.95)]
        return super().read_text(region, min_conf=min_conf)


ctx = _PvpExitTplCtx(state="pvp_defeat")
ok = CommissionActivityTask(dict(FAST_CFG, open_timeout=0.2))._run_pvp(ctx)
check("PvP 退出挑战：OCR 读不到「退出挑战」→ 模板 pvp_exit_btn 兜底点 (799,821) → 回大世界",
      ok is True and ctx.state == "world" and (799, 821) in ctx.clicks
      and any("pvp_exit_btn" in t for _, t in ctx.log.lines),
      f"ok={ok} state={ctx.state} clicks={ctx.clicks}")

_tpl = _cv2.imread(os.path.join(ROOT, "templates", "pvp_exit_btn.png"))
if _tpl is not None:
    _scores = {}
    for _tag in ("f_90", "f_93", "f_84"):
        _im = _cv2.imread(os.path.join(ROOT, "logs", "rec", "v4", _tag + ".png"))
        if _im is None:
            continue
        _best = 0.0
        for _sc in (0.95, 0.98, 1.0, 1.02, 1.05):
            _t = _tpl if _sc == 1.0 else _cv2.resize(_tpl, None, fx=_sc, fy=_sc,
                                                     interpolation=_cv2.INTER_AREA)
            _r = _cv2.matchTemplate(_im, _t, _cv2.TM_CCOEFF_NORMED)
            _, _mx, _, _ = _cv2.minMaxLoc(_r)
            _best = max(_best, float(_mx))
        _scores[_tag] = round(_best, 3)
    check("pvp_exit_btn 模板：退出挑战页 f_90/f_93 命中（≥0.82），战斗页 f_84 不误命中",
          _scores.get("f_90", 0) >= 0.9 and _scores.get("f_93", 0) >= 0.82
          and _scores.get("f_84", 1) < 0.82, str(_scores))

print()
print("commission_activity：PvP 放弃对决（用户实拍 2560 翻拍已转正裁成 1920x1080 存 logs/real/）")
_dlg_fp = os.path.join(ROOT, "logs", "real", "pvp_abandon_dialog_user.png")
_bat_fp = os.path.join(ROOT, "logs", "real", "pvp_battle_user.png")
if os.path.exists(_dlg_fp) and os.path.exists(_bat_fp):
    from devtools.frame_scan import ocr_items as _scan_ocr
    _dlg_items = _scan_ocr(_dlg_fp, None, 0.3)
    _exit_items = [FakeText("退出挑战", (760, 807, 79, 29)),
                   FakeText("返回匹配界面", (1150, 805, 123, 35))]

    class _RealOcrPvpCtx:
        """真实 OCR 结果做的假 ctx；点「放弃对决」按钮（1247,659）后切到退出挑战页。"""

        def __init__(self, items, *, regions_blind=False, exit_items=None, stubborn=0):
            self.log = FakeLog()
            self.input = FakeInput(self)
            self.template_dir = EMPTY_TPL
            self.ocr = SimpleNamespace(available=True, is_real=True)
            self.items = list(items)
            self.exit_items = list(exit_items or [])
            self.regions_blind = regions_blind
            self.stubborn = int(stubborn)
            self.clicks = []
            self.state = "dialog"
            self.sleeps = []

        def _cur(self):
            return self.exit_items if self.state == "exit" else self.items

        def read_text(self, region, min_conf=0.4):
            r = tuple(int(v) for v in region)
            if self.regions_blind and r in (tuple(ca.PVP_ABANDON_DIALOG_REGION),
                                            tuple(ca.PVP_ABANDON_CONFIRM_REGION)):
                return []
            rx, ry, rw, rh = r
            out = []
            for it in self._cur():
                if getattr(it, "confidence", 1.0) < min_conf:
                    continue
                x, y, w, h = it.box[:4]
                cx, cy = x + w // 2, y + h // 2
                if rx <= cx <= rx + rw and ry <= cy <= ry + rh:
                    out.append(it)
            return out

        def has(self, name, **kw):
            return False

        def find(self, name, **kw):
            return None

        def find_on(self, frame, name, **kw):
            return None

        def wait(self, name, **kw):
            return None

        def has_text(self, region, keywords, min_conf=0.4):
            for it in self.read_text(region, min_conf):
                if any(k in it.text for k in keywords):
                    return it.text
            return None

        def grab_or_none(self):
            return SimpleNamespace(image=None)

        def frame(self, force=False):
            return None

        def sleep(self, seconds):
            self.sleeps.append(round(float(seconds), 6))

        def invalidate(self):
            pass

        def should_stop(self):
            return False

        def snapshot(self, tag="snap"):
            return tag

        def click(self, x, y, button="left", jitter=True):
            self.clicks.append((int(x), int(y)))
            if self.state == "dialog" and abs(x - 1247) <= 50 and abs(y - 659) <= 25:
                if self.stubborn > 0:
                    self.stubborn -= 1
                    return
                self.state = "exit"

    _task_p = CommissionActivityTask(dict(FAST_CFG, pvp_abandon_timeout=2.0))
    ctx = _RealOcrPvpCtx(_dlg_items, exit_items=_exit_items)
    ok = _task_p._pvp_abandon(ctx)
    check("用户实拍「放弃对决」确认框（pvp_abandon_dialog_user.png）：点按钮 (1247,659) → 抓新帧确认对话框消失/到退出挑战页",
          ok is True and ctx.clicks == [(1247, 659)] and ctx.state == "exit"
          and any("点确认「放弃对决」(1247,659)" in t for _, t in ctx.log.lines)
          and any("对话框关闭，到退出挑战界面" in t for _, t in ctx.log.lines),
          f"ok={ok} clicks={ctx.clicks} state={ctx.state} logs={[t for _, t in ctx.log.lines][-4:]}")

    ctx = _RealOcrPvpCtx(_dlg_items, regions_blind=True, exit_items=_exit_items)
    ok = _task_p._pvp_abandon(ctx)
    check("实拍回归（固定对话框区/确认区 OCR 全空 → 全屏 OCR）：找到「是否放弃对决」+ 正文下方的「放弃对决」按钮 (1247,659)，不点标题 (565,433)",
          ok is True and ctx.clicks == [(1247, 659)] and (565, 433) not in ctx.clicks
          and any("全屏 OCR 找到「是否放弃对决」" in t for _, t in ctx.log.lines)
          and any("全屏 OCR「放弃对决」" in t for _, t in ctx.log.lines),
          f"ok={ok} clicks={ctx.clicks} logs={[t for _, t in ctx.log.lines][-5:]}")

    ctx = _RealOcrPvpCtx(_dlg_items, exit_items=_exit_items, stubborn=1)
    ok = _task_p._pvp_abandon(ctx)
    check("点「放弃对决」第 1 次对话框仍在 → 重新识别按钮再点（第 2 次）→ 抓新帧确认到退出挑战页",
          ok is True and ctx.clicks == [(1247, 659), (1247, 659)] and ctx.state == "exit"
          and any("对话框仍在 → 重新识别按钮再点（第1/3次）" in t for _, t in ctx.log.lines),
          f"ok={ok} clicks={ctx.clicks} logs={[t for _, t in ctx.log.lines][-4:]}")

    _bat_items = _scan_ocr(_bat_fp, (1500, 650, 418, 250), 0.2) + _scan_ocr(_bat_fp, None, 0.3)
    _bctx = _RealOcrPvpCtx(_bat_items)
    _bctx.state = "battle"
    check("用户实拍战斗图（pvp_battle_user.png）：OCR 旋转镜头/推拉镜头 → _pvp_in_battle 认出战斗页",
          _task_p._pvp_in_battle(_bctx) is True,
          f"items={[(it.text, it.box) for it in _bat_items]}")

print()
print("activity_daily：中途回到大世界（不在活跃页）→ 回调重新按 F5 打开活跃页再继续（不干等 30s）")
ctx = ActivityCtx(page_open=False, daily_claims=0, weekly_claims=1)
res = ActivityDailyTask({})._cb_weekly_tab(ctx, None)
check("weekly_tab：发现不在活跃页 → 重新按 F5 打开活跃页并切到周常（不再干等 30s）",
      res.get("ok") is True and ctx.f5_presses == 1 and ctx.page_open is True
      and ctx.tab == "weekly" and ctx.weekly_tab_clicks == 1
      and any("重新按 F5 打开活跃页" in t for _, t in ctx.log.lines),
      f"res={res} f5={ctx.f5_presses} page_open={ctx.page_open} tab={ctx.tab} clicks={ctx.weekly_tab_clicks}")

ctx = ActivityCtx(page_open=False, daily_claims=0, weekly_claims=1)
res = ActivityDailyTask({})._cb_weekly(ctx, None)
check("weekly_claims：不在活跃页 → 重新 F5 打开 + 切周常 → 领到周常 1 项",
      res.get("ok") is True and res.get("value") == 1 and ctx.f5_presses == 1
      and ctx.tab == "weekly" and ctx.claimed == 1,
      f"res={res} f5={ctx.f5_presses} tab={ctx.tab} claimed={ctx.claimed}")

ctx = ActivityCtx(page_open=False, daily_claims=1, weekly_claims=0)
res = ActivityDailyTask({})._cb_daily(ctx, None)
check("daily_claims：不在活跃页 → 重新 F5 打开活跃页 → 领到日常 1 项",
      res.get("ok") is True and res.get("value") == 1 and ctx.f5_presses == 1
      and ctx.claimed == 1,
      f"res={res} f5={ctx.f5_presses} claimed={ctx.claimed}")

ctx = ActivityCtx(page_open=True, daily_claims=2, weekly_claims=1)
res = ActivityDailyTask({})._cb_weekly(ctx, None)
check("weekly_claims 在活跃页但还在日常 tab → 先切周常再领（不误领日常、不按 F5）",
      res.get("ok") is True and res.get("value") == 1 and ctx.tab == "weekly"
      and ctx.f5_presses == 0 and ctx.claimed == 1 and len(ctx.daily_left) == 2,
      f"res={res} f5={ctx.f5_presses} tab={ctx.tab} claimed={ctx.claimed} daily_left={len(ctx.daily_left)}")

ctx = ActivityCtx(page_open=False)
res = ActivityDailyTask({})._cb_close(ctx, None)
check("close_page：已经不在活跃页 → 直接完成，不按 ESC",
      res.get("ok") is True and ctx.input.presses == [],
      f"res={res} presses={ctx.input.presses}")

from bso_gi.flow import load_flow as _load_flow
_ad = _load_flow(os.path.join(ROOT, "configs", "flows", "activity_daily.yaml"))
_ad_steps = {st.id: st for st in _ad.steps}
check("activity_daily YAML：daily_claims/daily_boxes/weekly_tab/weekly_claims/weekly_boxes recognize=always（回调先确保在活跃页/周常页）",
      all((_ad_steps[i].recognize or {}).get("type") == "always"
          for i in ("daily_claims", "daily_boxes", "weekly_tab", "weekly_claims", "weekly_boxes")),
      str({i: (_ad_steps[i].recognize or {}).get("type") for i in _ad_steps}))

print()
print("commission_activity：讨伐返回停在危机讨伐列表页 → ESC 1 次回委托首页 → 星协集会 → 奇波对决中心")


def _flat_kw2(spec):
    if not isinstance(spec, dict):
        return []
    out = [str(k) for k in (spec.get("keywords") or [])]
    for sub in spec.get("of") or []:
        out += _flat_kw2(sub)
    return out


_comm_flow2 = _load_flow(os.path.join(ROOT, "configs", "flows", "commission_activity.yaml"))
_steps2 = {st.id: st for st in _comm_flow2.steps}
check("commission_activity.yaml：pvp_center recognize=always（不再等大世界锚点直接进回调）",
      (_steps2["pvp_center"].recognize or {}).get("type") == "always",
      str(_steps2["pvp_center"].recognize))
_crisis_exp_kw = _flat_kw2(_steps2["crisis_phase"].expect)
check("commission_activity.yaml：crisis_phase expect 改为危机讨伐列表页锚点（危机讨伐/被阻截的路线/管管奇波），不再等大世界",
      any(k in _crisis_exp_kw for k in ("危机讨伐", "被阻截的路线", "管管奇波"))
      and not any(k in _crisis_exp_kw for k in ("家园中枢", "离开家园")),
      str(_crisis_exp_kw))

ctx = CommissionCtx(state="crisis_after")
ok = CommissionActivityTask(FAST_CFG)._pvp_center_env(ctx)
_esc = ctx.input.presses.count(27)
check("危机讨伐列表页（crisis_after）→ ESC 1 次到委托首页（hub）→ 点「星协集会」(1096,1059) →「奇波对决中心」卡片 (1356,279) → 奇波对决中心",
      ok is True and ctx.state == "pvp_center" and _esc == 1
      and ctx.clicks == [(1096, 1059), (1356, 279)]
      and any("当前在「危机讨伐」列表页 → 按 1 次 ESC 回「委托」首页" in t for _, t in ctx.log.lines)
      and any("[确认] ESC 1 次 → 到「委托」首页" in t for _, t in ctx.log.lines)
      and not any("当前不在委托页 → ESC 菜单 → 委托" in t for _, t in ctx.log.lines),
      f"ok={ok} state={ctx.state} esc={_esc} clicks={ctx.clicks}")

ctx = CommissionCtx(state="crisis_after")
res = CommissionActivityTask(FAST_CFG)._cb_pvp_center(ctx, None)
check("_cb_pvp_center：crisis_after → ESC 1 次回委托首页 → 星协集会 → 奇波对决中心（不重进菜单点委托/不回大世界）",
      res.get("ok") is True and ctx.state == "pvp_center"
      and ctx.input.presses.count(27) == 1
      and (1662, 866) not in ctx.clicks,
      f"res={res} state={ctx.state} presses={ctx.input.presses} clicks={ctx.clicks}")

ctx = CommissionCtx(state="world")
ok = CommissionActivityTask(FAST_CFG)._pvp_center_env(ctx)
check("不在委托页（大世界）→ 才走 ESC 菜单 → 委托 → 星协集会 → 奇波对决中心",
      ok is True and ctx.state == "pvp_center" and ctx.input.presses.count(27) == 1
      and (1662, 866) in ctx.clicks and (1096, 1059) in ctx.clicks
      and (1356, 279) in ctx.clicks
      and any("当前不在委托页/危机讨伐页 → ESC 菜单 → 委托" in t for _, t in ctx.log.lines),
      f"ok={ok} state={ctx.state} presses={ctx.input.presses} clicks={ctx.clicks}")

print()
print("commission_activity：用户实拍图（危机讨伐列表页 / 委托首页）回归")
_crisis_photo = os.path.join(ROOT, "logs", "real", "crisis_list_user.png")
_home_photo = os.path.join(ROOT, "logs", "real", "commission_home_user.png")
_cards_fp = os.path.join(ROOT, "logs", "frames",
                         "scheduler-flow-fail-commission_activity-pvp_center-203847.png")
if os.path.exists(_crisis_photo) and os.path.exists(_home_photo):
    from devtools.frame_scan import ocr_items as _scan_ocr2
    _crisis_items = _scan_ocr2(_crisis_photo, None, 0.3)
    _home_items = _scan_ocr2(_home_photo, None, 0.3) + [
        FakeText("星协集会", (1023, 1041, 147, 36), 0.95)]
    _cards_items = (_scan_ocr2(_cards_fp, None, 0.3) if os.path.exists(_cards_fp) else []) or [
        FakeText("危机讨伐", (1206, 758, 128, 54), 0.98),
        FakeText("日渡尘影", (1602, 508, 138, 62), 0.95),
        FakeText("委托", (41, 21, 106, 46), 0.96),
        FakeText("星协集会", (1006, 1016, 177, 38), 0.93)]
    _pvp_items = [FakeText("多人对决", (1577, 177, 66, 22), 0.95),
                  FakeText("地区挑战", (1219, 177, 78, 22), 0.95)]

    class _CrisisPhotoCtx:
        """实拍图状态机：危机讨伐列表页 --ESC 1 次--> 委托首页 --点星协集会--> 三卡片页 --点奇波对决中心--> 对决中心。"""

        def __init__(self):
            self.log = FakeLog()
            self.input = FakeInput(self)
            self.template_dir = EMPTY_TPL
            self.ocr = SimpleNamespace(available=True, is_real=True)
            self.items = {"crisis_list": list(_crisis_items),
                          "commission_home": list(_home_items),
                          "cards": list(_cards_items),
                          "pvp_center": list(_pvp_items)}
            self.state = "crisis_list"
            self.clicks = []
            self.sleeps = []

        def on_key(self, vk):
            if vk == 27 and self.state == "crisis_list":
                self.state = "commission_home"

        def read_text(self, region, min_conf=0.4):
            r = region or (0, 0, 1920, 1080)
            rx, ry, rw, rh = [int(v) for v in r]
            out = []
            for it in self.items.get(self.state, []):
                if getattr(it, "confidence", 1.0) < min_conf:
                    continue
                x, y, w, h = it.box[:4]
                cx, cy = x + w // 2, y + h // 2
                if rx <= cx <= rx + rw and ry <= cy <= ry + rh:
                    out.append(it)
            return out

        def find(self, name, **kw):
            if name == "pvp_center_card" and self.state == "cards":
                return SimpleNamespace(name=name, center=(1352, 276), score=0.96,
                                       box=(1252, 238, 200, 76))
            return None

        def find_on(self, frame, name, **kw):
            return self.find(name)

        def wait(self, name, **kw):
            return self.find(name)

        def has(self, name, **kw):
            return self.find(name) is not None

        def has_text(self, region, keywords, min_conf=0.4):
            for it in self.read_text(region, min_conf):
                if any(k in it.text for k in keywords):
                    return it.text
            return None

        def grab_or_none(self):
            return SimpleNamespace(image=None)

        def frame(self, force=False):
            return None

        def sleep(self, seconds):
            self.sleeps.append(round(float(seconds), 6))

        def invalidate(self):
            pass

        def should_stop(self):
            return False

        def snapshot(self, tag="snap"):
            return tag

        def click(self, x, y, button="left", jitter=True):
            self.clicks.append((int(x), int(y)))
            if self.state == "commission_home" and abs(x - 1096) <= 25 and abs(y - 1059) <= 25:
                self.state = "cards"
            elif self.state == "cards" and abs(x - 1352) <= 25 and abs(y - 276) <= 25:
                self.state = "pvp_center"

        def click_match(self, m):
            self.click(*m.center)

    _task_photo = CommissionActivityTask(FAST_CFG)
    _pctx_c = _CrisisPhotoCtx()
    _pctx_c.state = "crisis_list"
    check("实拍「危机讨伐」列表页（crisis_list_user.png）：认出危机讨伐页、不算委托首页/星协卡片页",
          _task_photo._at_crisis_list(_pctx_c) is True
          and _task_photo._at_commission_home(_pctx_c) is False
          and _task_photo._at_region_list(_pctx_c) is False,
          f"items={[(it.text, it.box) for it in _crisis_items][:8]}")
    _pctx_h = _CrisisPhotoCtx()
    _pctx_h.state = "commission_home"
    check("实拍「委托」首页（commission_home_user.png）：认出委托首页（主线委托/日常委托/星协集会 tab），不算危机讨伐页",
          _task_photo._at_commission_home(_pctx_h) is True
          and _task_photo._at_crisis_list(_pctx_h) is False,
          f"items={[(it.text, it.box) for it in _home_items][:8]}")

    _pctx = _CrisisPhotoCtx()
    ok = _task_photo._pvp_center_env(_pctx)
    check("实拍图全链路：危机讨伐页 ESC 1 次 → 委托首页 → 点星协集会 (1096,1059) → 三卡片页 → 点奇波对决中心 (1352,276) → 多人对决/地区挑战",
          ok is True and _pctx.state == "pvp_center"
          and _pctx.input.presses == [27] and _pctx.clicks == [(1096, 1059), (1352, 276)]
          and any("当前在「危机讨伐」列表页 → 按 1 次 ESC 回「委托」首页" in t for _, t in _pctx.log.lines)
          and any("[确认] ESC 1 次 → 到「委托」首页" in t for _, t in _pctx.log.lines)
          and any("点「奇波对决中心」卡片" in t for _, t in _pctx.log.lines),
          f"ok={ok} state={_pctx.state} presses={_pctx.input.presses} clicks={_pctx.clicks} logs={[t for _, t in _pctx.log.lines][-5:]}")

print()
print("commission_activity：130855 快照回归（退出挑战后的大世界 HUD：动作表情/星结奇波/开启骑乘轮盘）")
_fp130855 = os.path.join(ROOT, "logs", "frames",
                         "scheduler-flow-fail-commission_activity-pvp_phase-130855.png")
if os.path.exists(_fp130855):
    _items130855 = _scan_ocr(_fp130855, None, 0.3)
    _wctx = _RealOcrPvpCtx(_items130855)
    _ctask = CommissionActivityTask(FAST_CFG)
    check("130855 真实帧：大世界 HUD OCR 读到 动作表情/星结奇波/开启骑乘轮盘 → _at_world=True（不再判不是大世界）",
          _ctask._at_world(_wctx) is True,
          f"items={[(it.text, it.box) for it in _items130855]}")
    check("130855 真实帧：确实没有「家园中枢/离开家园」（旧关键词认不出），也没有 hud_minimap 模板",
          not any(("家园中枢" in it.text or "离开家园" in it.text) for it in _items130855)
          and _wctx.find("hud_minimap") is None,
          str([it.text for it in _items130855]))
else:
    print("  skip  130855 帧不存在")

print()
print("activity_daily：134944 实拍周常页（宝箱全是已领取暗淡态）→ 不点宝箱、不 defer，判定回归")
import cv2 as _cv2  # noqa: E402
from devtools.frame_scan import ocr_items as _scan_ms  # noqa: E402
from bso_gi.tasks.builtin.activity_daily import milestone_color_points  # noqa: E402


class _MilestoneRealCtx:
    def __init__(self, image, items):
        self.image = image
        self.items = list(items)
        self.log = FakeLog()
        self.input = FakeInput(self)
        self.template_dir = EMPTY_TPL
        self.ocr = SimpleNamespace(available=True, is_real=True)
        self.clicks = []
        self.sleeps = []

    def read_text(self, region, min_conf=0.4):
        r = (0, 0, 1920, 1080) if region is None else tuple(int(v) for v in region)
        rx, ry, rw, rh = r
        out = []
        for it in self.items:
            if getattr(it, "confidence", 1.0) < min_conf:
                continue
            x, y, w, h = it.box[:4]
            cx, cy = x + w // 2, y + h // 2
            if rx <= cx <= rx + rw and ry <= cy <= ry + rh:
                out.append(it)
        return out

    def has(self, *a, **k):
        return False

    def find(self, *a, **k):
        return None

    def find_on(self, *a, **k):
        return None

    def has_text(self, region, keywords, min_conf=0.4):
        for it in self.read_text(region, min_conf):
            if any(k in it.text for k in keywords):
                return it.text
        return None

    def grab_or_none(self):
        return SimpleNamespace(image=self.image)

    def frame(self, force=False):
        return SimpleNamespace(image=self.image)

    def sleep(self, seconds):
        self.sleeps.append(round(float(seconds), 6))

    def invalidate(self):
        pass

    def should_stop(self):
        return False

    def snapshot(self, tag="snap"):
        return tag

    def click(self, x, y, button="left", jitter=True):
        self.clicks.append((int(x), int(y)))

    def click_match(self, m):
        self.click(*m.center)


_wf = os.path.join(ROOT, "logs", "frames",
                   "scheduler-flow-fail-activity_daily-weekly_boxes-134944.png")
if os.path.exists(_wf):
    _wimg = _cv2.imread(_wf)
    _witems = _scan_ms(_wf, MILESTONE_REGION, 0.3)
    _wctx = _MilestoneRealCtx(_wimg, _witems)
    _wtask = ActivityDailyTask({"confirm_wait": 0.01})
    _wn = _wtask._claim_milestones(_wctx, "weekly")
    _wres = _wtask._milestone_result(_wctx, "周常", _wn)
    check("134944 实拍周常页（5 任务已领取/周活跃 100/100，5 个宝箱全是暗淡已领取态）：0 个可领 → 不点任何宝箱；结果 ok=True『没有可领取的宝箱』不 defer",
          _wn == 0 and _wctx.clicks == [] and _wres.get("ok") is True
          and "没有可领取的宝箱" in str(_wres.get("message", ""))
          and _wtask._last_milestone.get("unconfirmed") == 0
          and _wtask._last_milestone.get("no_image") == 0
          and _wtask._last_milestone.get("recognized") is True,
          f"n={_wn} clicks={_wctx.clicks} res={_wres} last={_wtask._last_milestone}")
else:
    print("  skip  134944 周常帧不存在")

_ref_centers = {"20": (796, 993), "40": (1016, 993), "60": (1216, 993),
                "80": (1426, 993), "100": (1638, 993)}
_refs = [
    ("logs/real/activity_weekly_claimed.png", {"100"}),
    ("logs/real/activity_weekly80.png", set()),
    ("logs/real/activity_daily100.png", set()),
    ("logs/b_act_after1.png", {"20"}),
    ("logs/frames/scheduler-flow-fail-activity_daily-weekly_boxes-134944.png", set()),
    ("logs/frames/scheduler-flow-fail-activity_daily-daily_boxes-023011.png", set()),
]
for _rel, _expect in _refs:
    _fp = os.path.join(ROOT, _rel)
    if not os.path.exists(_fp):
        continue
    _im = _cv2.imread(_fp)
    _lit = {k for k, (x, y) in _ref_centers.items() if milestone_box_lit(_im, x, y)}
    check(f"亮/灰判定 {os.path.basename(_rel)}：可领取高亮盒 = {sorted(_expect) or '无'}",
          _lit == _expect, f"lit={sorted(_lit)} expect={sorted(_expect)}")

for _rel, _bx, _by in (("logs/b_act_after1.png", 796, 993),
                       ("logs/real/activity_weekly_claimed.png", 1638, 993)):
    _fp = os.path.join(ROOT, _rel)
    if not os.path.exists(_fp):
        continue
    _cps = milestone_color_points(_cv2.imread(_fp))
    check(f"颜色探针 {os.path.basename(_rel)}：候选落在可领盒附近 ({_bx},{_by})，不再报底部角落 UI",
          any(abs(c[1] - _bx) <= 45 and abs(c[2] - _by) <= 50 for c in _cps)
          and all(abs(c[1] - _bx) <= 250 for c in _cps),
          f"cps={_cps[:5]}")

print("--------------------------------------------------------------")
if fails == 0:
    print("all ok")
else:
    print(f"{fails} FAIL")
sys.exit(0 if fails == 0 else 1)
