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
from bso_gi.tasks.builtin.home_base import HomeBaseTask  # noqa: E402
from bso_gi.tasks.builtin.menu_roundtrip import MenuRoundTripTask  # noqa: E402
from bso_gi.tasks.builtin.order_board import OrderBoardTask  # noqa: E402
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
print("home_base：声明式 Flow 样板任务（configs/flows/home_base.yaml）")
print("-" * 56)

_flow_path = HomeBaseTask._flow_path()
check("home_base：流程定义来自 configs/flows/home_base.yaml（可加载）",
      bool(_flow_path) and _flow_path.endswith("home_base.yaml")
      and os.path.exists(_flow_path), _flow_path)
from bso_gi.flow import load_flow  # noqa: E402
_hb_flow = load_flow(_flow_path)
check("home_base：YAML 步骤齐全（两篮/出售/订单看板/耕作/收取/种子管理/种子添加/关种子页）",
      all(sid in {s.id for s in _hb_flow.steps} for sid in (
          "enter_hub", "basket1", "basket2", "sell", "sell_orders", "order_board",
          "farm", "collect", "seed_manage", "seed_add", "seed_close")),
      str([s.id for s in _hb_flow.steps]))

ctx = FakeCtx()
res = HomeBaseTask({}).run(ctx)
check("home_base：没进中枢/识别不到 → defer（不假 done），不盲点任何坐标",
      res.verb.value == "defer" and "家园流程未完成" in res.message
      and ("enter_hub" in res.message or "goto_hub" in res.message)
      and ctx.clicked == [], f"{res.verb} {res.message} clicks={ctx.clicked}")
check("home_base：ESC 仍走 escape（VK 27），失败日志可见",
      presses(ctx) and all(p == ("press", 27, 0.03) for p in presses(ctx))
      and any("没能进入家园中枢" in t for _, t in ctx.log.lines)
      and any("[流]" in t for _, t in ctx.log.lines),
      str(presses(ctx)) + " | " + str(ctx.log.lines[-4:]))
check("home_base：流程 stats 含各步字段（失败记 ×）",
      all(k in res.stats for k in ("家园中枢", "篮1", "篮2", "货品出售", "订单看板",
                                   "耕作小屋", "一键收取", "种子管理", "一键添加")),
      str(res.stats))


# ════════════════════════════════════════════════════════════════════════
print()
print("claim_rewards：ESC -> escape（VK 27）")
print("-" * 56)

ctx = FakeCtx()
ok = ClaimRewardsTask({})._ensure_menu(ctx)
check("claim_rewards._ensure_menu：找不到菜单时按 2 次 escape（VK 27）",
      ok is False and presses(ctx) == [("press", 27, 0.03)] * 2, str(presses(ctx)))
check("claim_rewards._ensure_menu：每次按完轮询等待约 25s（不是一次 1s 就判死）",
      sum(ctx.sleeps) >= 2 * 24.0 and all(s == 0.5 for s in ctx.sleeps),
      f"total={sum(ctx.sleeps)} n={len(ctx.sleeps)}")

ctx = FakeCtx(found={"menu_btn_mail"})
ok = ClaimRewardsTask({})._ensure_menu(ctx)
check("claim_rewards._ensure_menu：菜单已开时不按键", ok is True and presses(ctx) == [])

ctx = FakeCtx()
res = ClaimRewardsTask({}).run(ctx)
check("claim_rewards.run（Flow）：打不开 ESC 菜单 → defer；每次 2 次 escape",
      presses(ctx) == [("press", 27, 0.03)] * 2
      and res.verb.value == "defer" and "无法打开 ESC 菜单" in res.message,
      f"presses={presses(ctx)} verb={res.verb} msg={res.message}")
check("claim_rewards.run：没有 hotkey 直调、失败步骤统计为 ×",
      all(e[0] != "hotkey" for e in ctx.input.events)
      and res.stats.get("邮件") == "×" and "活跃" not in res.stats,
      str(res.stats))

# 奖励弹窗：只点 OCR 命中的提示文字中心（不再点固定 (960,900)），并确认弹窗消失
from types import SimpleNamespace as _NS  # noqa: E402
_popup = [_NS(text="点击下方空白处关闭", box=(820, 560, 240, 30), confidence=0.99)]
ctx = FakeCtx(texts=_popup)
_claim = ClaimRewardsTask({})
ctx.read_text = lambda region, **kw: (list(_popup) if region == (520, 220, 880, 260) else [])
# 点一次后弹窗消失
def _click_dismiss(x, y, *a, **k):
    ctx.clicked.append((int(x), int(y)))
    if abs(x - 940) <= 10 and abs(y - 575) <= 10:
        ctx.read_text = lambda region, **kw: []
ctx.click = _click_dismiss
closed_n = _claim._dismiss_reward_popup(ctx)
check("claim_rewards 关奖励弹窗：点 OCR 文字框中心 (940,575)，不点旧坐标 (960,900)",
      closed_n == 1 and (940, 575) in ctx.clicked and (960, 900) not in ctx.clicked
      and any("[确认]" in t or "奖励弹窗" in t for _, t in ctx.log.lines),
      f"closed={closed_n} clicks={ctx.clicked}")

# 19:13 实机闪退回归：点「全部领取」→ 先抓帧看「获得」奖励弹窗 → 关弹窗 → 再确认邮件页；
# 弹窗在时不重点「全部领取」，没弹窗最多点 2 次，仍不行就 defer
class MailPopupCtx(FakeCtx):
    def __init__(self, *, popup_after_click=True, variant_after_click=False):
        super().__init__(found={"menu_btn_mail"},
                         texts=[SimpleNamespace(text="任务", box=(1320, 40, 60, 30), confidence=0.95),
                                SimpleNamespace(text="全部领取", box=(1500, 700, 100, 30),
                                                confidence=0.95)])
        self.popup_after_click = popup_after_click
        self.variant_after_click = variant_after_click
        self.claimed_clicks = 0
        self.popup_closed = False
        self.variant = False
        self.snaps = []

    def snapshot(self, tag="snap"):
        self.snaps.append(tag)
        return tag

    @staticmethod
    def _popup_items():
        return [SimpleNamespace(text="点击下方空白处关闭", box=(820, 560, 240, 30), confidence=0.99),
                SimpleNamespace(text="获得", box=(900, 260, 60, 40), confidence=0.99)]

    def read_text(self, region, **kw):
        items = list(self._texts)
        if self.claimed_clicks and self.popup_after_click and not self.popup_closed:
            # 弹窗盖在邮件页上：按钮仍在 OCR 里（实测就是这样误点的）→ 必须先处理弹窗
            return items + self._popup_items()
        if self.claimed_clicks and self.popup_closed:
            items = [t for t in items if "全部领取" not in getattr(t, "text", "")]
        if self.claimed_clicks and self.variant:
            items = items + [SimpleNamespace(text="邮件已领取", box=(900, 300, 120, 30),
                                             confidence=0.9)]
        return items

    def click(self, x, y, button="left", jitter=True):
        super().click(x, y, button=button, jitter=jitter)
        if abs(x - 1550) <= 60 and abs(y - 715) <= 30:
            self.claimed_clicks += 1
            if self.variant_after_click:
                self.variant = True
        if self.popup_after_click and abs(x - 940) <= 10 and abs(y - 575) <= 10:
            self.popup_closed = True


ctx = MailPopupCtx(popup_after_click=True)
n = ClaimRewardsTask({})._claim_mail(ctx)
check("点「全部领取」出现「获得」弹窗：不再点全部领取，先点提示文字 (940,575) 关弹窗，关后按钮消失 → 领取 1 次",
      n == 1 and ctx.claimed_clicks == 1 and (940, 575) in ctx.clicked
      and any("出现「获得」奖励弹窗" in t for _, t in ctx.log.lines),
      f"n={n} claimed_clicks={ctx.claimed_clicks} clicks={ctx.clicked}")

ctx = MailPopupCtx(popup_after_click=False)
n = ClaimRewardsTask({})._claim_mail(ctx)
check("点「全部领取」没弹窗、OCR 画面也没变、按钮仍在 → 只再点 1 次（共 2 次）→ 仍没确认 → 返回 0、不再点",
      n == 0 and ctx.claimed_clicks == 2
      and any("不再点，defer" in t for _, t in ctx.log.lines),
      f"n={n} claimed_clicks={ctx.claimed_clicks}")

ctx = MailPopupCtx(popup_after_click=False, variant_after_click=True)
n = ClaimRewardsTask({})._claim_mail(ctx)
check("点「全部领取」没弹窗但 OCR 文本变了（非提示框）→ 先存帧 claim-mail-changed + 日志写出新增/消失 → 不重点返回 0",
      n == 0 and ctx.claimed_clicks == 1
      and "claim-mail-changed" in ctx.snaps
      and any("新增 ['邮件已领取']" in t and "消失" in t for _, t in ctx.log.lines)
      and any("已存帧 claim-mail-changed" in t for _, t in ctx.log.lines),
      f"n={n} claimed_clicks={ctx.claimed_clicks} snaps={ctx.snaps} logs={[t for _, t in ctx.log.lines][-4:]}")

# 点「全部领取」后弹确认/提示框（是否领取全部奖励？确认/取消）：按 OCR 点「确认」→ 按钮消失 → 领取成功（不 defer、不 ESC）
class MailPromptCtx(FakeCtx):
    def __init__(self):
        super().__init__(found={"menu_btn_mail"},
                         texts=[SimpleNamespace(text="任务", box=(1320, 40, 60, 30), confidence=0.95),
                                SimpleNamespace(text="全部领取", box=(1500, 700, 100, 30),
                                                confidence=0.95)])
        self.claimed_clicks = 0
        self.prompt_open = False
        self.claimed_done = False
        self.snaps = []

    def read_text(self, region, **kw):
        items = list(self._texts)
        if self.prompt_open:
            items = items + [SimpleNamespace(text="提示", box=(900, 300, 80, 30), confidence=0.95),
                             SimpleNamespace(text="是否领取全部奖励？", box=(700, 380, 440, 44),
                                             confidence=0.95),
                             SimpleNamespace(text="取消", box=(760, 500, 60, 24), confidence=0.95),
                             SimpleNamespace(text="确认", box=(900, 500, 80, 30), confidence=0.95)]
        elif self.claimed_done:
            items = [t for t in items if "全部领取" not in getattr(t, "text", "")]
        return items

    def click(self, x, y, button="left", jitter=True):
        super().click(x, y, button=button, jitter=jitter)
        if abs(x - 1550) <= 60 and abs(y - 715) <= 30 and not self.prompt_open \
                and not self.claimed_done:
            self.claimed_clicks += 1
            self.prompt_open = True
        elif self.prompt_open and abs(x - 940) <= 45 and abs(y - 515) <= 25:
            self.prompt_open = False
            self.claimed_done = True

    def snapshot(self, tag="snap"):
        self.snaps.append(tag)
        return tag


ctx = MailPromptCtx()
n = ClaimRewardsTask({})._claim_mail(ctx)
check("点「全部领取」后出现确认框 → 按 OCR 点「确认」(940,515)（不 ESC）→ 按钮消失 → 领取 1 次",
      n == 1 and ctx.claimed_clicks == 1 and (940, 515) in ctx.clicked
      and (760, 512) not in ctx.clicked
      and not any(e[0] == "press" for e in ctx.input.events)
      and "claim-mail-changed" in ctx.snaps
      and any("按 OCR 点「确认」" in t for _, t in ctx.log.lines)
      and any("点掉邮件确认/提示框后「全部领取」按钮消失" in t for _, t in ctx.log.lines),
      f"n={n} clicks={ctx.clicked} snaps={ctx.snaps} logs={[t for _, t in ctx.log.lines][-4:]}")

# Flow：文本变了但不是提示框 → 存帧在 ESC 之前（ESC 菜单不会掩盖失败画面），defer
class MailChangedFlowCtx(FakeCtx):
    def __init__(self):
        super().__init__(found={"menu_btn_mail"},
                         texts=[SimpleNamespace(text="任务", box=(1320, 40, 60, 30), confidence=0.95),
                                SimpleNamespace(text="全部领取", box=(1500, 700, 100, 30),
                                                confidence=0.95)])
        self.claimed_clicks = 0
        self.snaps = []

    def read_text(self, region, **kw):
        items = list(self._texts)
        if self.claimed_clicks:
            items = items + [SimpleNamespace(text="邮件已领取", box=(900, 300, 120, 30),
                                             confidence=0.9)]
        return items

    def click(self, x, y, button="left", jitter=True):
        super().click(x, y, button=button, jitter=jitter)
        if abs(x - 1550) <= 60 and abs(y - 715) <= 30:
            self.claimed_clicks += 1

    def snapshot(self, tag="snap"):
        self.snaps.append(tag)
        self.input.events.append(("snap", tag))
        return tag


ctx = MailChangedFlowCtx()
res = ClaimRewardsTask({}).run(ctx)
_ev = ctx.input.events
_snap_i = next((i for i, e in enumerate(_ev) if e[0] == "snap"), -1)
_esc_i = next((i for i, e in enumerate(_ev) if e[0] == "press" and e[1] == 27), -1)
check("Flow：文本变了不是提示框 → 0/1 次点击不重点、存帧 claim-mail-changed 在 ESC 之前 → 回菜单后 defer",
      res.verb.value == "defer" and ctx.claimed_clicks == 1
      and "claim-mail-changed" in ctx.snaps and _snap_i >= 0 and _esc_i >= 0 and _snap_i < _esc_i,
      f"{res.verb} {res.message} clicks={ctx.claimed_clicks} snaps={ctx.snaps} events={_ev}")

ctx = MailPopupCtx(popup_after_click=False)
res = ClaimRewardsTask({}).run(ctx)
check("claim_rewards Flow：全部领取点 2 次仍没确认 → defer（不假 done），邮件统计 ×",
      res.verb.value == "defer" and ctx.claimed_clicks == 2
      and res.stats.get("邮件") == "×",
      f"{res.verb} {res.message} claimed_clicks={ctx.claimed_clicks} stats={res.stats}")

# Flow YAML 的 call 名称必须能在回调表里找到（之前 claim_mail_flow 漏注册导致 mail 步直接 defer）
# 这里用「所有入口模板都在」的假 ctx 走完整条 Flow：open_menu → open_mail → claim_mail。
# 模板 find 永远 None，但文字按钮「全部领取」由 OCR 读到并点击；点后该文字消失 → 确认领取 1 次。
class ClaimFlowCtx(FakeCtx):
    def __init__(self):
        super().__init__(found={"menu_btn_mail"},
                         texts=[SimpleNamespace(text="任务", box=(1320, 40, 60, 30), confidence=0.95),
                                SimpleNamespace(text="全部领取", box=(1500, 700, 100, 30),
                                                confidence=0.95)])
        self.claimed_clicked = False

    def read_text(self, region, **kw):
        items = list(self._texts)
        if self.claimed_clicked:
            items = [t for t in items if "全部领取" not in getattr(t, "text", "")]
        return items

    def click(self, x, y, button="left", jitter=True):
        super().click(x, y, button=button, jitter=jitter)
        if abs(x - 1550) <= 60 and abs(y - 715) <= 30:
            self.claimed_clicked = True


ctx = ClaimFlowCtx()
res = ClaimRewardsTask({}).run(ctx)
check("claim_rewards Flow（只领邮件）：全部 call 回调已注册、OCR 点到「全部领取」并确认消失 → done",
      "回调不存在" not in res.message and res.verb.value == "done"
      and ctx.claimed_clicked and res.stats.get("邮件") == "领取 1 次"
      and "共领取 1 次" in res.message,
      f"{res.verb} {res.message} stats={res.stats} clicked={ctx.clicked}")
check("claim_rewards Flow：只做邮件（没有活跃步骤/活跃统计）",
      "活跃" not in res.stats and "活跃" not in res.message, str(res.stats))

# 领取 0 次（点了按钮不消失 / 找不到按钮）→ 不假 done，返回 defer 并写明没确认到
ctx = FakeCtx(found={"menu_btn_mail"},
              texts=[SimpleNamespace(text="任务", box=(1320, 40, 60, 30), confidence=0.95)])
res = ClaimRewardsTask({}).run(ctx)
check("claim_rewards Flow：找不到「全部领取」→ 领取 0 次 → defer（不假 done）",
      res.verb.value == "defer" and "全部领取" in res.message and res.stats.get("邮件") == "×",
      f"{res.verb} {res.message} stats={res.stats}")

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
check("order_board._goto_hub：一直不在中枢 → 最多 2 次 escape（VK 27）、每次轮询等约 25s，返回 False",
      ok is False and presses(ctx) == [("press", 27, 0.03)] * 2
      and sum(ctx.sleeps) >= 2 * 24.0 and all(s == 0.5 for s in ctx.sleeps),
      f"{presses(ctx)} total_sleep={sum(ctx.sleeps)}")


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
check("order_board._goto_hub：按 1 次 escape 后轮询看到中枢 → 返回 True（不重复按 ESC）",
      ok is True and presses(ctx) == [("press", 27, 0.03)] * 1, str(presses(ctx)))

class TplCtx(FakeCtx):
    """带模板匹配的假 ctx：用于 order_board._produce（数量条/开始按钮都由模板命中）。"""

    def __init__(self, matches=None, **kw):
        super().__init__(**kw)
        self.matches = matches or {}

    def find(self, name, **kw):
        return self.matches.get(name)


_TPL = {
    "workshop_qty_minus": SimpleNamespace(score=0.95, center=(1280, 833), name="workshop_qty_minus"),
    "workshop_qty_plus": SimpleNamespace(score=0.95, center=(1628, 833), name="workshop_qty_plus"),
    "workshop_start_btn": SimpleNamespace(score=0.95, center=(1585, 900), name="workshop_start_btn"),
}
ctx = TplCtx(matches=dict(_TPL))
ok = OrderBoardTask({})._produce(ctx, 38)
check("order_board._produce：返回 True（数量条/开始按钮模板都命中）",
      ok is True, str(ctx.input.events))
check("order_board._produce：点模板中点数量框 (1454,833) → select_all（Ctrl+A 17/65）→ 输入数量 → 点开始生产模板 (1585,900)",
      ctx.input.events == [
          ("click", 1454, 833),
          ("down", 17), ("down", 65), ("up", 65), ("up", 17),
          ("type", "38"),
          ("click", 1585, 900),
      ], str(ctx.input.events))
check("order_board._produce：没有直接调 ctx.input.hotkey",
      all(e[0] != "hotkey" for e in ctx.input.events))
check("order_board._produce：时序（点框后 0.4 / combo_gap+hold / 0.1 / 0.5 / 1.5）",
      ctx.sleeps == [0.4, 0.015, 0.03, 0.1, 0.5, 1.5], str(ctx.sleeps))

ctx = TplCtx(matches=dict(_TPL), input_=PressOnlyInput())
ok = OrderBoardTask({})._produce(ctx, 38)
check("order_board._produce：组合键发不出去（后端不支持 key_down）→ 仍返回 False、不输入数量",
      ok is False and ctx.input.events == [("click", 1454, 833)],
      str(ctx.input.events))

ctx = TplCtx(matches={})     # 模板全不命中 → 不盲点坐标
ok = OrderBoardTask({})._produce(ctx, 38)
check("order_board._produce：数量条模板没命中 → 不盲点，返回 False",
      ok is False and ctx.input.events == [] and any("[没找到]" in t for _, t in ctx.log.lines),
      f"events={ctx.input.events} logs={ctx.log.lines[:3]}")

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

ctx = TplCtx(matches=dict(_TPL))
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

# 种子仓库「一键添加」：点按钮→抓新帧按 OCR 确认（不要只等 frame_diff）；点前就有种子=已添加
class SeedAddCtx(FakeCtx):
    def __init__(self, *, fresh=True, adds_on_click=True):
        super().__init__(found={"home_seed_add"},
                         texts=[SimpleNamespace(text="种子仓库", box=(887, 259, 142, 57), confidence=0.97),
                                SimpleNamespace(text="优先播种高星种子", box=(1409, 766, 151, 23),
                                                confidence=1.0)])
        self.fresh = fresh
        self.adds_on_click = adds_on_click
        self.added = False
        self.add_clicks = 0

    def read_text(self, region, **kw):
        if tuple(region) == (500, 440, 900, 260):
            if self.fresh and not self.added:
                return [SimpleNamespace(text="待添加", box=(539 + 155 * k, 645, 57, 22),
                                        confidence=0.9) for k in range(10)]
            return [SimpleNamespace(text="609", box=(845, 659, 61, 22), confidence=0.98),
                    SimpleNamespace(text="寺添加", box=(1326, 650, 50, 21), confidence=0.72)]
        return list(self._texts)

    def find(self, name, **kw):
        if name == "home_seed_add":
            return SimpleNamespace(center=(1696, 949), score=1.0)
        return None

    def click(self, x, y, button="left", jitter=True):
        super().click(x, y, button=button, jitter=jitter)
        if abs(x - 1696) <= 6 and abs(y - 949) <= 6:
            self.add_clicks += 1
            if self.adds_on_click:
                self.added = True


ctx = SeedAddCtx(fresh=True, adds_on_click=True)
res = HomeBaseTask({})._cb_seed_add(ctx, None)
check("一键添加（全空）：点 (1696,949) 1 次 → 待添加 10 个变 1 个/出现种子数字 → 确认成功",
      res.get("ok") is True and ctx.add_clicks == 1
      and any("待添加槽已填入种子" in t for _, t in ctx.log.lines),
      f"res={res} add_clicks={ctx.add_clicks}")

ctx = SeedAddCtx(fresh=False, adds_on_click=True)
res = HomeBaseTask({})._cb_seed_add(ctx, None)
check("一键添加（20:34 已添加过、仓库已满）：点 1 次没变化 → 但槽内已有种子（609 + 1 个待添加）→ 按已添加确认",
      res.get("ok") is True and ctx.add_clicks == 1
      and any("已添加过，按完成" in t for _, t in ctx.log.lines),
      f"res={res} add_clicks={ctx.add_clicks}")

ctx = SeedAddCtx(fresh=True, adds_on_click=False)
res = HomeBaseTask({})._cb_seed_add(ctx, None)
check("一键添加（全空、点了没反应）：重新识别再点，共 2 次 → 待添加仍空 → 返回失败（defer），不假 done",
      res.get("ok") is False and ctx.add_clicks == 2
      and "仍空着" in str(res.get("message", "")),
      f"res={res} add_clicks={ctx.add_clicks}")

# 点击点核对：模板中心 (1696,949) 偏上 → 用黄色圆钮质心 (≈1695,967) 点更居中
import cv2 as _cv2
import numpy as _np
_ctx = SeedAddCtx(fresh=False)
_img = _np.zeros((1080, 1920, 3), _np.uint8)
_cv2.circle(_img, (1696, 968), 40, (0, 230, 255), -1)
_ctx.grab_or_none = lambda: SimpleNamespace(image=_img)
_ctx.frame = lambda force=False: SimpleNamespace(image=_img)
_pt = HomeBaseTask({})._seed_add_point(_ctx)
check("一键添加点击点：颜色找黄色圆钮质心 ≈(1696,968)，不是模板中心偏上的 (1696,949)",
      _pt is not None and abs(_pt[0] - 1696) <= 3 and abs(_pt[1] - 968) <= 3,
      f"pt={_pt}")
_fp = os.path.join(ROOT, "logs", "now_seed.png")
if os.path.exists(_fp):
    _rimg = _cv2.imread(_fp)
    _rctx = SeedAddCtx(fresh=False)
    _rctx.grab_or_none = lambda: SimpleNamespace(image=_rimg)
    _rctx.frame = lambda force=False: SimpleNamespace(image=_rimg)
    _rpt = HomeBaseTask({})._seed_add_point(_rctx)
    check("203455 同类实机帧（now_seed）：一键添加点击点落在黄色圆钮内（≈1695,967）",
          _rpt is not None and 1655 <= _rpt[0] <= 1740 and 955 <= _rpt[1] <= 1005,
          f"pt={_rpt}")

# 收获箱空（0/100）时一键收取不弹「收获物品」：collect_check 按 OCR 计数全 0 → skip（不点/不等/不 fail）
class CollectCheckCtx(FakeCtx):
    def __init__(self, counts):
        super().__init__()
        self._count_items = [SimpleNamespace(text=t, box=b, confidence=0.99)
                             for t, b in counts]

    def read_text(self, region, **kw):
        if tuple(region) == (700, 380, 1000, 340):
            return list(self._count_items)
        return []


_hb = HomeBaseTask({})
ctx = CollectCheckCtx([("0/100", (785, 647, 60, 21)), ("0/100", (1381, 580, 61, 21)),
                       ("0/100", (1044, 464, 63, 24))])
res = _hb._cb_collect_check(ctx, None)
check("212008 快照（3 个收获箱 0/100）：collect_check 返回 skip（已空）→ 不点一键收取、不等弹窗、不 fail",
      res.get("skip") is True and res.get("value") == "已空"
      and any("[跳过] 收获箱计数全是 0" in t for _, t in ctx.log.lines),
      f"res={res}")

ctx = CollectCheckCtx([("②0/100", (1359, 574, 83, 33))])
res = _hb._cb_collect_check(ctx, None)
check("212049 快照（OCR 只读到一个 0/100、其余漏读）：仍按全 0 跳过",
      res.get("skip") is True and res.get("value") == "已空", f"res={res}")

ctx = CollectCheckCtx([("0/100", (785, 647, 60, 21)), ("50/100", (1381, 580, 61, 21))])
res = _hb._cb_collect_check(ctx, None)
check("收获箱有非 0 计数（50/100）：不跳过，正常走 collect 点一键收取等弹窗",
      res.get("ok") is True and res.get("skip") in (None, False)
      and any("正常点「一键收取」" in t for _, t in ctx.log.lines), f"res={res}")

ctx = CollectCheckCtx([])
res = _hb._cb_collect_check(ctx, None)
check("读不到收获箱计数：不跳过，正常走 collect",
      res.get("ok") is True and res.get("skip") in (None, False), f"res={res}")

# ════════════════════════════════════════════════════════════════════════
print()
print("claim_rewards：13:01 实机邮件页（未读邮件 0 + OCR 抖动）→ 不假失败")
print("-" * 56)
_fp_mail_zero = os.path.join(ROOT, "logs", "frames", "scheduler-claim-mail-changed-130112.png")
if os.path.exists(_fp_mail_zero):
    import cv2 as _cv2
    _mail_zero_img = _cv2.imread(_fp_mail_zero)

    class MailJitterZeroCtx(FakeCtx):
        """13:01 实机邮件页：全部领取点 1 次无反应；OCR 文本只是字形抖动；侧栏 未读邮件 0（真实帧）。"""

        def __init__(self):
            super().__init__(found={"menu_btn_mail"}, texts=[
                SimpleNamespace(text="任务", box=(1320, 40, 60, 30), confidence=0.95),
                SimpleNamespace(text="全部领取", box=(687, 810, 83, 29), confidence=0.99),
                SimpleNamespace(text="全部删除", box=(455, 806, 79, 35), confidence=0.99),
                SimpleNamespace(text="《蓝色星原：旅谣》", box=(497, 576, 139, 23), confidence=0.97),
                SimpleNamespace(text="感在护间的。以下补，。", box=(905, 401, 565, 32), confidence=0.67),
            ])
            self.claimed_clicks = 0
            self.snaps = []

        def snapshot(self, tag="snap"):
            self.snaps.append(tag)
            return tag

        def click(self, x, y, button="left", jitter=True):
            super().click(x, y, button=button, jitter=jitter)
            if abs(x - 728) <= 50 and abs(y - 820) <= 30:
                self.claimed_clicks += 1

        def read_text(self, region, **kw):
            if tuple(region) == (180, 230, 260, 460):
                return [SimpleNamespace(text="未读邮件", box=(276, 410, 71, 22), confidence=0.99)]
            items = list(self._texts)
            if self.claimed_clicks:
                jitter = {"《蓝色星原：旅谣》": "《蓝星原：旅谣》",
                          "感在护间的。以下补，。": "感在护间的。以补，。"}
                items = [SimpleNamespace(text=jitter.get(getattr(t, "text", ""), getattr(t, "text", "")),
                                         box=t.box, confidence=getattr(t, "confidence", 0.9))
                         for t in items]
            return items

        def frame(self, force=False):
            return SimpleNamespace(image=_mail_zero_img)

        def grab_or_none(self):
            return SimpleNamespace(image=_mail_zero_img)

    _c = MailJitterZeroCtx()
    _task = ClaimRewardsTask({})
    _n = _task._claim_mail(_c)
    check("13:01 邮件页（未读 0 + OCR 抖动）：点「全部领取」1 次无反应 → 抖动不算文本变化 → 识别未读邮件 0 → 不再点、记确认日志",
          _n == 0 and _c.claimed_clicks == 1 and _task._unread_zero_seen is True
          and any("OCR 文本差异只是抖动" in t for _, t in _c.log.lines)
          and any("[确认] 邮件页侧栏「未读邮件 0」" in t for _, t in _c.log.lines),
          f"n={_n} clicks={_c.claimed_clicks} logs={[t for _, t in _c.log.lines][-5:]}")

    _c = MailJitterZeroCtx()
    _res = ClaimRewardsTask({}).run(_c)
    check("13:01 邮件页：未读邮件 0 → claim_rewards Flow DONE（统计 邮件=无未读邮件），不再 defer",
          _res.verb.value == "done" and "没有可领取的邮件" in _res.message
          and _res.stats.get("邮件") == "无未读邮件" and _c.claimed_clicks == 1,
          f"{_res.verb} {_res.message} stats={_res.stats} clicks={_c.claimed_clicks}")
else:
    print("  skip  130112 邮件帧不存在")

# ════════════════════════════════════════════════════════════════════════
print()
print("home_base：130247 订单看板页 / 130158 详情弹窗 → _goto_hub 按 ESC 回菜单 → 点家园中枢 → 中枢")
print("-" * 56)


class BoardToHubCtx(FakeCtx):
    """订单看板/详情弹窗/ESC 菜单/家园中枢 状态机（按 OCR 文字命中，不靠模板）。"""

    def __init__(self, page="board"):
        super().__init__()
        self.page = page
        self.key_list = []
        self.input = SimpleNamespace(key_press=self._key, click=lambda *a, **k: None,
                                     type_text=lambda t: None)

    def _key(self, vk, hold=0.03):
        self.key_list.append(int(vk))
        if vk == 27 and self.page == "detail":
            self.page = "board"
        elif vk == 27 and self.page == "board":
            self.page = "menu"

    def read_text(self, region, **kw):
        rx, ry, rw, rh = [int(v) for v in region]
        min_conf = float(kw.get("min_conf", 0.4))
        if self.page == "board":
            items = [SimpleNamespace(text="订单看板", box=(38, 18, 166, 57), confidence=0.98),
                     SimpleNamespace(text="订单上限：4/15", box=(1155, 92, 164, 30), confidence=0.99),
                     SimpleNamespace(text="材料不足", box=(753, 571, 89, 29), confidence=0.99),
                     SimpleNamespace(text="总刷新次数：6", box=(1707, 1000, 126, 35), confidence=0.98)]
        elif self.page == "detail":
            items = [SimpleNamespace(text="公正之仪摆件", box=(818, 358, 178, 44), confidence=0.99),
                     SimpleNamespace(text="手工制作的工艺品", box=(825, 420, 152, 30), confidence=0.99)]
        elif self.page == "menu":
            items = [SimpleNamespace(text="成就", box=(1686, 988, 86, 29), confidence=0.99),
                     SimpleNamespace(text="背包", box=(1107, 988, 83, 29), confidence=0.99),
                     SimpleNamespace(text="家园中枢", box=(510, 985, 134, 30), confidence=0.95),
                     SimpleNamespace(text="星源之庭", box=(1468, 983, 135, 37), confidence=0.99)]
        elif self.page == "hub":
            items = [SimpleNamespace(text="家园中枢", box=(121, 44, 140, 36), confidence=0.96)]
        else:
            items = []
        out = []
        for it in items:
            x, y, w, h = it.box
            cx, cy = x + w // 2, y + h // 2
            if rx <= cx <= rx + rw and ry <= cy <= ry + rh and it.confidence >= min_conf:
                out.append(it)
        return out

    def click(self, x, y, button="left", jitter=True):
        self.clicked.append((int(x), int(y)))
        if self.page == "menu" and abs(x - 577) <= 40 and abs(y - 1000) <= 25:
            self.page = "hub"


_hb2 = HomeBaseTask({"page_timeout": 3.0, "poll_interval": 0.05})
_c = BoardToHubCtx("board")
ok = _hb2._goto_hub(_c)
check("130247 订单看板页：_goto_hub 按 ESC 回 ESC 菜单 → OCR 点「家园中枢」(577,1000) → 回到中枢（不再干等 49s）",
      ok is True and _c.page == "hub" and _c.key_list == [27]
      and (577, 1000) in _c.clicked,
      f"ok={ok} page={_c.page} keys={_c.key_list} clicks={_c.clicked}")
_c = BoardToHubCtx("detail")
ok = _hb2._goto_hub(_c)
check("130158 详情弹窗：_goto_hub ESC 关详情回订单看板 → 再 ESC 回菜单 → 点家园中枢 → 回到中枢",
      ok is True and _c.page == "hub" and _c.key_list == [27, 27]
      and (577, 1000) in _c.clicked,
      f"ok={ok} page={_c.page} keys={_c.key_list} clicks={_c.clicked}")

set_actions(None)

print("-" * 56)
print("全部通过" if fails == 0 else f"{fails} 个失败")
sys.exit(0 if fails == 0 else 1)
