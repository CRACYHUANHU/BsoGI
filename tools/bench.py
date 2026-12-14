"""性能基准：给关键路径量时间，结果写 logs/bench.json。

用途：改完代码之后确认没把哪条路弄慢，或者排查"为什么任务跑得慢"。

用法::

    python tools/bench.py              # 跑全部
    python tools/bench.py --repeat 5   # 每项多跑几次取最快
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)


def _timeit(fn, repeat: int = 3) -> float:
    """跑 repeat 次取最快，单位 ms。"""
    best = float("inf")
    for _ in range(repeat):
        t = time.perf_counter()
        fn()
        best = min(best, (time.perf_counter() - t) * 1000)
    return round(best, 2)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser("bench", description="关键路径性能基准")
    ap.add_argument("--repeat", type=int, default=3)
    args = ap.parse_args(argv)

    import cv2
    import numpy as np

    from bso_gi.capture.frame import Frame
    from bso_gi.vision.colors import HSV_BLUE, bar_fill_ratio, find_color_blobs
    from bso_gi.vision.match import TemplateSpec, find_one, make_scale_range, match_template

    results: dict = {}
    rep = args.repeat
    print("=" * 60)
    print(f" 性能基准（每项跑 {rep} 次取最快）")
    print("=" * 60)

    # ── 模板匹配 ────────────────────────────────────────────────────────
    print("\n[模板匹配]")
    sizes = [(640, 480), (1280, 720), (1920, 1080)]
    for w, h in sizes:
        img = np.random.randint(0, 255, (h, w, 3), dtype=np.uint8)
        tpl = np.random.randint(0, 255, (60, 160, 3), dtype=np.uint8)
        img[100:160, 100:260] = tpl
        frame = Frame(image=img)
        ms = _timeit(lambda: match_template(frame, tpl, threshold=0.9), rep)
        results[f"template_{w}x{h}"] = ms
        print(f"  {w:4d}x{h:<4d}  单倍率 {ms:7.2f} ms")

    # 多倍率（5 档）
    img = np.random.randint(0, 255, (1080, 1920, 3), dtype=np.uint8)
    tpl = np.random.randint(0, 255, (48, 140, 3), dtype=np.uint8)
    img[300:348, 300:440] = tpl
    frame = Frame(image=img)
    ms = _timeit(lambda: match_template(frame, tpl, threshold=0.8,
                                        scales=make_scale_range(0.85, 1.15, 5)), rep)
    results["template_1920x1080_multiscale5"] = ms
    print(f"  1920x1080 多倍率5档 {ms:7.2f} ms")

    # ── 颜色 ────────────────────────────────────────────────────────────
    print("\n[颜色识别]")
    img = np.random.randint(20, 60, (1080, 1920, 3), dtype=np.uint8)
    cv2.rectangle(img, (100, 100), (400, 200), (230, 140, 40), -1)
    frame = Frame(image=img)
    ms = _timeit(lambda: find_color_blobs(frame, HSV_BLUE[0], HSV_BLUE[1], min_area=200), rep)
    results["color_blobs_1920x1080"] = ms
    print(f"  色块检测 1920x1080   {ms:7.2f} ms")

    bar = np.zeros((20, 800, 3), np.uint8)
    cv2.rectangle(bar, (0, 4), (500, 15), (0, 255, 0), -1)
    bf = Frame(image=bar)
    ms = _timeit(lambda: bar_fill_ratio(bf, (0, 0, 800, 20), (40, 90, 80), (85, 255, 255)), rep)
    results["bar_fill_ratio"] = ms
    print(f"  血条比例（800px）    {ms:7.2f} ms")

    # ── OCR ─────────────────────────────────────────────────────────────
    print("\n[OCR]")
    from bso_gi.vision.ocr import Ocr

    t0 = time.perf_counter()
    ocr = Ocr()
    init_ms = (time.perf_counter() - t0) * 1000
    results["ocr_init"] = round(init_ms, 0)
    print(f"  引擎: {ocr.name}（真实 OCR={ocr.is_real}）")
    print(f"  初始化               {init_ms:7.0f} ms")

    if ocr.is_real:
        canvas = np.full((120, 500, 3), 240, np.uint8)
        cv2.putText(canvas, "ABCD 1234 测试", (12, 80), cv2.FONT_HERSHEY_SIMPLEX,
                    1.4, (20, 20, 20), 3, cv2.LINE_AA)
        cf = Frame(image=canvas)
        ms = _timeit(lambda: ocr.read(cf, min_conf=0.3), rep)
        results["ocr_small"] = ms
        print(f"  小图 500x120         {ms:7.2f} ms")

        for w, h in ((640, 360), (1280, 720), (1600, 1027)):
            big = np.random.randint(20, 60, (h, w, 3), dtype=np.uint8)
            cv2.putText(big, "hp 1234", (40, 80), cv2.FONT_HERSHEY_SIMPLEX,
                        1.4, (240, 240, 240), 3, cv2.LINE_AA)
            bfr = Frame(image=big)
            ms = _timeit(lambda f=bfr: ocr.read(f, min_conf=0.4), max(1, rep - 1))
            results[f"ocr_{w}x{h}"] = ms
            print(f"  全屏 {w:4d}x{h:<4d}      {ms:7.2f} ms")

        # 区域 OCR 才是实际用法
        bfr = Frame(image=np.random.randint(20, 60, (1027, 1600, 3), dtype=np.uint8))
        ms = _timeit(lambda: ocr.read(bfr, (40, 40, 300, 80), min_conf=0.3), rep)
        results["ocr_region"] = ms
        print(f"  区域 300x80          {ms:7.2f} ms")

    # ── 抓图 ────────────────────────────────────────────────────────────
    print("\n[抓图]")
    try:
        import ctypes

        from bso_gi.capture import ScreenCapture

        hwnd = ctypes.windll.user32.GetForegroundWindow()
        cap = ScreenCapture(hwnd)
        cap.start()
        be = cap.backend.name if cap.backend else "?"
        ms = _timeit(lambda: cap.grab(), rep)
        results["capture_grab"] = ms
        print(f"  后端 {be:12s}      {ms:7.2f} ms/帧")
        cap.stop()
    except Exception as e:  # noqa: BLE001
        print(f"  跳过（{str(e)[:50]}）")

    # ── 汇总 ────────────────────────────────────────────────────────────
    print("\n" + "=" * 60)
    slow = [k for k, v in results.items() if isinstance(v, (int, float)) and v > 200]
    if slow:
        print("超过 200ms 的项：" + ", ".join(f"{k}={results[k]}ms" for k in slow))
    else:
        print("所有项都在 200ms 以内。")

    out = os.path.join(ROOT, "logs", "bench.json")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, "w", encoding="utf-8") as f:
        json.dump(results, f, ensure_ascii=False, indent=2)
    print(f"结果: {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
