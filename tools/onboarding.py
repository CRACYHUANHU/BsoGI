"""启动自检：第一次运行时的引导流程。

新用户拿到这套东西，最需要的是"**现在该干什么**"。这个工具把
所有自检项和引导步骤串成一条线，按"能不能用 → 能用多少 → 下一步做什么"展开。

它和 `all_checks.py` 的分工：
- `all_checks` = 开发者视角，跑全部 21 项验证（语法、单元、彩排…）
- `onboarding`  = 使用者视角，只检查"我这台机器现在能跑到哪一步"

输出三段：
1. **环境**：Python / 依赖 / 游戏进程 / 窗口
2. **能力**：抓图、输入、模板、OCR、小地图各就绪了没
3. **下一步**：按当前状态给出**具体的下一条命令**

用法::

    python tools/onboarding.py
    python tools/onboarding.py --json
"""
from __future__ import annotations

import argparse
import importlib
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)


def _bar(ok: bool) -> str:
    return "✅" if ok else "❌"


def collect() -> dict:
    from bso_gi.win32 import api
    from bso_gi.win32.window import AZUR_PROMILIA, find_any_game_exe_process, find_game_window

    api.set_process_dpi_aware()
    st: dict = {"steps": [], "next": []}

    def add(name: str, ok: bool, detail: str, hint: str = "") -> None:
        st["steps"].append({"name": name, "ok": ok, "detail": detail, "hint": hint})

    # ① 解释器与依赖
    mods = {}
    for m in ("cv2", "numpy", "yaml", "onnxruntime"):
        try:
            importlib.import_module(m)
            mods[m] = True
        except ImportError:
            mods[m] = False
    core_ok = mods["cv2"] and mods["numpy"] and mods["yaml"]
    add("Python 环境", core_ok,
        f"{sys.version.split()[0]} · " + " ".join(f"{k}{'✓' if v else '✗'}" for k, v in mods.items()),
        "" if core_ok else 'python tools\\deps.py --install')

    # ② 配置文件
    cfg_ok = all(os.path.exists(os.path.join(ROOT, p)) for p in (
        "configs/app.yaml", "templates/anchors.yaml", "templates/blueprints.yaml"))
    add("配置文件", cfg_ok, "app.yaml + anchors.yaml + blueprints.yaml",
        "" if cfg_ok else "配置缺失，检查 configs/ 和 templates/")

    # ③ 游戏进程
    pids = find_any_game_exe_process(AZUR_PROMILIA)
    add("游戏进程", bool(pids), f"pid={pids}" if pids else "没在运行", "先启动游戏")

    # ③b 安装状态（下载/更新中会挡住一切）
    try:
        from bso_gi.install_state import check_install

        ist = check_install(measure_download=True, download_window=2.0)
        add("安装状态", ist.ready, ist.describe(),
            "" if ist.ready else "等下载/更新完成，或先切到另一份完整安装")
        st_dict = {"ready": ist.ready, "reason": ist.reason, "size_gb": ist.size_gb,
                   "downloading": ist.downloading,
                   "eta_seconds": ist.eta_seconds}
    except Exception as e:  # noqa: BLE001
        add("安装状态", False, str(e)[:50])
        st_dict = {}

    # ④ 游戏窗口
    game = find_game_window(AZUR_PROMILIA)
    win_ok = game is not None
    add("游戏窗口", win_ok,
        f"{game.exe_name} {game.client_size[0]}x{game.client_size[1]}" if game else "未找到",
        "" if win_ok else "保持窗口化运行（不要独占全屏）")

    if st_dict.get("downloading"):
        mins = (st_dict.get("eta_seconds") or 0) / 60
        st["next"].append(
            f"游戏正在下载（{st_dict.get('size_gb')}GB，约还剩 {mins:.0f} 分钟）——"
            "等装完再跑；现在跑任务会被门禁自动挡住"
        )
    if not win_ok:
        st["next"].append("启动游戏，确认窗口化模式，然后重跑本工具")
        return st

    # ⑤ 抓图
    from bso_gi.capture import ScreenCapture

    cap_ok, cap_detail = False, ""
    try:
        with ScreenCapture(game.hwnd) as cap:
            f = cap.grab()
            cap_ok = not f.is_blank() and f.width > 100
            cap_detail = f"{cap.backend.name if cap.backend else '?'} · {f.width}x{f.height}"
    except Exception as e:  # noqa: BLE001
        cap_detail = str(e)[:60]
    add("抓图", cap_ok, cap_detail, "" if cap_ok else "游戏改窗口化；或 start.bat doctor 看哪个后端可用")
    if not cap_ok:
        st["next"].append("start.bat doctor      —— 看抓图后端为什么不行")
        return st

    # ⑥ 输入
    from bso_gi.input import probe_all

    probes = probe_all(game.hwnd)
    usable = [p.backend for p in probes if p.ok]
    add("输入通道", bool(usable), ", ".join(usable) or "无", "")
    if usable:
        st["next"].append("start.bat run --task self_check --once   —— 确认点击真的送到游戏里")
    else:
        st["next"].append("没有可用输入后端；看 docs/SCOPE.md 第五节的硬件路线")

    # ⑦ 模板
    from bso_gi.tasks.registry import all_tasks

    tpl_dir = os.path.join(ROOT, "templates")
    anchors = {}
    apath = os.path.join(tpl_dir, "anchors.yaml")
    if os.path.exists(apath):
        import yaml

        with open(apath, encoding="utf-8") as f:
            anchors = yaml.safe_load(f) or {}
    have = [k for k, v in anchors.items() if v.get("have") and
            os.path.exists(os.path.join(tpl_dir, f"{k}.png"))]
    add("模板", len(have) > 0, f"{len(have)}/{len(anchors)} 已采集",
        "" if have else "python tools\\capture_set.py --set main_hud")
    if not have:
        st["next"].append("python tools\\capture_set.py --set main_hud  —— 采第一批模板")

    # ⑧ OCR
    try:
        from bso_gi.vision.ocr import Ocr

        o = Ocr()
        add("OCR", o.available, f"{o.name}（真实 OCR={o.is_real}）")
    except Exception as e:  # noqa: BLE001
        add("OCR", False, str(e)[:60])

    # ⑨ 小地图底图
    maps = os.path.join(ROOT, "maps")
    mfiles = [f for f in os.listdir(maps) if f.endswith(".npz")] if os.path.isdir(maps) else []
    add("小地图底图", bool(mfiles), ", ".join(mfiles[:3]) or "未采集",
        "" if mfiles else "python tools\\map_learn.py")

    # ⑩ 任务就绪度
    from bso_gi.config import AppConfig
    from bso_gi.tasks.registry import build_tasks

    tasks = build_tasks(AppConfig())
    ready = 0
    for t in tasks:
        names = set()

        def walk(obj):
            if isinstance(obj, dict):
                for v in obj.values():
                    walk(v)
            elif isinstance(obj, (list, tuple)):
                for v in obj:
                    walk(v)
            elif isinstance(obj, str) and obj in anchors:
                names.add(obj)

        walk(t.config)
        for attr in ("entry", "hud", "menu"):
            v = getattr(t, attr, None)
            if isinstance(v, str) and v in anchors:
                names.add(v)
        if all(os.path.exists(os.path.join(tpl_dir, f"{n}.png")) for n in names):
            ready += 1
    add("任务就绪", ready > 2, f"{ready}/{len(tasks)} 个任务能跑")
    if ready <= 2:
        st["next"].append("start.bat readiness   —— 看每个任务还缺哪几个模板")

    # 最终建议
    if cap_ok and usable and have:
        st["next"].insert(0, "start.bat run        —— 可以开始托管了")
    return st


def main(argv=None) -> int:
    ap = argparse.ArgumentParser("onboarding", description="启动自检与引导")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    try:
        st = collect()
    except Exception as e:  # noqa: BLE001
        import traceback

        traceback.print_exc()
        print(f"\n自检出错: {e}")
        return 2

    if args.json:
        print(json.dumps(st, ensure_ascii=False, indent=2))
        return 0

    print("=" * 66)
    print(" BsoGI 启动自检")
    print("=" * 66)
    for s in st["steps"]:
        print(f" {_bar(s['ok'])}  {s['name']:<12} {s['detail']}")
        if not s["ok"] and s["hint"]:
            print(f"               → {s['hint']}")

    print()
    if st["next"]:
        print(" 下一步：")
        for i, n in enumerate(st["next"][:4], 1):
            print(f"   {i}. {n}")
    else:
        print(" 都就绪了。")
    print("=" * 66)
    return 0


if __name__ == "__main__":
    sys.exit(main())
