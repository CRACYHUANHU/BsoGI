"""测试：动作键位层（bso_gi/actions.py）。

不需要游戏窗口、不真的发键：用 Fake 输入对象记录调用。
覆盖：
1. 默认动作表（B 服已确认键位 / 占位默认的注释 / 组合键 / 动作名齐全）
2. press：单键、组合键、hold 覆盖、直接传 controller、绑定 target
3. hold：key_down → sleep → key_up、后端不支持独立按下时退回 key_press(hold=)
4. sequence：顺序、gap、带秒数的项、组合键项、错误项
5. override：部分覆盖（只改 hold / 只改 vk）、新增动作（映射 / int / list 简写）、非法输入
6. 配置文件：per-action override、defaults、未知字段保留、缺文件写默认、
   原子写（无 .tmp 残留、替换失败不动原文件）、坏配置报错
7. 未知动作报清晰错误、输入目标不支持报错
8. 仓库里 configs/actions.yaml 与内置默认一致（已确认键位）

用法::

    python tests/test_actions.py
"""
from __future__ import annotations

import copy
import os
import sys
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))

import tempdir as _td  # noqa: E402  统一清理临时目录
import yaml  # noqa: E402

from bso_gi.actions import (  # noqa: E402
    ACTION_SCHEMA_VERSION,
    DEFAULT_ACTIONS,
    DEFAULT_COMBO_GAP,
    DEFAULT_HOLD,
    DEFAULT_SEQUENCE_GAP,
    ActionError,
    Actions,
    ActionSpec,
    default_actions_path,
)

fails = 0


def check(name, cond, detail=""):
    global fails
    if cond:
        print(f"  ok    {name}")
    else:
        fails += 1
        print(f"  FAIL  {name}  {detail}")


def raises(exc, fn, *args, **kwargs):
    try:
        fn(*args, **kwargs)
    except exc:
        return True
    except Exception:  # noqa: BLE001
        return False
    return False


def error_text(fn, *args, **kwargs):
    try:
        fn(*args, **kwargs)
    except Exception as e:  # noqa: BLE001
        return f"{type(e).__name__}: {e}"
    return ""


def read_text(path):
    with open(path, "r", encoding="utf-8") as f:
        return f.read()


def write_text(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


def tmp_leftovers(dirpath):
    return sorted(n for n in os.listdir(dirpath) if n.endswith(".tmp"))


class FakeInput:
    """记录按键调用的假输入对象。``with_down=False`` 模拟不支持独立按下的后端（如手柄）。"""

    def __init__(self, with_down=True):
        self.calls = []
        self.with_down = with_down

    def key_press(self, vk, hold=0.03):
        self.calls.append(("press", int(vk), round(float(hold), 6)))

    def key_down(self, vk):
        if not self.with_down:
            raise RuntimeError("该后端不支持独立按下")
        self.calls.append(("down", int(vk)))

    def key_up(self, vk):
        if not self.with_down:
            raise RuntimeError("该后端不支持独立抬起")
        self.calls.append(("up", int(vk)))


class PressOnlyInput:
    """只有 key_press 的假输入对象（连 key_down 属性都没有）。"""

    def __init__(self):
        self.calls = []

    def key_press(self, vk, hold=0.03):
        self.calls.append(("press", int(vk), round(float(hold), 6)))


class FakeCtx:
    """模拟 TaskContext：.input 发键、.sleep 记录（不真睡）、.invalidate 计数。"""

    def __init__(self, with_down=True):
        self.input = FakeInput(with_down=with_down)
        self.sleeps = []
        self.invalidated = 0

    def sleep(self, seconds):
        self.sleeps.append(round(float(seconds), 6))

    def invalidate(self):
        self.invalidated += 1


class PressOnlyCtx:
    def __init__(self):
        self.input = PressOnlyInput()
        self.sleeps = []
        self.invalidated = 0

    def sleep(self, seconds):
        self.sleeps.append(round(float(seconds), 6))

    def invalidate(self):
        self.invalidated += 1


tmp = _td.tempdir()

# ════════════════════════════════════════════════════════════════════════
print("默认动作表")
print("-" * 56)

act = Actions()
check("内置默认动作表有 25 个动作", len(act.names()) == 25 and len(DEFAULT_ACTIONS) == 25,
      f"{len(act.names())}")
check("schema 版本 / 默认参数",
      act.schema_version == ACTION_SCHEMA_VERSION == 1
      and act.defaults == {"hold": 0.03, "combo_gap": 0.015, "sequence_gap": 0.06}
      and (DEFAULT_HOLD, DEFAULT_COMBO_GAP, DEFAULT_SEQUENCE_GAP) == (0.03, 0.015, 0.06))

required = ["escape", "back", "confirm", "interact", "open_menu", "jump", "sprint", "attack",
            "skill", "ultimate", "switch_char_1", "switch_char_2", "switch_char_3",
            "switch_char_4", "open_map", "open_bag", "enter", "tab"]
missing = [n for n in required if n not in act]
check("lead 要求的动作名都在", missing == [], str(missing))
extra_names = ["home_hub", "home_leave", "activity", "dodge", "skill_1", "skill_2", "select_all"]
check("补充的动作名（家园 / 活跃 / 战斗 / 全选）也在",
      all(n in act for n in extra_names), str([n for n in extra_names if n not in act]))

check("B 服已确认键位：escape/back/open_menu = 27 (ESC)",
      act.get_spec("escape").vk == 27 and act.get_spec("back").vk == 27
      and act.get_spec("open_menu").vk == 27)
check("B 服已确认键位：home_hub = 71 (G)", act.get_spec("home_hub").vk == 71)
check("B 服已确认键位：home_leave = 72 (H)", act.get_spec("home_leave").vk == 72)
check("B 服已确认键位：activity = 116 (F5)", act.get_spec("activity").vk == 116)
check("B 服已确认键位：enter = 13 (回车)", act.get_spec("enter").vk == 13)
check("仓库战斗键位：dodge=16 / attack=32 / skill_1=69 / skill_2=81",
      (act.get_spec("dodge").vk, act.get_spec("attack").vk,
       act.get_spec("skill_1").vk, act.get_spec("skill_2").vk) == (16, 32, 69, 81))
sa = act.get_spec("select_all")
check("组合键 select_all = Ctrl+A = (17, 65)",
      sa.keys == (17, 65) and sa.is_combo and sa.vk == 65)
check("单键动作 is_combo=False、vk=唯一键",
      not act.get_spec("escape").is_combo and act.get_spec("escape").keys == (27,))

specs_ok = True
desc_ok = True
for name in act.names():
    spec = act.get_spec(name)
    if (not isinstance(spec, ActionSpec) or not spec.keys
            or any(isinstance(k, bool) or not isinstance(k, int) or not (1 <= k <= 255)
                   for k in spec.keys)
            or not (isinstance(spec.hold, float) and spec.hold > 0)):
        specs_ok = False
    if not isinstance(spec.desc, str) or not spec.desc.strip():
        desc_ok = False
check("每个动作都有合法 keys / hold>0 / 非空 desc", specs_ok and desc_ok)
confirmed_names = ["escape", "back", "open_menu", "home_hub", "home_leave", "activity",
                   "enter", "dodge", "attack", "skill_1", "skill_2", "select_all"]
placeholder_names = ["confirm", "interact", "sprint", "jump", "skill", "ultimate",
                     "switch_char_1", "open_map", "open_bag", "tab"]
check("已确认动作的 desc 标明「已确认」",
      all("已确认" in act.get_spec(n).desc for n in confirmed_names),
      str([n for n in confirmed_names if "已确认" not in act.get_spec(n).desc]))
check("占位动作的 desc 标明「占位」/未实测",
      all(("占位" in act.get_spec(n).desc) for n in placeholder_names),
      str([n for n in placeholder_names if "占位" not in act.get_spec(n).desc]))

check("'escape' in act / 未知不在", "escape" in act and "nope" not in act and 5 not in act)
txt = error_text(act.get_spec, "no_such_action")
check("未知动作报 ActionError 且列出可用动作",
      "ActionError" in txt and "no_such_action" in txt and "未知动作" in txt and "escape" in txt,
      txt)

d = act.to_dict()
check("to_dict：schema_version / defaults / actions",
      d["schema_version"] == 1
      and set(d["defaults"]) >= {"hold", "combo_gap", "sequence_gap"}
      and set(d["actions"]) == set(act.names()))
check("to_dict：单键写 vk，组合键写 keys",
      d["actions"]["escape"].get("vk") == 27 and "keys" not in d["actions"]["escape"]
      and d["actions"]["select_all"].get("keys") == [17, 65] and "vk" not in d["actions"]["select_all"])
check("to_dict 每条都带 hold / desc",
      all("hold" in v and "desc" in v for v in d["actions"].values()))
check("from_dict({}) == 默认表", Actions.from_dict({}).to_dict() == d)
check("from_dict(to_dict()) 往返一致", Actions.from_dict(copy.deepcopy(d)).to_dict() == d)
check("default_actions_path 指向 configs/actions.yaml",
      os.path.normcase(os.path.basename(default_actions_path())) == "actions.yaml"
      and os.path.normcase(os.path.basename(os.path.dirname(default_actions_path()))) == "configs")

# ════════════════════════════════════════════════════════════════════════
print()
print("press：单键 / 组合键")
print("-" * 56)

ctx = FakeCtx()
ret = act.press(ctx, "escape")
check("press 单键：key_press(27, hold=0.03)",
      ctx.input.calls == [("press", 27, 0.03)] and ret is None)
check("press 后 ctx.invalidate() 被调用、没有多余 sleep",
      ctx.invalidated == 1 and ctx.sleeps == [])

ctx = FakeCtx()
act.press(ctx, "activity")
check("press activity -> key_press(116, 0.03)", ctx.input.calls == [("press", 116, 0.03)])

ctx = FakeCtx()
act.press(ctx, "home_hub", hold=0.08)
check("press 的 hold 参数可临时覆盖按住秒数", ctx.input.calls == [("press", 71, 0.08)])

inp = FakeInput()
act.press(inp, "home_leave")
check("press 可直接传 InputController/InputBackend（有 key_press 的对象）",
      inp.calls == [("press", 72, 0.03)])

ctx = FakeCtx()
Actions(target=ctx).press("enter")
check("绑定 target 后 press(action) 可用", ctx.input.calls == [("press", 13, 0.03)])

ctx = FakeCtx()
act.press(ctx, "select_all")
check("组合键：Ctrl+A 依次按下、倒序抬起",
      ctx.input.calls == [("down", 17), ("down", 65), ("up", 65), ("up", 17)],
      str(ctx.input.calls))
check("组合键：按下间隔 combo_gap + 整体按住 hold",
      ctx.sleeps == [0.015, 0.03], str(ctx.sleeps))
check("组合键：invalidate 一次", ctx.invalidated == 1)

a2 = Actions()
spec = a2.override("combo3", {"keys": [17, 16, 65], "hold": 0.05})
ctx = FakeCtx()
a2.press(ctx, "combo3")
check("三键组合键（Ctrl+Shift+A）",
      ctx.input.calls == [("down", 17), ("down", 16), ("down", 65),
                          ("up", 65), ("up", 16), ("up", 17)]
      and ctx.sleeps == [0.015, 0.015, 0.05], f"{ctx.input.calls} {ctx.sleeps}")
check("override 返回新的 ActionSpec", isinstance(spec, ActionSpec) and spec.hold == 0.05)

a3 = Actions()
a3.override("alt_tab", [18, 9])
ctx = FakeCtx()
a3.press(ctx, "alt_tab")
check("列表简写 override -> 组合键，hold 取默认 0.03",
      a3.get_spec("alt_tab").keys == (18, 9)
      and ctx.input.calls == [("down", 18), ("down", 9), ("up", 9), ("up", 18)]
      and ctx.sleeps == [0.015, 0.03])

# 只有 key_press 的输入目标：单键可以、组合键要报清楚
ctx = PressOnlyCtx()
act.press(ctx, "escape")
check("没有 key_down 的目标：单键仍可用", ctx.input.calls == [("press", 27, 0.03)])
ctx = PressOnlyCtx()
txt = error_text(act.press, ctx, "select_all")
check("没有 key_down 的目标：组合键抛 ActionError（说明需要 key_down/key_up）",
      "ActionError" in txt and "组合键" in txt and "key_down" in txt, txt)

# 后端声称支持 key_down 但调用失败（模拟手柄 / 不支持的通道）
ctx = FakeCtx(with_down=False)
txt = error_text(act.press, ctx, "select_all")
check("key_down 调用失败：组合键抛 ActionError 并带原错误",
      "ActionError" in txt and "组合键" in txt and "不支持独立按下" in txt, txt)

check("未知动作 press 抛 ActionError", raises(ActionError, act.press, FakeCtx(), "nope"))
check("press hold 负数抛 ActionError", raises(ActionError, act.press, FakeCtx(), "escape", hold=-0.1))
txt = error_text(act.press, object(), "escape")
check("输入目标不认识时报清楚", "ActionError" in txt and "输入目标" in txt, txt)
txt = error_text(Actions().press, "escape")
check("未绑定 target 时 press(action) 报清楚", "ActionError" in txt and "绑定" in txt, txt)

# ════════════════════════════════════════════════════════════════════════
print()
print("hold：按住若干秒")
print("-" * 56)

ctx = FakeCtx()
act.hold(ctx, "jump", 0.4)
check("hold 单键：key_down -> sleep(0.4) -> key_up",
      ctx.input.calls == [("down", 32), ("up", 32)] and ctx.sleeps == [0.4]
      and ctx.invalidated == 1, str(ctx.input.calls))
ctx = FakeCtx()
act.hold(ctx, "jump", seconds=0.25)
check("hold 可用 seconds 关键字", ctx.sleeps == [0.25])
ctx = FakeCtx()
Actions(target=ctx).hold("escape", 0.05)
check("绑定 target 后 hold(action, seconds)",
      ctx.input.calls == [("down", 27), ("up", 27)] and ctx.sleeps == [0.05])

ctx = PressOnlyCtx()
act.hold(ctx, "jump", 0.3)
check("不支持独立按下（无 key_down）：退回 key_press(vk, hold=0.3)",
      ctx.input.calls == [("press", 32, 0.3)] and ctx.sleeps == [] and ctx.invalidated == 1)

ctx = FakeCtx(with_down=False)
act.hold(ctx, "jump", 0.3)
check("key_down 调用失败（手柄等）：退回 key_press(vk, hold=0.3)",
      ctx.input.calls == [("press", 32, 0.3)] and ctx.sleeps == [], str(ctx.input.calls))

ctx = FakeCtx()
act.hold(ctx, "select_all", 0.2)
check("hold 组合键：所有键一起按住 0.2 秒后倒序松开",
      ctx.input.calls == [("down", 17), ("down", 65), ("up", 65), ("up", 17)]
      and ctx.sleeps == [0.015, 0.2], f"{ctx.input.calls} {ctx.sleeps}")

check("hold 负数秒抛 ActionError", raises(ActionError, act.hold, FakeCtx(), "jump", -1))
check("hold 缺秒数抛 TypeError", raises(TypeError, act.hold, FakeCtx(), "jump"))
check("hold 未知动作抛 ActionError", raises(ActionError, act.hold, FakeCtx(), "nope", 0.1))
txt = error_text(Actions().hold, "jump", 0.2)
check("未绑定 target 时 hold(action, seconds) 报清楚", "ActionError" in txt and "绑定" in txt, txt)

# ════════════════════════════════════════════════════════════════════════
print()
print("sequence")
print("-" * 56)

ctx = FakeCtx()
names_done = act.sequence(ctx, ["escape", "home_hub"])
check("sequence：按顺序 press，动作间默认间隔 sequence_gap=0.06",
      ctx.input.calls == [("press", 27, 0.03), ("press", 71, 0.03)]
      and ctx.sleeps == [0.06] and ctx.invalidated == 2
      and names_done == ["escape", "home_hub"], f"{ctx.input.calls} {ctx.sleeps} {names_done}")

ctx = FakeCtx()
act.sequence(ctx, ["escape", "activity"], gap=0.2)
check("sequence gap 可覆盖", ctx.sleeps == [0.2])

ctx = FakeCtx()
names_done = act.sequence(ctx, ["escape", ("jump", 0.25), "home_hub"])
check("sequence 支持 (动作名, 秒) 按住项",
      ctx.input.calls == [("press", 27, 0.03), ("down", 32), ("up", 32), ("press", 71, 0.03)]
      and ctx.sleeps == [0.06, 0.25, 0.06] and ctx.invalidated == 3
      and names_done == ["escape", "jump", "home_hub"],
      f"{ctx.input.calls} {ctx.sleeps} {names_done}")

ctx = FakeCtx()
ret2 = act.sequence(ctx, ["select_all", "escape"])
check("sequence 里可以有组合键",
      ctx.input.calls == [("down", 17), ("down", 65), ("up", 65), ("up", 17),
                          ("press", 27, 0.03)]
      and ctx.sleeps == [0.015, 0.03, 0.06] and ret2 == ["select_all", "escape"],
      f"{ctx.input.calls} {ctx.sleeps}")

ctx = FakeCtx()
ret3 = Actions(target=ctx).sequence(["enter"])
check("绑定 target 后 sequence([...]) 可用",
      ret3 == ["enter"] and ctx.input.calls == [("press", 13, 0.03)])
check("sequence 空列表是空操作", act.sequence(FakeCtx(), []) == [])
check("sequence 未知动作抛 ActionError",
      raises(ActionError, act.sequence, FakeCtx(), ["escape", "nope"]))
check("sequence 不认识的项目抛 ActionError", raises(ActionError, act.sequence, FakeCtx(), ["escape", 5]))
check("sequence (动作名,) 缺秒数抛 ActionError",
      raises(ActionError, act.sequence, FakeCtx(), [("jump",)]))
check("sequence 第二项是数字（秒）而非列表抛 ActionError",
      raises(ActionError, act.sequence, FakeCtx(), 5))
check("sequence 负数 gap 抛 ActionError",
      raises(ActionError, act.sequence, FakeCtx(), ["escape"], gap=-1))
txt = error_text(Actions().sequence, ["escape"])
check("未绑定 target 时 sequence([...]) 报清楚", "ActionError" in txt and "绑定" in txt, txt)

# ════════════════════════════════════════════════════════════════════════
print()
print("override（运行期 per-action 覆盖）")
print("-" * 56)

a = Actions()
old_desc = a.get_spec("escape").desc
spec = a.override("escape", {"hold": 0.1})
check("部分覆盖：只改 hold，vk / desc 沿用",
      spec.keys == (27,) and spec.hold == 0.1 and spec.desc == old_desc)
ctx = FakeCtx()
a.press(ctx, "escape")
check("覆盖后的 hold 生效", ctx.input.calls == [("press", 27, 0.1)])
spec = a.override("escape", 28)
check("整数简写覆盖：只换 vk，hold / desc 沿用当前",
      spec.keys == (28,) and spec.hold == 0.1 and spec.desc == old_desc)
spec = a.override("escape", {"desc": "新说明"})
check("只改 desc 也可以", spec.keys == (28,) and spec.desc == "新说明" and spec.hold == 0.1)
spec = a.override("new_combo", [17, 81])
check("新增组合键（列表简写）：hold 取默认 0.03、desc 为空",
      spec.keys == (17, 81) and spec.hold == a.defaults["hold"] and spec.desc == ""
      and "new_combo" in a.names())
spec = a.override("new_action", {"vk": 90, "hold": 0.02, "desc": "Z 键"})
check("新增单键（映射）：字段正确",
      spec.keys == (90,) and spec.hold == 0.02 and spec.desc == "Z 键")
a.override("new_action", {"vk": 91, "extra_flag": True})
check("override 的未知字段保留进 to_dict",
      a.to_dict()["actions"]["new_action"].get("extra_flag") is True
      and a.to_dict()["actions"]["new_action"].get("vk") == 91)

bad_overrides = [
    ("空名", "", {"vk": 90}),
    ("名字非字符串", 5, {"vk": 90}),
    ("同时写 vk/keys", "x1", {"vk": 27, "keys": [17, 65]}),
    ("新动作缺 vk/keys", "x2", {"hold": 0.1}),
    ("keys 为空", "x3", {"keys": []}),
    ("vk 越界", "x4", {"vk": 999}),
    ("hold 负数", "x5", {"vk": 27, "hold": -0.5}),
    ("定义 bool", "x6", True),
]
bad_names = []
for label, name, spec_raw in bad_overrides:
    if not raises(ActionError, Actions().override, name, spec_raw):
        bad_names.append(label)
check("非法 override 一律抛 ActionError", bad_names == [], str(bad_names))

# ════════════════════════════════════════════════════════════════════════
print()
print("配置文件：per-action override / 未知字段 / 原子写")
print("-" * 56)

cfg_path = os.path.join(tmp, "custom", "actions.yaml")
write_text(cfg_path, """schema_version: 1
defaults:
  hold: 0.05
  combo_gap: 0.01
  custom_default: keep-me
actions:
  escape:
    hold: 0.1
    extra_flag: true
  home_hub:
    vk: 75
    hold: 0.04
  quick_use:
    keys: [17, 81]
    hold: 0.02
    desc: "Ctrl+Q 自定义动作"
  attack: 34
  craft_only:
    vk: 0x5A
    desc: "Z 键（自定义）"
note: 顶层未知字段
future_section:
  x: [1, 2]
""")
loaded = Actions.load(cfg_path)
check("load：schema_version / defaults（文件里的 defaults 生效、缺的保持默认）",
      loaded.schema_version == 1 and loaded.defaults["hold"] == 0.05
      and loaded.defaults["combo_gap"] == 0.01 and loaded.defaults["sequence_gap"] == 0.06)
check("per-action override：只改 hold（escape）→ vk / desc 沿用默认",
      loaded.get_spec("escape").keys == (27,) and loaded.get_spec("escape").hold == 0.1
      and "ESC" in loaded.get_spec("escape").desc)
check("per-action override：只改 vk（home_hub: 75）→ hold 0.04、desc 沿用",
      loaded.get_spec("home_hub").keys == (75,) and loaded.get_spec("home_hub").hold == 0.04
      and loaded.get_spec("home_hub").desc == Actions().get_spec("home_hub").desc)
check("新动作（映射、组合键）quick_use = Ctrl+Q",
      loaded.get_spec("quick_use").keys == (17, 81)
      and loaded.get_spec("quick_use").hold == 0.02
      and loaded.get_spec("quick_use").desc == "Ctrl+Q 自定义动作")
check("整数简写 attack: 34 → vk 34，hold 取 defaults.hold=0.05",
      loaded.get_spec("attack").keys == (34,) and loaded.get_spec("attack").hold == 0.05)
check("十六进制 vk 0x5A → 90，hold 取 defaults.hold=0.05",
      loaded.get_spec("craft_only").keys == (90,) and loaded.get_spec("craft_only").hold == 0.05
      and loaded.get_spec("craft_only").desc == "Z 键（自定义）")
check("文件没提到的动作保持内置默认（select_all、hold 仍是 0.03）",
      loaded.get_spec("select_all").keys == (17, 65)
      and loaded.get_spec("select_all").hold == 0.03)
ld = loaded.to_dict()
check("未知字段保留：顶层 / defaults / 动作条目",
      ld.get("note") == "顶层未知字段" and ld.get("future_section") == {"x": [1, 2]}
      and ld["defaults"].get("custom_default") == "keep-me"
      and ld["actions"]["escape"].get("extra_flag") is True, str(ld.get("note")))

ctx = FakeCtx()
loaded.press(ctx, "quick_use")
check("加载的 override 实际生效（press 用文件里的 keys/hold/combo_gap）",
      ctx.input.calls == [("down", 17), ("down", 81), ("up", 81), ("up", 17)]
      and ctx.sleeps == [0.01, 0.02], f"{ctx.input.calls} {ctx.sleeps}")
ctx = FakeCtx()
loaded.press(ctx, "attack")
check("加载的 attack=34 生效", ctx.input.calls == [("press", 34, 0.05)])
ctx = FakeCtx()
loaded.press(ctx, "escape")
check("加载的 escape hold=0.1 生效", ctx.input.calls == [("press", 27, 0.1)])

# 写回 / 读回 / 原子写
cfg_dir = os.path.dirname(cfg_path)
out_path = os.path.join(tmp, "out", "actions_copy.yaml")
ret_path = loaded.save(out_path)
check("save 返回绝对路径、无 .tmp 残留",
      os.path.isabs(ret_path) and os.path.normcase(ret_path) == os.path.normcase(os.path.abspath(out_path))
      and tmp_leftovers(os.path.dirname(out_path)) == [])
text_out = read_text(out_path)
check("保存文件带说明注释头、中文不转义", text_out.startswith("# 语义动作") and "家园中枢" in text_out)
raw_out = yaml.safe_load(text_out)
check("保存的 YAML：schema_version / 动作 / 未知字段都在",
      raw_out["schema_version"] == 1
      and raw_out["actions"]["escape"]["hold"] == 0.1
      and raw_out["actions"]["escape"].get("extra_flag") is True
      and raw_out["actions"]["quick_use"]["keys"] == [17, 81]
      and raw_out.get("note") == "顶层未知字段"
      and raw_out["defaults"].get("custom_default") == "keep-me")
reloaded = Actions.load(out_path)
check("save -> load 回读一致（to_dict 相等）", reloaded.to_dict() == loaded.to_dict())
check("save 后原文件内容没被改", read_text(cfg_path).count("quick_use") == 1)

# 自定义 header
h_path = os.path.join(tmp, "out", "actions_header.yaml")
Actions().save(h_path, header="# 自定义头\n")
check("save 支持自定义 header", read_text(h_path).startswith("# 自定义头\n")
      and Actions.load(h_path).to_dict() == Actions().to_dict())

# 原子性：替换失败时原文件不被破坏、不留 tmp
good_path = os.path.join(tmp, "out", "atomic.yaml")
Actions().save(good_path)
before = read_text(good_path)
a_bad = Actions()
a_bad.override("escape", {"vk": 99})
with mock.patch("bso_gi.config.os.replace", side_effect=PermissionError("locked")):
    failed = raises(PermissionError, a_bad.save, good_path)
check("原子写：os.replace 失败抛异常", failed)
check("原子写：替换失败时原文件保持完整", read_text(good_path) == before)
check("原子写：替换失败后临时文件被清理",
      tmp_leftovers(os.path.dirname(good_path)) == [], str(tmp_leftovers(os.path.dirname(good_path))))

# 缺文件 → 写默认
miss_path = os.path.join(tmp, "fresh", "actions.yaml")
fresh = Actions.load(miss_path)
check("load 缺文件：自动写出默认文件且无 .tmp 残留",
      os.path.exists(miss_path) and tmp_leftovers(os.path.dirname(miss_path)) == [])
raw_miss = yaml.safe_load(read_text(miss_path))
check("自动生成的默认文件内容 = 内置默认表",
      raw_miss["schema_version"] == 1 and len(raw_miss["actions"]) == len(DEFAULT_ACTIONS)
      and raw_miss["actions"]["escape"]["vk"] == 27
      and raw_miss["actions"]["select_all"]["keys"] == [17, 65]
      and raw_miss["actions"]["home_hub"]["vk"] == 71)
check("自动生成的文件带注释头", read_text(miss_path).startswith("# 语义动作"))
check("缺文件 load 结果 = 默认表、回读一致",
      fresh.to_dict() == Actions().to_dict()
      and Actions.load(miss_path).to_dict() == fresh.to_dict())
no_create_path = os.path.join(tmp, "fresh", "not_created.yaml")
nc = Actions.load(no_create_path, create_missing=False)
check("create_missing=False：缺文件不写盘、仍用默认表",
      not os.path.exists(no_create_path) and nc.to_dict() == Actions().to_dict())

# 绑定 target 的 load
ctx = FakeCtx()
bound = Actions.load(miss_path, target=ctx)
bound.press("home_hub")
check("load(..., target=ctx) 绑定后 press(action) 可用",
      ctx.input.calls == [("press", 71, 0.03)])

# 空文件 / 坏文件
empty_path = os.path.join(tmp, "out", "empty.yaml")
write_text(empty_path, "")
check("空 YAML 文件 -> 默认表", Actions.load(empty_path).to_dict() == Actions().to_dict())
broken_path = os.path.join(tmp, "out", "broken.yaml")
write_text(broken_path, "actions: [unclosed\n")
check("坏 YAML 抛 ActionError", raises(ActionError, Actions.load, broken_path))
list_path = os.path.join(tmp, "out", "list.yaml")
write_text(list_path, "- 1\n- 2\n")
check("顶层是列表的 YAML 抛 ActionError", raises(ActionError, Actions.load, list_path))

# 非法配置
bad_configs = [
    ("顶层是列表", []),
    ("顶层是字符串", "x"),
    ("schema_version 字符串", {"schema_version": "1"}),
    ("schema_version 布尔", {"schema_version": True}),
    ("schema_version 0", {"schema_version": 0}),
    ("actions 是列表", {"actions": []}),
    ("动作名非字符串", {"actions": {1: {"vk": 27}}}),
    ("动作名为空", {"actions": {"": {"vk": 27}}}),
    ("动作定义是 bool", {"actions": {"x": True}}),
    ("动作定义是字符串", {"actions": {"x": "vk27"}}),
    ("vk 是字符串", {"actions": {"x": {"vk": "27"}}}),
    ("vk 是浮点", {"actions": {"x": {"vk": 27.5}}}),
    ("vk 越界 0", {"actions": {"x": {"vk": 0}}}),
    ("vk 越界 256", {"actions": {"x": {"vk": 256}}}),
    ("keys 为空", {"actions": {"x": {"keys": []}}}),
    ("keys 元素非法", {"actions": {"x": {"keys": [17, "A"]}}}),
    ("keys 是字符串", {"actions": {"x": {"keys": "17"}}}),
    ("vk 和 keys 同时写", {"actions": {"x": {"vk": 27, "keys": [17, 65]}}}),
    ("新动作缺 vk/keys", {"actions": {"brand_new": {"hold": 0.1}}}),
    ("hold 负数", {"actions": {"x": {"vk": 27, "hold": -1}}}),
    ("hold 字符串", {"actions": {"x": {"vk": 27, "hold": "fast"}}}),
    ("hold 是 NaN", {"actions": {"x": {"vk": 27, "hold": float("nan")}}}),
    ("desc 非字符串", {"actions": {"x": {"vk": 27, "desc": 5}}}),
    ("defaults 非映射", {"defaults": []}),
    ("defaults.hold 负数", {"defaults": {"hold": -0.1}}),
    ("defaults.combo_gap 字符串", {"defaults": {"combo_gap": "x"}}),
]
bad_cfg = []
for label, raw in bad_configs:
    if not raises(ActionError, Actions.from_dict, copy.deepcopy(raw)):
        bad_cfg.append(label)
check(f"{len(bad_configs)} 种非法配置都抛 ActionError", bad_cfg == [], str(bad_cfg))

# 引号字符串 vk 的文件
quoted_path = os.path.join(tmp, "out", "quoted_vk.yaml")
write_text(quoted_path, 'actions:\n  x:\n    vk: "27"\n')
check("文件里 vk 写成字符串也抛 ActionError", raises(ActionError, Actions.load, quoted_path))

# 仓库里的 configs/actions.yaml
real_path = os.path.join(ROOT, "configs", "actions.yaml")
if os.path.exists(real_path):
    before_real = read_text(real_path)
    real = Actions.load(real_path)
    confirmed = {"escape": 27, "back": 27, "open_menu": 27, "home_hub": 71,
                 "home_leave": 72, "activity": 116, "enter": 13,
                 "dodge": 16, "attack": 32, "skill_1": 69, "skill_2": 81}
    wrong = [n for n, vk in confirmed.items()
             if n not in real or real.get_spec(n).vk != vk]
    check("仓库 configs/actions.yaml 可加载、已确认键位正确", wrong == [], str(wrong))
    check("仓库 configs/actions.yaml 含全部默认动作与组合键 select_all",
          all(n in real for n in DEFAULT_ACTIONS)
          and real.get_spec("select_all").keys == (17, 65))
    real_copy = os.path.join(tmp, "out", "real_copy.yaml")
    real.save(real_copy)
    check("仓库配置另存后回读一致", Actions.load(real_copy).to_dict() == real.to_dict())
    check("加载仓库配置不会改动它", read_text(real_path) == before_real)
else:
    check("仓库 configs/actions.yaml 存在", False, real_path)

print("-" * 56)
print("全部通过" if fails == 0 else f"{fails} 个失败")
sys.exit(0 if fails == 0 else 1)
