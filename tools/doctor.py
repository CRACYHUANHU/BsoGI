"""doctor：环境体检。

和 CLI 的 doctor 不同，这个可以单独跑，且不依赖 cv2（缺了会标 SKIP）。
输出一份易读报告，并把结论写进 logs/doctor.json。
"""
from __future__ import annotations

import importlib
import json
import os
import sys
import traceback
from typing import Any

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)


def _section(title: str) -> None:
    print("\n" + "─" * 68)
    print(f" {title}")
    print("─" * 68)


def run() -> dict[str, Any]:
    from bso_gi.win32 import api
    from bso_gi.win32.window import AZUR_PROMILIA, find_game_window, list_candidate_windows

    api.set_process_dpi_aware()
    report: dict[str, Any] = {}

    # ① 环境
    _section("① 运行环境")
    env = {
        "python": sys.version.split()[0],
        "executable": sys.executable,
        "elevated": api.is_process_elevated(),
    }
    print(f"  Python        {env['python']}")
    print(f"  解释器        {env['executable']}")
    print(f"  管理员权限    {'是' if env['elevated'] else '否'}")
    mods = {}
    for mod, label in (("cv2", "opencv"), ("numpy", "numpy"), ("yaml", "pyyaml"),
                       ("psutil", "psutil"), ("mss", "mss"), ("dxcam", "dxcam"),
                       ("vgamepad", "vgamepad")):
        try:
            m = importlib.import_module(mod)
            ver = getattr(m, "__version__", "?")
            mods[mod] = ver
            print(f"  {label:12s}  {ver}")
        except ImportError:
            mods[mod] = None
            print(f"  {label:12s}  —（未安装）")
    report["env"] = env
    report["modules"] = mods

    if mods["cv2"] is None:
        print("\n  !! 没装 opencv，抓图/识别不可用；先跑 tools/deps.py --install")
        report["ok"] = False
        return report

    # ② 窗口
    _section("② 游戏窗口")
    wins = list_candidate_windows(AZUR_PROMILIA)
    if not wins:
        print("  没有找到候选窗口。请启动游戏，并保持窗口化运行。")
        report["window"] = None
        report["ok"] = False
        return report
    for w in wins[:5]:
        print(f"  [{w.score:5.1f}] {w.describe()}")
        print(f"          {w.reason}")
    game = find_game_window(AZUR_PROMILIA)
    if game is None:
        print("  候选可信度都不够，无法锁定。")
        report["ok"] = False
        return report
    print(f"\n  已锁定: {game.describe()}")
    report["window"] = {
        "hwnd": game.hwnd, "pid": game.pid, "exe": game.exe_name,
        "title": game.title, "class": game.class_name,
        "client": list(game.client_size), "score": game.score,
    }

    # ③ 抓图
    _section("③ 抓图后端")
    from bso_gi.capture import AUTO_ORDER

    cap_results = []
    for cls in AUTO_ORDER:
        name = cls.__name__.replace("Backend", "").lower()
        if not cls.is_available():
            print(f"  {name:14s} 跳过（依赖缺失）")
            cap_results.append({"backend": name, "ok": False, "why": "依赖缺失", "fps": 0})
            continue
        try:
            import time as _t

            with cls(game.hwnd) as be:
                ok, why = be.validate()
                fps = 0.0
                if ok:
                    # 边抓边睡 8ms，避免 dxcam 缓存命中把帧率测虚高
                    t0 = _t.perf_counter()
                    n = 0
                    while _t.perf_counter() - t0 < 0.6:
                        be.grab()
                        n += 1
                        _t.sleep(0.008)
                    fps = n / (_t.perf_counter() - t0)
                print(f"  {name:14s} {'OK' if ok else 'FAIL':5s} {why:28s} {fps:6.0f} fps")
                cap_results.append({"backend": name, "ok": ok, "why": why, "fps": round(fps, 1)})
        except Exception as e:  # noqa: BLE001
            print(f"  {name:14s} FAIL  {e}")
            cap_results.append({"backend": name, "ok": False, "why": str(e), "fps": 0})
    report["capture"] = cap_results
    usable = [c for c in cap_results if c["ok"]]
    if usable:
        usable.sort(key=lambda c: c["fps"], reverse=True)
        print(f"\n  推荐: {usable[0]['backend']}")
    else:
        print("\n  !! 没有可用抓图后端。把游戏改成窗口化再试。")

    # ④ 输入
    _section("④ 输入后端")
    from bso_gi.input import probe_all

    probes = probe_all(game.hwnd)
    report["input"] = [{"backend": p.backend, "status": p.status, "detail": p.detail,
                        "latency_ms": round(p.latency_ms, 1)} for p in probes]
    for p in probes:
        mark = {"ok": "OK  ", "untested": "???  ", "failed": "FAIL"}.get(p.status, "    ")
        print(f"  {p.backend:14s} {mark} {p.detail}")

    # ⑤ 结论
    _section("⑤ 结论")
    ok_cap = bool(usable)
    ok_inp = any(p["status"] in ("ok", "untested") for p in report["input"])
    report["ok"] = ok_cap and ok_inp
    if ok_cap and ok_inp:
        print("  抓图与输入都有可用后端。下一步：")
        print("    python -m bso_gi probe-input        # 交互式确认输入真的生效")
        print("    python -m bso_gi collect --set main_hud")
    else:
        if not ok_cap:
            print("  · 抓图不通 → 游戏改窗口化 / 关掉全屏独占")
        if not ok_inp:
            print("  · 输入不通 → 换后端，或用管理员身份运行")
    return report


def main() -> int:
    print("=" * 68)
    print(" BsoGI doctor")
    print("=" * 68)
    try:
        report = run()
    except Exception:  # noqa: BLE001
        traceback.print_exc()
        return 2
    os.makedirs(os.path.join(ROOT, "logs"), exist_ok=True)
    path = os.path.join(ROOT, "logs", "doctor.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    print(f"\n报告已写入 {path}")
    return 0 if report.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
