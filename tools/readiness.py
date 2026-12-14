"""任务就绪度检查：这个任务现在跑得起来吗？缺哪几个模板？

用法::

    python tools/readiness.py            # 表格
    python tools/readiness.py --ready    # 只列已就绪的
    python tools/readiness.py --json     # 机读
"""
from __future__ import annotations

import argparse
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import yaml


def _collect_names(obj, anchors: dict, out: set) -> None:
    if isinstance(obj, dict):
        for v in obj.values():
            _collect_names(v, anchors, out)
    elif isinstance(obj, (list, tuple)):
        for v in obj:
            _collect_names(v, anchors, out)
    elif isinstance(obj, str) and obj in anchors:
        out.add(obj)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser("readiness")
    ap.add_argument("--ready", action="store_true", help="只列已就绪的")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    from bso_gi.config import AppConfig
    from bso_gi.tasks.registry import build_tasks

    tpl_dir = os.path.join(ROOT, "templates")
    anchors = {}
    apath = os.path.join(tpl_dir, "anchors.yaml")
    if os.path.exists(apath):
        with open(apath, encoding="utf-8") as f:
            anchors = yaml.safe_load(f) or {}

    cfg = AppConfig()
    tasks = build_tasks(cfg)

    rows = []
    for t in tasks:
        names: set = set()
        _collect_names(t.config, anchors, names)
        for attr in ("entry", "hud", "menu"):
            v = getattr(t, attr, None)
            if isinstance(v, str) and v in anchors:
                names.add(v)
        missing = [n for n in sorted(names) if not os.path.exists(os.path.join(tpl_dir, f"{n}.png"))]
        rows.append({"name": t.name, "label": t.label, "ready": not missing,
                     "needs": sorted(names), "missing": missing})

    if args.json:
        print(json.dumps(rows, ensure_ascii=False, indent=2))
        return 0

    ready = [r for r in rows if r["ready"]]
    waiting = [r for r in rows if not r["ready"]]

    print("=" * 70)
    print(f"任务就绪度   {len(ready)} 个能跑 / 共 {len(rows)} 个")
    print("=" * 70)

    if ready:
        print("\n✅ 现在就能跑：")
        for r in ready:
            need = ", ".join(r["needs"]) or "无需模板"
            print(f"   {r['name']:22s} {r['label']}")
            print(f"      {need}")
    if waiting and not args.ready:
        print("\n⬜ 等模板：")
        for r in waiting:
            print(f"   {r['name']:22s} {r['label']}")
            print(f"      需要: {', '.join(r['needs']) or '（无）'}")
            print(f"      缺:   {', '.join(r['missing']) or '（无）'}")

    if ready:
        print("\n下一步：")
        print(f"   python -m bso_gi run --task {ready[0]['name']} --once")
    else:
        print("\n还没有任务能跑。先采模板：")
        print("   python tools/capture_set.py --set main_hud")
        print("   python tools/capture_set.py --measure templates/_raw/main_hud_0.png")
    return 0


if __name__ == "__main__":
    sys.exit(main())
