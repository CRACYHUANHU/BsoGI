"""识别子系统：模板匹配、颜色、蓝图、OCR。

**延迟导出**：本包的顶层不 import cv2，子模块在首次访问时才加载。
这样没装 opencv 的机器上，任务框架与配置照样可用（只是不能识别画面）。
"""
from __future__ import annotations

import importlib

_LAZY = {
    "Blueprint": "blueprint",
    "detect": "blueprint",
    "load_blueprints": "blueprint",
    "average_color": "colors",
    "color_present": "colors",
    "find_color_blobs": "colors",
    "ratio_of_color": "colors",
    "bar_fill_ratio": "colors",
    "Match": "match",
    "TemplateSpec": "match",
    "find_all": "match",
    "find_one": "match",
    "match_template": "match",
    "wait_for": "match",
    "make_scale_range": "match",
}

__all__ = sorted(_LAZY)


def __getattr__(name: str):
    mod = _LAZY.get(name)
    if mod is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    m = importlib.import_module(f".{mod}", __name__)
    val = getattr(m, name)
    globals()[name] = val
    return val

