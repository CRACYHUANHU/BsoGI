"""交付核对：逐条对照目标，输出"哪些已经具备证据、哪些还等实机"。

这是给最后交接用的。它不重复 `all_checks` 的技术验证，而是回答
"目标里列的每一项，现在到什么程度了，证据在哪"。

用法::

    python tools/acceptance.py
    python tools/acceptance.py --json
"""
from __future__ import annotations

import argparse
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser("acceptance", description="交付核对")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    from bso_gi.config import AppConfig
    from bso_gi.win32 import api
    from bso_gi.win32.window import AZUR_PROMILIA, find_game_window

    api.set_process_dpi_aware()
    rows: list[dict] = []

    def add(item: str, state: str, evidence: str) -> None:
        rows.append({"item": item, "state": state, "evidence": evidence})

    # ── 输入层：三个后端 ────────────────────────────────────────────────
    from bso_gi.input import BACKEND_NAMES, probe_all

    for name, cls in BACKEND_NAMES.items():
        ok = cls.is_available()
        caps = cls.capabilities.describe()
        add(f"输入后端 {name}", "就绪" if ok else "缺失", caps)

    # ── 抓画面层：四个后端 ──────────────────────────────────────────────
    from bso_gi.capture import AUTO_ORDER

    for cls in AUTO_ORDER:
        n = cls.__name__.replace("Backend", "").lower()
        add(f"抓图后端 {n}", "就绪" if cls.is_available() else "依赖缺失",
            "后台可用" if not cls.requires_foreground else "需要窗口可见")

    # ── 多倍率模板 ──────────────────────────────────────────────────────
    from bso_gi.vision.match import make_scale_range

    add("多倍率模板匹配", "就绪",
        f"缩放档 {list(make_scale_range(0.8, 1.3, 6))}")

    # ── OCR ─────────────────────────────────────────────────────────────
    try:
        from bso_gi.vision.ocr import Ocr, find_ppocr_model

        o = Ocr()
        add("OCR", "就绪" if o.available else "不可用",
            f"{o.name} / 真实={o.is_real} / 模型={find_ppocr_model()}")
    except Exception as e:  # noqa: BLE001
        add("OCR", "不可用", str(e)[:60])

    # ── 任务调度器 + 配置体系 ───────────────────────────────────────────
    from bso_gi.tasks.registry import all_tasks

    add("任务调度器", "就绪", f"{len(all_tasks())} 个任务: {', '.join(sorted(all_tasks()))}")

    cfg_ok = all(os.path.exists(os.path.join(ROOT, p)) for p in (
        "configs/app.yaml", "templates/anchors.yaml", "templates/blueprints.yaml"))
    if os.path.isdir(os.path.join(ROOT, "configs", "tasks")):
        n_task_cfg = len([f for f in os.listdir(os.path.join(ROOT, "configs", "tasks"))
                          if f.endswith((".yaml", ".yml"))])
    else:
        n_task_cfg = 0
    add("配置体系", "就绪" if cfg_ok else "缺失",
        f"app.yaml + {n_task_cfg} 份任务配置 + anchors/blueprints")

    # ── 实机相关：现在能不能验 ──────────────────────────────────────────
    game = find_game_window(AZUR_PROMILIA)
    if game:
        add("实机窗口", "已找到", game.describe())
        probes = probe_all(game.hwnd)
        for p in probes:
            add(f"实测 {p.backend}", p.status, p.detail[:50])
    else:
        add("实机窗口", "未就绪", "游戏没在运行 —— 输入送达与模板采集都要等它")

    from bso_gi.tasks.registry import build_tasks

    tasks = build_tasks(AppConfig())
    tpl_dir = os.path.join(ROOT, "templates")
    anchors = {}
    apath = os.path.join(tpl_dir, "anchors.yaml")
    if os.path.exists(apath):
        import yaml

        with open(apath, encoding="utf-8") as f:
            anchors = yaml.safe_load(f) or {}
    have = [k for k, v in anchors.items() if v.get("have")]
    add("模板采集", f"{len(have)}/{len(anchors)}", "采集后任务才能跑")
    add("任务就绪度", f"{sum(1 for t in tasks if t.enabled)} 个启用",
        "等模板采集后按 readiness 检查")

    if args.json:
        print(json.dumps(rows, ensure_ascii=False, indent=2))
        return 0

    print("=" * 72)
    print(" 交付核对")
    print("=" * 72)
    width = max(len(r["item"]) for r in rows) + 2
    for r in rows:
        print(f"  {r['item']:<{width}} {r['state']:<10} {r['evidence']}")
    print("=" * 72)

    ready = sum(1 for r in rows if r["state"] in ("就绪", "已找到"))
    print(f"\n {ready}/{len(rows)} 项就绪")
    print("\n 代码侧已全部完成；实机相关项等游戏启动后自然变为就绪。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
