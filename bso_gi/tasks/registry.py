"""任务注册表：任务名 → 类。新增任务只要在这里登记一行。

任务文件的发现顺序：
1. 本模块里内置的任务（已知的日常流程）
2. ``bso_gi/tasks/plugins/`` 下用户自己放的任务模块（``*.py``，类名以 Task 结尾）
"""
from __future__ import annotations

import importlib
import importlib.util
import logging
import os
import sys
from typing import Optional, Type

from .base import Task
from .builtin.combat_task import CombatTask
from .builtin.daily_commission import DailyCommissionTask
from .builtin.claim_rewards import ClaimRewardsTask
from .builtin.home_base import HomeBaseTask
from .builtin.order_board import OrderBoardTask
from .builtin.menu_roundtrip import MenuRoundTripTask
from .builtin.open_game import OpenGameTask
from .builtin.self_check import SelfCheckTask
from .builtin.game_update import GameUpdateTask
from .builtin.activity_daily import ActivityDailyTask
from .builtin.commission_activity import CommissionActivityTask
from .builtin.beta_tasks import BETA_TASKS
from .routes import WorldRouteTask

log = logging.getLogger(__name__)

BUILTIN: dict[str, Type[Task]] = {
    OpenGameTask.name: OpenGameTask,
    SelfCheckTask.name: SelfCheckTask,
    GameUpdateTask.name: GameUpdateTask,
    MenuRoundTripTask.name: MenuRoundTripTask,
    ClaimRewardsTask.name: ClaimRewardsTask,
    DailyCommissionTask.name: DailyCommissionTask,
    HomeBaseTask.name: HomeBaseTask,
    OrderBoardTask.name: OrderBoardTask,
    ActivityDailyTask.name: ActivityDailyTask,
    CommissionActivityTask.name: CommissionActivityTask,
    CombatTask.name: CombatTask,
    WorldRouteTask.name: WorldRouteTask,
}
for _beta_cls in BETA_TASKS:
    BUILTIN[_beta_cls.name] = _beta_cls


def _load_plugins() -> dict[str, Type[Task]]:
    """从 tasks/plugins 目录动态加载任务模块。"""
    out: dict[str, Type[Task]] = {}
    plugin_dir = os.path.join(os.path.dirname(__file__), "plugins")
    if not os.path.isdir(plugin_dir):
        return out
    for fn in os.listdir(plugin_dir):
        if not fn.endswith(".py") or fn.startswith("_"):
            continue
        path = os.path.join(plugin_dir, fn)
        mod_name = f"bso_gi.tasks.plugins.{fn[:-3]}"
        try:
            spec = importlib.util.spec_from_file_location(mod_name, path)
            if spec is None or spec.loader is None:
                continue
            mod = importlib.util.module_from_spec(spec)
            sys.modules[mod_name] = mod
            spec.loader.exec_module(mod)
        except Exception as e:  # noqa: BLE001
            log.warning("加载任务插件 %s 失败: %s", fn, e)
            continue
        for attr in dir(mod):
            obj = getattr(mod, attr)
            if isinstance(obj, type) and issubclass(obj, Task) and obj is not Task:
                if getattr(obj, "name", "task") != "task":
                    out[obj.name] = obj
    return out


#: 独立任务卡片与默认展示顺序（按一条龙流程先后）
TASK_ORDER = [
    "open_game", "game_update", "self_check", "claim_rewards",
    "home_base", "commission_activity", "daily_commission", "combat", "menu_roundtrip",
    "daily_checkin", "monthly_card", "event_checkin", "achievements",
    "weekly_tasks", "abyss_shade", "star_atlas",
    "home_planting", "home_watering", "home_processing", "home_dining",
    "exploration_collect", "dungeon_event", "shop_economy", "character_growth", "social_association",
    "world_route", "order_board", "activity_daily",
]


def all_tasks() -> dict[str, Type[Task]]:
    merged = dict(BUILTIN)
    merged.update(_load_plugins())
    idx = {n: i for i, n in enumerate(TASK_ORDER)}
    return dict(sorted(merged.items(), key=lambda kv: idx.get(kv[0], len(idx))))


def build_tasks(config, only: Optional[list[str]] = None) -> list[Task]:
    """按配置实例化任务。

    ``only`` 给定时只建这些任务（用于调试单任务）。
    """
    from ..config import load_task_config

    registry = all_tasks()
    disabled = set(getattr(config, "disabled_tasks", []) or [])
    enabled_list = set(getattr(config, "enable_tasks", []) or [])

    tasks: list[Task] = []
    for name, cls in registry.items():
        if only is not None and name not in only:
            continue
        if only is None and disabled and name in disabled:
            continue
        cfg = load_task_config(name)
        if only is None and enabled_list and name not in enabled_list and name not in ("open_game", "self_check"):
            # enable_tasks 非空时按白名单放行，但关键前置任务始终保留
            continue
        task = cls(cfg)
        if only is None and not task.enabled:
            continue
        tasks.append(task)

    # 前置任务优先
    priority = {"open_game": 0, "self_check": 1}
    tasks.sort(key=lambda t: priority.get(t.name, 5))
    return tasks


def check_requirements(tasks: list[Task], template_dir: str) -> list[dict]:
    """检查每个任务“能不能真的跑起来”。

    一个任务跑不动的常见原因只有一个：**它要用的模板图还没采集**。
    把它引用的模板名收集起来，逐个看 templates/<名字>.png 在不在。
    """
    import os

    import yaml

    anchors: dict = {}
    apath = os.path.join(template_dir, "anchors.yaml")
    if os.path.exists(apath):
        try:
            with open(apath, encoding="utf-8") as f:
                anchors = yaml.safe_load(f) or {}
        except Exception:  # noqa: BLE001
            anchors = {}

    def collect(obj, out: set[str]) -> None:
        if isinstance(obj, dict):
            for v in obj.values():
                collect(v, out)
        elif isinstance(obj, (list, tuple)):
            for v in obj:
                collect(v, out)
        elif isinstance(obj, str) and obj in anchors:
            out.add(obj)

    rows: list[dict] = []
    for t in tasks:
        names: set[str] = set()
        collect(t.config, names)
        for attr in ("entry", "hud", "menu"):
            v = getattr(t, attr, None)
            if isinstance(v, str) and v in anchors:
                names.add(v)
        missing = [
            n for n in sorted(names)
            if not os.path.exists(os.path.join(template_dir, f"{n}.png"))
        ]
        rows.append({
            "name": t.name,
            "label": t.label,
            "ready": not missing,
            "needs": sorted(names),
            "missing": missing,
        })
    return rows


def describe_tasks() -> list[dict]:
    return [
        {
            "name": cls.name,
            "label": cls.label,
            "description": cls.description,
            "interval": cls.default_interval,
            "enabled_by_default": cls.default_enabled,
            "requires": list(cls.requires),
        }
        for cls in all_tasks().values()
    ]
