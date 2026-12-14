"""配置自检：把蓝图、锚点清单、任务配置、模板图核对一遍。

它不碰游戏，只检查"配置本身有没有写错"，输出一份体检报告：
- 蓝图引用的锚点是否都在 anchors.yaml 里
- 任务配置引用的模板名是否都已采集（have: true 且有 png）
- 有没有多余的模板图（有图但没登记）

用法::

    python tools/check_config.py
    python tools/check_config.py --strict   # 有缺失就返回非 0
"""
from __future__ import annotations

import argparse
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

try:
    import yaml
except ImportError:  # pragma: no cover
    print("需要 pyyaml：pip install pyyaml")
    sys.exit(2)


def load(path):
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser("check-config")
    ap.add_argument("--strict", action="store_true", help="有缺失就报错退出")
    args = ap.parse_args(argv)

    tpl_dir = os.path.join(ROOT, "templates")
    anchors_path = os.path.join(tpl_dir, "anchors.yaml")
    bp_path = os.path.join(tpl_dir, "blueprints.yaml")
    problems: list[str] = []
    notes: list[str] = []

    anchors = load(anchors_path)
    blueprints = load(bp_path)

    print("=" * 70)
    print(f"模板目录: {tpl_dir}")
    print(f"锚点登记: {len(anchors)} 项")
    print(f"界面蓝图: {len(blueprints)} 个")

    # ① 蓝图 -> 锚点
    for bp_name, bp in blueprints.items():
        for a in bp.get("anchors", []) or []:
            if a not in anchors:
                problems.append(f"蓝图 {bp_name} 引用了未登记的锚点 {a!r}")
        for step in bp.get("entry", []) or []:
            if step not in anchors and step not in blueprints:
                problems.append(f"蓝图 {bp_name} 的入口步骤 {step!r} 既不是锚点也不是蓝图")

    # ② 任务配置 -> 模板
    task_dir = os.path.join(ROOT, "configs", "tasks")
    referenced: set[str] = set()
    for fn in sorted(os.listdir(task_dir)):
        if not fn.endswith((".yaml", ".yml")):
            continue
        data = load(os.path.join(task_dir, fn))
        stack = [data]
        while stack:
            cur = stack.pop()
            if isinstance(cur, dict):
                stack.extend(cur.values())
            elif isinstance(cur, list):
                stack.extend(cur)
            elif isinstance(cur, str) and cur.isidentifier() and cur in anchors:
                referenced.add(cur)
            elif isinstance(cur, str) and cur.startswith(("menu_", "battle_", "home_", "mail_",
                                                          "signin_", "activity_", "shop_",
                                                          "level_slot_", "popup_", "energy_")):
                referenced.add(cur)

    # ③ 检查每个被引用的模板是否真的可用
    missing_flagged: list[str] = []
    missing_file: list[str] = []
    for name in sorted(referenced):
        spec = anchors.get(name)
        if spec is None:
            problems.append(f"任务配置引用了 anchors.yaml 里没有的模板 {name!r}")
            continue
        if not spec.get("have"):
            missing_flagged.append(name)
            continue
        png = os.path.join(tpl_dir, f"{name}.png")
        if not os.path.exists(png):
            missing_file.append(name)
            problems.append(f"{name} 标记 have: true 但找不到 {png}")

    # ④ 多余的图
    used = {n for n, s in anchors.items() if s.get("have")}
    extra = [
        f for f in os.listdir(tpl_dir)
        if f.endswith(".png") and f[:-4] not in used
    ]

    print(f"任务配置引用模板: {len(referenced)} 个；已采集 {len(referenced) - len(missing_flagged) - len(missing_file)}")
    if missing_flagged:
        notes.append("还没采集（have: false）: " + ", ".join(missing_flagged))
    if missing_file:
        notes.append("标记已采集但缺图: " + ", ".join(missing_file))
    if extra:
        notes.append("有图但未登记: " + ", ".join(extra))

    print()
    if notes:
        print("【提示】")
        for n in notes:
            print("  - " + n)
    if problems:
        print("\n【问题】")
        for p in problems:
            print("  x " + p)
    if not problems and not notes:
        print("配置自洽，没有发现问题。")
    print("=" * 70)
    return 1 if (problems and args.strict) else 0


if __name__ == "__main__":
    sys.exit(main())
