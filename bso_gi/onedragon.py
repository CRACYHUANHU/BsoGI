"""一条龙配置 v2（核心层）：多套命名配置 + 每任务参数覆写 + 完成动作 / 失败策略。

文件位置：``configs/onedragon.yaml``（读写走 ``bso_gi.config.atomic_write_yaml``）。

v2 结构
-------
::

    schema_version: 2
    current: 默认配置                      # 当前使用的配置名
    configs:
      默认配置:
        order: [open_game, self_check, home_base]   # 任务执行顺序
        enabled: {open_game: true, self_check: true, home_base: true}
        params:                                     # 一条龙级参数覆写（可只写要覆盖的键）
          home_base: {feed_enabled: false}
        after_action: ""                            # 跑完后动作：""(留空) / stop / wait
        on_failure: continue                        # 失败策略：continue / stop

每套配置的字段（缺字段用默认）：

- ``order``：任务名列表，顺序即执行顺序（允许同名重复 = 同一任务跑两次）。
  缺省时：有 ``enabled`` 就取它的键，否则取 ``default_order``（没给就空）。
- ``enabled``：``{任务名: bool}``。只有 true 的任务才会进 ``resolve_plan()``。
  order 里有、enabled 里缺条目的任务：默认取 ``configs/tasks/<任务>.yaml``
  的 ``enabled``（布尔）；任务 yaml 没写 / 不存在 → 默认 true。**读入时会补齐**
  这些缺的条目（同时保留 enabled 里 task 之外的键）。也兼容 v1 的列表写法
  ``enabled: [任务名, ...]``：名单里的 true，order 里没列出的 false。
- ``params``：``{任务名: {...}}``。**参数优先顺序由核心决定**：
  ``configs/tasks/<任务>.yaml`` 的参数是基础，一条龙的 ``params[任务]``
  深合并覆盖它（嵌套 dict 逐键合并；列表 / 标量整体替换）。能进 plan 的任务，
  合并结果里的 ``enabled`` 先统一置 true（是否执行由一条龙的 enabled 说了算；
  任务 yaml 的 enabled 只是默认值），随后 ``params[任务]`` 里显式写的键仍可覆盖。
- ``after_action``：整条流水线跑完后的动作。``""``（留空 = 未指定，默认）/
  ``"stop"`` / ``"wait"``。核心层只存 + 校验，具体含义由执行器解释。
- ``on_failure``：某任务失败后的策略。``"continue"``（默认，和当前
  ``TaskCoordinator.run_pipeline`` 的「失败继续」一致）/ ``"stop"``（失败即停）。

v1 兼容（自动迁移）
-------------------
老格式（没有 ``schema_version`` 或 ``schema_version: 1``）::

    current: 默认配置
    configs:
      默认配置:
        order: [open_game, self_check, home_base]
        enabled: {open_game: true, self_check: true, home_base: true}

``load()`` / ``from_dict()`` / ``migrate_onedragon()`` 自动迁成 v2：补
``schema_version: 2``、``params: {}``、``after_action: ""``、``on_failure: continue``，
``order`` / ``enabled`` / ``current`` 原样保留；也兼容顶层直接写 ``order`` /
``enabled`` 的简式（包成一套「默认配置」）。
**未知字段原样保留**：顶层未知字段（如 ``note``、``start_task``）和每套配置里的
未知字段都会带到 ``to_dict()`` / 保存结果里。``schema_version`` 比程序新（> 2）
只警告，按已知字段读、版本号不降级。

错误
----
非法结构 / 类型 / 取值统一抛 ``OneDragonError``（``ValueError`` 子类），不静默吞；
文件不存在 → 返回默认配置（一套空的「默认配置」，可用 ``default_order`` 给默认顺序）。
至少要有一套配置；``current`` 指向不存在的配置时告警并回退到第一套。

用法::

    from bso_gi.onedragon import OneDragonConfig

    cfg = OneDragonConfig.load()                  # configs/onedragon.yaml
    cfg.current(), cfg.config_names()
    for task, params in cfg.resolve_plan():       # 已按 order/enabled 过滤、参数已合并
        ...
    cfg.set_current("晚间")
    cfg.add_config("新配置")                      # 默认复制当前配置
    cfg.rename("新配置", "周末")
    cfg.delete("周末")
    cfg.save()
"""
from __future__ import annotations

import copy
import logging
import os
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Optional, Sequence

try:
    import yaml
except ImportError:  # pragma: no cover
    yaml = None

from . import config as _config
from .config import deep_merge

log = logging.getLogger(__name__)

ONEDRAGON_SCHEMA_VERSION = 2
DEFAULT_CONFIG_NAME = "默认配置"

#: 完成后动作：留空（未指定）/ 停止 / 等待（实际动作由执行器解释）
AFTER_ACTIONS: tuple[str, ...] = ("", "stop", "wait")
#: 失败策略
ON_FAILURE_CHOICES: tuple[str, ...] = ("continue", "stop")
DEFAULT_AFTER_ACTION = ""
DEFAULT_ON_FAILURE = "continue"

_TOP_KEYS = frozenset({"schema_version", "current", "configs"})
_ENTRY_KEYS = frozenset({"order", "enabled", "params", "after_action", "on_failure"})

#: ``task -> 任务配置 dict``；默认 ``config.load_task_config``
TaskLoader = Callable[[str], Mapping[str, Any]]

_SAVE_HEADER = (
    "# 一条龙配置 v2（GUI / CLI 维护，也可以手改）\n"
    "# schema_version: 2\n"
    "# current: 当前使用的配置名\n"
    "# configs.<配置名>.order: 任务执行顺序（任务名，来自 bso_gi.tasks.registry）\n"
    "# configs.<配置名>.enabled: {任务名: bool} 这套配置里每个任务是否启用\n"
    "# configs.<配置名>.params: {任务名: {...}} 一条龙级参数覆写（覆盖 configs/tasks/<任务>.yaml）\n"
    "# configs.<配置名>.after_action: 跑完后的动作：\"\"(留空) / stop / wait\n"
    "# configs.<配置名>.on_failure: 任务失败策略：continue(默认) / stop\n"
)


class OneDragonError(ValueError):
    """一条龙配置不合法（迁移 / 校验失败）。"""


# ════════════════════════════════════════════════════════════════════════
# 小工具
# ════════════════════════════════════════════════════════════════════════
def _require_config_name(name: Any, *, where: str = "配置名") -> str:
    """配置名必须是非空字符串（不 strip，保持原样）。"""
    if not isinstance(name, str) or not name.strip():
        raise OneDragonError(f"{where}必须是非空字符串: {name!r}")
    return name


def _clean_config_name(name: Any) -> str:
    """API 用：配置名 strip 后必须非空。"""
    if not isinstance(name, str) or not name.strip():
        raise OneDragonError(f"配置名不能为空: {name!r}")
    return name.strip()


def _require_task_name(value: Any, where: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise OneDragonError(f"{where}: 任务名必须是非空字符串，实际 {value!r}")
    return value


def _normalize_default_order(default_order: Optional[Sequence[str]]) -> list[str]:
    if default_order is None:
        return []
    if isinstance(default_order, (str, bytes)) or not isinstance(default_order, (list, tuple)):
        raise OneDragonError(
            f"default_order 应为任务名列表，实际 {type(default_order).__name__}")
    return [_require_task_name(t, "default_order") for t in default_order]


def _parse_choice(value: Any, choices: tuple[str, ...], default: str,
                  where: str, hint: str) -> str:
    """枚举字段：None → 默认；字符串 strip+lower 后必须在 choices 里；其它报错。"""
    if value is None:
        return default
    if not isinstance(value, str):
        raise OneDragonError(
            f"{where}: 应为字符串（{hint}），实际 {value!r}（{type(value).__name__}）")
    normalized = value.strip().lower()
    if normalized not in choices:
        raise OneDragonError(f"{where}: 非法取值 {value!r}（可选：{hint}）")
    return normalized


def default_enabled_for_task(task: str, task_loader: Optional[TaskLoader] = None) -> bool:
    """任务在 ``enabled`` 里没有条目时的默认启用状态。

    取 ``configs/tasks/<task>.yaml`` 的 ``enabled``（布尔）；文件没这一项 /
    读不到 → 默认 True。
    """
    loader = task_loader or _config.load_task_config
    try:
        data = loader(task)
    except Exception as e:  # noqa: BLE001 - 默认值不值得把加载炸掉
        log.debug("读取任务 %s 的默认启用状态失败（按 True）: %s", task, e)
        return True
    if isinstance(data, Mapping):
        value = data.get("enabled")
        if isinstance(value, bool):
            return value
    return True


# ════════════════════════════════════════════════════════════════════════
# 迁移 / 规范化（v1 → v2）
# ════════════════════════════════════════════════════════════════════════
def _default_entry_dict(order: Sequence[str],
                        task_loader: Optional[TaskLoader]) -> dict[str, Any]:
    tasks = list(order)
    return {
        "order": tasks,
        "enabled": {t: default_enabled_for_task(t, task_loader) for t in tasks},
        "params": {},
        "after_action": DEFAULT_AFTER_ACTION,
        "on_failure": DEFAULT_ON_FAILURE,
    }


def _migrate_entry(name: str, spec: Any, *, default_order: list[str],
                   task_loader: Optional[TaskLoader]) -> dict[str, Any]:
    """解析一套配置（v1 / v2 都接受），返回规范化的 v2 字典。"""
    if not isinstance(spec, Mapping):
        raise OneDragonError(
            f"configs.{name} 应为映射，实际 {type(spec).__name__}")
    where = f"configs.{name}"

    # ── enabled：映射（v1/v2）或任务名列表（v1 的另一种写法）────────────
    enabled_raw = spec.get("enabled", None)
    enabled_list: Optional[list[str]] = None
    enabled_map: dict[str, bool] = {}
    if enabled_raw is None:
        pass
    elif isinstance(enabled_raw, Mapping):
        for key, value in enabled_raw.items():
            if not isinstance(key, str) or not key.strip():
                raise OneDragonError(f"{where}.enabled: 任务名必须是非空字符串: {key!r}")
            if not isinstance(value, bool):
                raise OneDragonError(
                    f"{where}.enabled.{key}: 应为 bool（true/false），"
                    f"实际 {value!r}（{type(value).__name__}）")
            enabled_map[key] = value
    elif isinstance(enabled_raw, (list, tuple)):
        enabled_list = [_require_task_name(t, f"{where}.enabled") for t in enabled_raw]
    else:
        raise OneDragonError(
            f"{where}.enabled 应为 {{任务名: bool}} 映射或任务名列表，"
            f"实际 {type(enabled_raw).__name__}")

    # ── order ──────────────────────────────────────────────────────────
    order_raw = spec.get("order", None)
    if order_raw is None:
        if enabled_list is not None:
            order = list(dict.fromkeys(enabled_list))
        elif enabled_map:
            order = list(enabled_map.keys())
        else:
            order = list(default_order)
    elif isinstance(order_raw, (list, tuple)):
        order = [_require_task_name(t, f"{where}.order") for t in order_raw]
    else:
        raise OneDragonError(
            f"{where}.order 应为任务名列表，实际 {type(order_raw).__name__}")

    if enabled_list is not None:
        listed = set(enabled_list)
        enabled: dict[str, bool] = {task: (task in listed) for task in order}
        for task in enabled_list:
            enabled.setdefault(task, True)
    else:
        enabled = dict(enabled_map)
    # order 里有、enabled 里缺的任务：按任务默认补（读入即规范化）
    for task in order:
        if task not in enabled:
            enabled[task] = default_enabled_for_task(task, task_loader)

    # ── params ─────────────────────────────────────────────────────────
    params_raw = spec.get("params", None)
    if params_raw is None:
        params: dict[str, dict[str, Any]] = {}
    elif isinstance(params_raw, Mapping):
        params = {}
        for task, value in params_raw.items():
            if not isinstance(task, str) or not task.strip():
                raise OneDragonError(f"{where}.params: 任务名必须是非空字符串: {task!r}")
            if not isinstance(value, Mapping):
                raise OneDragonError(
                    f"{where}.params.{task} 应为参数映射 {{...}}，"
                    f"实际 {type(value).__name__}")
            params[task] = copy.deepcopy(dict(value))
    else:
        raise OneDragonError(
            f"{where}.params 应为 {{任务名: {{...}}}} 映射，实际 {type(params_raw).__name__}")

    # ── after_action / on_failure ──────────────────────────────────────
    after_action = _parse_choice(
        spec.get("after_action", None), AFTER_ACTIONS, DEFAULT_AFTER_ACTION,
        f"{where}.after_action", "\"\"(留空) / stop / wait")
    on_failure = _parse_choice(
        spec.get("on_failure", None), ON_FAILURE_CHOICES, DEFAULT_ON_FAILURE,
        f"{where}.on_failure", "continue / stop")

    entry: dict[str, Any] = {
        "order": order,
        "enabled": enabled,
        "params": params,
        "after_action": after_action,
        "on_failure": on_failure,
    }
    for key, value in spec.items():  # 未知字段原样保留
        if key not in _ENTRY_KEYS:
            entry[key] = copy.deepcopy(value)
    return entry


def migrate_onedragon(
    raw: Any,
    *,
    default_order: Optional[Sequence[str]] = None,
    default_name: str = DEFAULT_CONFIG_NAME,
    task_loader: Optional[TaskLoader] = None,
) -> dict[str, Any]:
    """把 v1 / 旧简式 / v2 的一条龙数据规范成 v2 字典（纯转换，不读写文件）。

    - v1（没有 ``schema_version`` 或 =1）自动升成 v2；``order`` / ``enabled`` /
      ``current`` 不丢，缺的字段补默认；未知字段原样保留。
    - 非法结构 / 类型 / 取值抛 ``OneDragonError``。
    - ``task_loader``：给 enabled 缺条目的任务算默认启用状态用（默认读
      ``configs/tasks/<任务>.yaml``）。
    """
    if not isinstance(raw, Mapping):
        raise OneDragonError(f"一条龙配置顶层应为映射，实际 {type(raw).__name__}")
    default_name = _require_config_name(default_name, where="default_name")
    default_order_list = _normalize_default_order(default_order)

    # ── 版本 ───────────────────────────────────────────────────────────
    raw_ver = raw.get("schema_version", None)
    if raw_ver is None:
        version = 1
    elif isinstance(raw_ver, bool) or not isinstance(raw_ver, int) or raw_ver < 1:
        raise OneDragonError(f"schema_version 非法: {raw_ver!r}（应为正整数；v1 可省略）")
    else:
        version = int(raw_ver)
    out_version = version if version > ONEDRAGON_SCHEMA_VERSION else ONEDRAGON_SCHEMA_VERSION
    if version > ONEDRAGON_SCHEMA_VERSION:
        log.warning(
            "一条龙配置 schema_version=%d 比当前程序支持的 %d 新；"
            "已按已知字段读取，未知字段原样保留",
            version, ONEDRAGON_SCHEMA_VERSION)

    # ── configs（兼容顶层简式 order / enabled）──────────────────────────
    consumed_top: set[str] = set(_TOP_KEYS)
    configs_raw = raw.get("configs", None)
    if configs_raw is None and any(
            k in raw for k in ("order", "enabled", "params", "after_action", "on_failure")):
        configs_raw = {
            default_name: {
                k: raw[k]
                for k in ("order", "enabled", "params", "after_action", "on_failure")
                if k in raw
            }
        }
        consumed_top |= {"order", "enabled", "params", "after_action", "on_failure"}
    if configs_raw is None:
        configs_raw = {}
    if not isinstance(configs_raw, Mapping):
        raise OneDragonError(
            f"configs 应为映射（配置名 → 配置），实际 {type(configs_raw).__name__}")

    configs: dict[str, dict[str, Any]] = {}
    for name, spec in configs_raw.items():
        name = _require_config_name(name, where="configs 的配置名")
        configs[name] = _migrate_entry(
            name, spec, default_order=default_order_list, task_loader=task_loader)
    if not configs:
        configs = {default_name: _default_entry_dict(default_order_list, task_loader)}

    # ── current ────────────────────────────────────────────────────────
    current_raw = raw.get("current", None)
    first_name = next(iter(configs))
    if current_raw is None or current_raw == "":
        current = first_name
    elif not isinstance(current_raw, str):
        raise OneDragonError(
            f"current 应为配置名字符串，实际 {type(current_raw).__name__}")
    elif current_raw in configs:
        current = current_raw
    else:
        log.warning("一条龙配置 current=%r 不在 configs 里，改用第一套配置 %r",
                    current_raw, first_name)
        current = first_name

    out: dict[str, Any] = {
        "schema_version": out_version,
        "current": current,
        "configs": configs,
    }
    for key, value in raw.items():  # 顶层未知字段原样保留
        if key not in consumed_top and key not in out:
            out[key] = copy.deepcopy(value)
    return out


# ════════════════════════════════════════════════════════════════════════
# 数据模型
# ════════════════════════════════════════════════════════════════════════
@dataclass
class OneDragonEntry:
    """一套命名的一条龙配置（v2）。"""

    order: list[str] = field(default_factory=list)
    enabled: dict[str, bool] = field(default_factory=dict)
    params: dict[str, dict[str, Any]] = field(default_factory=dict)
    after_action: str = DEFAULT_AFTER_ACTION
    on_failure: str = DEFAULT_ON_FAILURE

    def __post_init__(self) -> None:
        # 非 dataclass 字段：未知字段（原样保留、写回）
        self._extras: dict[str, Any] = {}

    # ── 查询 ────────────────────────────────────────────────────────────
    def is_enabled(self, task: str, *, task_loader: Optional[TaskLoader] = None) -> bool:
        """任务是否启用。

        ``enabled`` 里有 bool 就照它；没有 → 按任务默认（任务 yaml 的 enabled，
        没有则 True）。这样直接改 order 但忘了补 enabled 也不会漏跑。
        """
        enabled = self.enabled if isinstance(self.enabled, Mapping) else {}
        if task in enabled and isinstance(enabled[task], bool):
            return enabled[task]
        return default_enabled_for_task(task, task_loader)

    def params_for(self, task: str) -> dict[str, Any]:
        """该任务的一条龙级参数覆写（没有返回空 dict 的副本）。"""
        value = self.params.get(task) if isinstance(self.params, Mapping) else None
        return copy.deepcopy(dict(value)) if isinstance(value, Mapping) else {}

    # ── 校验 / 序列化 ───────────────────────────────────────────────────
    def validate(self) -> list[str]:
        """检查字段类型 / 枚举。返回问题列表（空 = 合法）。"""
        problems: list[str] = []
        if (not isinstance(self.order, list)
                or any(not isinstance(t, str) or not t.strip() for t in self.order)):
            problems.append(f"order: 应为非空任务名字符串列表，实际 {self.order!r}")
        if not isinstance(self.enabled, Mapping):
            problems.append(
                f"enabled: 应为 {{任务名: bool}} 映射，实际 {type(self.enabled).__name__}")
        else:
            for key, value in self.enabled.items():
                if not isinstance(key, str) or not key.strip():
                    problems.append(f"enabled: 任务名必须是非空字符串: {key!r}")
                elif not isinstance(value, bool):
                    problems.append(f"enabled.{key}: 应为 bool，实际 {value!r}")
        if not isinstance(self.params, Mapping):
            problems.append(
                f"params: 应为 {{任务名: {{...}}}} 映射，实际 {type(self.params).__name__}")
        else:
            for key, value in self.params.items():
                if not isinstance(key, str) or not key.strip():
                    problems.append(f"params: 任务名必须是非空字符串: {key!r}")
                elif not isinstance(value, Mapping):
                    problems.append(
                        f"params.{key}: 应为参数映射，实际 {type(value).__name__}")
        if self.after_action not in AFTER_ACTIONS:
            problems.append(
                f"after_action: 应为 {' / '.join(repr(x) for x in AFTER_ACTIONS)} 之一，"
                f"实际 {self.after_action!r}")
        if self.on_failure not in ON_FAILURE_CHOICES:
            problems.append(
                f"on_failure: 应为 {ON_FAILURE_CHOICES} 之一，实际 {self.on_failure!r}")
        return problems

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "order": list(self.order),
            "enabled": dict(self.enabled),
            "params": copy.deepcopy(dict(self.params)),
            "after_action": self.after_action,
            "on_failure": self.on_failure,
        }
        extras = getattr(self, "_extras", None)
        if extras:
            for key, value in extras.items():
                if key not in data:
                    data[key] = copy.deepcopy(value)
        return data


@dataclass
class OneDragonConfig:
    """一条龙配置集（v2）。至少一套配置；``current_name`` 指向当前使用的那套。"""

    current_name: str = DEFAULT_CONFIG_NAME
    configs: dict[str, OneDragonEntry] = field(default_factory=dict)
    schema_version: int = ONEDRAGON_SCHEMA_VERSION

    def __post_init__(self) -> None:
        self._path: Optional[str] = None
        self._extras: dict[str, Any] = {}
        if not self.configs:
            self.configs = {self.current_name: OneDragonEntry()}
        elif self.current_name not in self.configs:
            self.current_name = next(iter(self.configs))

    # ── 读写 ────────────────────────────────────────────────────────────
    @classmethod
    def load(
        cls,
        path: Optional[str] = None,
        *,
        default_order: Optional[Sequence[str]] = None,
        default_name: str = DEFAULT_CONFIG_NAME,
        task_loader: Optional[TaskLoader] = None,
    ) -> "OneDragonConfig":
        """读一条龙配置（v2 / v1 自动迁移）。

        - 文件不存在 → 默认配置：一套 ``default_name``，``order`` 用
          ``default_order``（没给就空），enabled 按任务默认补齐。
        - 文件解析失败 / 非法结构 → 抛 ``OneDragonError``。
        """
        target = os.path.abspath(
            path or os.path.join(_config.CONFIG_DIR, "onedragon.yaml"))
        default_name = _require_config_name(default_name, where="default_name")
        default_order_list = _normalize_default_order(default_order)
        if not os.path.exists(target):
            entry = OneDragonEntry(
                order=list(default_order_list),
                enabled={t: default_enabled_for_task(t, task_loader)
                         for t in default_order_list})
            cfg = cls(current_name=default_name, configs={default_name: entry})
            cfg._path = target
            return cfg
        if yaml is None:
            raise OneDragonError("一条龙配置需要 pyyaml：pip install pyyaml")
        try:
            with open(target, "r", encoding="utf-8") as f:
                raw = yaml.safe_load(f)
        except Exception as e:  # noqa: BLE001
            raise OneDragonError(f"读取一条龙配置失败 {target}: {e}") from e
        cfg = cls.from_dict(
            {} if raw is None else raw,
            default_order=default_order_list,
            default_name=default_name,
            task_loader=task_loader,
        )
        cfg._path = target
        return cfg

    @classmethod
    def from_dict(
        cls,
        raw: Any,
        *,
        default_order: Optional[Sequence[str]] = None,
        default_name: str = DEFAULT_CONFIG_NAME,
        task_loader: Optional[TaskLoader] = None,
    ) -> "OneDragonConfig":
        """从 v1 / v2 字典构造（自动迁移；不读写文件）。"""
        data = migrate_onedragon(
            raw, default_order=default_order, default_name=default_name,
            task_loader=task_loader)
        entries: dict[str, OneDragonEntry] = {}
        for name, spec in data["configs"].items():
            entry = OneDragonEntry(
                order=list(spec["order"]),
                enabled=dict(spec["enabled"]),
                params=copy.deepcopy(spec["params"]),
                after_action=spec["after_action"],
                on_failure=spec["on_failure"],
            )
            extras = {k: copy.deepcopy(v) for k, v in spec.items()
                      if k not in _ENTRY_KEYS}
            if extras:
                entry._extras = extras
            entries[name] = entry
        cfg = cls(
            current_name=data["current"],
            configs=entries,
            schema_version=data["schema_version"],
        )
        top_extras = {k: copy.deepcopy(v) for k, v in data.items()
                      if k not in _TOP_KEYS}
        if top_extras:
            cfg._extras = top_extras
        return cfg

    def to_dict(self) -> dict[str, Any]:
        """转成 v2 字典（含未知字段、schema_version）。"""
        data: dict[str, Any] = {
            "schema_version": int(self.schema_version),
            "current": self.current_name,
            "configs": {name: entry.to_dict() for name, entry in self.configs.items()},
        }
        extras = getattr(self, "_extras", None)
        if extras:
            for key, value in extras.items():
                if key not in data:
                    data[key] = copy.deepcopy(value)
        return data

    def validate(self) -> list[str]:
        """保存前校验（类型 / 枚举 / 至少一套配置 / current 有效）。返回问题列表。"""
        problems: list[str] = []
        if (isinstance(self.schema_version, bool)
                or not isinstance(self.schema_version, int) or self.schema_version < 1):
            problems.append(
                f"schema_version: 应为正整数，实际 {self.schema_version!r}")
        if not isinstance(self.current_name, str) or not self.current_name.strip():
            problems.append(
                f"current: 应为配置名（非空字符串），实际 {self.current_name!r}")
        if not isinstance(self.configs, Mapping) or not self.configs:
            problems.append("configs: 至少要有一套配置")
            return problems
        if (isinstance(self.current_name, str)
                and self.current_name not in self.configs):
            problems.append(f"current: 指向不存在的配置 {self.current_name!r}")
        for name, entry in self.configs.items():
            if not isinstance(name, str) or not name.strip():
                problems.append(f"配置名必须是非空字符串: {name!r}")
                continue
            if not isinstance(entry, OneDragonEntry):
                problems.append(
                    f"configs.{name}: 应为 OneDragonEntry，实际 {type(entry).__name__}")
                continue
            for problem in entry.validate():
                problems.append(f"configs.{name}.{problem}")
        return problems

    def save(self, path: Optional[str] = None, *, header: Optional[str] = None) -> str:
        """校验后原子写回（``config.atomic_write_yaml``）。校验失败抛 ``OneDragonError``，原文件不动。"""
        target = os.path.abspath(
            path or getattr(self, "_path", None)
            or os.path.join(_config.CONFIG_DIR, "onedragon.yaml"))
        problems = self.validate()
        if problems:
            raise OneDragonError(
                "一条龙配置校验失败，未写入 %s:\n  - %s"
                % (target, "\n  - ".join(problems)))
        _config.atomic_write_yaml(
            target, self.to_dict(),
            header=_SAVE_HEADER if header is None else header)
        self._path = target
        return target

    # ── 配置集操作 ──────────────────────────────────────────────────────
    def current(self) -> str:
        """当前使用的配置名。"""
        return self.current_name

    def config_names(self) -> list[str]:
        """全部配置名（按文件里的顺序）。"""
        return list(self.configs)

    def _existing_name(self, name: Any) -> str:
        if not isinstance(name, str) or name not in self.configs:
            raise KeyError(f"配置不存在: {name!r}（可用: {list(self.configs)}）")
        return name

    def set_current(self, name: str) -> None:
        """切换当前配置；不存在抛 ``KeyError``。"""
        self.current_name = self._existing_name(name)

    def get_config(self, name: Optional[str] = None) -> OneDragonEntry:
        """取某套配置；``name=None`` 取当前配置；不存在抛 ``KeyError``。"""
        if name is None:
            name = self.current_name
        return self.configs[self._existing_name(name)]

    def add_config(self, name: str, copy_from: Optional[str] = None) -> OneDragonEntry:
        """新增一套配置：默认复制当前配置（``copy_from`` 可指定来源）；返回新 entry。

        配置名重复 / 为空抛 ``OneDragonError``；``copy_from`` 不存在抛 ``KeyError``。
        """
        new_name = _clean_config_name(name)
        if new_name in self.configs:
            raise OneDragonError(f"配置已存在：{new_name}")
        source_name = self.current_name if copy_from is None else copy_from
        if copy_from is not None and source_name not in self.configs:
            raise KeyError(f"配置不存在: {copy_from!r}")
        src = self.configs.get(source_name)
        if src is not None:
            entry = OneDragonEntry(
                order=list(src.order),
                enabled=dict(src.enabled),
                params=copy.deepcopy(src.params),
                after_action=src.after_action,
                on_failure=src.on_failure,
            )
            extras = getattr(src, "_extras", None)
            if extras:
                entry._extras = copy.deepcopy(extras)
        else:
            entry = OneDragonEntry()
        self.configs[new_name] = entry
        return entry

    def rename(self, old: str, new: str) -> None:
        """重命名配置（保持顺序；当前配置跟着改）。"""
        old = self._existing_name(old)
        new_name = _clean_config_name(new)
        if new_name == old:
            return
        if new_name in self.configs:
            raise OneDragonError(f"配置已存在：{new_name}")
        self.configs = {
            (new_name if k == old else k): v for k, v in self.configs.items()
        }
        if self.current_name == old:
            self.current_name = new_name

    def delete(self, name: str) -> None:
        """删掉一套配置；至少要保留一套，删当前配置则切到第一套剩下的。"""
        name = self._existing_name(name)
        if len(self.configs) <= 1:
            raise OneDragonError("至少要保留一个配置")
        del self.configs[name]
        if self.current_name == name:
            self.current_name = next(iter(self.configs))

    # ── 计划 ────────────────────────────────────────────────────────────
    def resolve_plan(
        self,
        name: Optional[str] = None,
        *,
        task_loader: Optional[TaskLoader] = None,
    ) -> list[tuple[str, dict[str, Any]]]:
        """算出真正要跑的任务列表：按 order 顺序、只留 enabled 的，参数已合并。

        参数优先顺序（核心决定）：``configs/tasks/<任务>.yaml`` 为基础，
        本配置的 ``params[任务]`` 深合并覆盖它（``config.deep_merge``）。
        能进 plan 的任务，合并结果里的 ``enabled`` 先统一置 True（任务 yaml 的
        enabled 只作为默认值），随后 ``params[任务]`` 若显式写了 ``enabled`` 仍可覆盖。

        Args:
            name: 配置名；None = 当前配置。
            task_loader: 任务参数加载器（默认 ``config.load_task_config``；测试可注入）。

        Returns:
            ``[(任务名, 合并后的参数 dict), ...]``；每次都是新副本。
        """
        entry = self.get_config(name)
        loader = task_loader or _config.load_task_config
        plan: list[tuple[str, dict[str, Any]]] = []
        if not isinstance(entry.order, (list, tuple)):
            raise OneDragonError(
                f"order 应为任务名列表，实际 {type(entry.order).__name__}")
        for task in entry.order:
            if not isinstance(task, str) or not task.strip():
                raise OneDragonError(f"order 里有非法任务名: {task!r}")
            if not entry.is_enabled(task, task_loader=task_loader):
                continue
            try:
                base = loader(task)
            except Exception as e:  # noqa: BLE001 - 单个任务 yaml 坏了不拖垮整条计划
                log.warning("读取任务配置 %s 失败，按空参数处理: %s", task, e)
                base = {}
            if not isinstance(base, Mapping):
                log.warning("任务配置 %s 顶层不是映射，按空参数处理", task)
                base = {}
            task_params = copy.deepcopy(dict(base))
            task_params["enabled"] = True
            override = entry.params_for(task)
            if override:
                task_params = deep_merge(task_params, override)
            plan.append((task, task_params))
        return plan
