"""内置任务（build_* 任务包）。

内置任务不再在代码里写死 VK 码：按键统一走 :mod:`bso_gi.actions` 的语义动作
（escape / home_hub / home_leave / activity / select_all …），键位表在
``configs/actions.yaml``（缺文件时 ``Actions.load()`` 会写默认）。

``get_actions()`` 懒加载并缓存一个共用的 ``Actions`` 实例；``set_actions()``
是给测试 / 重载用的替换入口（传 None 清空，下次 ``get_actions()`` 重新 load）。
"""
from __future__ import annotations

from typing import TYPE_CHECKING, Optional

if TYPE_CHECKING:  # 只在类型检查时导入
    from ...actions import Actions

_ACTIONS: Optional["Actions"] = None


def get_actions() -> "Actions":
    """内置任务共用的 ``Actions`` 实例（懒加载 ``Actions.load()``，读 configs/actions.yaml）。"""
    global _ACTIONS
    if _ACTIONS is None:
        from ...actions import Actions

        _ACTIONS = Actions.load()
    return _ACTIONS


def set_actions(actions: Optional["Actions"]) -> None:
    """替换 / 清空共用的 ``Actions`` 实例（测试 / 重载用；传 None 后下次重新 load）。"""
    global _ACTIONS
    _ACTIONS = actions
