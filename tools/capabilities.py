"""环境能力矩阵：一次把所有能力实测一遍，输出"这台机器现在能做什么"。

和 `doctor` 的区别：doctor 关注"窗口/后端选哪个"，
这个关注"哪些功能可用、哪些被降级、降级原因是什么"，
并把它写成 `logs/capabilities.json` 给后续排查用。

输出分四块：
- **运行时**：Python / 依赖 / 权限
- **抓图**：每个后端的可用性与帧率
- **输入**：每个后端的能力表与探测结论
- **识别**：模板匹配 / 颜色 / OCR 引擎 / 各引擎耗时

用法::

    python tools/capabilities.py
    python tools/capabilities.py --json
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)


def collect() -> dict:
    import importlib

    from bso_gi.config import AppConfig
    from bso_gi.win32 import api

    api.set_process_dpi_aware()
    cfg = AppConfig.load()
    caps: dict = {"runtime": {}, "capture": {}, "input": {}, "vision": {}, "config": {}}

    # ── 运行时 ──────────────────────────────────────────────────────────
    caps["runtime"]["python"] = sys.version.split()[0]
    caps["runtime"]["exe"] = sys.executable
    caps["runtime"]["elevated"] = api.is_process_elevated()
    mods = {}
    for m in ("cv2", "numpy", "yaml", "psutil", "mss", "dxcam", "vgamepad",
              "onnxruntime", "pynput"):
        try:
            mod = importlib.import_module(m)
            mods[m] = getattr(mod, "__version__", "ok")
        except ImportError:
            mods[m] = None
    caps["runtime"]["modules"] = mods

    # ── 抓图 ────────────────────────────────────────────────────────────
    from bso_gi.capture import AUTO_ORDER
    from bso_gi.win32.window import AZUR_PROMILIA, find_game_window

    game = find_game_window(AZUR_PROMILIA)
    if game:
        target_hwnd = game.hwnd
        caps["capture"]["target"] = {"exe": game.exe_name, "client": list(game.client_size),
                                     "score": game.score}
    else:
        # 没有游戏窗口时拿当前前台窗口当靶子；**前台也可能是没有**（后台进程、
        # 窗口切换瞬间），这时直接跳过抓图/输入探测，而不是让 int(None) 炸掉
        target_hwnd = api.user32.GetForegroundWindow()
        if target_hwnd:
            caps["capture"]["target"] = {"note": "没找到游戏窗口，用当前前台窗口测",
                                         "hwnd": int(target_hwnd)}
        else:
            caps["capture"]["target"] = {"note": "没有游戏窗口也没有前台窗口，跳过探测"}
            caps["capture"]["backends"] = {"note": "跳过"}
            caps["input"]["backends"] = {"note": "跳过"}
            return caps
    cap_rows = {}
    for cls in AUTO_ORDER:
        name = cls.__name__.replace("Backend", "").lower()
        if not cls.is_available():
            cap_rows[name] = {"available": False, "reason": "依赖缺失"}
            continue
        try:
            with cls(target_hwnd) as be:
                ok, why = be.validate()
                fps = 0.0
                if ok:
                    t0 = time.perf_counter()
                    n = 0
                    while time.perf_counter() - t0 < 0.5:
                        be.grab()
                        n += 1
                        time.sleep(0.008)
                    fps = n / (time.perf_counter() - t0)
                cap_rows[name] = {"available": True, "valid": ok, "why": why,
                                  "fps": round(fps, 1)}
        except Exception as e:  # noqa: BLE001
            cap_rows[name] = {"available": True, "valid": False, "why": str(e)[:80]}
    caps["capture"]["backends"] = cap_rows
    best = [k for k, v in cap_rows.items() if v.get("valid")]
    caps["capture"]["usable"] = best
    if best:
        best.sort(key=lambda k: cap_rows[k].get("fps", 0), reverse=True)
        caps["capture"]["recommended"] = best[0]

    # ── 输入 ────────────────────────────────────────────────────────────
    from bso_gi.input import BACKEND_NAMES, probe_all

    probe_rows = {}
    for p in probe_all(target_hwnd):
        cls = BACKEND_NAMES[p.backend]
        caps_row = cls.capabilities
        probe_rows[p.backend] = {
            "available": True,
            "probe": p.status,
            "latency_ms": round(p.latency_ms, 1),
            "detail": p.detail,
            "capabilities": sorted(k for k, v in caps_row.__dict__.items() if v),
        }
    for name, cls in BACKEND_NAMES.items():
        if name not in probe_rows:
            probe_rows[name] = {"available": cls.is_available(), "probe": "unavailable"}
    caps["input"]["backends"] = probe_rows
    caps["input"]["usable"] = [k for k, v in probe_rows.items() if v.get("probe") in ("ok", "untested")]

    # ── 识别 ────────────────────────────────────────────────────────────
    vision: dict = {}
    try:
        import cv2
        import numpy as np

        from bso_gi.capture.frame import Frame
        from bso_gi.vision.match import match_template

        tpl = np.full((40, 100, 3), 200, np.uint8)
        img = np.full((400, 600, 3), 40, np.uint8)
        img[150:190, 250:350] = tpl
        t0 = time.perf_counter()
        for _ in range(10):
            match_template(Frame(image=img), tpl, threshold=0.9)
        vision["template_ms"] = round((time.perf_counter() - t0) * 100, 2)
        vision["template_ok"] = True
    except Exception as e:  # noqa: BLE001
        vision["template_ok"] = False
        vision["template_error"] = str(e)[:80]

    try:
        from bso_gi.vision.ocr import Ocr, find_ppocr_model

        t0 = time.perf_counter()
        o = Ocr()
        vision["ocr_init_ms"] = round((time.perf_counter() - t0) * 1000, 0)
        vision["ocr_engine"] = o.name
        vision["ocr_real"] = o.is_real
        vision["ocr_model_dir"] = find_ppocr_model()
        if o.is_real:
            import cv2
            import numpy as np

            from bso_gi.capture.frame import Frame

            canvas = np.full((120, 500, 3), 240, np.uint8)
            cv2.putText(canvas, "ABCD 1234", (12, 80), cv2.FONT_HERSHEY_SIMPLEX, 1.5,
                        (20, 20, 20), 3, cv2.LINE_AA)
            t0 = time.perf_counter()
            res = o.read(Frame(image=canvas), min_conf=0.3)
            vision["ocr_full_ms"] = round((time.perf_counter() - t0) * 1000, 0)
            vision["ocr_sample"] = [r.text for r in res][:3]
            t0 = time.perf_counter()
            o.read(Frame(image=canvas), (0, 0, 200, 60), min_conf=0.3)
            vision["ocr_region_ms"] = round((time.perf_counter() - t0) * 1000, 0)
    except Exception as e:  # noqa: BLE001
        vision["ocr_engine"] = "none"
        vision["ocr_error"] = str(e)[:80]
    caps["vision"] = vision

    # 推理设备：真探测，别信 get_available_providers()
    try:
        from bso_gi.vision.device import describe, pick_providers

        caps["vision"]["providers_listed"] = __import__("onnxruntime").get_available_providers()
        caps["vision"]["providers_used"] = pick_providers()
        caps["vision"]["device_note"] = describe()
    except Exception as e:  # noqa: BLE001
        caps["vision"]["device_error"] = str(e)[:80]

    # ── 配置 ────────────────────────────────────────────────────────────
    from bso_gi.tasks.registry import all_tasks

    caps["config"] = {
        "capture_backend": cfg.capture.backend,
        "input_backend": cfg.input.backend,
        "ocr_engine": cfg.ocr.engine,
        "hotkeys": {
            "start": cfg.hotkey.start, "stop": cfg.hotkey.stop,
            "pause": cfg.hotkey.pause, "screenshot": cfg.hotkey.screenshot,
        },
        "tasks": sorted(all_tasks()),
    }
    return caps


def main(argv=None) -> int:
    ap = argparse.ArgumentParser("capabilities", description="环境能力矩阵")
    ap.add_argument("--json", action="store_true", help="输出 JSON")
    args = ap.parse_args(argv)

    caps = collect()

    if args.json:
        print(json.dumps(caps, ensure_ascii=False, indent=2))
    else:
        rt = caps["runtime"]
        print("=" * 68)
        print(f" 环境能力矩阵   Python {rt['python']}")
        print("=" * 68)
        print(f" 管理员权限: {'是' if rt['elevated'] else '否'}")
        print(" 依赖:")
        for m, v in rt["modules"].items():
            print(f"   {'✓' if v else '·'} {m:14s} {v or '未安装'}")

        print("\n 抓图后端:")
        for name, row in caps["capture"]["backends"].items():
            if not row.get("available"):
                print(f"   · {name:12s} 依赖缺失")
            elif row.get("valid"):
                print(f"   ✓ {name:12s} {row['fps']:6.1f} fps")
            else:
                print(f"   ✗ {name:12s} {row.get('why', '')[:40]}")
        if caps["capture"].get("recommended"):
            print(f"   推荐: {caps['capture']['recommended']}")

        print("\n 输入后端:")
        for name, row in caps["input"]["backends"].items():
            if not row.get("available"):
                print(f"   · {name:12s} 依赖缺失")
                continue
            mark = {"ok": "✓", "untested": "?", "failed": "✗"}.get(row.get("probe"), "?")
            caps_str = ", ".join(row.get("capabilities", [])[:5])
            print(f"   {mark} {name:12s} {row.get('probe', ''):9s} {caps_str}")

        v = caps["vision"]
        print("\n 识别:")
        if v.get("template_ok"):
            print(f"   ✓ 模板匹配    单次 {v['template_ms']} ms（600x400 图）")
        else:
            print(f"   ✗ 模板匹配    {v.get('template_error', '')}")
        print(f"   {'✓' if v.get('ocr_real') else '·'} OCR 引擎     {v.get('ocr_engine', 'none')}"
              f"（真实 OCR={v.get('ocr_real', False)}）")
        if v.get("ocr_full_ms"):
            print(f"     全屏识别   {v['ocr_full_ms']} ms")
            print(f"     区域识别   {v.get('ocr_region_ms')} ms")
            print(f"     样例       {v.get('ocr_sample')}")

        print("\n 任务:", ", ".join(caps["config"]["tasks"]))
        hk = caps["config"]["hotkeys"]
        print(f" 热键: {hk['start']} 开始 / {hk['stop']} 停止 / {hk['pause']} 暂停 / {hk['screenshot']} 截图")
        print("=" * 68)

    out = os.path.join(ROOT, "logs", "capabilities.json")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, "w", encoding="utf-8") as f:
        json.dump(caps, f, ensure_ascii=False, indent=2)
    if not args.json:
        print(f"报告: {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
