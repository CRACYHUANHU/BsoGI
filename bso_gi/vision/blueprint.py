"""蓝图定义：把「打开哪几个界面 → 出现什么标志 → 点哪里」写成数据。

蓝色星原刚上线，界面细节随时会变，所以不把坐标写死在代码里，
而是写成蓝图 YAML，改一次不用动 Python。蓝图长这样::

    # templates/blueprints.yaml
    main_hud:
      label: 大世界主界面
      anchors: [hud_minimap, hud_quest_tracker, hud_skillbar]
      exits: {esc: 0}

    open_menu:
      label: 主菜单（ESC）
      anchors: [menu_panel_bg]
      steps: []

    daily_commission:
      label: 每日委托
      entry: [main_hud, open_menu, menu_btn_commission]
      anchors: [commission_title, commission_start]
      exits: {esc: 2}

界面识别靠 anchors（模板图）出现几个来打分，比单个模板稳。
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any, Optional

try:
    import yaml
except ImportError:  # pragma: no cover
    yaml = None


@dataclass
class Blueprint:
    name: str
    label: str = ""
    # 出现其中任意 N 个即认为在此界面
    anchors: list[str] = field(default_factory=list)
    min_anchors: int = 1
    # 从主界面进入要点的按钮序列
    entry: list[str] = field(default_factory=list)
    # 退出要按几次 ESC
    exit_esc: int = 1
    # 附加参数
    params: dict[str, Any] = field(default_factory=dict)

    def describe(self) -> str:
        return f"{self.name}({self.label}) anchors={len(self.anchors)}"


def load_blueprints(path: str) -> dict[str, Blueprint]:
    """从 YAML 读蓝图。文件不存在返回空字典。"""
    if not os.path.exists(path):
        return {}
    if yaml is None:
        raise RuntimeError("蓝图需要 pyyaml，请先 pip install pyyaml")
    with open(path, "r", encoding="utf-8") as f:
        raw = yaml.safe_load(f) or {}
    out: dict[str, Blueprint] = {}
    for name, spec in raw.items():
        if not isinstance(spec, dict):
            continue
        out[name] = Blueprint(
            name=name,
            label=spec.get("label", ""),
            anchors=list(spec.get("anchors", []) or []),
            min_anchors=int(spec.get("min_anchors", 1)),
            entry=list(spec.get("entry", []) or []),
            exit_esc=int(spec.get("exit_esc", 1)),
            params={k: v for k, v in spec.items()
                    if k not in ("label", "anchors", "min_anchors", "entry", "exit_esc")},
        )
    return out


def detect(frame, ctx, blueprints: dict[str, Blueprint], threshold: float = 0.82
           ) -> Optional[tuple[str, list]]:
    """在画面上判断当前处于哪个蓝图界面。

    返回 (蓝图名, 命中的 Match 列表)，都不像就返回 None。
    """
    best: Optional[tuple[str, list, int]] = None
    for name, bp in blueprints.items():
        hits = []
        for anchor in bp.anchors:
            try:
                m = ctx.find_on(frame, anchor, threshold=threshold)
            except FileNotFoundError:
                continue
            if m is not None:
                hits.append(m)
        if len(hits) >= bp.min_anchors:
            if best is None or len(hits) > best[2]:
                best = (name, hits, len(hits))
    if best is None:
        return None
    return best[0], best[1]
