"""危机讨伐 + 奇波对决（活跃）任务：复现两段用户录屏的完整链路。

**阶段一 · 危机讨伐**（录屏 ``logs/rec/v3``，1918x1056）：

    大世界 → ESC 菜单 →「委托」→ 委托首页（地区委托 tab）
    → 底部「星协集会」tab →「危机讨伐」卡片 → 难度 II（LV.30 列表）
    → OCR 找到「被阻截的路线」并点它所在行（不按固定坐标盲点；不选「管管奇波，救救草药」）
    →「单人挑战」→「开始委托」→ 加载/自动战斗
    → 识别右上角「自动战斗」开关：没开就点开，已经开着不点（亮绿进度弧 = ON）
    →「打开宝箱」弹窗：固定点「不领取结算」（不点「领取结算」/「消耗 3 倍领取」）
    → 二次确认框「是否放弃领取奖励并结算？」：OCR 找右下的「确认」按钮点它（不点「取消」）
    → MVP 结算页：**点人物/画面中央（角色）＝继续**（不点右上角「战斗统计」，点 MVP 下方空白不结算），点后新帧确认
      MVP 页消失；没有 MVP 的旧结算页才走「战斗统计 → 返回」原逻辑 → 回大世界。

**阶段二 · 奇波对决**（录屏 ``logs/rec/v4``，1918x1040；返回后「再进一次委托」）：

    大世界 → ESC 菜单 →「委托」→ 底部「星协集会」→「奇波对决中心」
    → 顶部「多人对决」tab →「练习赛」→「开始匹配」→ 等待匹配成功
    → 进入 PvP →（按录屏：暂停 →「放弃对决」→ 确认「放弃对决」）
    → DUEL DEFEAT →「退出挑战」→ 回大世界。

最后进 F5 活跃页逐项领取（日常活跃 / 周常活跃）由 ``activity_daily`` 任务负责。

缺口（录屏里看不到，需实机确认，详见 ``docs/research/ACTIVITY.md``）：
- MVP 结算页（123317 / 174450 帧 + v3 f_141..f_150）：**只点人物/画面中央＝继续，绝不主动点「战斗统计」**
  （用户 12-16 说明：右上角「战斗统计」是误触才会点到）。OCR 把金色 MVP 常读成 AIP/ALP/TVP/
  TOVTP，按位置+形态认；点后抓新帧确认 MVP 页消失，没消失就重新识别再点。
- 暂停 → 放弃对决 之间的菜单也没拍到（f_81 战斗 → f_84 确认弹窗）：实现成「点暂停后轮询
  OCR 是否出现『是否放弃对决』确认框或『放弃对决』菜单项；没出现就重试点暂停」。
- 自动战斗开关：OFF 态是「圆圈 + 循环箭头」（f_57，模板 ``battle_auto_off`` 0.96–1.0），
  ON 态是「括号 + 星 + 亮绿进度弧」（f_60+，ROI 亮绿像素 139–189；OFF 0–7）。战斗结束后的
  切镜阶段（f_135/138）开关图标会短暂回到 OFF 样，因此只在「挑战目标」仍为战斗阶段文字时
  才判定 OFF 并点击；目标变成「打开宝箱，领取任务奖励」后一律不动开关。
- 录屏里「自动战斗」是玩家在进入战斗后点开的（f_57 前 OFF → f_60 起 ON）；任务在检测到
  战斗中且 OFF 时点它，已 ON 则不点。若实机自动战斗默认关闭且 300s 内没打完，会 defer。
"""
from __future__ import annotations

import os
import re
import time
from types import SimpleNamespace
from typing import Any, Optional

from ..base import ParamSpec, Task, TaskContext, TaskResult, Verb
from ..common.ui import back_to_main
from . import get_actions
from .activity_daily import (
    DEFAULT_SCALES,
    DEFAULT_THRESHOLD,
    TEMPLATE_THRESHOLDS,
    ActivityDailyTask,
    box_center,
    pick_text_box,
)

# ══════════════════════════════════════════════════════════════════════════
# 阶段一：危机讨伐（1920x1080 客户区；录屏帧 1918x1056 换算）
# ══════════════════════════════════════════════════════════════════════════
HUB_TITLE_REGION = (0, 0, 320, 90)
MENU_REGION = (1400, 760, 520, 200)
BOTTOM_TAB_REGION = (600, 990, 700, 90)
CRISIS_CARD_REGION = (1050, 650, 720, 320)
CRISIS_TITLE_REGION = (0, 0, 320, 90)
DIFFICULTY_REGION = (20, 170, 170, 230)
DIFFICULTY_TEMPLATE = "commission_difficulty_2"
ROW_REGION = (170, 160, 650, 240)
SINGLE_REGION = (1350, 840, 360, 130)
SINGLE_TITLE_REGION = (10, 10, 320, 82)
START_REGION = (1350, 895, 470, 140)
#: 「打开宝箱」弹窗：只认「不领取结算」模板或 OCR（不点固定坐标）
SETTLE_REGION = (930, 690, 340, 150)
SETTLE_TEXT_REGION = (960, 690, 270, 140)
SETTLE_TEXTS = ("不领取结算",)
#: 点「不领取结算」后的二次确认框：标题「提示」，正文「是否放弃领取奖励并结算？」，
#: 按钮「取消」/「确认」（确认在右，绿色勾）。位置按用户手机拍照估算（确认按钮约
#: (930..1010, 490..510)），用 OCR 定位不写死；区域放宽 + 全屏 OCR 兜底。
GIVEUP_DIALOG_REGION = (160, 140, 1600, 800)
GIVEUP_DIALOG_TEXTS = (
    "是否放弃领取奖励并结算", "是否放弃领取奖励", "是否放弃领取", "放弃领取奖励",
)
#: 确认按钮区域：左边到 x=820（取消一般更靠左），覆盖照片估算 (930..1010, 490..510)
GIVEUP_CONFIRM_REGION = (820, 420, 1000, 520)
GIVEUP_CONFIRM_TEXTS = ("确认", "确定")
GIVEUP_CONFIRM_EXCLUDE = ("取消",)
#: 区域 OCR 没命中时的全屏兜底（限频调用）
GIVEUP_FULLSCREEN_REGION = (0, 0, 1920, 1080)
#: MVP 结算页右上角「战斗统计」& 右下角「返回」区域（仅用于点人物/画面中央时避让，绝不点）
STATS_BTN_REGION = (1650, 110, 260, 110)
RETURN_REGION = (1450, 880, 450, 140)
#: MVP 结算页：金色「MVP」大字 OCR 常读成 AIP/ALP/TVP/TOVTP/ETZP
#: （实测 123317 帧 MVP≈(1382,309,247,87) 读 AIP；v3 f_141..f_150 MVP≈(373,359,86,34) 读 TOVTP/TVP）
MVP_SCAN_REGION = (0, 0, 1920, 1080)
MVP_MIN_CONF = 0.3
MVP_Y_RANGE = (80, 760)          # MVP 只可能在画面中上部（排除底部 Tip 等小字）
MVP_AVOID_MARGIN = 70            # 点人物/画面中央时离「战斗统计/返回」区域的最小距离
#: 绝不点「战斗统计」：点人物/画面中央时避开的按钮区域（保留常量仅用于避让，不点）
MVP_AVOID_BOXES = (STATS_BTN_REGION, RETURN_REGION)

# ── 自动战斗开关（战斗界面右上角）────────────────────────────────────────
#: 开关图标 ROI（客户区 1920x1080；实际图按 w/1920、h/1080 比例换算）
AUTO_TOGGLE_ROI = (1834, 18, 70, 68)
#: 亮绿像素占 ROI 比例阈值（录屏 ON 约 3.2–4.3%，OFF 0–0.16%）
AUTO_GREEN_RATIO = 0.015
AUTO_OFF_SCORE = 0.82
#: 战斗 HUD 左上角挑战目标文字区 & 判断关键词
BATTLE_HUD_TEXT_REGION = (20, 60, 460, 230)
BATTLE_HUD_ACTIVE_TEXTS = ("挑战目标", "前往调查", "击败当前敌人", "完成委托", "秒内完成挑战")
BATTLE_CLEARED_TEXTS = ("打开宝箱", "领取任务奖励")
#: 屏幕中下「自动战斗中」横幅
AUTO_BANNER_REGION = (650, 840, 650, 130)

# ══════════════════════════════════════════════════════════════════════════
# 阶段二：奇波对决（录屏 v4，1918x1040 → 客户区 y×1080/1040≈×1.03846）
# ══════════════════════════════════════════════════════════════════════════
PVP_CENTER_REGION = (1100, 150, 800, 500)
PVP_TABS_REGION = (1000, 120, 700, 140)
PVP_DUEL_REGION = (1500, 700, 400, 300)
PVP_TEAM_REGION = (700, 930, 500, 100)
PVP_MATCH_REGION = (600, 890, 800, 150)
PVP_BATTLE_HUD_REGION = (1500, 650, 418, 250)
PVP_BATTLE_START_REGION = (0, 380, 1920, 240)
PVP_PAUSE_REGION = (1760, 0, 160, 120)
PVP_ABANDON_DIALOG_REGION = (300, 300, 1320, 520)
PVP_ABANDON_CONFIRM_REGION = (1000, 620, 500, 150)
PVP_EXIT_REGION = (650, 740, 400, 120)
#: 大世界右下角快捷键提示（离开家园 / 家园中枢）
WORLD_REGION = (1500, 650, 420, 220)


# ══════════════════════════════════════════════════════════════════════════
# 纯函数（测试直接调）
# ══════════════════════════════════════════════════════════════════════════
def battle_auto_green(image: Any) -> str:
    """看自动战斗开关 ROI 的亮绿弧线判断是否 ON。

    录屏实测（1918x1056 帧 ROI (1834,20,64,62)）：OFF 亮绿像素 0–7；ON 139–189。
    返回 ``"on"``（亮绿够多）/ ``"no_green"``（不够，需结合战斗 HUD 文本判断 OFF）/
    ``"unknown"``（无图或图太小）。图像按 1920x1080 客户区比例换算 ROI，适配其它分辨率。
    """
    if image is None:
        return "unknown"
    try:
        h, w = image.shape[:2]
    except Exception:  # noqa: BLE001
        return "unknown"
    if w < 200 or h < 200:
        return "unknown"
    x0 = int(round(AUTO_TOGGLE_ROI[0] * w / 1920.0))
    y0 = int(round(AUTO_TOGGLE_ROI[1] * h / 1080.0))
    x1 = int(round((AUTO_TOGGLE_ROI[0] + AUTO_TOGGLE_ROI[2]) * w / 1920.0))
    y1 = int(round((AUTO_TOGGLE_ROI[1] + AUTO_TOGGLE_ROI[3]) * h / 1080.0))
    roi = image[y0:y1, x0:x1]
    try:
        if roi is None or roi.size == 0:
            return "unknown"
        b = roi[:, :, 0].astype(int)
        g = roi[:, :, 1].astype(int)
        r = roi[:, :, 2].astype(int)
    except Exception:  # noqa: BLE001
        return "unknown"
    bright = int(((g > 185) & (g - r > 45) & (g - b > 5)).sum())
    area = int(roi.shape[0]) * int(roi.shape[1])
    if bright >= max(30, int(area * AUTO_GREEN_RATIO)):
        return "on"
    return "no_green"


class CommissionActivityTask(Task):
    name = "commission_activity"
    label = "活跃一条线（委托+对决+活跃）"
    description = "危机讨伐 → 奇波对决 → F5 活跃领取（日常/周常 + 宝箱）"
    default_interval = 6 * 3600
    default_enabled = True
    hide_in_task_list = False
    param_schema = (
        ParamSpec("battle_timeout", "战斗超时（秒）", "int", minimum=30),
        ParamSpec("open_timeout", "切页等待（秒）", "int", minimum=1),
        ParamSpec("return_timeout", "结算返回等待（秒）", "int", minimum=5),
    )

    def __init__(self, config=None):
        super().__init__(config)
        self.target = str(self.config.get("target", "被阻截的路线"))
        self.difficulty = str(self.config.get("difficulty", "II"))
        self.threshold = float(self.config.get("threshold", DEFAULT_THRESHOLD))
        self.thresholds = dict(TEMPLATE_THRESHOLDS)
        self.thresholds["menu_btn_commission"] = float(
            self.config.get("menu_threshold", 0.85))
        self.thresholds.update(self.config.get("thresholds", {}) or {})
        self.scales = tuple(self.config.get("scales", DEFAULT_SCALES))
        self.battle_timeout = float(self.config.get("battle_timeout", 300.0))
        self.return_timeout = float(self.config.get("return_timeout", 45.0))
        # 页面切换等待：默认 30s（可配），不要 7s 就放弃；点击没反应按 2.5s 间隔重试
        self.open_timeout = float(self.config.get("open_timeout", 30.0))
        self.open_click_interval = float(self.config.get("open_click_interval", 2.5))
        self.open_click_wait = float(self.config.get("open_click_wait", 3.0))
        self.open_max_clicks = max(1, int(self.config.get("open_max_clicks", 4)))
        self._open_hub_rounds = 0
        self._open_hub_clicks = 0
        self.click_delay = float(self.config.get("click_delay", 0.9))
        self.poll_interval = float(self.config.get("poll_interval", 0.8))
        # 自动战斗开关
        self.max_auto_clicks = int(self.config.get("max_auto_clicks", 4))
        self.auto_wait = float(self.config.get("auto_wait", 1.0))
        self.auto_window = float(self.config.get("auto_window", 30.0))
        # MVP 结算页：只点人物/画面中央＝继续（绝不点「战斗统计」）；MVP 页有常驻动画，
        # 不要求整帧静止：出现后等固定 mvp_click_delay 再点，点后按 OCR 连续 mvp_confirm_need 帧确认
        self.mvp_click_delay = float(self.config.get("mvp_click_delay", 1.2))
        self.mvp_max_clicks = max(1, int(self.config.get("mvp_max_clicks", 4)))
        self.mvp_confirm_need = max(1, int(self.config.get("mvp_confirm_need", 2)))
        # 点人物/画面中央后先可能是加载画面（近 10s 无 MVP 无锚点）：等锚点 25–40s，期间不点
        self.mvp_anchor_timeout = float(self.config.get("mvp_anchor_timeout", 30.0))
        # 最终结算页（SS/900pt/完成委托/返回）：点右下角「返回」后等下一画面
        self.final_return_timeout = float(self.config.get("final_return_timeout", 30.0))
        # 「不领取结算」后的「是否放弃领取奖励并结算？」确认框
        self.giveup_timeout = float(self.config.get("giveup_timeout", 25.0))
        self.giveup_grace = float(self.config.get("giveup_grace", 1.5))
        # 阶段二：奇波对决
        self.match_timeout = float(self.config.get("match_timeout", 120.0))
        self.pvp_enter_timeout = float(self.config.get("pvp_enter_timeout", 60.0))
        self.pvp_abandon_timeout = float(self.config.get("pvp_abandon_timeout", 30.0))
        self.pvp_end_timeout = float(self.config.get("pvp_end_timeout", 30.0))
        self.world_timeout = float(self.config.get("world_timeout", 30.0))
        self.abandon_pvp = bool(self.config.get("abandon_pvp", True))
        # 合并：奇波对决回到大世界后直接接 F5 活跃领取（activity_daily 作为阶段被调用）
        self.with_activity = bool(self.config.get("with_activity", True))
        self._battle_started_at = 0.0
        self._phase_state = {"crisis": False, "pvp": False}
        self._last_activity = None

    # ── 识别小工具 ────────────────────────────────────────────────────
    @staticmethod
    def _ocr_available(ctx: Any) -> bool:
        try:
            return bool(ctx.ocr.available)
        except Exception:  # noqa: BLE001
            return False

    def _find_template(self, ctx: TaskContext, name: str, region=None):
        thr = float(self.thresholds.get(name, self.threshold))
        try:
            return ctx.find(name, threshold=thr, region=region, scales=self.scales)
        except FileNotFoundError:
            return None
        except Exception:  # noqa: BLE001
            return None

    def _read_text(self, ctx: TaskContext, region, min_conf: float = 0.4) -> list:
        try:
            return list(ctx.read_text(region, min_conf=min_conf) or [])
        except Exception:  # noqa: BLE001
            return []

    def _text_list(self, ctx: TaskContext, region) -> list[str]:
        return [str(getattr(x, "text", "") or "") for x in self._read_text(ctx, region)]

    def _has_text_box(self, ctx: TaskContext, region, keywords, *,
                      exclude=()) -> Optional[tuple[int, int, int, int]]:
        items = self._read_text(ctx, region)
        box = pick_text_box(items, keywords, exclude=exclude)
        if box is not None:
            return box
        if not items and not exclude:
            try:
                hit = ctx.has_text(region, tuple(keywords), min_conf=0.4)
                if hit:
                    return (int(region[0]), int(region[1]), int(region[2]), int(region[3]))
            except Exception:  # noqa: BLE001
                pass
        return None

    def _click_text_or_template(self, ctx: TaskContext, *, template: Optional[str] = None,
                                templates=(), region=None, texts=(), exclude=(),
                                min_conf: float = 0.4) -> bool:
        """点击优先级：OCR 文字框中心（文字按钮优先）→ 模板兜底。无坐标兜底；没命中返回 False。"""
        if texts and region is not None:
            items = self._read_text(ctx, region, min_conf=min_conf)
            box = pick_text_box(items, texts, exclude=exclude)
            if box is not None:
                cx, cy = box_center(box)
                ctx.log.action("点击文字 %s (%d,%d)", "/".join(texts), cx, cy)
                ctx.click(cx, cy)
                ctx.sleep(self.click_delay)
                return True
        names = []
        if template:
            names.append(template)
        names.extend(str(t) for t in (templates or ()) if t)
        for name in names:
            m = self._find_template(ctx, name, region)
            if m is not None:
                ctx.log.action("点击模板 %s (score=%.2f)（OCR 没命中，模板兜底）", name,
                               float(getattr(m, "score", 0.0) or 0.0))
                ctx.click_match(m)
                ctx.sleep(self.click_delay)
                return True
        ctx.log.warn("[没找到] %s%s，等待重试",
                     f"模板 {'/'.join(names)}" if names else "",
                     f" / OCR {'/'.join(texts)}" if texts else "")
        return False

    # 菜单「委托」入口：模板（新旧两版）+ OCR 变体（含空格/异体字）；敏感度放宽到 0.25
    MENU_COMMISSION_TEXTS = ("委托", "委 托", "委讬", "委拖", "委托Adventure")
    MENU_COMMISSION_TEMPLATES = ("menu_btn_commission", "menu_btn_commission_v2")

    def _menu_open(self, ctx: TaskContext) -> bool:
        """ESC 菜单是否开着（信封/活跃/委托任一模板或文字命中都算）。"""
        try:
            if ctx.has("menu_btn_mail", threshold=0.85) or ctx.has("menu_btn_activity", threshold=0.85):
                return True
        except Exception:  # noqa: BLE001
            pass
        return self._menu_commission_box(ctx) is not None

    def _menu_commission_box(self, ctx: TaskContext):
        """找菜单里的「委托」入口：先模板（新旧两版），再 OCR 变体，返回 (box, desc)。"""
        for name in self.MENU_COMMISSION_TEMPLATES:
            m = self._find_template(ctx, name, MENU_REGION)
            if m is not None:
                cx, cy = int(m.center[0]), int(m.center[1])
                return (cx - 20, cy - 10, 40, 20), f"模板 {name} ({cx},{cy})"
        items = self._read_text(ctx, MENU_REGION, min_conf=0.25)
        box = pick_text_box(items, self.MENU_COMMISSION_TEXTS, exclude=("商城", "商阪"))
        if box is not None:
            return box, f"OCR「{self._menu_text_of(items, box)}」"
        return None

    def _menu_text_of(self, items, box):
        for it in items or []:
            b = getattr(it, "box", None)
            if b is not None and len(b) >= 4 and \
                    (int(b[0]), int(b[1]), int(b[2]), int(b[3])) == tuple(box):
                return str(getattr(it, "text", "") or "")
        return "?"

    def _click_hit(self, ctx: TaskContext, hit) -> None:
        kind, val = hit
        if kind == "template":
            ctx.click_match(val)
        else:
            cx, cy = box_center(val)
            ctx.click(cx, cy)
        ctx.sleep(self.click_delay)

    def _wait_until(self, ctx: TaskContext, check, timeout: float) -> bool:
        deadline = time.time() + max(0.05, float(timeout))
        while time.time() < deadline:
            if ctx.should_stop():
                return False
            try:
                if check():
                    return True
            except Exception:  # noqa: BLE001
                pass
            ctx.sleep(self.poll_interval)
        if ctx.should_stop():
            return False
        try:
            return bool(check())
        except Exception:  # noqa: BLE001
            return False

    # ── 页面判定 ──────────────────────────────────────────────────────
    def _at_hub(self, ctx: TaskContext) -> bool:
        if self._find_template(ctx, "commission_page", HUB_TITLE_REGION) is not None:
            return True
        return self._has_text_box(ctx, HUB_TITLE_REGION, ("委托",),
                                  exclude=("危机讨伐", "星协")) is not None

    def _at_region_list(self, ctx: TaskContext) -> bool:
        """星协集会三卡片页（模板 commission_crisis / pvp_center_card，或 OCR 危机讨伐/日渡尘影/奇波对决中心）。"""
        if self._at_crisis_list(ctx):
            return False        # 危机讨伐列表页不是星协集会卡片页
        for name, region in (("commission_crisis", CRISIS_CARD_REGION),
                             ("pvp_center_card", PVP_CENTER_REGION)):
            if self._find_template(ctx, name, region) is not None:
                return True
        if self._has_text_box(ctx, CRISIS_CARD_REGION, ("危机讨伐",)) is not None:
            return True
        try:
            items = self._read_text(ctx, (0, 0, 1920, 1080), min_conf=0.3)
            if pick_text_box(items, ("危机讨伐", "日渡尘影", "奇波对决中心")) is not None:
                return True
        except Exception:  # noqa: BLE001
            pass
        return False

    def _at_crisis_list(self, ctx: TaskContext) -> bool:
        if self._find_template(ctx, "commission_crisis_title", CRISIS_TITLE_REGION) is not None:
            return True
        return self._has_text_box(ctx, CRISIS_TITLE_REGION, ("危机讨伐",)) is not None

    def _at_world(self, ctx: TaskContext) -> bool:
        if self._find_template(ctx, "hud_minimap", (0, 0, 280, 220)) is not None:
            return True
        # 大世界/家园 HUD 右下角会 OCR 出不同字样（离开家园/家园中枢/回奇波/动作表情/星结奇波…）
        box = self._has_text_box(ctx, WORLD_REGION,
                                 ("家园中枢", "离开家园", "唤回奇波", "唤回", "回奇波",
                                  "动作表情", "动作表", "星结奇波", "开启骑乘轮盘"))
        return box is not None

    # ── 阶段一：委托 → 危机讨伐 ─────────────────────────────────────
    def _open_hub(self, ctx: TaskContext) -> bool:
        """ESC 菜单 →「委托」→ 委托首页（页面切换默认最多等 30s，多次重试；不 7s 就放弃）。

        每轮日志 `[重试] 打开委托页 第N次`：
        - ESC 没开菜单 → 重按 ESC；
        - 菜单开着 → 模板（新旧两版/多尺度）+ OCR 变体（委托/委 托/委讬/委拖）找「委托」，点了没跳就重试点击；
        - 一轮仍不进 → ESC 重来下一轮；总超时才 defer 并写清轮数/点击次数。
        """
        self._open_hub_rounds = 0
        self._open_hub_clicks = 0
        if self._at_hub(ctx):
            return True
        actions = get_actions()
        timeout = max(0.1, float(self.open_timeout))
        deadline = time.time() + timeout
        interval = max(0.05, float(self.open_click_interval))
        wait_slice = max(0.05, float(self.open_click_wait))
        rounds = 0
        clicks = 0
        while time.time() < deadline:
            if ctx.should_stop():
                break
            rounds += 1
            ctx.log.info("[重试] 打开委托页 第%d次", rounds)
            if self._at_hub(ctx):
                self._open_hub_rounds = rounds
                return True
            # 1) 菜单没开？ESC 打开（没看到菜单就重按一次）
            if self._menu_commission_box(ctx) is None and not self._menu_open(ctx):
                for esc_try in range(2):
                    if ctx.should_stop() or time.time() >= deadline:
                        break
                    ctx.log.action("按 ESC 打开菜单")
                    actions.press(ctx, "escape")
                    ctx.sleep(0.9)
                    if hasattr(ctx, "invalidate"):
                        ctx.invalidate()
                    if self._at_hub(ctx):
                        self._open_hub_rounds = rounds
                        return True
                    if self._menu_commission_box(ctx) is not None:
                        break
                    ctx.log.warn("[重试] 打开委托页 第%d次：ESC 后没看到菜单，再按一次", rounds)
            # 2) 重新找菜单里的「委托」并点击；没跳转 → 间隔 2-3s 重试点击
            for click_try in range(self.open_max_clicks):
                if ctx.should_stop() or time.time() >= deadline:
                    break
                if self._at_hub(ctx):
                    self._open_hub_rounds = rounds
                    return True
                clicked = self._click_text_or_template(
                    ctx, template="menu_btn_commission",
                    templates=("menu_btn_commission_v2",),
                    region=MENU_REGION,
                    texts=self.MENU_COMMISSION_TEXTS,
                    exclude=("商城", "商阪"), min_conf=0.25)
                if not clicked:
                    ctx.log.warn("[重试] 打开委托页 第%d次：菜单里没找到「委托」，重新开菜单", rounds)
                    break
                clicks += 1
                self._open_hub_clicks = clicks
                ctx.sleep(1.0)
                slice_t = min(wait_slice, max(0.05, deadline - time.time()))
                if self._wait_until(ctx, lambda: self._at_hub(ctx), slice_t):
                    ctx.log.info("[确认] 点「委托」→ 看到委托首页（第%d轮，第%d次点击）",
                                 rounds, click_try + 1)
                    self._open_hub_rounds = rounds
                    return True
                ctx.log.warn("[未确认] 第%d轮第%d次点「委托」后没进入委托首页，稍后重试点击",
                             rounds, click_try + 1)
                if not self._menu_open(ctx):
                    # 菜单已关 = 点击被接受、页面在加载：等页面出来，不乱按 ESC 退到更远
                    remaining = max(0.05, deadline - time.time())
                    if self._wait_until(ctx, lambda: self._at_hub(ctx), remaining):
                        ctx.log.info("[确认] 点「委托」→ 页面加载后看到委托首页（第%d轮）", rounds)
                        self._open_hub_rounds = rounds
                        return True
                    break
                ctx.sleep(min(interval, max(0.05, deadline - time.time())))
            if ctx.should_stop():
                break
            if self._at_hub(ctx):
                self._open_hub_rounds = rounds
                return True
            if time.time() < deadline:
                ctx.log.info("[重试] 打开委托页 第%d次未成功，ESC 重来", rounds)
                actions.press(ctx, "escape")
                ctx.sleep(0.7)
                if hasattr(ctx, "invalidate"):
                    ctx.invalidate()
        self._open_hub_rounds = rounds
        if not ctx.should_stop():
            ctx.log.warn("[未确认] 打不开委托页（已尝试 %d 轮 / %d 次点击，超时 %.0fs）",
                         rounds, clicks, timeout)
        return self._at_hub(ctx)


    def _go_region_cards(self, ctx: TaskContext) -> bool:
        """委托首页 → 底部「星协集会」tab → 星协集会卡片页（OCR 命中才点，等待+确认）。"""
        if self._at_region_list(ctx):
            return True
        for attempt in range(3):
            if ctx.should_stop():
                return False
            clicked = self._click_text_or_template(
                ctx, region=BOTTOM_TAB_REGION, texts=("星协集会",),
                exclude=("地区委托",))
            if clicked:
                ctx.sleep(1.0)
                if self._wait_until(ctx, lambda: self._at_region_list(ctx), self.open_timeout):
                    return True
                ctx.log.warn("[未确认] 点「星协集会」后没进入卡片页（第%d次）", attempt + 1)
            else:
                ctx.sleep(self.poll_interval)
        return self._wait_until(ctx, lambda: self._at_region_list(ctx), self.open_timeout)

    def _enter_crisis(self, ctx: TaskContext) -> bool:
        """星协集会卡片页 → 点「危机讨伐」卡片（模板/OCR）→ 确认危机讨伐列表出现。"""
        if not self._go_region_cards(ctx):
            ctx.log.warn("[没找到] 星协集会「危机讨伐」卡片")
            return False
        for attempt in range(3):
            if ctx.should_stop():
                return False
            clicked = self._click_text_or_template(
                ctx, template="commission_crisis", region=CRISIS_CARD_REGION,
                texts=("危机讨伐",))
            if clicked:
                ctx.sleep(1.0)
                if self._wait_until(ctx, lambda: self._at_crisis_list(ctx), self.open_timeout):
                    return True
                ctx.log.warn("[未确认] 点「危机讨伐」后没进入列表（第%d次）", attempt + 1)
            else:
                ctx.sleep(self.poll_interval)
        return self._wait_until(ctx, lambda: self._at_crisis_list(ctx), self.open_timeout)

    @staticmethod
    def difficulty_selected_color(image, cx: int, cy: int) -> bool:
        """难度按钮选中态颜色：高亮（亮/高饱和）占比明显高于暗态；用于点后复核。"""
        if image is None:
            return False
        try:
            h, w = image.shape[:2]
            import numpy as np
            sx, sy = w / 1920.0, h / 1080.0
            x0, x1 = max(0, int((cx - 34) * sx)), min(w, int((cx + 34) * sx))
            y0, y1 = max(0, int((cy - 26) * sy)), min(h, int((cy + 26) * sy))
            roi = np.asarray(image[y0:y1, x0:x1]).astype(int)
            if roi.ndim != 3 or roi.shape[2] < 3 or roi.size == 0:
                return False
            mx, mn = roi.max(axis=2), roi.min(axis=2)
            bright = int((((mx - mn) > 45) & (mx > 120)).sum())
            ratio = bright / float(roi.shape[0] * roi.shape[1])
            return ratio >= 0.08
        except Exception:  # noqa: BLE001
            return False

    def _select_stage(self, ctx: TaskContext) -> bool:
        """选难度 II（模板）→ OCR 找到目标条目 → 点条目 → 确认单人挑战页出现。"""
        m = None
        for attempt in range(3):
            if ctx.should_stop():
                return False
            m = self._find_template(ctx, DIFFICULTY_TEMPLATE, DIFFICULTY_REGION)
            if m is not None:
                break
            ctx.log.warn("[没找到] 难度 %s 按钮（模板 %s），等待重试", self.difficulty,
                         DIFFICULTY_TEMPLATE)
            ctx.sleep(self.poll_interval)
        if m is None:
            # 文字/罗马数字按钮 OCR 兜底：难度 II / 难度II / 难度Ⅱ / II / Ⅱ（区域 + 全屏）
            roman = str(self.difficulty or "II")
            texts = (f"难度 {roman}", f"难度{roman}", f"难度 {roman.upper()}", f"难度{roman.upper()}",
                     roman, roman.upper())
            box = None
            for region in (DIFFICULTY_REGION, (0, 0, 1920, 1080)):
                items = self._read_text(ctx, region, min_conf=0.3)
                # 注意不能把 "I" 当排除词（它是 "II" 的子串，会把 II 也排掉）
                box = pick_text_box(items, texts, exclude=("III", "IV", "V", "VI", "难度 I", "挑战"))
                if box is not None:
                    break
            if box is not None:
                cx, cy = box_center(box)
                ctx.log.action("选难度 %s（模板没命中，OCR 兜底 %d,%d）", self.difficulty, cx, cy)
                m = SimpleNamespace(score=0.0, center=(cx, cy))
            else:
                ctx.log.warn("[没找到] 难度 %s 按钮（模板 %s / OCR 变体都没命中），取消选择（不盲点）",
                             self.difficulty, DIFFICULTY_TEMPLATE)
                try:
                    ctx.snapshot("crisis-difficulty-fail")
                except Exception:  # noqa: BLE001
                    pass
                return False
        else:
            ctx.log.action("选难度 %s（模板 %.2f）", self.difficulty,
                           float(getattr(m, "score", 0.0) or 0.0))
        ctx.click_match(m)
        ctx.sleep(self.click_delay)
        # 难度选中态颜色复核（真实帧）：点完应亮起；仍暗只告警，后面用目标条目 OCR 确认
        try:
            frame = ctx.grab_or_none()
            img = getattr(frame, "image", None) if frame is not None else None
            if img is not None and getattr(img, "shape", (0, 0))[1] >= 1900:
                if not self.difficulty_selected_color(img, int(m.center[0]), int(m.center[1])):
                    ctx.log.warn("[未确认] 点难度 %s 后颜色仍偏暗（选中态颜色检查）", self.difficulty)
                else:
                    ctx.log.info("[确认] 难度 %s 选中态高亮（颜色）", self.difficulty)
        except Exception:  # noqa: BLE001
            pass
        if not self._ocr_available(ctx):
            ctx.log.warn("没有 OCR，无法定位条目「%s」；按用户要求不盲点固定坐标", self.target)
            return False
        box = None
        for _retry in range(3):
            self._wait_until(
                ctx,
                lambda: self._has_text_box(ctx, ROW_REGION, (self.target,)) is not None,
                min(5.0, max(0.1, self.open_timeout)))
            box = self._has_text_box(ctx, ROW_REGION, (self.target,))
            if box is not None:
                break
            # 点了没看到列表刷新 → 重新识别难度按钮再点一次（不放弃）
            m2 = self._find_template(ctx, DIFFICULTY_TEMPLATE, DIFFICULTY_REGION)
            if m2 is None:
                ctx.log.warn("[没找到] 难度 %s 按钮，无法重试", self.difficulty)
                break
            ctx.log.warn("[重试] 点难度 %s 后没看到「%s」，再点一次（第 %d 次）",
                         self.difficulty, self.target, _retry + 1)
            ctx.click_match(m2)
            ctx.sleep(self.click_delay)
        if box is None:
            ctx.log.warn("[没找到] 危机讨伐条目「%s」，不盲点", self.target)
            return False
        cx, cy = box_center(box)
        ctx.log.action("点危机讨伐条目「%s」(%d,%d)", self.target, cx, cy)
        ctx.click(cx, cy)
        ctx.sleep(self.click_delay)
        ctx.sleep(0.8)
        # 确认：点完条目后详情页出现「单人挑战」模板 或 OCR「单人挑战」
        ok = self._wait_until(
            ctx,
            lambda: self._find_template(ctx, "commission_single", SINGLE_REGION) is not None
            or self._has_text_box(ctx, SINGLE_REGION, ("单人挑战",)) is not None,
            self.open_timeout)
        if not ok:
            ctx.log.warn("[未确认] 点条目「%s」后没看到单人挑战按钮", self.target)
            try:
                ctx.snapshot("crisis-single-fail")
            except Exception:  # noqa: BLE001
                pass
            return False
        return not ctx.should_stop()

    # ── 自动战斗开关 ──────────────────────────────────────────────────
    def _battle_hud_phase(self, ctx: TaskContext) -> str:
        """fighting / cleared / unknown（依据左上挑战目标 OCR）。"""
        joined = " ".join(self._text_list(ctx, BATTLE_HUD_TEXT_REGION))
        if any(k in joined for k in BATTLE_CLEARED_TEXTS):
            return "cleared"
        if any(k in joined for k in BATTLE_HUD_ACTIVE_TEXTS):
            return "fighting"
        return "unknown"

    def _auto_banner_on(self, ctx: TaskContext) -> bool:
        joined = " ".join(self._text_list(ctx, AUTO_BANNER_REGION))
        return "自动战斗" in joined

    def _auto_state(self, ctx: TaskContext) -> str:
        """自动战斗开关状态：'on' / 'off' / 'unknown'。

        ON 判定：ROI 亮绿弧线（主）+「自动战斗中」横幅 OCR（辅）。
        OFF 判定：战斗 HUD 仍在（fighting）且没有亮绿/横幅；OCR 不可用/切镜头时用
        ``battle_auto_off`` 模板（只在开打后的 auto_window 秒内，避免战斗结束切镜误判）。
        战斗已结束（挑战目标变成「打开宝箱，领取任务奖励」）→ unknown，不动开关。
        """
        color = "unknown"
        frame = None
        try:
            frame = ctx.grab_or_none()
        except Exception:  # noqa: BLE001
            frame = None
        if frame is not None:
            img = getattr(frame, "image", None)
            if img is None:
                try:
                    import numpy as np  # noqa: F401

                    img = frame.image
                except Exception:  # noqa: BLE001
                    img = None
            color = battle_auto_green(img)
        if color == "on":
            return "on"
        if self._auto_banner_on(ctx):
            return "on"
        phase = self._battle_hud_phase(ctx)
        if phase == "fighting":
            return "off"
        if phase == "cleared":
            return "unknown"
        # OCR 读不到文字（切镜头/加载）或 OCR 不可用：模板兜底，只限开打后短窗口
        if self._battle_started_at and (time.time() - self._battle_started_at) <= self.auto_window:
            m = self._find_template(ctx, "battle_auto_off", (1780, 0, 140, 120))
            if m is not None:
                return "off"
        return "unknown"

    # ── 结算 / 战斗统计 / 返回 ────────────────────────────────────────
    def _settle_button(self, ctx: TaskContext):
        """「打开宝箱」弹窗：固定「不领取结算」按钮（模板优先，OCR 次之）。

        关键词只认「不领取结算」；「领取结算」不含「不」字，不会被命中。
        """
        m = self._find_template(ctx, "settlement_decline", SETTLE_REGION)
        if m is not None:
            return ("template", m)
        items = self._read_text(ctx, SETTLE_TEXT_REGION)
        box = pick_text_box(items, SETTLE_TEXTS)
        if box is not None:
            return ("ocr", box)
        return None

    # ── MVP 结算页：点人物/画面中央＝继续（不点「战斗统计」，点 MVP 下方空白不结算）──
    def _mvp_text_box(self, ctx: TaskContext, items=None):
        """MVP 结算页的「MVP」文字框（OCR 常把金色大字读成 AIP/ATP/ALP/TVP/TOVTP/ETZP）。

        位置限定在画面中上部（实测：MVP≈(1382,309,247,87) 读 AIP/ATP；
        MVP≈(373,359,86,34) 读 TOVTP/TVP），文本形态：含 MVP 或 2–6 个大写字母+P。
        找不到返回 None（表示当前不是 MVP 结算页）。
        """
        if items is None:
            items = self._read_text(ctx, MVP_SCAN_REGION, min_conf=MVP_MIN_CONF)
        lo, hi = MVP_Y_RANGE
        best = None
        for it in items:
            text = self._compact(getattr(it, "text", "") or "").upper()
            if not text:
                continue
            box = getattr(it, "box", None)
            if box is None or len(box) < 4:
                continue
            try:
                x, y, w, h = [int(v) for v in box[:4]]
            except (TypeError, ValueError):
                continue
            if w <= 0 or h <= 0:
                continue
            cy = y + h // 2
            if not (lo <= cy <= hi):
                continue
            if not ("MVP" in text or re.fullmatch(r"[A-Z]{2,6}P", text) or text == "AP"):
                continue
            if w * h < 40 * 20:
                continue
            key = (w * h, -cy)
            if best is None or key > best[0]:
                best = (key, (x, y, w, h))
        return best[1] if best else None

    def _mvp_click_point(self, ctx: TaskContext, size=(1920, 1080)) -> tuple[int, int]:
        """MVP 结算页点「人物/画面中央」推进（点 MVP 下方空白不结算，用户 17:xx 实测）。

        取当前帧中心 (w//2, h//2)；若中心恰好落在右上「战斗统计」/右下「返回」避让区，
        往中央附近挪开（绝不点战斗统计/返回）。
        """
        width, height = int(size[0]), int(size[1])
        try:
            frame = ctx.grab_or_none()
            img = getattr(frame, "image", None) if frame is not None else None
            if img is not None and len(getattr(img, "shape", ())) >= 2:
                height, width = int(img.shape[0]), int(img.shape[1])
        except Exception:  # noqa: BLE001
            pass
        cx, cy = width // 2, height // 2
        avoids = []
        for b in MVP_AVOID_BOXES:
            try:
                avoids.append(tuple(int(v) for v in b[:4]))
            except Exception:  # noqa: BLE001
                pass

        def _blocked(x: int, y: int) -> bool:
            return any(ax - MVP_AVOID_MARGIN <= x <= ax + aw + MVP_AVOID_MARGIN
                       and ay - MVP_AVOID_MARGIN <= y <= ay + ah + MVP_AVOID_MARGIN
                       for ax, ay, aw, ah in avoids)

        if not _blocked(cx, cy):
            return int(cx), int(cy)
        for dx, dy in ((0, 80), (0, 160), (-80, 0), (-160, 0), (0, -80)):
            x, y = cx + dx, cy + dy
            if 20 <= x <= width - 20 and 20 <= y <= height - 20 and not _blocked(x, y):
                return int(x), int(y)
        return int(cx), int(cy)

    def _at_after_mvp(self, ctx: TaskContext, items=None, *, include_final: bool = True) -> bool:
        """离开 MVP 结算页后的下一画面锚点。

        锚点集合：
        - 委托页（地区委托/星协集会/危机讨伐/主线委托/日常委托/委托标题/commission_page 模板）
        - 奇波对决中心（多人对决/地区挑战）
        - 大世界 HUD、家园中枢/离开家园
        - 最终结算页（182637：SS 徽章、900pt、完成委托、360/270 秒内完成挑战、被阻截的路线、
          战斗统计、返回）——include_final=False 时不认这一页（用于点「返回」后确认已离开）
        加载画面（无 MVP 无锚点）不算，但也不算失败。
        """
        if items is None:
            items = self._read_text(ctx, MVP_SCAN_REGION, min_conf=MVP_MIN_CONF)
        texts = " ".join(self._compact(getattr(it, "text", "") or "") for it in (items or []))
        if any(k in texts for k in ("地区委托", "星协集会", "危机讨伐", "主线委托",
                                    "日常委托", "多人对决", "地区挑战",
                                    "家园中枢", "家园中", "离开家园")):
            return True
        if include_final:
            if any(k in texts for k in ("完成委托", "完成挑战", "被阻截的路线",
                                        "战斗统计", "返回")):
                return True
            if re.search(r"\d+\s*pt", texts, re.I) or "SS" in texts.upper():
                return True        # 最终结算页分数/徽章（900pt / SS）
        try:
            if self._at_world(ctx):
                return True
            if self._has_text_box(ctx, HUB_TITLE_REGION, ("委托",),
                                  exclude=("危机讨伐", "星协")) is not None:
                return True
        except Exception:  # noqa: BLE001
            pass
        for name, region in (("hud_minimap", (0, 0, 280, 220)),
                             ("commission_page", HUB_TITLE_REGION),
                             ("daily_commission_page", HUB_TITLE_REGION),
                             ("pvp_center_card", PVP_CENTER_REGION)):
            try:
                if self._find_template(ctx, name, region) is not None:
                    return True
            except Exception:  # noqa: BLE001
                pass
        return False

    def _final_return_point(self, ctx: TaskContext):
        """最终结算页右下角「返回」按钮中心：OCR「返回」→ 模板 commission_return → 右下黄色按钮块。

        实测 182637：OCR「返回」(1657,925,52,35) 中心 (1683,942)（区域 OCR 0.72）；
        模板 commission_return 0.984 @(1687,943)；右下黄色按钮 bbox (1557,920,256,48) 中心 (1685,944)。
        绝不点右上「战斗统计」。
        """
        try:
            items = list(ctx.read_text((1350, 760, 570, 260), min_conf=0.2) or [])
            box = pick_text_box(items, ("返回",), exclude=("返回匹配", "返回大世界", "退出挑战"))
            if box is not None:
                cx, cy = box_center(box)
                return (cx, cy), "OCR「返回」"
        except Exception:  # noqa: BLE001
            pass
        try:
            m = self._find_template(ctx, "commission_return", RETURN_REGION)
            if m is not None:
                return ((int(m.center[0]), int(m.center[1])),
                        f"模板 commission_return ({float(getattr(m, 'score', 0.0) or 0.0):.2f})")
        except Exception:  # noqa: BLE001
            pass
        try:
            import cv2 as _cv2
            frame = ctx.grab_or_none()
            img = getattr(frame, "image", None) if frame is not None else None
            if img is not None and len(getattr(img, "shape", ())) >= 2:
                h, w = int(img.shape[0]), int(img.shape[1])
                x0, y0 = int(w * 0.62), int(h * 0.68)
                roi = img[y0:h, x0:w, :3]
                hsv = _cv2.cvtColor(roi, _cv2.COLOR_BGR2HSV)
                mask = ((hsv[:, :, 0] >= 15) & (hsv[:, :, 0] <= 40)
                        & (hsv[:, :, 1] >= 90) & (hsv[:, :, 2] >= 170)).astype("uint8")
                n, _lab, stats, _cent = _cv2.connectedComponentsWithStats(mask, 8)
                best = None
                for i in range(1, n):
                    bx, by, bw, bh, area = [int(v) for v in stats[i]]
                    if area < max(1500, int(0.0008 * w * h)):
                        continue
                    ar = bw / float(max(1, bh))
                    if not (2.0 <= ar <= 10.0):
                        continue
                    if best is None or area > best[0]:
                        best = (area, bx, by, bw, bh)
                if best is not None:
                    return ((x0 + best[1] + best[3] // 2, y0 + best[2] + best[4] // 2),
                            f"右下黄色按钮 ({best[0]}px)")
        except Exception:  # noqa: BLE001
            pass
        return None, ""

    def _is_final_settlement(self, ctx: TaskContext, items=None, *,
                             mvp_present=None) -> bool:
        """最终结算页判定（不靠固定 SS/900pt 字样，也不靠 MVP 页也有的「战斗统计」）。

        条件（当前帧 OCR 没有 MVP）：
        - 右下 OCR 看到「返回」按钮；或
        - 有结算分数/时间标记（pt 通配，如 750pt/1200pt/OCR 读成 9o0pt；或 TIME）
          **并且**有挑战目标清单（完成委托 / 完成挑战 / 秒内完成挑战）。
        只有「战斗统计」（MVP 页也有）或等级字样（SS/S/A/B/C/D）不算。
        """
        if items is None:
            items = self._read_text(ctx, MVP_SCAN_REGION, min_conf=MVP_MIN_CONF)
        if mvp_present is None:
            mvp_present = self._mvp_text_box(ctx, items=items) is not None
        if mvp_present:
            return False
        texts = " ".join(self._compact(getattr(it, "text", "") or "") for it in (items or []))
        if any(k in texts for k in ("地区委托", "星协集会", "危机讨伐", "主线委托",
                                    "日常委托", "多人对决", "地区挑战",
                                    "家园中枢", "家园中", "离开家园")):
            return False
        # 1) 右下「返回」按钮（OCR 文字框；只用 OCR，避免颜色/模板在无关页误判）
        try:
            ret_items = list(ctx.read_text((1350, 760, 570, 260), min_conf=0.2) or [])
            if pick_text_box(ret_items, ("返回",),
                             exclude=("返回匹配", "返回大世界", "退出挑战")) is not None:
                return True
        except Exception:  # noqa: BLE001
            pass
        # 2) 分数(pt 通配)/TIME + 挑战目标清单
        has_score_or_time = (bool(re.search(r"\d[\w]{0,6}\s*pt\b", texts, re.I))
                             or "TIME" in texts.upper())
        has_goal = any(k in texts for k in ("完成委托", "完成挑战", "秒内完成挑战"))
        return bool(has_score_or_time and has_goal)

    def _wait_next_after_return(self, ctx: TaskContext) -> bool:
        """点「返回」后抓帧确认进入下一画面（委托页/大世界/奇波对决中心等）；仍在最终结算页返回 False。"""
        deadline = time.time() + max(0.1, self.final_return_timeout)
        poll = 0.4
        confirm = 0
        while time.time() < deadline:
            if ctx.should_stop():
                return False
            ctx.sleep(poll)
            if hasattr(ctx, "invalidate"):
                ctx.invalidate()
            items = self._read_text(ctx, MVP_SCAN_REGION, min_conf=MVP_MIN_CONF)
            if self._is_final_settlement(ctx, items=items):
                return False        # 「返回」还没生效/仍在最终结算页 → 重新识别再点
            if self._at_after_mvp(ctx, items=items, include_final=False):
                confirm += 1
                if confirm >= self.mvp_confirm_need:
                    return True
            else:
                confirm = 0
        return False

    def _leave_final_settlement(self, ctx: TaskContext) -> bool:
        """最终结算页：点右下角「返回」→ 抓帧确认进入下一画面；点后仍是结算页就再点（≤3 次）。

        「返回」按钮还没渲染/OCR 不到时在 final_return_timeout 内等它出现（不按 ESC）。
        """
        deadline = time.time() + max(0.5, self.final_return_timeout)
        attempt = 0
        last_warn = 0.0
        while time.time() < deadline and attempt < 3:
            if ctx.should_stop():
                return False
            pt, how = self._final_return_point(ctx)
            if pt is None:
                now = time.time()
                if now - last_warn >= 2.0:
                    last_warn = now
                    ctx.log.warn("[没找到] 最终结算页「返回」按钮（OCR/模板/右下黄色按钮都没命中），等待出现")
                ctx.sleep(0.4)
                if hasattr(ctx, "invalidate"):
                    ctx.invalidate()
                continue
            attempt += 1
            ctx.log.action("最终结算页：点右下角「返回」(%d,%d)（%s；第%d/3次，不点「战斗统计」）",
                           pt[0], pt[1], how, attempt)
            ctx.click(pt[0], pt[1])
            if self._wait_next_after_return(ctx):
                ctx.log.info("[确认] 点「返回」后进入下一画面（连续 %d 次 OCR 看到委托页/大世界/奇波对决中心等）",
                             self.mvp_confirm_need)
                return True
            ctx.log.warn("[未确认] 点「返回」后仍在最终结算页/没看到下一画面（第%d/3次）", attempt)
            if hasattr(ctx, "invalidate"):
                ctx.invalidate()
        return False

    def _wait_settle(self, ctx: TaskContext) -> bool:
        """等战斗结束弹「打开宝箱」，点「不领取结算」；期间按需开启自动战斗。"""
        deadline = time.time() + max(0.1, self.battle_timeout)
        start_retries = 0
        auto_clicks = 0
        auto_logged_on = False
        while time.time() < deadline:
            if ctx.should_stop():
                return False
            hit = self._settle_button(ctx)
            if hit is not None:
                kind, val = hit
                if kind == "template":
                    ctx.log.action("打开宝箱：点「不领取结算」（模板）")
                else:
                    ctx.log.action("打开宝箱：点「不领取结算」(%d,%d)", *box_center(val))
                self._click_hit(ctx, hit)
                return True
            # 自动战斗开关：ON 不动；OFF 才点开（点完复核，最多 max_auto_clicks 次）
            state = self._auto_state(ctx)
            if state == "on":
                if not auto_logged_on:
                    ctx.log.info("自动战斗已开启，不点开关")
                    auto_logged_on = True
            elif state == "off" and auto_clicks < self.max_auto_clicks:
                m = self._find_template(ctx, "battle_auto_off", AUTO_TOGGLE_ROI)
                if m is not None:
                    ctx.log.action("自动战斗未开启，点开开关（模板 %.2f）",
                                   float(getattr(m, "score", 0.0) or 0.0))
                    ctx.click_match(m)
                    auto_clicks += 1
                    ctx.sleep(self.auto_wait)
                    continue
                ctx.log.warn("[没找到] 自动战斗开关模板 battle_auto_off，等待重试")
                ctx.sleep(self.poll_interval)
                continue
            # 开始委托没点中 → 还在单人挑战页（commission_go 只在那一页出现）：重试
            if start_retries < 2:
                m = self._find_template(ctx, "commission_go", START_REGION)
                if m is not None:
                    ctx.log.info("还停在单人挑战页，重试点「开始委托」")
                    ctx.click_match(m)
                    start_retries += 1
                    ctx.sleep(self.click_delay)
                    continue
            ctx.sleep(self.poll_interval)
        return False

    @staticmethod
    def _compact(text: str) -> str:
        """OCR 文本归一化：去掉所有空白（「确 认」→「确认」）与常见标点。"""
        s = "".join(str(text or "").split())
        for ch in ("？", "?", "！", "!", "。", "，", ",", "：", ":", "（", "）", "(", ")"):
            s = s.replace(ch, "")
        return s

    @classmethod
    def _items_have_text(cls, items, keywords) -> bool:
        joined = cls._compact(" ".join(str(getattr(x, "text", "") or "") for x in items))
        return any(cls._compact(k) in joined for k in keywords)

    @classmethod
    def _pick_giveup_confirm_box(cls, items):
        """从 OCR 结果里找「确认」按钮（排除「取消」；归一化空白）。

        多个候选（如全屏 OCR 时）取**中心 x 最大**的那个——确认按钮在右。
        """
        cands = []
        for it in items:
            text = cls._compact(getattr(it, "text", "") or "")
            if not text:
                continue
            if any(ex in text for ex in GIVEUP_CONFIRM_EXCLUDE):
                continue
            if not (any(k in text for k in GIVEUP_CONFIRM_TEXTS) or text.endswith("认")):
                continue
            b = getattr(it, "box", None)
            if b is not None and len(b) >= 4:
                cands.append((int(b[0]), int(b[1]), int(b[2]), int(b[3])))
            else:
                try:
                    cands.append((int(getattr(it, "x", 0)), int(getattr(it, "y", 0)),
                                  int(getattr(it, "w", 0)), int(getattr(it, "h", 0))))
                except (TypeError, ValueError):
                    pass
        if not cands:
            return None
        return max(cands, key=lambda b: (b[0] + b[2] // 2, b[1] + b[3] // 2))

    @staticmethod
    def _ocr_snippet(items, n: int = 10) -> str:
        parts = [str(getattr(x, "text", "") or "") for x in (items or [])[:n]]
        return " / ".join(p for p in parts if p) or "（空）"

    def _confirm_giveup_dialog(self, ctx: TaskContext) -> bool:
        """点「不领取结算」后：OCR 看到「是否放弃领取奖励并结算？」→ 点「确认」（不点取消）。

        定位顺序：确认区（820,420,1000,520，按用户照片估算覆盖确认按钮）→ 对话框区域 →
        全屏 OCR 兜底（限频）+ 文本去空白归一化（「确 认」也能读）；确认在右取最右的。
        日志带 `[确认框]` 前缀（看到/没看到、OCR 片段、按钮坐标），不再静默等待。
        返回 True=已点「确认」且弹窗消失；False=没等到弹窗/没点到（调用方继续后续步骤）。
        """
        timeout = max(0.1, self.giveup_timeout)
        deadline = time.time() + timeout
        clicked = 0
        absent_since = None
        attempt = 0
        last_full_ocr = 0.0
        seen_once = False
        ctx.log.info("[确认框] 等待「是否放弃领取奖励并结算？」（最多 %.1fs；区域=%s）",
                     timeout, GIVEUP_DIALOG_REGION)
        while time.time() < deadline:
            if ctx.should_stop():
                ctx.log.info("[确认框] 被中断（clicked=%d）", clicked)
                return False
            attempt += 1
            items = self._read_text(ctx, GIVEUP_DIALOG_REGION, min_conf=0.25)
            present = self._items_have_text(items, GIVEUP_DIALOG_TEXTS)
            box = self._pick_giveup_confirm_box(
                self._read_text(ctx, GIVEUP_CONFIRM_REGION, min_conf=0.25))
            if box is None:
                box = self._pick_giveup_confirm_box(items)
            # 区域 OCR 没命中正文或按钮 → 全屏 OCR 兜底（最多每 2.5s 一次，第一次立即）
            if not present or box is None:
                now = time.time()
                if now - last_full_ocr >= 2.5:
                    last_full_ocr = now
                    full_items = self._read_text(ctx, GIVEUP_FULLSCREEN_REGION, min_conf=0.25)
                    full_present = self._items_have_text(full_items, GIVEUP_DIALOG_TEXTS)
                    full_box = self._pick_giveup_confirm_box(full_items)
                    if full_present or full_box is not None:
                        ctx.log.info(
                            "[确认框] 区域OCR未完整命中，全屏OCR兜底：正文=%s 确认=%s（%d 条文本）",
                            full_present, full_box is not None, len(full_items))
                    if not present:
                        present = full_present
                    if box is None:
                        box = full_box
            if box is None and present:
                # 花体「确认」OCR 读不出（读成 角认/耳消）→ 用「取消」按钮位置：同一行右侧 300px 是确认
                for _it in items:
                    _t = self._compact(getattr(_it, "text", "") or "")
                    _b = getattr(_it, "box", None)
                    if "取消" in _t and _b is not None and len(_b) >= 4:
                        box = (int(_b[0] + _b[2] + 200), int(_b[1] + _b[3] // 2 - 25), 260, 50)
                        ctx.log.info("[确认框] OCR 没读出「确认」，按「取消」位置右移估算确认按钮 (%d,%d)",
                                     box[0] + box[2] // 2, box[1] + box[3] // 2)
                        break
            if not present:
                if clicked > 0:
                    ctx.log.info("[确认框] 已点「确认」，确认框消失")
                    return True
                if absent_since is None:
                    absent_since = time.time()
                elif time.time() - absent_since >= self.giveup_grace:
                    ctx.log.info(
                        "[确认框] %.1fs 内没看到确认框（区域+全屏OCR都未命中），继续后续步骤；"
                        "区域OCR读到 %d 条：%s", self.giveup_grace, len(items),
                        self._ocr_snippet(items))
                    return False
                if attempt <= 2 or attempt % 4 == 0:
                    ctx.log.info("[确认框] 第%d次OCR：还没看到确认框；对话框区域读到 %d 条：%s",
                                 attempt, len(items), self._ocr_snippet(items))
                ctx.sleep(self.poll_interval)
                continue
            absent_since = None
            if not seen_once:
                seen_once = True
                ctx.log.info("[确认框] 检测到确认框；OCR：%s", self._ocr_snippet(items))
            if box is None:
                if attempt <= 2 or attempt % 4 == 0:
                    ctx.log.warn(
                        "[确认框] 已看到正文但没读到「确认」按钮（第%d次）；OCR：%s",
                        attempt, self._ocr_snippet(items))
                ctx.sleep(self.poll_interval)
                continue
            cx, cy = box_center(box)
            ctx.log.action("[确认框] 点「确认」(%d,%d)（第%d次）", cx, cy, clicked + 1)
            ctx.click(cx, cy)
            clicked += 1
            ctx.sleep(self.click_delay)
            if clicked >= 3:
                still = self._items_have_text(
                    self._read_text(ctx, GIVEUP_DIALOG_REGION, min_conf=0.25),
                    GIVEUP_DIALOG_TEXTS)
                ctx.log.warn("[确认框] 「确认」已点 %d 次，确认框仍在=%s", clicked, still)
                return not still
        ctx.log.warn("[确认框] 等待确认框超时（%.1fs，clicked=%d）", timeout, clicked)
        return clicked > 0

    def _wait_stats_and_return(self, ctx: TaskContext) -> bool:
        """MVP 结算页推进：只点人物/画面中央（＝继续），**绝不点「战斗统计」/「返回」/ESC**。

        截图点击流程（不看整帧像素差）：
        - OCR 还看到 MVP（金色大字常读成 AIP/ATP/ALP/TVP/TOVTP）→ 等固定 mvp_click_delay
          （约 1.2s）再抓新帧，仍看到 MVP 就点人物/画面中央（当前帧 w//2,h//2，避开
          战斗统计/返回，最多 4 次）；点 MVP 下方空白不结算（用户 17:xx 实测）。
        - 点后抓新帧：OCR **不再见 MVP** 即认为这次点击生效 → 进入「等下一画面锚点」阶段；
          中间可能是**加载画面**（无 MVP、无锚点、持续近 10s）——加载画面期间不点任何东西、
          不判失败，只等锚点（mvp_anchor_timeout 默认 30s，25–40s 档）。
        - 锚点：委托页（地区委托/星协集会/危机讨伐/主线委托/日常委托/委托标题/模板）、
          奇波对决中心（多人对决/地区挑战）、大世界 HUD、家园中枢/离开家园、
          结算详情页（900pt 分数 / 完成委托 / 完成挑战 / 被阻截的路线 / 战斗统计）；连续
          mvp_confirm_need 次 OCR 看到锚点才返回 True。
        - 等待锚点期间若 OCR 又看到 MVP（真的还在/又回来）→ 回去再点人物/画面中央（≤4 次）。
        """
        started = time.time()
        deadline = started + max(0.1, self.return_timeout)
        poll = 0.4
        mvp_clicks = 0
        mvp_absent = 0          # 连续几次 OCR 没看到 MVP（要连续 2 次才算离开 MVP 页）
        confirm_count = 0
        anchor_deadline = None
        warned_cap = False
        last_progress_log = started
        ctx.log.info("结算页：等待 MVP 结算页（最多 %.1fs；只点人物/画面中央，不点「战斗统计」；"
                     "MVP 消失后等下一画面锚点 %.0fs，加载画面期间不点）",
                     self.return_timeout, self.mvp_anchor_timeout)
        while time.time() < deadline:
            if ctx.should_stop():
                return False
            if hasattr(ctx, "invalidate"):
                ctx.invalidate()
            items = self._read_text(ctx, MVP_SCAN_REGION, min_conf=MVP_MIN_CONF)
            mvp_box = self._mvp_text_box(ctx, items=items)
            if time.time() - last_progress_log >= 5.0:
                last_progress_log = time.time()
                anchor_now = (self._at_after_mvp(ctx, items=items, include_final=False)
                              if (mvp_box is None and mvp_clicks > 0) else False)
                final_now = (self._is_final_settlement(ctx, items=items)
                             if (mvp_box is None and mvp_clicks > 0) else False)
                ctx.log.info("结算页等待中：MVP=%s 下一画面锚点=%s 最终结算页=%s（已点人物/画面中央 %d 次；"
                             "锚点确认 %d/%d；已等 %.0fs）",
                             mvp_box is not None, anchor_now, final_now, mvp_clicks,
                             confirm_count, self.mvp_confirm_need, time.time() - started)
            if mvp_box is not None:
                # MVP 还在（或又回来）→ 等固定时间后再点人物/画面中央；不点战斗统计、不按 ESC
                mvp_absent = 0
                confirm_count = 0
                anchor_deadline = None
                if mvp_clicks >= self.mvp_max_clicks:
                    if not warned_cap:
                        warned_cap = True
                        ctx.log.warn("[未确认] MVP 结算页人物中心点了 %d 次仍看到 MVP，继续等待（不 ESC）",
                                     mvp_clicks)
                    ctx.sleep(poll)
                    continue
                ctx.log.info("[流] MVP 已出现：等 %.1fs 后再点人物/画面中央（第%d/%d次）",
                             self.mvp_click_delay, mvp_clicks + 1, self.mvp_max_clicks)
                try:
                    ctx.sleep(self.mvp_click_delay)
                except Exception:  # noqa: BLE001
                    pass
                if hasattr(ctx, "invalidate"):
                    ctx.invalidate()
                items2 = self._read_text(ctx, MVP_SCAN_REGION, min_conf=MVP_MIN_CONF)
                mvp_box = self._mvp_text_box(ctx, items=items2)
                if mvp_box is None:
                    continue        # 等完 MVP 已消失 → 回循环顶部进入等锚点
                pt = self._mvp_click_point(ctx)
                ctx.log.action("MVP 结算页：点人物/画面中央 (%d,%d) 继续（第%d/%d次，不点「战斗统计」，"
                               "不点 MVP 下方空白）", pt[0], pt[1], mvp_clicks + 1, self.mvp_max_clicks)
                ctx.click(*pt)
                mvp_clicks += 1
                ctx.sleep(poll)
                if hasattr(ctx, "invalidate"):
                    ctx.invalidate()
                items3 = self._read_text(ctx, MVP_SCAN_REGION, min_conf=MVP_MIN_CONF)
                post_mvp = self._mvp_text_box(ctx, items=items3)
                if post_mvp is None:
                    ctx.log.info("[复核] 第%d/%d次点人物中心 (%d,%d) → OCR 已看不到 MVP（再抓帧确认，"
                                 "连续 %d 次没 MVP 才算离开）",
                                 mvp_clicks, self.mvp_max_clicks, pt[0], pt[1],
                                 self.mvp_confirm_need)
                else:
                    ctx.log.info("[复核] 第%d/%d次点人物中心 (%d,%d) → OCR 仍见 MVP，稍后再点",
                                 mvp_clicks, self.mvp_max_clicks, pt[0], pt[1])
                continue
            # OCR 看不到 MVP。还没点过 → 还没到 MVP 结算页（或初始加载）→ 继续等 MVP
            if mvp_clicks <= 0:
                ctx.sleep(poll)
                continue
            # MVP 消失要连续 2 次 OCR 都没有 MVP 才算（单帧 OCR 漏读不切下一画面/最终结算页分支）
            mvp_absent += 1
            if mvp_absent < self.mvp_confirm_need:
                ctx.log.info("[复核] MVP 疑似消失（连续第%d/%d次 OCR 没读到 MVP）→ 再抓一帧确认",
                             mvp_absent, self.mvp_confirm_need)
                ctx.sleep(poll)
                continue
            # 点过且 MVP 连续 2 帧消失 → 等下一画面锚点（含加载画面；期间不点任何东西）
            if anchor_deadline is None:
                anchor_deadline = time.time() + max(0.1, self.mvp_anchor_timeout)
                ctx.log.info("[流] MVP 已消失（点击生效）→ 等下一画面锚点（最多 %.0fs；"
                             "加载画面无 MVP/无锚点期间不点任何东西）", self.mvp_anchor_timeout)
            # 最终结算页（SS/pt/完成委托/完成挑战/被阻截的路线/战斗统计）不是「已离开」：
            # 先点右下角「返回」，确认进到真正下一画面（委托页/大世界/对决中心）才通过
            if self._is_final_settlement(ctx, items=items, mvp_present=False):
                ctx.log.info("[确认] 已离开 MVP → 最终结算页（pt 分数/TIME+完成委托/完成挑战/右下返回）；"
                             "不按 ESC，先点右下角「返回」")
                if self._leave_final_settlement(ctx):
                    return True
                ctx.log.warn("[未确认] 最终结算页点「返回」后没进入下一画面")
                return False
            if self._at_after_mvp(ctx, items=items, include_final=False):
                confirm_count += 1
                if confirm_count >= self.mvp_confirm_need:
                    ctx.log.info("[确认] 已离开 MVP 结算页：连续 %d 次 OCR 看到下一画面锚点"
                                 "（点了 %d 次人物中心）", confirm_count, mvp_clicks)
                    return True
                ctx.sleep(poll)
                continue
            confirm_count = 0
            if time.time() >= anchor_deadline:
                ctx.log.warn("[未确认] MVP 已消失但 %.0fs 内没等到下一画面锚点（加载画面/页面异常）",
                             self.mvp_anchor_timeout)
                return False
            ctx.sleep(poll)
        return False

    def _back_to_world(self, ctx: TaskContext) -> bool:
        """ESC 回大世界（最多 5 次）；MVP 结算页还在时绝不按 ESC（返回 False，调用方回去点空白）。

        每次按 ESC 前后都先看画面：大世界锚点命中直接 True；MVP 还在就停手。
        """
        for _ in range(5):
            if ctx.should_stop():
                return False
            if hasattr(ctx, "invalidate"):
                ctx.invalidate()
            if self._at_world(ctx):
                return True
            if self._mvp_text_box(ctx) is not None:
                ctx.log.warn("[未确认] 还在 MVP 结算页 → 不按 ESC；回去继续点人物/画面中央")
                return False
            if self._is_final_settlement(ctx):
                ctx.log.warn("[未确认] 还在最终结算页（SS/pt/完成委托/返回）→ 不按 ESC；"
                             "回去点右下角「返回」")
                return False
            try:
                get_actions().press(ctx, "escape")
            except Exception:  # noqa: BLE001
                pass
            ctx.sleep(0.8)
        if hasattr(ctx, "invalidate"):
            ctx.invalidate()
        return self._at_world(ctx)

    # ── 阶段二：再进一次委托 → 奇波对决 ─────────────────────────────
    def _at_pvp_center(self, ctx: TaskContext) -> bool:
        """奇波对决中心页：顶部 tab 地区挑战 / 多人对决。"""
        items = self._read_text(ctx, PVP_TABS_REGION)
        return pick_text_box(items, ("多人对决", "多人对", "地区挑战", "地区挑")) is not None

    def _at_pvp_duel(self, ctx: TaskContext) -> bool:
        items = self._read_text(ctx, PVP_DUEL_REGION)
        return pick_text_box(items, ("练习赛", "邀请好友")) is not None

    def _at_pvp_team(self, ctx: TaskContext) -> bool:
        items = self._read_text(ctx, PVP_TEAM_REGION)
        return pick_text_box(items, ("开始匹配",)) is not None

    def _at_commission_home(self, ctx: TaskContext) -> bool:
        """是否在「委托」首页：底部 地区委托/星协集会 tab，或 主线委托/日常委托/往厄残影 卡片，或 委托 标题。"""
        try:
            items = self._read_text(ctx, BOTTOM_TAB_REGION)
            if pick_text_box(items, ("地区委托", "星协集会", "地区委", "星协集")) is not None:
                return True
        except Exception:  # noqa: BLE001
            pass
        try:
            full = self._read_text(ctx, (0, 0, 1920, 1080), min_conf=0.3)
            if pick_text_box(full, ("主线委托", "日常委托", "往厄残影",
                                    "地区委托", "星协集会")) is not None:
                return True
        except Exception:  # noqa: BLE001
            pass
        try:
            if self._at_hub(ctx):
                return True
        except Exception:  # noqa: BLE001
            pass
        return False

    def _pvp_center_env(self, ctx: TaskContext) -> bool:
        """再进一次委托 → 星协集会 → 点「奇波对决中心」卡片 → 奇波对决中心。

        卡片标题 OCR 常常读不出（203847 只读出 危机讨伐/日渡尘影）→ 用 pvp_center_card 模板
        （203847 裁出的「奇波对决中心」卡片标题）在 PVP_CENTER_REGION 找；OCR 读到时优先点
        文字框中心。点了没反应就重新识别卡片再点（≤3 次），进入后确认顶部 多人对决/地区挑战。
        """
        if self._at_commission_home(ctx):
            ctx.log.info("已在「委托」首页 → 直接点「星协集会」→「奇波对决中心」（不 ESC 回大世界）")
        elif self._at_crisis_list(ctx):
            # 讨伐结算后停在「危机讨伐」列表页 → 按 1 次 ESC 回「委托」首页（不 ESC 回大世界）
            ctx.log.info("当前在「危机讨伐」列表页 → 按 1 次 ESC 回「委托」首页（不 ESC 回大世界）")
            ctx.sleep(0.6)
            try:
                from . import get_actions
                get_actions().press(ctx, "escape")
            except Exception:  # noqa: BLE001
                pass
            ctx.sleep(0.8)
            if hasattr(ctx, "invalidate"):
                ctx.invalidate()
            if not self._wait_until(ctx, lambda: self._at_commission_home(ctx),
                                    max(5.0, self.open_timeout)):
                ctx.log.warn("按 1 次 ESC 后没确认到「委托」首页（地区委托/星协集会/主线委托/日常委托）；不再 ESC")
                return False
            ctx.log.info("[确认] ESC 1 次 → 到「委托」首页")
        elif self._at_region_list(ctx):
            ctx.log.info("已在星协集会三卡片页 → 直接点「奇波对决中心」")
        else:
            ctx.log.info("当前不在委托页/危机讨伐页 → ESC 菜单 → 委托")
            if not self._open_hub(ctx):
                ctx.log.warn("不在委托页，ESC 菜单重进委托失败")
                return False
        if not self._go_region_cards(ctx):
            ctx.log.warn("没看到星协集会三卡片页")
            return False
        for attempt in range(1, 4):
            if ctx.should_stop():
                return False
            if hasattr(ctx, "invalidate"):
                ctx.invalidate()
            if self._at_pvp_center(ctx):
                return True
            clicked = self._click_text_or_template(
                ctx, template="pvp_center_card", region=PVP_CENTER_REGION,
                texts=("奇波对决中心", "奇波对决", "对决中心"))
            if not clicked:
                ctx.sleep(self.poll_interval)
                continue
            ctx.sleep(1.0)
            wait = min(5.0, max(0.2, self.open_timeout))
            if self._wait_until(ctx, lambda: self._at_pvp_center(ctx), wait):
                ctx.log.info("[确认] 点「奇波对决中心」卡片 → 进入奇波对决中心（第%d次点击）", attempt)
                return True
            ctx.log.warn("[未确认] 点「奇波对决中心」卡片后没进入奇波对决中心 → 重新识别卡片再点"
                         "（第%d/3次）", attempt)
        return self._wait_until(ctx, lambda: self._at_pvp_center(ctx),
                                min(3.0, max(0.2, self.open_timeout)))

    def _pvp_in_battle(self, ctx: TaskContext) -> bool:
        if self._find_template(ctx, "pvp_pause", PVP_PAUSE_REGION) is not None:
            return True
        items = self._read_text(ctx, PVP_BATTLE_HUD_REGION)
        if pick_text_box(items, ("旋转镜头", "推拉镜头")) is not None:
            return True
        items = self._read_text(ctx, PVP_BATTLE_START_REGION)
        return pick_text_box(items, ("BATTLE",)) is not None

    def _pvp_exit_present(self, ctx: TaskContext) -> bool:
        items = self._read_text(ctx, PVP_EXIT_REGION)
        return pick_text_box(items, ("退出挑战", "返回匹配界")) is not None

    def _pvp_abandon(self, ctx: TaskContext) -> bool:
        """战斗中点上角 ‖（pvp_pause）→「放弃对决」确认框 → 点「放弃对决」→（有二次确认再点）→ 退出页。

        用户实拍（logs/real/pvp_abandon_dialog_user.png）：‖ 点下去直接弹「放弃对决」确认框
        （标题 放弃对决 / 正文「是否放弃对决?」/ 左 取消 右 放弃对决 / 右上 X）；不是暂停菜单。
        固定区域找不到正文或「放弃对决」按钮时用全屏 OCR 找（标题与按钮同名：取正文下方那个）；
        点后抓新帧确认对话框消失/到退出挑战页；没消失就重新识别按钮再点（≤3 次）。
        """
        deadline = time.time() + max(0.1, self.pvp_abandon_timeout)
        pause_clicks = 0
        last_pause = 0.0
        confirm_clicks = 0
        while time.time() < deadline:
            if ctx.should_stop():
                return False
            if self._pvp_exit_present(ctx):
                return True
            dlg_items = self._read_text(ctx, PVP_ABANDON_DIALOG_REGION)
            body_box = pick_text_box(dlg_items, ("是否放弃对决",))
            scan_items = list(dlg_items)
            if body_box is None:
                # 固定区域没读到正文 → 全屏 OCR 找（新 UI 位置/尺寸不同）
                scan_items = self._read_text(ctx, (0, 0, 1920, 1080), min_conf=0.3)
                body_box = pick_text_box(scan_items, ("是否放弃对决",))
                if body_box is not None:
                    ctx.log.info("放弃对决：固定对话框区没读到正文 → 全屏 OCR 找到「是否放弃对决」%s",
                                 tuple(body_box))
            if body_box is not None:
                body_cy = int(body_box[1] + body_box[3] // 2)
                target = None    # (cx, cy, how)
                # 1) 原确认按钮区 OCR（正文下方）
                btn_box = pick_text_box(self._read_text(ctx, PVP_ABANDON_CONFIRM_REGION), ("放弃对决",))
                if btn_box is not None and int(btn_box[1] + btn_box[3] // 2) > body_cy - 40:
                    target = (int(btn_box[0] + btn_box[2] // 2), int(btn_box[1] + btn_box[3] // 2),
                              "确认区 OCR")
                # 2) 全屏 OCR：正文下方最靠下的「放弃对决」（排除同名标题）
                if target is None:
                    if scan_items is dlg_items or not scan_items:
                        scan_items = self._read_text(ctx, (0, 0, 1920, 1080), min_conf=0.3)
                    cands = []
                    for it in scan_items:
                        txt = str(getattr(it, "text", "") or "")
                        bx = getattr(it, "box", None)
                        if "放弃对决" not in txt or "是否" in txt or bx is None or len(bx) < 4:
                            continue
                        cy = int(bx[1] + bx[3] // 2)
                        if cy <= body_cy - 40:
                            continue        # 正文/按钮行上方的是标题，不是按钮
                        cands.append((cy, int(bx[0] + bx[2] // 2)))
                    if cands:
                        cands.sort()
                        cy, cx = cands[-1]
                        target = (cx, cy, "全屏 OCR「放弃对决」")
                # 3) 模板兜底（确认区 → 全屏）
                if target is None:
                    m = self._find_template(ctx, "pvp_abandon_btn", PVP_ABANDON_CONFIRM_REGION)
                    if m is None:
                        m = self._find_template(ctx, "pvp_abandon_btn")
                    if m is not None and int(m.center[1]) > body_cy - 40:
                        target = (int(m.center[0]), int(m.center[1]),
                                  f"模板 pvp_abandon_btn ({float(getattr(m, 'score', 0.0) or 0.0):.2f})")
                if target is None:
                    ctx.log.warn("[没找到] 放弃对决确认框里的「放弃对决」按钮（确认区/全屏 OCR/模板都没命中），等待重试")
                    ctx.sleep(self.poll_interval)
                    continue
                if confirm_clicks >= 3:
                    ctx.log.warn("[未确认] 「放弃对决」按钮点了 3 次对话框仍在")
                    break
                confirm_clicks += 1
                ctx.log.action("放弃对决：点确认「放弃对决」(%d,%d)（%s，第%d/3次）",
                               target[0], target[1], target[2], confirm_clicks)
                ctx.click(target[0], target[1])
                ctx.sleep(max(0.2, self.click_delay))
                if hasattr(ctx, "invalidate"):
                    ctx.invalidate()
                ctx.sleep(0.5)
                if hasattr(ctx, "invalidate"):
                    ctx.invalidate()
                # 抓新帧确认：到退出页 / 二次确认 / 仍在对话框
                if self._pvp_exit_present(ctx):
                    ctx.log.info("[确认] 点「放弃对决」→ 对话框关闭，到退出挑战界面")
                    return True
                still = pick_text_box(
                    self._read_text(ctx, (0, 0, 1920, 1080), min_conf=0.3), ("是否放弃对决",))
                if still is None:
                    prompt_items = self._read_text(ctx, (0, 0, 1920, 1080), min_conf=0.3)
                    cbox = pick_text_box(prompt_items, ("确认放弃", "确定放弃", "确认", "确定"),
                                         exclude=("放弃对决", "取消", "是否放弃"))
                    if cbox is not None:
                        cx, cy = box_center(cbox)
                        ctx.log.action("放弃对决：出现二次确认 → 按 OCR 点「确认」(%d,%d)", cx, cy)
                        ctx.click(cx, cy)
                        ctx.sleep(max(0.2, self.click_delay))
                        if hasattr(ctx, "invalidate"):
                            ctx.invalidate()
                        ctx.sleep(0.5)
                        if self._pvp_exit_present(ctx):
                            ctx.log.info("[确认] 点二次确认「确认」→ 到退出挑战界面")
                            return True
                    ctx.log.info("[确认] 点「放弃对决」→ 对话框消失")
                    return True
                ctx.log.warn("[未确认] 点「放弃对决」后对话框仍在 → 重新识别按钮再点（第%d/3次）",
                             confirm_clicks)
                continue
            # 2) 旧 UI：暂停菜单里的「放弃对决」项（没有「是否放弃对决」正文）
            menu_box = pick_text_box(dlg_items, ("放弃对决",))
            if menu_box is None:
                if scan_items is dlg_items or not scan_items:
                    scan_items = self._read_text(ctx, (0, 0, 1920, 1080), min_conf=0.3)
                menu_box = pick_text_box(scan_items, ("放弃对决",), exclude=("是否放弃对决",))
            if menu_box is not None:
                cx, cy = box_center(menu_box)
                ctx.log.action("点暂停菜单「放弃对决」(%d,%d)", cx, cy)
                ctx.click(cx, cy)
                ctx.sleep(max(0.2, self.click_delay))
                if hasattr(ctx, "invalidate"):
                    ctx.invalidate()
                continue
            # 3) 还没看到确认框：点右上角 ‖（模板 pvp_pause；OCR 暂停 兜底）
            now = time.time()
            if pause_clicks < 3 and now - last_pause >= 2.5:
                m = self._find_template(ctx, "pvp_pause", PVP_PAUSE_REGION)
                if m is None:
                    m = self._find_template(ctx, "pvp_pause")
                if m is not None:
                    ctx.log.action("点右上角 ‖（放弃对决），打开「放弃对决」确认框")
                    ctx.click_match(m)
                    pause_clicks += 1
                    last_pause = now
                    ctx.sleep(0.8)
                    if hasattr(ctx, "invalidate"):
                        ctx.invalidate()
                    continue
                pbox = pick_text_box(self._read_text(ctx, PVP_PAUSE_REGION, min_conf=0.3),
                                     ("‖", "Ⅱ", "||", "暂停"))
                if pbox is None:
                    pbox = pick_text_box(self._read_text(ctx, (0, 0, 1920, 1080), min_conf=0.3),
                                         ("‖", "Ⅱ", "暂停"))
                if pbox is not None:
                    cx, cy = box_center(pbox)
                    ctx.log.action("点右上角暂停/‖（OCR %d,%d），打开「放弃对决」确认框", cx, cy)
                    ctx.click(cx, cy)
                    pause_clicks += 1
                    last_pause = now
                    ctx.sleep(0.8)
                    if hasattr(ctx, "invalidate"):
                        ctx.invalidate()
                    continue
                ctx.log.warn("[没找到] 右上角 ‖ 按钮（模板 pvp_pause / OCR 暂停 都没命中），等待重试")
                ctx.sleep(self.poll_interval)
                continue
            ctx.sleep(self.poll_interval)
        return self._pvp_exit_present(ctx)


    def _pvp_matching_started(self, ctx: TaskContext) -> bool:
        """点「开始匹配」生效：出现 匹配中/取消匹配/匹配成功，或已进对战/退出页。"""
        if self._pvp_in_battle(ctx) or self._pvp_exit_present(ctx):
            return True
        items = self._read_text(ctx, PVP_MATCH_REGION)
        return pick_text_box(items, ("匹配中", "取消匹配", "匹配成功")) is not None

    def _click_verify_step(self, ctx: TaskContext, *, label: str, click_fn, check_fn,
                           timeout: float, max_clicks: int = 3) -> bool:
        """截图点击：点后抓新帧确认进了下一页；没进就重新识别目标再点（≤max_clicks，每次记日志）。"""
        attempts = max(1, int(max_clicks))
        for attempt in range(1, attempts + 1):
            if ctx.should_stop():
                return False
            if hasattr(ctx, "invalidate"):
                ctx.invalidate()
            if check_fn():
                if attempt > 1:
                    ctx.log.info("[确认] %s：已在下一页（第%d次点击后）", label, attempt - 1)
                return True
            clicked = click_fn()
            if not clicked:
                ctx.log.warn("[没找到] %s 目标（OCR/模板/颜色都没命中）→ 重新识别再找（第%d/%d次）",
                             label, attempt, attempts)
                ctx.sleep(max(0.2, min(1.0, self.click_delay)))
                continue
            ctx.sleep(max(0.2, min(1.5, self.click_delay + 0.2)))
            if self._wait_until(ctx, check_fn, max(0.3, float(timeout))):
                ctx.log.info("[确认] %s：进入下一页（第%d次点击）", label, attempt)
                return True
            ctx.log.warn("[未确认] 点「%s」后没进下一页 → 重新识别目标再点（第%d/%d次）",
                         label, attempt, attempts)
        return bool(check_fn())

    def _run_pvp(self, ctx: TaskContext) -> bool:
        """多人对决 → 练习赛 → 开始匹配 → 进 PvP → 放弃对决 → 退出挑战 → 回大世界。

        每步都按截图点击：点后抓新帧看有没有进下一页；没进就重新识别目标再点（≤3 次），
        每次记录；目标 OCR 也读不到时用模板兜底（练习赛 pvp_practice / 开始匹配
        pvp_start_match / 退出挑战 pvp_exit_btn）。
        """
        step_wait = min(5.0, max(1.0, self.open_timeout))

        # 1) 顶部「多人对决」tab（OCR；没读到重新识别再点）
        def _click_multi_tab():
            return self._click_text_or_template(
                ctx, region=PVP_TABS_REGION, texts=("多人对决", "多人对"))

        if not self._click_verify_step(
                ctx, label="多人对决 tab", click_fn=_click_multi_tab,
                check_fn=lambda: self._at_pvp_duel(ctx),
                timeout=step_wait, max_clicks=3):
            ctx.log.warn("没进入「多人对决」页")
            return False

        # 2) 练习赛（OCR「练习赛」→ 模板 pvp_practice 兜底；点后确认进队伍页）
        def _click_practice():
            return self._click_text_or_template(
                ctx, template="pvp_practice", region=PVP_DUEL_REGION,
                texts=("练习赛", "练习"))

        if not self._click_verify_step(
                ctx, label="练习赛", click_fn=_click_practice,
                check_fn=lambda: self._at_pvp_team(ctx),
                timeout=step_wait, max_clicks=3):
            ctx.log.warn("没进入奇波对决队伍页（开始匹配）")
            return False

        # 3) 开始匹配（OCR「开始匹配」→ 模板 pvp_start_match 兜底；点后确认出现 匹配中/取消匹配）
        def _click_start_match():
            return self._click_text_or_template(
                ctx, template="pvp_start_match", region=PVP_TEAM_REGION,
                texts=("开始匹配", "开始匹"))

        if not self._click_verify_step(
                ctx, label="开始匹配", click_fn=_click_start_match,
                check_fn=lambda: self._pvp_matching_started(ctx),
                timeout=min(step_wait, max(1.0, self.match_timeout)), max_clicks=3):
            ctx.log.warn("点了「开始匹配」没反应（没出现 匹配中/取消匹配/匹配成功）")
            return False

        # 4) 等匹配成功（期间不再点「开始匹配」）
        deadline = time.time() + max(0.1, self.match_timeout)
        matched = False
        while time.time() < deadline:
            if ctx.should_stop():
                return False
            if self._pvp_in_battle(ctx) or self._pvp_exit_present(ctx):
                matched = True
                break
            if pick_text_box(self._read_text(ctx, PVP_MATCH_REGION), ("匹配成功",)) is not None:
                matched = True
                break
            ctx.sleep(self.poll_interval)
        if not matched:
            ctx.log.warn("匹配超时（%.0fs 没出现「匹配成功」）", self.match_timeout)
            return False
        ctx.log.info("匹配成功，等待进入对决")
        ctx.sleep(1.0)
        # 5) 等进入对战（旋转镜头/推拉镜头/BATTLE START/暂停按钮）或直接到退出页
        deadline = time.time() + max(0.1, self.pvp_enter_timeout)
        in_battle = False
        while time.time() < deadline:
            if ctx.should_stop():
                return False
            if self._pvp_exit_present(ctx):
                break
            if self._pvp_in_battle(ctx):
                in_battle = True
                break
            ctx.sleep(self.poll_interval)
        if in_battle and self.abandon_pvp:
            self._pvp_abandon(ctx)
        # 6) 等结算/退出页 → 点「退出挑战」（没反应重新识别再点 ≤3 次）→ 确认回大世界
        if not self._wait_until(ctx, lambda: self._pvp_exit_present(ctx), self.pvp_end_timeout):
            ctx.log.warn("没等到「退出挑战」界面")
            return False

        def _click_exit():
            return self._click_text_or_template(
                ctx, template="pvp_exit_btn", region=PVP_EXIT_REGION,
                texts=("退出挑战", "退出挑"))

        for attempt in range(1, 4):
            if ctx.should_stop():
                return False
            if self._at_world(ctx):
                return True
            if hasattr(ctx, "invalidate"):
                ctx.invalidate()
            if not _click_exit():
                break
            ctx.sleep(max(0.3, self.click_delay + 0.2))
            # 点后：要么直接回大世界，要么「退出挑战」消失（进入加载画面）→ 等加载完再认大世界
            if self._wait_until(ctx, lambda: self._at_world(ctx) or not self._pvp_exit_present(ctx),
                                min(step_wait, max(1.0, self.world_timeout))):
                if self._wait_until(ctx, lambda: self._at_world(ctx), max(float(self.world_timeout), 90.0)):
                    ctx.log.info("[确认] 退出挑战 → 加载完回到大世界")
                    return True
                ctx.log.warn("点「退出挑战」后加载完没等到大世界")
                return False
        if self._wait_until(ctx, lambda: self._at_world(ctx), max(float(self.world_timeout), 90.0)):
            return True
        ctx.log.warn("点「退出挑战」后没确认回到大世界（%.0fs）", self.world_timeout)
        return False
        return True

    # ── 主流程 ────────────────────────────────────────────────────────
    # ── Flow 回调 / 主流程 ────────────────────────────────────────────
    @staticmethod
    def _flow_path() -> str:
        try:
            from ...config import CONFIG_DIR
            from ...paths import BUNDLE_DIR
        except Exception:  # noqa: BLE001
            return ""
        for p in (os.path.join(CONFIG_DIR, "flows", "commission_activity.yaml"),
                  os.path.join(BUNDLE_DIR, "configs", "flows", "commission_activity.yaml")):
            if os.path.exists(p):
                return p
        return ""

    def _cb_open_hub(self, ctx: TaskContext, step) -> dict:
        ok = self._open_hub(ctx)
        if not ok:
            try:
                ctx.snapshot("commission-open-fail")
            except Exception:  # noqa: BLE001
                pass
            return {"ok": False,
                    "message": f"打不开委托页（ESC 菜单 → 委托；已尝试 {self._open_hub_rounds} 轮 / {self._open_hub_clicks} 次点击）"}
        return {"ok": True, "message": "已进入委托首页"}

    def _run_crisis_phase(self, ctx: TaskContext) -> tuple[bool, str]:
        if not self._enter_crisis(ctx):
            return False, "进不去危机讨伐（星协集会 → 危机讨伐 卡片）"
        if ctx.should_stop():
            return False, "被中断"
        if not self._select_stage(ctx):
            if ctx.should_stop():
                return False, "被中断"
            return False, f"没选到危机讨伐条目「{self.target}」（需要 OCR 找到该行）"
        if ctx.should_stop():
            return False, "被中断"

        ctx.log.action("点「单人挑战」")
        self._click_text_or_template(
            ctx, template="commission_single", region=SINGLE_REGION,
            texts=("单人挑战",))
        ctx.sleep(1.0)
        if self._ocr_available(ctx) and not self._wait_until(
                ctx,
                lambda: self._has_text_box(ctx, SINGLE_TITLE_REGION, ("单人挑战",)) is not None,
                self.open_timeout):
            if ctx.should_stop():
                return False, "被中断"
            return False, "点了单人挑战但没进单人挑战页"
        ctx.sleep(0.5)

        ctx.log.action("点「开始委托」")
        self._click_text_or_template(
            ctx, template="commission_go", region=START_REGION,
            texts=("开始委托",))
        self._battle_started_at = time.time()
        ctx.sleep(1.5)
        if ctx.should_stop():
            return False, "被中断"

        if not self._wait_settle(ctx):
            if ctx.should_stop():
                return False, "被中断"
            return False, (f"战斗/结算超时：{self.battle_timeout:.0f}s 内没等到"
                           "「打开宝箱 / 不领取结算」")
        if ctx.should_stop():
            return False, "被中断"

        # 点「不领取结算」后会出现二次确认框：是否放弃领取奖励并结算？→ 点「确认」
        self._confirm_giveup_dialog(ctx)
        ctx.sleep(1.5)
        if ctx.should_stop():
            return False, "被中断"
        # 离开 MVP 结算页（新帧确认）→ 画面已在委托页（最终结算页点「返回」后的下一画面）；
        # 不再 ESC 回大世界、不再重开 ESC 菜单重进委托（直接接 pvp_center 的 星协集会 → 奇波对决中心）
        if not self._wait_stats_and_return(ctx):
            if ctx.should_stop():
                return False, "被中断"
            return False, (f"结算页 {self.return_timeout:.0f}s 内没走完"
                           "「点人物/画面中央 → 确认离开 MVP → 最终结算页点返回 → 委托页」")
        if ctx.should_stop():
            return False, "被中断"
        if hasattr(ctx, "invalidate"):
            ctx.invalidate()
        if self._mvp_text_box(ctx) is not None:
            return False, "MVP 结算页一直没离开（只在点人物/画面中央，未按 ESC）"
        if self._is_final_settlement(ctx):
            return False, "最终结算页一直没离开（只点右下角「返回」，未按 ESC）"
        ctx.log.info("危机讨伐结算完成：已点「返回」（停在危机讨伐列表页）→ 下一步 ESC 1 次回「委托」首页 → 星协集会 → 奇波对决中心（不 ESC 回大世界）")
        return True, ""


    def _cb_crisis_phase(self, ctx: TaskContext, step) -> dict:
        ok, msg = self._run_crisis_phase(ctx)
        if ok:
            self._phase_state["crisis"] = True
        return {"ok": ok, "message": msg or "危机讨伐完成"}

    def _cb_pvp_center(self, ctx: TaskContext, step) -> dict:
        # 已在委托页就直接 星协集会 → 奇波对决中心；不在委托页才在 _pvp_center_env 里 ESC 菜单重进
        if not self._pvp_center_env(ctx):
            try:
                ctx.snapshot("pvp-reenter-fail")
            except Exception:  # noqa: BLE001
                pass
            return {"ok": False, "message": "进不去奇波对决中心（星协集会 → 奇波对决中心）"}
        return {"ok": True, "message": "已进入奇波对决中心"}

    def _cb_pvp_phase(self, ctx: TaskContext, step) -> dict:
        if not self._run_pvp(ctx):
            if ctx.should_stop():
                return {"ok": False, "message": "被中断"}
            return {"ok": False,
                    "message": "奇波对决未完成（多人对决 → 练习赛 → 匹配 → PvP → 退出挑战 某一步超时）"}
        self._phase_state["pvp"] = True
        return {"ok": True, "message": "奇波对决完成"}

    def _cb_activity(self, ctx: TaskContext, step):
        act_cfg = {k: self.config[k] for k in (
            "threshold", "thresholds", "scales", "max_claims", "max_scroll_pages",
            "scroll", "popup_wait", "poll_interval", "claim_retries", "confirm_wait",
            "click_delay", "open_timeout",
        ) if k in self.config}
        sub = self.config.get("activity")
        if isinstance(sub, dict):
            act_cfg.update(sub)
        ctx.log.info("委托 + 奇波对决完成，直接进 F5 活跃页领取日常/周常")
        act_res = ActivityDailyTask(act_cfg).run(ctx)
        self._last_activity = act_res
        return act_res

    def run(self, ctx: TaskContext) -> TaskResult:
        self._phase_state = {"crisis": False, "pvp": False}
        self._last_activity = None
        path = self._flow_path()
        if not path:
            return TaskResult.defer(600, "找不到流程定义 configs/flows/commission_activity.yaml")
        try:
            from ...flow import Step, load_flow, run_flow
            flow = load_flow(path)
        except Exception as e:  # noqa: BLE001
            return TaskResult.defer(600, f"加载委托流程失败: {e}")
        if self.with_activity:
            flow.steps.append(Step(
                id="activity",
                recognize={"type": "always"},
                action={"type": "call", "name": "activity"},
            ))
        callbacks = {
            "open_hub": self._cb_open_hub,
            "crisis_phase": self._cb_crisis_phase,
            "pvp_center": self._cb_pvp_center,
            "pvp_phase": self._cb_pvp_phase,
            "activity": self._cb_activity,
        }
        res = run_flow(ctx, flow, callbacks=callbacks)
        base = f"危机讨伐「{self.target}」(不领取结算) + 奇波对决练习赛 PvP"
        stats = {"crisis": bool(self._phase_state.get("crisis")),
                 "pvp": bool(self._phase_state.get("pvp"))}

        if ctx.should_stop():
            return TaskResult.defer(60, "被中断", **stats)

        if self.with_activity and self._last_activity is not None:
            ar = self._last_activity
            merged = dict(stats)
            merged["activity_ok"] = ar.verb is Verb.DONE
            for k in ("daily", "weekly", "daily_boxes", "weekly_boxes"):
                if isinstance(getattr(ar, "stats", None), dict) and k in ar.stats:
                    merged[k] = ar.stats[k]
            if res.verb is Verb.DONE and ar.verb is Verb.DONE:
                res.message = f"活跃一条线完成：{base} → {ar.message}"
                res.stats.update(merged)
                return res
            if ar.verb is not Verb.DONE:
                return TaskResult.defer(
                    float(getattr(ar, "defer_seconds", 1800.0) or 1800.0),
                    f"委托/对决已完成，但最后 F5 活跃领取未完成：{ar.message}",
                    reason=getattr(ar, "reason", "") or "", **merged)

        if res.verb is Verb.DONE:
            if not self.with_activity:
                res.message = f"活跃流程完成：{base}"
            res.stats.update(stats)
            if self.with_activity and self._last_activity is not None:
                res.stats["activity_ok"] = self._last_activity.verb is Verb.DONE
            return res

        # 阶段失败：保留已经完成的阶段统计（crisis / pvp）
        if self.with_activity and self._last_activity is not None and self._last_activity.verb is not Verb.DONE:
            ar = self._last_activity
            merged = dict(stats)
            merged["activity_ok"] = False
            for k in ("daily", "weekly", "daily_boxes", "weekly_boxes"):
                if isinstance(getattr(ar, "stats", None), dict) and k in ar.stats:
                    merged[k] = ar.stats[k]
            return TaskResult.defer(
                float(getattr(ar, "defer_seconds", 1800.0) or 1800.0),
                f"委托/对决已完成，但最后 F5 活跃领取未完成：{ar.message}",
                reason=getattr(ar, "reason", "") or "", **merged)
        res.stats.update(stats)
        return res


    def _back_main(self, ctx: TaskContext) -> bool:
        try:
            return bool(back_to_main(ctx, esc_times=3, anchor="hud_minimap"))
        except Exception:  # noqa: BLE001
            return False
