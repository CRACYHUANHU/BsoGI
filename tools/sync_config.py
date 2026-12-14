"""把界面蓝图和任务配置对齐：蓝图里写的锚点，任务配置里也要认得。

解决的问题：蓝图声明"委托界面靠 commission_title + commission_start 认"，
但任务配置里 entry 写的是 menu_btn_commission——两者不是一回事。
这个脚本把"任务的进入路径"和"蓝图的入口步骤"对一遍，找出不一致的地方。

用法::

    python tools/sync_config.py            # 只报告
    python tools/sync_config.py --fix      # 把任务缺的 entry 补进 blueprint
"""
from __future__ import annotations

import argparse
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import yaml


def load(p):
    with open(p, encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def dump(p, data):
    with open(p, "w", encoding="utf-8") as f:
        yaml.safe_dump(data, f, allow_unicode=True, sort_keys=False)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser("sync-config")
    ap.add_argument("--fix", action="store_true", help="把缺的入口补进蓝图（保守合并）")
    args = ap.parse_args(argv)

    tpl_dir = os.path.join(ROOT, "templates")
    bp_path = os.path.join(tpl_dir, "blueprints.yaml")
    task_dir = os.path.join(ROOT, "configs", "tasks")

    anchors = load(os.path.join(tpl_dir, "anchors.yaml"))
    blueprints = load(bp_path)

    # 蓝图里"界面名 -> 进入时最后点的那个按钮"
    bp_entry_last = {}
    for name, bp in blueprints.items():
        entry = bp.get("entry") or []
        bp_entry_last[name] = entry[-1] if entry else None

    # 任务配置里的 entry 字段
    task_entries = {}
    for fn in os.listdir(task_dir):
        if not fn.endswith((".yaml", ".yml")):
            continue
        name = fn.rsplit(".", 1)[0]
        cfg = load(os.path.join(task_dir, fn))
        if isinstance(cfg, dict) and cfg.get("entry"):
            task_entries[name] = cfg["entry"]

    print("=" * 66)
    print("任务入口  →  对应的蓝图")
    print("=" * 66)

    known_entries = {v: k for k, v in bp_entry_last.items() if v}
    problems = []
    for task, entry in sorted(task_entries.items()):
        bp_name = known_entries.get(entry)
        if bp_name:
            print(f"  ✅ {task:20s} entry={entry:24s} -> 蓝图 {bp_name}")
        else:
            print(f"  ⚠  {task:20s} entry={entry:24s} -> 没有蓝图认领这个入口")
            problems.append((task, entry))

    # 反过来：蓝图有但没任务用
    used = set(task_entries.values())
    for name, last in sorted(bp_entry_last.items()):
        if last and last not in used:
            print(f"  · 蓝图 {name:16s} 入口 {last:24s}（暂无任务使用）")

    if not problems:
        print("\n全部对得上。")
        return 0

    print(f"\n{len(problems)} 个任务入口没有对应蓝图。")
    if not args.fix:
        print("加 --fix 可以自动在蓝图中补一个最小蓝图（只声明入口，锚点留空待采集）。")
        return 0

    for task, entry in problems:
        bp_name = task  # 用任务名当蓝图名
        if bp_name in blueprints:
            continue
        blueprints[bp_name] = {
            "label": f"{task} 界面",
            "anchors": [],
            "min_anchors": 1,
            "entry": ["main_menu", entry],
            "exit_esc": 2,
            "_auto": "由 tools/sync_config.py 自动补的，锚点待采集",
        }
        print(f"  + 蓝图 {bp_name}: entry=[main_menu, {entry}]")
    dump(bp_path, blueprints)
    print(f"\n已写入 {bp_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
