"""测试：内置任务接到动作层（bso_gi/tasks/builtin/*.py）。

不碰游戏、不真发键：用假 ctx / 假 input 记录按键事件，断言内置任务走
``bso_gi.actions`` 的语义动作、最终按下的 VK 正确。覆盖：

1. builtin 共用 Actions 缓存（get_actions / set_actions）
2. 源码里不再硬编码键值（ctx.key(...) / 0x1B / VK_ 常量 / ctx.input.hotkey(...)），
   含 common/ui.py 的 back_to_main
3. home_base：全流程 3 次 escape（VK 27），点击/时序/结果保持不变
4. claim_rewards：_ensure_menu / 全流程 ESC = escape（VK 27）
5. menu_roundtrip：开 / 关菜单 = escape（VK 27），含「第一次没开再按一次」分支
6. order_board：_goto_hub 的 escape（VK 27）；_produce 的 select_all = Ctrl+A（17/65）
7. common/ui.back_to_main：锚点存在 → 每次 escape（VK 27）+ 0.5s；
   锚点未采集 → 不按键直接返回 True
8. 用 set_actions 注入改过键位的 Actions → 任务按新 VK 发键（证明真的走动作表）
9. 真实 TaskContext + 假 input 的兼容性

用法::

    python tests/test_builtin_actions.py
"""
from __future__ import annotations

import inspect
import os
import re
import sys
from types import SimpleNamespace

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))

import tempdir as _td  # noqa: E402  统一清理临时目录

from bso_gi.actions import Actions  # noqa: E402
from bso_gi.tasks.base import TaskContext  # noqa: E402
from bso_gi.tasks.builtin import get_actions, set_actions  # noqa: E402
from bso_gi.tasks.builtin.claim_rewards import ClaimRewardsTask  # noqa: E402
from bso_gi.tasks.builtin.home_base import MENU_HUB, HomeBaseTask  # noqa: E402
from bso_gi.tasks.builtin.menu_roundtrip import MenuRoundTripTask  # noqa: E402
from bso_gi.tasks.builtin.order_board import BTN_START, QTY_FIELD, OrderBoardTask  # noqa: E402
from bso_gi.tasks.builtin.self_check import SelfCheckTask  # noqa: E402
from bso_gi.tasks.common.ui import back_to_main  # noqa: E402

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
# 放一个假的 hud_minimap.png：让 back_to_main 认为「锚点已采集」，走按 ESC 的回退分支
TPL_WITH_ANCHOR = os.path.join(tmp, "tpl_anchor")
os.makedirs(TPL_WITH_ANCHOR, exist_ok=True)
with open(os.path.join(TPL_WITH_ANCHOR, "hud_minimap.png"), "wb") as _f:
    _f.write(b"\x89PNG\r\n")


# ════════════════════════════════════════════════════════════════════════
# 假对象
# ════════════════════════════════════════════════════════════════════════
class FakeInput:
    """记录按键 / 点击 / 输入文字；有 key_down/key_up（组合键用）。"""

    def __init__(self, with_down=True):
        self.events = []
        self.with_down = with_down

    def key_press(self, vk, hold=0.03):
        self.events.append(("press", int(vk), round(float(hold), 6)))

    def key_down(self, vk):
        if not self.with_down:
            raise RuntimeError("该后端不支持独立按下")
        self.events.append(("down", int(vk)))

    def key_up(self, vk):
        if not self.with_down:
            raise RuntimeError("该后端不支持独立抬起")
        self.events.append(("up", int(vk)))

    def click(self, x, y, button="left", hold=0.02):
        self.events.append(("click", int(x), int(y)))

    def type_text(self, text):
        self.events.append(("type", str(text)))

    def hotkey(self, *vks, hold=0.02):
        # 正常迁移后任务不应该再直接调 hotkey（测试里记录下来好断言）
        self.events.append(("hotkey",) + tuple(int(v) for v in vks))


class PressOnlyInput(FakeInput):
    """只有 key_press 的输入（组合键会失败）。"""

    def __init__(self):
        super().__init__(with_down=True)

    def key_down(self, vk):  # 报「不支持」，模拟手柄那类后端
        raise RuntimeError("不支持独立按下")

    def key_up(self, vk):
        raise RuntimeError("不支持独立抬起")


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


class FakeCtx:
    """够内置任务跑的假 TaskContext：识别一律「找不到」，记录按键/点击/sleep。"""

    def __init__(self, found=(), wait_plan=None, texts=None, stop=False, input_=None):
        self.input = input_ if input_ is not None else FakeInput()
        self.log = FakeLog()
        self.sleeps = []
        self.invalidated = 0
        self.clicked = []
        self.found = set(found or ())
        self.wait_plan = {k: list(v) for k, v in (wait_plan or {}).items()}
        self.waits = []
        self._texts = list(texts or [])
        self._stop = stop
        self.template_dir = EMPTY_TPL

    # 输入 / 时序
    def click(self, x, y, button="left", jitter=True):
        self.clicked.append((int(x), int(y)))
        self.input.events.append(("click", int(x), int(y)))

    def click_match(self, m):
        cx, cy = m.center
        self.click(cx, cy)

    def sleep(self, seconds):
        self.sleeps.append(round(float(seconds), 6))

    def invalidate(self):
        self.invalidated += 1

    def should_stop(self):
        return bool(self._stop)

    # 识别（一律找不到）
    def has(self, name, **kw):
        return name in self.found

    def find(self, name, **kw):
        return None

    def find_on(self, frame, name, **kw):
        return None

    def wait(self, name, timeout=10.0, threshold=0.85, **kw):
        self.waits.append(name)
        plan = self.wait_plan.get(name)
        if plan:
            return plan.pop(0)
        if name in self.found:
            return SimpleNamespace(score=0.92, center=(10, 10), name=name)
        return None

    def read_text(self, region, **kw):
        return list(self._texts)

    def has_text(self, region, keywords, **kw):
        return None

    def grab_or_none(self):
        return None

    def frame(self, force=False):
        return None

    def snapshot(self, tag="snap"):
        return tag


def presses(ctx):
    return [e for e in ctx.input.events if e[0] == "press"]


def key_events(ctx):
    return [e for e in ctx.input.events if e[0] in ("press", "down", "up")]


# ════════════════════════════════════════════════════════════════════════
print("builtin 共用 Actions 缓存")
print("-" * 56)

set_actions(None)
a1 = get_actions()
a2 = get_actions()
check("get_actions() 懒加载并缓存同一个 Actions 实例",
      isinstance(a1, Actions) and a1 is a2)
x = Actions()
set_actions(x)
check("set_actions() 可替换共用实例", get_actions() is x)
set_actions(None)
a3 = get_actions()
check("set_actions(None) 后重新懒加载一个新实例", isinstance(a3, Actions) and a3 is not x)
# 后续流程测试用内置默认表（不依赖 configs/actions.yaml 当前内容）
set_actions(Actions())

# ════════════════════════════════════════════════════════════════════════
print()
print("源码检查：内置任务里不再写死键位")
print("-" * 56)

BUILTIN_DIR = os.path.join(ROOT, "bso_gi", "tasks", "builtin")


def src(name):
    with open(os.path.join(BUILTIN_DIR, name), "r", encoding="utf-8") as f:
        return f.read()


for fn in ("home_base.py", "claim_rewards.py", "menu_roundtrip.py", "order_board.py"):
    text = src(fn)
    check(f"{fn}：无 ctx.key( / 0x1B / VK_ 常量 / hotkey( 直调",
          "ctx.key(" not in text and "0x1B" not in text and "hotkey(" not in text
          and not re.search(r"\bVK_[A-Z0-9_]+\b", text),
          "找到残留：" + ", ".join(t for t in ("ctx.key(", "0x1B", "hotkey(")
                                  if t in text))
    check(f"{fn}：走 get_actions().press(ctx, ...)", "get_actions().press(ctx," in text)
check("order_board 用了 select_all 动作", '"select_all"' in src("order_board.py"))
check("home_base 不再定义 VK_ESC / VK_G / VK_H",
      not re.search(r"^VK_(ESC|G|H)\s*=", src("home_base.py"), re.M))
check("self_check 键盘探针默认键走 escape 动作（不再写死 0x1B）",
      "0x1B" not in src("self_check.py")
      and 'get_spec("escape").vk' in src("self_check.py")
      and inspect.signature(SelfCheckTask._try_keyboard).parameters["vk"].default is None)

UI_SRC_PATH = os.path.join(ROOT, "bso_gi", "tasks", "common", "ui.py")
with open(UI_SRC_PATH, "r", encoding="utf-8") as f:
    ui_text = f.read()
check("common/ui.py：无 ctx.key( / 0x1B / VK_ 常量 / hotkey( 直调",
      "ctx.key(" not in ui_text and "0x1B" not in ui_text and "hotkey(" not in ui_text
      and not re.search(r"\bVK_[A-Z0-9_]+\b", ui_text))
check("common/ui.py back_to_main：走 get_actions().press(ctx, \"escape\")",
      'get_actions().press(ctx, "escape")' in ui_text
      and "from ..builtin import get_actions" in ui_text)

# ════════════════════════════════════════════════════════════════════════
print()
print("home_base：进入中枢 / 模板+OCR 兜底 / 失败不报 done")
print("-" * 56)

from bso_gi.tasks.builtin.home_base import (  # noqa: E402
    FARM_COLLECT_REGION, HUB_FARM_REGION, HUB_ORDERS_REGION, HUB_SELL_REGION,
    SEED_ADD_REGION,
)


def _ft(text, box, conf=0.9):
    x, y, w, h = box
    return SimpleNamespace(text=text, box=box, confidence=conf, x=x, y=y, w=w, h=h)


def log_has(ctx, level, needle):
    return any(lv == level and needle in txt for lv, txt in ctx.log.lines)


class HomeFakeCtx(FakeCtx):
    """按区域返回 OCR 文本的家园假 ctx（模板命中仍走 FakeCtx.found）。"""

    def __init__(self, *, texts_by_region=None, **kw):
        super().__init__(**kw)
        self.texts_by_region = {tuple(k): list(v) for k, v in (texts_by_region or {}).items()}
        self.regions_read = []

    def read_text(self, region, **kw):
        if region is None:
            return []
        key = tuple(region)
        self.regions_read.append(key)
        return list(self.texts_by_region.get(key, []))


class HomeEntryInput(FakeInput):
    """ESC 在「大世界 → ESC 菜单 → 家园中枢」之间切换；给 _goto_hub 测试用。"""

    def __init__(self, ctx):
        super().__init__()
        self.ctx = ctx

    def key_press(self, vk, hold=0.03):
        super().key_press(vk, hold)
        c = self.ctx
        if int(vk) == 27:
            if c.hub_open:
                c.hub_open = False
                c.world = True
            elif c.menu_open:
                c.menu_open = False
            elif c.world:
                c.menu_open = True


class HomeEntryCtx(HomeFakeCtx):
    """动态状态：一开始在大世界；ESC 开菜单；点菜单「家园」进入中枢。"""

    def __init__(self, **kw):
        super().__init__(**kw)
        self.menu_open = False
        self.hub_open = False
        self.world = True
        self.input = HomeEntryInput(self)

    def has(self, name, **kw):
        if name == "home_hub_title":
            return self.hub_open
        if name in ("menu_btn_home", "menu_btn_mail"):
            return self.menu_open
        if name == "hud_minimap":
            return self.world and not self.menu_open and not self.hub_open
        return super().has(name, **kw)

    def click(self, x, y, button="left", jitter=True):
        super().click(x, y, button, jitter)
        if self.menu_open:
            self.menu_open = False
            self.hub_open = True


# 12-16 实机修复：① 进不了家园中枢时不再盲点 → 明确 defer，不报 done
ctx = FakeCtx()
res = HomeBaseTask({}).run(ctx)
check("home_base：进不了家园中枢 → defer（不再报 done）",
      res.verb.value == "defer" and "没进入家园中枢" in res.message,
      f"{res.verb.value} {res.message}")
check("home_base：进不了中枢时所有步骤记 ×，不盲点 (93,1038)",
      all(res.stats.get(k) == "×" for k in ("篮1", "篮2", "货品出售", "订单看板",
                                            "耕作小屋", "一键收取", "种子管理", "一键添加"))
      and (93, 1038) not in ctx.clicked, str(res.stats))
check("home_base：进不了中枢时不盲点菜单坐标；ESC 仍走 escape（VK 27）",
      MENU_HUB not in ctx.clicked
      and presses(ctx) and all(p == ("press", 27, 0.03) for p in presses(ctx)),
      str(presses(ctx)))
check("home_base：失败留下 [家园] 日志（不再静默）",
      log_has(ctx, "warn", "没能进入家园中枢"), str(ctx.log.lines[-3:]))

# ② 大世界 → ESC 菜单 → 点菜单「家园」→ 中枢（验证不再盲按 ESC+盲点）
found_all = {"home_hub_basket_buildings", "home_hub_basket_ranch", "home_hub_sell",
             "home_hub_farm", "home_collect_all", "home_seed_manage", "order_board_title"}
ctx = HomeEntryCtx(found=set(found_all),
                   texts_by_region={SEED_ADD_REGION: [_ft("添加", (1672, 963, 50, 28), 0.46)]})
res = HomeBaseTask({}).run(ctx)
check("home_base：大世界先 ESC 开菜单 → 点「家园」→ 等 home_hub_title → 全流程 done",
      res.verb.value == "done" and res.message == "家园基础流程完成"
      and all(res.stats.get(k) == "✓" for k in ("篮1", "篮2", "货品出售",
                                                "耕作小屋", "一键收取", "种子管理", "一键添加")),
      f"{res.verb.value} {res.message} {res.stats}")
check("home_base：进入中枢是「先开菜单再点」，且 ESC 只走 escape（VK 27）",
      ctx.clicked[:1] == [MENU_HUB] and (93, 1038) in ctx.clicked
      and presses(ctx) == [("press", 27, 0.03), ("press", 27, 0.03)],
      f"clicks={ctx.clicked[:3]} presses={presses(ctx)}")
check("home_base：没有走 ctx.input.hotkey 直调、日志有进入中枢与步骤点击",
      all(e[0] != "hotkey" for e in ctx.input.events)
      and log_has(ctx, "action", "点兜底 (578,1006)")
      and log_has(ctx, "info", "进入家园中枢成功"),
      str(ctx.log.lines[:4]))

# ③ 已在中枢：不按 ESC 直接开始；模板缺失的按钮走 OCR 兜底
ctx = HomeFakeCtx(
    found={"home_hub_title", "home_hub_basket_buildings", "home_hub_basket_ranch",
           "home_seed_manage", "order_board_title"},
    texts_by_region={
        HUB_SELL_REGION: [_ft("货品出售", (265, 825, 101, 35), 0.99)],
        HUB_FARM_REGION: [_ft("进作小屋", (1252, 994, 72, 21), 0.94)],
        FARM_COLLECT_REGION: [_ft("收取", (1370, 866, 64, 27), 0.95)],
        SEED_ADD_REGION: [_ft("添加", (1672, 963, 50, 28), 0.46)],
    })
res = HomeBaseTask({}).run(ctx)
check("home_base：已在中枢不按 ESC（只有最后关种子页 1 次 escape）",
      presses(ctx) == [("press", 27, 0.03)], str(presses(ctx)))
check("home_base：经营按钮模板没命中 → OCR 兜底点击，流程 done",
      res.verb.value == "done" and all(res.stats.get(k) == "✓" for k in (
          "篮1", "篮2", "货品出售", "耕作小屋", "一键收取", "种子管理", "一键添加")),
      f"{res.verb.value} {res.message} {res.stats}")
check("home_base：OCR 兜底点的是标签中心（出售 315,842 / 耕作 1288,1004 / 收取 1402,879 / 添加 1697,977）",
      (315, 842) in ctx.clicked and (1288, 1004) in ctx.clicked
      and (1402, 879) in ctx.clicked and (1697, 977) in ctx.clicked,
      str(ctx.clicked))
check("home_base：日志打出 OCR 兜底来源",
      log_has(ctx, "action", "home_hub_sell 模板没命中，OCR 兜底")
      and log_has(ctx, "action", "home_hub_farm 模板没命中，OCR 兜底")
      and log_has(ctx, "action", "home_collect_all 模板没命中，OCR 兜底")
      and log_has(ctx, "action", "种子管理点「一键添加」"),
      str([x for x in ctx.log.lines if "OCR" in x[1]][:4]))

# ④ 关键步骤失败（篮子/种子管理模板没命中）→ defer + 列出未完成步骤
ctx = HomeFakeCtx(found={"home_hub_title", "order_board_title"})
res = HomeBaseTask({}).run(ctx)
check("home_base：关键步骤失败 → defer 并在文案列出未完成步骤（不报 done）",
      res.verb.value == "defer" and "家园流程未完成" in res.message
      and "篮1" in res.message and "种子管理" in res.message
      and res.stats.get("篮1") == "×" and res.stats.get("种子管理") == "×",
      f"{res.verb.value} {res.message} {res.stats}")
check("home_base：失败时每步都有 [家园] 警告日志",
      log_has(ctx, "warn", "没找到 home_hub_basket_buildings")
      and log_has(ctx, "warn", "没找到 home_seed_manage"),
      str([x for x in ctx.log.lines if x[0] == "warn"][:4]))

# ════════════════════════════════════════════════════════════════════════
print()
print("claim_rewards：ESC -> escape（VK 27）")
print("-" * 56)

ctx = FakeCtx()
ok = ClaimRewardsTask({})._ensure_menu(ctx)
check("claim_rewards._ensure_menu：找不到菜单时按 2 次 escape（VK 27）",
      ok is False and presses(ctx) == [("press", 27, 0.03)] * 2, str(presses(ctx)))
check("claim_rewards._ensure_menu：每次按完睡 1.0s 不变", ctx.sleeps == [1.0, 1.0], str(ctx.sleeps))

ctx = FakeCtx(found={"menu_btn_mail"})
ok = ClaimRewardsTask({})._ensure_menu(ctx)
check("claim_rewards._ensure_menu：菜单已开时不按键", ok is True and presses(ctx) == [])

ctx = FakeCtx()
res = ClaimRewardsTask({}).run(ctx)
check("claim_rewards.run：两条分支各按 2 次 ESC → 4 次 escape（VK 27）",
      presses(ctx) == [("press", 27, 0.03)] * 4, str(presses(ctx)))
check("claim_rewards.run：没有 hotkey 直调、结果文案不变",
      all(e[0] != "hotkey" for e in ctx.input.events)
      and res.verb.value == "done" and res.message == "没有可领取的奖励（或入口模板未采集）"
      and res.stats.get("邮件") == "无法打开 ESC 菜单"
      and res.stats.get("活跃") == "无法打开 ESC 菜单",
      str(res.stats))

# ════════════════════════════════════════════════════════════════════════
print()
print("menu_roundtrip：开 / 关菜单 -> escape（VK 27）")
print("-" * 56)

ctx = FakeCtx(found={"hud_minimap", "menu_panel_bg"})
res = MenuRoundTripTask({}).run(ctx)
check("menu_roundtrip.run：开、关各 1 次 escape（VK 27）",
      presses(ctx) == [("press", 27, 0.03)] * 2, str(presses(ctx)))
check("menu_roundtrip.run：等待顺序不变（先菜单后主界面）",
      ctx.waits == ["menu_panel_bg", "hud_minimap"], str(ctx.waits))
check("menu_roundtrip.run：结果 done、文案不变",
      res.verb.value == "done" and "ESC 往返成功" in res.message)

ctx = FakeCtx(found={"hud_minimap"},
              wait_plan={"menu_panel_bg": [None, SimpleNamespace(score=0.9, center=(1, 1))]})
res = MenuRoundTripTask({}).run(ctx)
check("menu_roundtrip.run：第一次没开菜单 → 再按一次 escape（共 3 次）",
      presses(ctx) == [("press", 27, 0.03)] * 3 and res.verb.value == "done",
      str(presses(ctx)))

ctx = FakeCtx(found={"hud_minimap"})
res = MenuRoundTripTask({}).run(ctx)
check("menu_roundtrip.run：菜单一直没出现 → defer，仍按了 2 次 escape（VK 27）",
      res.verb.value == "defer" and presses(ctx) == [("press", 27, 0.03)] * 2
      and "按了 ESC 但没识别到菜单" in res.message, str(presses(ctx)))

# ════════════════════════════════════════════════════════════════════════
print()
print("order_board：ESC -> escape，Ctrl+A -> select_all")
print("-" * 56)

ctx = FakeCtx()
ok = OrderBoardTask({})._goto_hub(ctx)
check("order_board._goto_hub：一直不在中枢 → 4 次 escape（VK 27）并返回 False",
      ok is False and presses(ctx) == [("press", 27, 0.03)] * 4 and ctx.sleeps == [1.0] * 4,
      f"{presses(ctx)} {ctx.sleeps}")


class AppearAfterCtx(FakeCtx):
    """has(name) 前 N 次返回 False，之后返回 True。"""

    def __init__(self, name, appear_after):
        super().__init__()
        self._name = name
        self._left = appear_after

    def has(self, name, **kw):
        if name == self._name:
            if self._left <= 0:
                return True
            self._left -= 1
        return super().has(name, **kw)


ctx = AppearAfterCtx("home_hub_title", appear_after=2)
ok = OrderBoardTask({})._goto_hub(ctx)
check("order_board._goto_hub：按 2 次 escape 后看到中枢 → 返回 True",
      ok is True and presses(ctx) == [("press", 27, 0.03)] * 2, str(presses(ctx)))

ctx = FakeCtx()
ok = OrderBoardTask({})._produce(ctx, 38)
check("order_board._produce：返回 True",
      ok is True)
check("order_board._produce：点数量框 → select_all（Ctrl+A 组合键 17/65）→ 输入数量 → 点开始生产",
      ctx.input.events == [
          ("click", QTY_FIELD[0], QTY_FIELD[1]),
          ("down", 17), ("down", 65), ("up", 65), ("up", 17),
          ("type", "38"),
          ("click", BTN_START[0], BTN_START[1]),
      ], str(ctx.input.events))
check("order_board._produce：没有直接调 ctx.input.hotkey",
      all(e[0] != "hotkey" for e in ctx.input.events))
check("order_board._produce：时序（点框后 0.4 / combo_gap+hold / 0.1 / 0.5 / 1.5）",
      ctx.sleeps == [0.4, 0.015, 0.03, 0.1, 0.5, 1.5], str(ctx.sleeps))

ctx = FakeCtx(input_=PressOnlyInput())
ok = OrderBoardTask({})._produce(ctx, 38)
check("order_board._produce：组合键发不出去（后端不支持 key_down）→ 仍返回 False、不输入数量",
      ok is False and ctx.input.events == [("click", QTY_FIELD[0], QTY_FIELD[1])],
      str(ctx.input.events))

# ════════════════════════════════════════════════════════════════════════
print()
print("common/ui.back_to_main：ESC -> escape（VK 27）")
print("-" * 56)

ctx = FakeCtx()
ctx.template_dir = EMPTY_TPL
ok = back_to_main(ctx, esc_times=3, anchor="hud_minimap")
check("back_to_main：锚点未采集 → 跳过、不按键、返回 True",
      ok is True and presses(ctx) == [], str(presses(ctx)))

ctx = FakeCtx()
ctx.template_dir = TPL_WITH_ANCHOR
ok = back_to_main(ctx, esc_times=2, anchor="hud_minimap")
check("back_to_main：锚点已采集但画面找不到 → 按 2 次 escape（VK 27）、每次后睡 0.5s",
      ok is False and presses(ctx) == [("press", 27, 0.03)] * 2
      and ctx.sleeps == [0.5, 0.5], f"{presses(ctx)} {ctx.sleeps}")
check("back_to_main：没有走 ctx.key / hotkey 直调",
      all(e[0] != "hotkey" for e in ctx.input.events))

ctx = FakeCtx()
ctx.template_dir = TPL_WITH_ANCHOR
ctx._stop = True
ok = back_to_main(ctx, esc_times=2, anchor="hud_minimap")
check("back_to_main：已请求停止 → 不按键、返回 False", ok is False and presses(ctx) == [])

# ════════════════════════════════════════════════════════════════════════
print()
print("注入改过键位的 Actions：任务按新 VK 发键")
print("-" * 56)

custom = Actions.from_dict({"actions": {
    "escape": {"vk": 99},
    "select_all": {"keys": [17, 66]},
}})
set_actions(custom)
ctx = FakeCtx()
ClaimRewardsTask({})._ensure_menu(ctx)
check("escape 改成 VK 99 后：claim_rewards 按 99（不是 27）",
      presses(ctx) == [("press", 99, 0.03)] * 2, str(presses(ctx)))

ctx = FakeCtx(found={"hud_minimap", "menu_panel_bg"})
MenuRoundTripTask({}).run(ctx)
check("escape 改成 VK 99 后：menu_roundtrip 按 99",
      presses(ctx) == [("press", 99, 0.03)] * 2, str(presses(ctx)))

ctx = FakeCtx()
OrderBoardTask({})._produce(ctx, 7)
combo = [e for e in ctx.input.events if e[0] in ("down", "up")]
check("select_all 改成 [17, 66] 后：order_board 按 Ctrl+B",
      combo == [("down", 17), ("down", 66), ("up", 66), ("up", 17)], str(combo))

ctx = FakeCtx()
ctx.template_dir = TPL_WITH_ANCHOR
back_to_main(ctx, esc_times=1, anchor="hud_minimap")
check("escape 改成 VK 99 后：back_to_main 按 99（不是 27）",
      presses(ctx) == [("press", 99, 0.03)], str(presses(ctx)))
set_actions(Actions())

# ════════════════════════════════════════════════════════════════════════
print()
print("真实 TaskContext + 假 input 的兼容性")
print("-" * 56)


class DummyCapture:
    def grab(self):
        return None

    def grab_or_none(self):
        return None


real_ctx = TaskContext(
    capture=DummyCapture(),
    input_=FakeInput(),
    config=SimpleNamespace(behavior=None),
    logger=FakeLog(),
    template_dir=EMPTY_TPL,
)
set_actions(Actions())
get_actions().press(real_ctx, "escape")
get_actions().hold(real_ctx, "jump", 0.02)
check("真实 TaskContext：press/hold 走 ctx.input（escape=press 27、jump=down/up 32）",
      real_ctx.input.events == [("press", 27, 0.03), ("down", 32), ("up", 32)],
      str(real_ctx.input.events))
ctx = FakeCtx()
get_actions().press(ctx, "home_hub")
check("动作表里的 home_hub = VK 71（G）", presses(ctx) == [("press", 71, 0.03)], str(presses(ctx)))
ctx = FakeCtx()
get_actions().press(ctx, "home_leave")
check("动作表里的 home_leave = VK 72（H）", presses(ctx) == [("press", 72, 0.03)], str(presses(ctx)))
ctx = FakeCtx()
get_actions().press(ctx, "activity")
check("动作表里的 activity = VK 116（F5）", presses(ctx) == [("press", 116, 0.03)], str(presses(ctx)))

set_actions(None)

print("-" * 56)
print("全部通过" if fails == 0 else f"{fails} 个失败")
sys.exit(0 if fails == 0 else 1)
