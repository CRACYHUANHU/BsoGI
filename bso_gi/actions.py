"""动作键位层：语义动作（escape / home_hub / activity …）→ 虚拟键码的映射与发送。

为什么要有这一层
----------------
以前任务里直接写 ``ctx.key(0x1B)`` / ``VK_G = 0x47``：游戏一改键、或者同一个
语义在不同界面要用不同键，就得改代码。这里把「做什么」（动作名）和「按哪个
键」（vk / 组合键 / 按住时长）分开：

- 映射表在 ``configs/actions.yaml``（缺文件自动写默认；原子写；未知字段原样保留）；
- 任务里写 ``actions.press(ctx, "home_hub")``、``actions.hold(ctx, "jump", 0.4)``、
  ``actions.sequence(ctx, ["open_menu", "enter"])``；
- 找不到动作名时抛 ``ActionError``，错误信息里带可用动作名。

键位表（内置默认）
------------------
见 ``DEFAULT_ACTIONS`` / ``configs/actions.yaml``。每条带 ``desc`` 说明依据：

- **B 服已确认**：来自仓库里实机跑过的任务代码 / 调研文档，例如
  ``escape``/``open_menu``=27（各任务 ``ctx.key(0x1B)``、claim_rewards「ESC 开菜单」）、
  ``home_hub``=71（home_base.py ``VK_G``；HOME.md「按 G 打开家园中枢」）、
  ``home_leave``=72（home_base.py ``VK_H``；HOME.md「按 H 进入/离开家园」）、
  ``activity``=116（claim_rewards.py「活跃入口…快捷键 F5」）、``enter``=13
  （hotkey.py ``enter = 0x0D``）、``dodge``=16 / ``attack``=32 / ``skill_1``=69 /
  ``skill_2``=81（combat.py 的键位默认值）、``select_all``=[17, 65]（Ctrl+A，
  order_board.py ``ctx.input.hotkey(VK_CTRL, VK_A)``）。
- **占位默认（未实机确认）**：``jump`` / ``sprint`` / ``interact`` / ``confirm`` /
  ``ultimate`` / ``switch_char_1..4`` / ``open_map`` / ``open_bag`` / ``tab`` 等，
  按常见键位填了值，**没有在 B 服逐项实测**；改键请直接改 ``configs/actions.yaml``
  （或在代码里 ``actions.override(name, ...)``），改了建议顺手改 desc。

YAML 结构
---------
::

    schema_version: 1
    defaults:
      hold: 0.03          # 动作没写 hold 时的默认按住秒数
      combo_gap: 0.015    # 组合键：相邻两个键按下的间隔（秒）
      sequence_gap: 0.06  # Actions.sequence() 两个动作之间的默认间隔（秒）
    actions:
      escape: {vk: 27, hold: 0.03, desc: "..."}
      select_all: {keys: [17, 65], hold: 0.03, desc: "..."}
      custom: {vk: 0x5A, hold: 0.05}

- 单键写 ``vk``；组合键写 ``keys``（按顺序按下、倒序抬起），二选一。
- 也接受简写：``escape: 28``（整数 = vk）或 ``combo: [17, 65]``（列表 = 组合键）。
- **per-action override**：文件里只写要改的字段即可（如 ``escape: {hold: 0.1}``
  或 ``home_hub: {vk: 75}``），其余字段沿用内置默认；新动作必须写 ``vk``/``keys``。
- 动作没写 ``hold`` → 用 ``defaults.hold``。未知字段（顶层 / defaults / 动作条目里）
  原样保留并写回。非法配置抛 ``ActionError``（不静默吞）。
- ``schema_version`` 缺失按 1 读；比 1 新只告警、版本号不降级。

发送到游戏
----------
``Actions.press(ctx_or_controller, action)``：

- 传 ``TaskContext`` 时用它的 ``.input`` 发键，延时用 ``ctx.sleep``（暂停/取消可感知），
  发完调用 ``ctx.invalidate()`` 让帧缓存失效；
- 也接受 ``InputController`` / ``InputBackend``（有 ``key_press`` 的对象），延时用
  ``time.sleep``；
- 单键走 ``key_press(vk, hold)``；组合键走 ``key_down``/``key_up``（后端不支持
  独立按下时抛 ``ActionError``，比如手柄后端只支持单键）；
- ``hold(ctx, action, seconds)``：按住若干秒（单键优先 key_down → sleep → key_up，
  后端不支持独立按下时退回 ``key_press(vk, hold=seconds)``）；
- ``sequence(ctx, [动作名 或 (动作名, 秒), ...])``：按顺序执行，默认间隔
  ``defaults.sequence_gap``，返回实际执行的动作名列表；
- 也可以把目标绑定在对象上：``a = Actions(target=ctx); a.press("escape")``。
"""
from __future__ import annotations

import copy
import logging
import math
import os
import time
from dataclasses import dataclass
from typing import Any, Callable, Mapping, Optional, Sequence

try:
    import yaml
except ImportError:  # pragma: no cover
    yaml = None

from . import config as _config

log = logging.getLogger(__name__)

ACTION_SCHEMA_VERSION = 1

DEFAULT_HOLD = 0.03
DEFAULT_COMBO_GAP = 0.015
DEFAULT_SEQUENCE_GAP = 0.06

_DEFAULTS_KEYS = ("hold", "combo_gap", "sequence_gap")
_ACTION_KEYS = ("vk", "keys", "hold", "desc")
_TOP_KEYS = ("schema_version", "defaults", "actions")

_DEFAULT_HEADER = (
    "# 语义动作 → 键位映射（《蓝色星原：旅谣》B 服）\n"
    "#\n"
    "# 任务/脚本里写动作名（如 actions.press(ctx, \"home_hub\")），不直接写 VK 码；\n"
    "# 游戏改键后只改这个文件，不用改代码。\n"
    "#\n"
    "# 结构：\n"
    "#   schema_version: 1\n"
    "#   defaults:\n"
    "#     hold: 0.03          # 动作没写 hold 时的默认按住秒数\n"
    "#     combo_gap: 0.015    # 组合键：相邻两个键按下的间隔（秒）\n"
    "#     sequence_gap: 0.06  # Actions.sequence() 两个动作之间的默认间隔（秒）\n"
    "#   actions:\n"
    "#     <动作名>:\n"
    "#       vk: 27            # 单键：虚拟键码（VK_ESCAPE=27）；和 keys 二选一\n"
    "#       keys: [17, 65]    # 组合键：按顺序按下、倒序抬起（Ctrl+A = [17, 65]）\n"
    "#       hold: 0.03        # 按住秒数\n"
    "#       desc: \"...\"       # 说明（依据：B 服已确认 / 占位默认未实测）\n"
    "#\n"
    "# 覆盖规则：\n"
    "#   - 只写要改的字段即可：如 `escape: {hold: 0.1}`，其余沿用内置默认；\n"
    "#   - 新动作必须写 vk 或 keys；未知字段会原样保留；\n"
    "#   - desc 标「B 服已确认」的来自仓库里实机跑过的任务代码/调研文档；\n"
    "#     标「占位默认」的是常见键位占位值，没在 B 服逐项实测，改了请顺手改 desc。\n"
)

#: 内置默认动作表。``keys``：VK 序列（单键 1 个；组合键按顺序按下、倒序抬起）；
#: ``hold``：按住秒数；``desc``：说明 + 依据（B 服已确认 / 占位默认未实测）。
#: 依据来源：home_base.py（VK_ESC/VK_G/VK_H）、combat.py（key_dodge/key_normal_attack/
#: key_skill_1/key_skill_2）、claim_rewards.py（F5 活跃 / ESC 开菜单）、order_board.py
#: （Ctrl+A）、hotkey.py（enter=0x0D）、HOME.md（G/H 家园）。
DEFAULT_ACTIONS: dict[str, dict[str, Any]] = {
    # ── B 服已确认 ─────────────────────────────────────────────────────
    "escape": {"vk": 27, "hold": 0.03,
               "desc": "返回 / 关闭当前界面（ESC）。B 服已确认：各任务 ctx.key(0x1B)"},
    "back": {"vk": 27, "hold": 0.03,
             "desc": "同 escape（返回）。B 服已确认"},
    "open_menu": {"vk": 27, "hold": 0.03,
                  "desc": "打开菜单（ESC）。B 服已确认：claim_rewards「ESC 开菜单」"},
    "home_hub": {"vk": 71, "hold": 0.03,
                 "desc": "家园中枢（G）。B 服已确认：home_base.py VK_G=0x47；HOME.md「按 G 打开家园中枢」"},
    "home_leave": {"vk": 72, "hold": 0.03,
                   "desc": "进入 / 离开家园（H，随后弹确认框）。B 服已确认：home_base.py VK_H=0x48；HOME.md「按 H 进入/离开家园」"},
    "activity": {"vk": 116, "hold": 0.03,
                 "desc": "活跃奖励页（F5）。B 服已确认：claim_rewards.py「活跃入口…快捷键 F5」"},
    "enter": {"vk": 13, "hold": 0.03,
              "desc": "回车（VK_RETURN=13）。键值已确认：hotkey.py enter=0x0D"},
    "dodge": {"vk": 16, "hold": 0.03,
              "desc": "闪避（左 Shift）。B 服已确认：combat.py key_dodge=0x10"},
    "attack": {"vk": 32, "hold": 0.03,
               "desc": "普通攻击（空格）。B 服已确认：combat.py key_normal_attack=0x20"},
    "skill_1": {"vk": 69, "hold": 0.03,
                "desc": "技能 1（E）。B 服已确认：combat.py key_skill_1=0x45"},
    "skill_2": {"vk": 81, "hold": 0.03,
                "desc": "技能 2（Q）。B 服已确认：combat.py key_skill_2=0x51"},
    "select_all": {"keys": [17, 65], "hold": 0.03,
                   "desc": "全选（Ctrl+A，组合键）。B 服已确认：order_board.py ctx.input.hotkey(VK_CTRL, VK_A)"},
    # ── 占位默认（未在 B 服逐项实测；改键改 configs/actions.yaml）─────
    "confirm": {"vk": 13, "hold": 0.03,
                "desc": "确认弹窗（占位默认回车；目前弹窗确认走点击确认按钮，Enter 是否确认未实测）"},
    "interact": {"vk": 70, "hold": 0.03,
                 "desc": "交互（占位默认 F，未实机确认）"},
    "sprint": {"vk": 16, "hold": 0.03,
               "desc": "疾跑（占位默认左 Shift；与 dodge 同键，未实机确认）"},
    "jump": {"vk": 32, "hold": 0.03,
             "desc": "跳跃（占位默认空格；导航执行层按空格跳，B 服未单独实测）"},
    "skill": {"vk": 69, "hold": 0.03,
              "desc": "技能（占位默认 = skill_1 的 E，按实际键位改）"},
    "ultimate": {"vk": 82, "hold": 0.03,
                 "desc": "终结技（占位默认 R，未实机确认）"},
    "switch_char_1": {"vk": 49, "hold": 0.03,
                      "desc": "切换角色 1（占位默认数字键 1，未实机确认）"},
    "switch_char_2": {"vk": 50, "hold": 0.03,
                      "desc": "切换角色 2（占位默认数字键 2，未实机确认）"},
    "switch_char_3": {"vk": 51, "hold": 0.03,
                      "desc": "切换角色 3（占位默认数字键 3，未实机确认）"},
    "switch_char_4": {"vk": 52, "hold": 0.03,
                      "desc": "切换角色 4（占位默认数字键 4，未实机确认）"},
    "open_map": {"vk": 77, "hold": 0.03,
                 "desc": "打开地图（占位默认 M，未实机确认）"},
    "open_bag": {"vk": 66, "hold": 0.03,
                 "desc": "打开背包（占位默认 B，未实机确认）"},
    "tab": {"vk": 9, "hold": 0.03,
            "desc": "Tab 键（占位：只定义键值，具体界面切换用途未确认）"},
}


class ActionError(ValueError):
    """动作配置 / 动作执行出错（未知动作、非法定义、后端不支持组合键等）。"""


# ════════════════════════════════════════════════════════════════════════
# 数据模型
# ════════════════════════════════════════════════════════════════════════
@dataclass(frozen=True)
class ActionSpec:
    """一个动作的定义：虚拟键序列 + 按住秒数 + 说明。"""

    keys: tuple[int, ...]
    hold: float = DEFAULT_HOLD
    desc: str = ""

    @property
    def vk(self) -> int:
        """主键：组合键是最后一个键（真正被按下的那个），单键就是它本身。"""
        return self.keys[-1]

    @property
    def is_combo(self) -> bool:
        return len(self.keys) > 1


@dataclass(frozen=True)
class _Target:
    """解析后的输入目标：真正的输入对象 + sleep + 可选 invalidate。"""

    inp: Any
    sleep: Callable[[float], Any]
    invalidate: Optional[Callable[[], Any]] = None


# ════════════════════════════════════════════════════════════════════════
# 校验小工具
# ════════════════════════════════════════════════════════════════════════
def _nonneg(value: Any, where: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ActionError(f"{where}: 应为非负数字（秒），实际 {value!r}（{type(value).__name__}）")
    v = float(value)
    if not math.isfinite(v) or v < 0:
        raise ActionError(f"{where}: 应为非负有限数，实际 {value!r}")
    return v


def _vk(value: Any, where: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ActionError(
            f"{where}: vk 应为整数虚拟键码（如 27=ESC），实际 {value!r}（{type(value).__name__}）")
    if not (1 <= value <= 255):
        raise ActionError(f"{where}: vk 应在 1..255 之间，实际 {value}")
    return int(value)


def _keys(value: Any, where: str) -> tuple[int, ...]:
    if isinstance(value, (str, bytes)) or not isinstance(value, (list, tuple)) or not value:
        raise ActionError(
            f"{where}: keys 应为非空 VK 列表（如 [17, 65] = Ctrl+A），实际 {value!r}")
    return tuple(_vk(v, f"{where}[{i}]") for i, v in enumerate(value))


def _parse_action_spec(raw: Any, *, base: Optional[ActionSpec], missing_hold: float,
                       where: str) -> tuple[ActionSpec, dict[str, Any]]:
    """解析一个动作定义。``base``：已有定义（per-action override 时沿用没写的字段）。

    Returns: (ActionSpec, 未知字段 extras)
    """
    if isinstance(raw, bool):
        raise ActionError(f"{where}: 动作定义不能是 bool")
    if isinstance(raw, int):
        return ActionSpec(keys=(_vk(raw, where),), hold=missing_hold,
                          desc=(base.desc if base else "")), {}
    if isinstance(raw, (list, tuple)):
        return ActionSpec(keys=_keys(raw, where), hold=missing_hold,
                          desc=(base.desc if base else "")), {}
    if isinstance(raw, Mapping):
        has_vk = "vk" in raw
        has_keys = "keys" in raw
        if has_vk and has_keys:
            raise ActionError(f"{where}: vk 和 keys 只能写一个（单键用 vk，组合键用 keys）")
        if has_vk:
            keys = (_vk(raw["vk"], f"{where}.vk"),)
        elif has_keys:
            keys = _keys(raw["keys"], f"{where}.keys")
        elif base is not None:
            keys = base.keys
        else:
            raise ActionError(f"{where}: 新动作必须写 vk（单键）或 keys（组合键）")
        hold = _nonneg(raw["hold"], f"{where}.hold") if "hold" in raw else missing_hold
        if "desc" in raw:
            desc_raw = raw["desc"]
            if not isinstance(desc_raw, str):
                raise ActionError(f"{where}.desc 应为字符串，实际 {desc_raw!r}")
            desc = desc_raw
        else:
            desc = base.desc if base is not None else ""
        extras = {k: copy.deepcopy(v) for k, v in raw.items() if k not in _ACTION_KEYS}
        return ActionSpec(keys=keys, hold=hold, desc=desc), extras
    raise ActionError(
        f"{where}: 动作定义应为映射 / 整数 VK / VK 列表，实际 {type(raw).__name__}")


def default_actions_path() -> str:
    """默认动作配置文件路径：``configs/actions.yaml``（跟随 ``config.CONFIG_DIR``）。"""
    return os.path.join(_config.CONFIG_DIR, "actions.yaml")


# ════════════════════════════════════════════════════════════════════════
# 输入目标解析 / 发送
# ════════════════════════════════════════════════════════════════════════
def _resolve_input(obj: Any) -> _Target:
    """``TaskContext`` / ``InputController`` / ``InputBackend`` → 可以发键的对象。

    - 有 ``key_press`` 的直接当输入对象（InputController / InputBackend / 测试替身）；
    - 否则看 ``.input``（TaskContext）：用它发键，sleep 用 ``ctx.sleep``（暂停/取消可感知），
      发完调 ``ctx.invalidate()`` 让帧缓存失效。
    """
    if obj is None:
        raise ActionError("没有输入目标：请传 TaskContext / InputController，或先 Actions(target=ctx)")
    if callable(getattr(obj, "key_press", None)):
        return _Target(obj, time.sleep, None)
    inp = getattr(obj, "input", None)
    if inp is not None and callable(getattr(inp, "key_press", None)):
        sleep_fn = getattr(obj, "sleep", None)
        if not callable(sleep_fn):
            sleep_fn = time.sleep
        inv = getattr(obj, "invalidate", None)
        return _Target(inp, sleep_fn, inv if callable(inv) else None)
    raise ActionError(
        f"输入目标不支持按键：{type(obj).__name__}（需要带 key_press 的 InputController/"
        "InputBackend，或带 .input 的 TaskContext）")


def _key_methods(inp: Any) -> tuple[Optional[Callable], Optional[Callable]]:
    """取 ``key_down`` / ``key_up``。InputController 还没 start 时先 start 再取。"""
    down = getattr(inp, "key_down", None)
    up = getattr(inp, "key_up", None)
    if (down is None or up is None) and callable(getattr(inp, "start", None)):
        try:
            inp.start()
        except Exception as e:  # noqa: BLE001 - 后面会报清楚的错
            log.debug("输入对象 start 失败: %s", e)
        down = getattr(inp, "key_down", None)
        up = getattr(inp, "key_up", None)
    return (down if callable(down) else None, up if callable(up) else None)


# ════════════════════════════════════════════════════════════════════════
# Actions
# ════════════════════════════════════════════════════════════════════════
class Actions:
    """动作键位表 + 发送器。

    用法::

        actions = Actions.load()                      # configs/actions.yaml（缺文件写默认）
        actions.press(ctx, "open_menu")               # 单键
        actions.press(ctx, "select_all")              # 组合键 Ctrl+A
        actions.hold(ctx, "jump", 0.4)                # 按住 0.4 秒
        actions.sequence(ctx, ["escape", "home_hub"]) # 依次执行
        actions.override("home_hub", {"vk": 75})      # 运行期覆盖

    也可把输入目标绑定在对象上：``a = Actions(target=ctx); a.press("escape")``。
    """

    def __init__(self, target: Any = None, *, path: Optional[str] = None):
        self._target = target
        self._path = os.path.abspath(path) if path else None
        self.schema_version = ACTION_SCHEMA_VERSION
        self.defaults: dict[str, float] = {
            "hold": DEFAULT_HOLD,
            "combo_gap": DEFAULT_COMBO_GAP,
            "sequence_gap": DEFAULT_SEQUENCE_GAP,
        }
        self._defaults_extras: dict[str, Any] = {}
        self._top_extras: dict[str, Any] = {}
        self._action_extras: dict[str, dict[str, Any]] = {}
        self.specs: dict[str, ActionSpec] = {}
        for name, raw in DEFAULT_ACTIONS.items():
            spec, extras = _parse_action_spec(
                raw, base=None, missing_hold=DEFAULT_HOLD, where=f"DEFAULT_ACTIONS.{name}")
            self.specs[name] = spec
            if extras:
                self._action_extras[name] = extras

    # ── 读写 ────────────────────────────────────────────────────────────
    @classmethod
    def load(cls, path: Optional[str] = None, *, create_missing: bool = True,
             target: Any = None) -> "Actions":
        """读 ``configs/actions.yaml``（或指定 path）。

        - 文件不存在 → 用内置默认表，并在该路径原子写出默认文件（``create_missing=True``）；
        - 文件里的动作条目是 per-action override：只写要改的字段，其余沿用默认；
        - 未知字段原样保留；坏 YAML / 非法定义抛 ``ActionError``。
        """
        target_path = os.path.abspath(path or default_actions_path())
        if not os.path.exists(target_path):
            inst = cls(target=target, path=target_path)
            if create_missing:
                inst.save(target_path)
            return inst
        if yaml is None:
            raise ActionError("动作配置需要 pyyaml：pip install pyyaml")
        try:
            with open(target_path, "r", encoding="utf-8") as f:
                raw = yaml.safe_load(f)
        except Exception as e:  # noqa: BLE001
            raise ActionError(f"读取动作配置失败 {target_path}: {e}") from e
        if raw is None:
            raw = {}
        return cls.from_dict(raw, path=target_path, target=target)

    @classmethod
    def from_dict(cls, raw: Any, *, path: Optional[str] = None,
                  target: Any = None) -> "Actions":
        """从字典构造（内置默认表 + ``raw`` 里的覆盖 / 新动作）。"""
        if not isinstance(raw, Mapping):
            raise ActionError(f"动作配置顶层应为映射，实际 {type(raw).__name__}")
        inst = cls(target=target, path=path)

        raw_ver = raw.get("schema_version", None)
        if raw_ver is None:
            version = ACTION_SCHEMA_VERSION
        elif isinstance(raw_ver, bool) or not isinstance(raw_ver, int) or raw_ver < 1:
            raise ActionError(f"schema_version 非法: {raw_ver!r}（应为正整数；缺失按 1 处理）")
        else:
            version = int(raw_ver)
        if version > ACTION_SCHEMA_VERSION:
            log.warning(
                "动作配置 schema_version=%d 比当前程序支持的 %d 新；"
                "已按已知字段读取，未知字段原样保留",
                version, ACTION_SCHEMA_VERSION)
            inst.schema_version = version

        defaults_raw = raw.get("defaults", None)
        if defaults_raw is not None:
            if not isinstance(defaults_raw, Mapping):
                raise ActionError(f"defaults 应为映射，实际 {type(defaults_raw).__name__}")
            new_defaults = dict(inst.defaults)
            extras: dict[str, Any] = {}
            for key, value in defaults_raw.items():
                if key in _DEFAULTS_KEYS:
                    new_defaults[key] = _nonneg(value, f"defaults.{key}")
                else:
                    extras[key] = copy.deepcopy(value)
            inst.defaults = new_defaults
            inst._defaults_extras = extras

        raw_actions = raw.get("actions", None)
        if raw_actions is not None:
            if not isinstance(raw_actions, Mapping):
                raise ActionError(f"actions 应为映射（动作名 → 定义），实际 {type(raw_actions).__name__}")
            for name, spec_raw in raw_actions.items():
                if not isinstance(name, str) or not name.strip():
                    raise ActionError(f"actions: 动作名必须是非空字符串: {name!r}")
                base = inst.specs.get(name)
                spec, extras = _parse_action_spec(
                    spec_raw, base=base, missing_hold=inst.defaults["hold"],
                    where=f"actions.{name}")
                inst.specs[name] = spec
                if extras:
                    inst._action_extras[name] = extras

        inst._top_extras = {
            k: copy.deepcopy(v) for k, v in raw.items() if k not in _TOP_KEYS
        }
        return inst

    def to_dict(self) -> dict[str, Any]:
        """转成 YAML 可写回的字典（含默认表 + 覆盖后的动作 + 未知字段）。"""
        defaults: dict[str, Any] = {k: self.defaults[k] for k in _DEFAULTS_KEYS}
        for key, value in self._defaults_extras.items():
            if key not in defaults:
                defaults[key] = copy.deepcopy(value)
        actions: dict[str, Any] = {}
        for name, spec in self.specs.items():
            data: dict[str, Any] = {}
            if spec.is_combo:
                data["keys"] = list(spec.keys)
            else:
                data["vk"] = spec.keys[0]
            data["hold"] = spec.hold
            if spec.desc:
                data["desc"] = spec.desc
            for key, value in (self._action_extras.get(name) or {}).items():
                if key not in data:
                    data[key] = copy.deepcopy(value)
            actions[name] = data
        out: dict[str, Any] = {
            "schema_version": int(self.schema_version),
            "defaults": defaults,
            "actions": actions,
        }
        for key, value in self._top_extras.items():
            if key not in out:
                out[key] = copy.deepcopy(value)
        return out

    def save(self, path: Optional[str] = None, *, header: Optional[str] = None) -> str:
        """原子写回（``config.atomic_write_yaml``；默认带说明注释头）。返回实际路径。"""
        target = os.path.abspath(path or self._path or default_actions_path())
        _config.atomic_write_yaml(
            target, self.to_dict(),
            header=_DEFAULT_HEADER if header is None else header)
        self._path = target
        return target

    # ── 查询 / 覆盖 ─────────────────────────────────────────────────────
    def names(self) -> list[str]:
        """全部动作名（内置在前，文件/override 新增的在后）。"""
        return list(self.specs)

    def __contains__(self, action: object) -> bool:
        return isinstance(action, str) and action in self.specs

    def get_spec(self, action: str) -> ActionSpec:
        """取动作定义；未知动作抛 ``ActionError``（错误信息带可用动作名）。"""
        if not isinstance(action, str) or action not in self.specs:
            available = ", ".join(sorted(self.specs))
            raise ActionError(
                f"未知动作 {action!r}；可用动作：{available}"
                "（可在 configs/actions.yaml 里新增，或用 Actions.override() 覆盖）")
        return self.specs[action]

    def override(self, name: str, spec: Any) -> ActionSpec:
        """运行期覆盖 / 新增一个动作（写法同 YAML：``{"vk": 75}`` / ``{"keys": [17, 65]}``
        / ``{"hold": 0.1}`` / 整数 vk / VK 列表）。

        覆盖已有动作时只写要改的字段即可，其余沿用当前定义；新动作必须写 vk 或 keys。
        返回新的 ``ActionSpec``。
        """
        if not isinstance(name, str) or not name.strip():
            raise ActionError(f"动作名必须是非空字符串: {name!r}")
        base = self.specs.get(name)
        new_spec, extras = _parse_action_spec(
            spec, base=base,
            missing_hold=(base.hold if base is not None else self.defaults["hold"]),
            where=f"override({name})")
        self.specs[name] = new_spec
        if extras:
            self._action_extras.setdefault(name, {}).update(extras)
        return new_spec

    # ── 发送 ────────────────────────────────────────────────────────────
    def press(self, *args: Any, hold: Optional[float] = None) -> None:
        """按一下动作（组合键：按顺序按下、倒序抬起）。

        用法：``press(ctx_or_controller, action)``，或绑定目标后 ``press(action)``。
        ``hold`` 可临时覆盖该动作的按住秒数。
        """
        target_obj, action = self._split_target_action(args, "press(ctx_or_controller, action)")
        spec = self.get_spec(action)
        h = spec.hold if hold is None else _nonneg(hold, "hold")
        tgt = _resolve_input(target_obj)
        if spec.is_combo:
            self._chord(tgt, spec.keys, h)
        else:
            tgt.inp.key_press(spec.keys[0], hold=h)
        try:
            if spec.is_combo:
                log.info("动作 %s → 组合键 %s (%.2fs)", action,
                         "+".join("0x%02X" % k for k in spec.keys), h)
            else:
                log.info("动作 %s → vk 0x%02X (%d)", action, spec.keys[0], spec.keys[0])
        except Exception:  # noqa: BLE001
            pass
        if tgt.invalidate is not None:
            tgt.invalidate()

    def hold(self, *args: Any, seconds: Optional[float] = None) -> None:
        """按住动作 ``seconds`` 秒再松开。

        用法：``hold(ctx_or_controller, action, seconds)``，或绑定目标后
        ``hold(action, seconds)`` / ``hold(action, seconds=...)``。
        组合键 = 所有键一起按住 ``seconds`` 秒后倒序松开。
        """
        args_list = list(args)
        if (seconds is None and args_list
                and isinstance(args_list[-1], (int, float))
                and not isinstance(args_list[-1], bool)):
            seconds = args_list.pop()
        if len(args_list) == 2:
            target_obj, action = args_list[0], args_list[1]
        elif len(args_list) == 1:
            if self._target is None:
                raise ActionError(
                    "没有绑定输入目标：用 hold(ctx_or_controller, action, seconds)，"
                    "或 Actions(target=ctx).hold(action, seconds)")
            target_obj, action = self._target, args_list[0]
        else:
            raise TypeError(
                "hold 用法：hold(ctx_or_controller, action, seconds)，"
                "或绑定目标后 hold(action, seconds)")
        if seconds is None:
            raise TypeError("hold 需要 seconds（按住秒数）")
        secs = _nonneg(seconds, "seconds")
        spec = self.get_spec(action)
        tgt = _resolve_input(target_obj)
        if spec.is_combo:
            self._chord(tgt, spec.keys, secs)
        else:
            self._hold_one(tgt, spec.keys[0], secs)
        if tgt.invalidate is not None:
            tgt.invalidate()

    def sequence(self, *args: Any, gap: Optional[float] = None) -> list[str]:
        """按顺序执行一串动作。

        用法：``sequence(ctx_or_controller, [动作名 或 (动作名, 秒), ...])``，
        或绑定目标后 ``sequence([...])``。元素：
        - ``"home_hub"``：按一下该动作；
        - ``("jump", 0.4)``：按住该动作 0.4 秒。
        ``gap`` 是动作之间的间隔（默认 ``defaults.sequence_gap``）。
        返回实际执行的动作名列表。
        """
        if len(args) == 2:
            target_obj, items = args[0], args[1]
        elif len(args) == 1:
            if self._target is None:
                raise ActionError(
                    "没有绑定输入目标：用 sequence(ctx_or_controller, [动作...])，"
                    "或 Actions(target=ctx).sequence([动作...])")
            target_obj, items = self._target, args[0]
        else:
            raise TypeError(
                "sequence 用法：sequence(ctx_or_controller, [动作名 或 (动作名, 秒), ...])")
        if isinstance(items, (str, bytes)) or not isinstance(items, (list, tuple)):
            raise ActionError(f"sequence 需要动作列表，实际 {type(items).__name__}")
        g = self.defaults["sequence_gap"] if gap is None else _nonneg(gap, "gap")
        tgt = _resolve_input(target_obj)
        performed: list[str] = []
        entries = list(items)
        for i, item in enumerate(entries):
            if isinstance(item, str):
                spec = self.get_spec(item)
                if spec.is_combo:
                    self._chord(tgt, spec.keys, spec.hold)
                else:
                    tgt.inp.key_press(spec.keys[0], hold=spec.hold)
                performed.append(item)
            elif (isinstance(item, (tuple, list)) and len(item) == 2
                  and isinstance(item[0], str)):
                spec = self.get_spec(item[0])
                secs = _nonneg(item[1], f"sequence[{i}] 秒数")
                if spec.is_combo:
                    self._chord(tgt, spec.keys, secs)
                else:
                    self._hold_one(tgt, spec.keys[0], secs)
                performed.append(item[0])
            else:
                raise ActionError(
                    f"sequence 第 {i} 项不认识: {item!r}（应是动作名，或 (动作名, 秒)）")
            if tgt.invalidate is not None:
                tgt.invalidate()
            if i < len(entries) - 1 and g > 0:
                tgt.sleep(g)
        return performed

    # ── 内部 ────────────────────────────────────────────────────────────
    def _split_target_action(self, args: tuple, usage: str) -> tuple[Any, Any]:
        if len(args) == 2:
            return args[0], args[1]
        if len(args) == 1:
            if self._target is None:
                raise ActionError(
                    f"没有绑定输入目标：用 {usage}，或 Actions(target=ctx).press(action)")
            return self._target, args[0]
        raise TypeError(f"{usage}（或绑定目标后 press(action)）")

    def _chord(self, tgt: _Target, keys: Sequence[int], hold: float) -> None:
        """组合键：依次 key_down（中间隔 combo_gap），按住 hold，倒序 key_up。"""
        down, up = _key_methods(tgt.inp)
        if down is None or up is None:
            raise ActionError(
                f"组合键 {list(keys)} 需要 key_down / key_up，当前输入目标不支持"
                "（比如手柄后端只支持单键）")
        gap = self.defaults["combo_gap"]
        pressed: list[int] = []
        try:
            for i, vk in enumerate(keys):
                try:
                    down(vk)
                except Exception as e:  # noqa: BLE001
                    raise ActionError(
                        f"组合键按下 0x{vk:02X} 失败（当前输入后端可能不支持组合键/独立按下）: {e}") from e
                pressed.append(vk)
                if i < len(keys) - 1 and gap > 0:
                    tgt.sleep(gap)
            if hold > 0:
                tgt.sleep(hold)
        finally:
            for vk in reversed(pressed):
                try:
                    up(vk)
                except Exception as e:  # noqa: BLE001 - 抬键尽力而为
                    log.warning("组合键抬起 0x%02X 失败: %s", vk, e)

    def _hold_one(self, tgt: _Target, vk: int, seconds: float) -> None:
        """单键按住：优先 key_down → sleep → key_up；不支持独立按下就退回 key_press(hold=)。"""
        down, up = _key_methods(tgt.inp)
        if down is not None and up is not None:
            try:
                down(vk)
            except Exception:  # noqa: BLE001 - 该后端不支持独立按下（如手柄）
                down = up = None
            else:
                try:
                    if seconds > 0:
                        tgt.sleep(seconds)
                finally:
                    try:
                        up(vk)
                    except Exception as e:  # noqa: BLE001
                        log.warning("按键抬起 0x%02X 失败: %s", vk, e)
                return
        tgt.inp.key_press(vk, hold=seconds)
