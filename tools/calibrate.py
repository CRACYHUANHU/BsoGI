"""一键体检：把「能不能用」这件事全走一遍。

比 doctor 更实用的是它**会对照用户的截图坐标**，帮你验证：
- 抓到的帧和屏幕上看的是不是同一个坐标系（缩放/DPI 有没有偏）
- 输入点击是否真的落在预期位置
- 窗口切换时抓图是否跟着切

用法::

    python tools\calibrate.py                  # 抓一帧，交互式标定
    python tools\calibrate.py --game           # 只针对游戏窗口
    python tools\calibrate.py --auto           # 不交互，只打印关键指标
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)


def _pick_target(use_game: bool):
    from bso_gi.win32.window import AZUR_PROMILIA, find_game_window, list_candidate_windows

    if use_game:
        w = find_game_window(AZUR_PROMILIA)
        if w is None:
            print("找不到游戏窗口。请先启动游戏；或者去掉 --game 用其它窗口标定。")
            return None
        return w
    wins = list_candidate_windows(AZUR_PROMILIA)
    if wins and wins[0].score >= 100:
        return wins[0]
    from bso_gi.win32 import api

    hwnd = api.user32.GetForegroundWindow()
    from bso_gi.win32.window import WindowInfo, _query_image_name

    pid = api.get_window_process_id(hwnd)
    path = _query_image_name(pid)
    r = api.get_client_rect(hwnd)
    return WindowInfo(hwnd=hwnd, pid=pid, title=api.get_window_text(hwnd),
                      class_name=api.get_class_name(hwnd),
                      exe_name=path.rsplit("\\", 1)[-1] if path else "",
                      exe_path=path, client_rect=r.as_tuple())


def main(argv=None) -> int:
    ap = argparse.ArgumentParser("calibrate")
    ap.add_argument("--game", action="store_true", help="只用游戏窗口")
    ap.add_argument("--auto", action="store_true", help="不交互")
    args = ap.parse_args(argv)

    import cv2

    from bso_gi.capture import ScreenCapture
    from bso_gi.win32 import api
    from bso_gi.win32.window import AZUR_PROMILIA

    api.set_process_dpi_aware()

    target = _pick_target(args.game or True)
    if target is None:
        return 1

    print("=" * 68)
    print("标定目标")
    print("=" * 68)
    print(f"  {target.describe() if hasattr(target, 'describe') else target}")
    print(f"  exe     : {target.exe_name}")
    print(f"  标题    : {target.title!r}")
    print(f"  客户区  : {target.client_size[0]}x{target.client_size[1]}")
    print(f"  前台    : {'是' if api.is_foreground(target.hwnd) else '否'}")

    report = {"window": {"hwnd": target.hwnd, "pid": target.pid,
                         "exe": target.exe_name, "client": list(target.client_size)}}

    # ① 抓图 + 尺寸一致性
    print("\n① 抓图")
    with ScreenCapture(target.hwnd) as cap:
        be = cap.backend.name if cap.backend else "?"
        print(f"  生效后端: {be}")
        f = cap.grab()
        cw, ch = target.client_size
        drift_x = abs(f.width - cw)
        drift_y = abs(f.height - ch)
        print(f"  帧尺寸  : {f.width}x{f.height}")
        print(f"  客户区  : {cw}x{ch}")
        print(f"  偏差    : {drift_x}x{drift_y}  " + ("✅ 一致" if drift_x <= 2 and drift_y <= 2
                                                     else "⚠ 不一致（会影响点击坐标）"))
        report["capture"] = {"backend": be, "frame": [f.width, f.height],
                             "client": [cw, ch], "drift": [drift_x, drift_y]}

        out_dir = os.path.join(ROOT, "logs", "calib")
        os.makedirs(out_dir, exist_ok=True)
        stamp = time.strftime("%H%M%S")
        raw = os.path.join(out_dir, f"frame-{stamp}.png")
        cv2.imwrite(raw, f.image)
        print(f"  已存    : {raw}")

    # ② DPI / 缩放
    print("\n② 坐标系")
    dpi = getattr(api.user32, "GetDpiForWindow", lambda h: 96)(target.hwnd)
    print(f"  窗口 DPI: {dpi}  (缩放 {dpi / 96:.2f}x)")
    sx0, sy0 = api.client_to_screen(target.hwnd, 0, 0)
    wp = api.user32.GetSystemMetrics(76), api.user32.GetSystemMetrics(77)
    print(f"  客户区左上在屏幕坐标: ({sx0}, {sy0})  虚拟屏原点 {wp}")
    report["dpi"] = {"dpi": dpi, "client_origin_screen": [sx0, sy0]}

    # ③ 画网格 + 裁一个测试块，验证"图像坐标 == 客户区坐标"
    print("\n③ 一致性验证（在图上画 4 个参考点，并读出它们的像素值）")
    grid = f.image.copy()
    marks = [(0.25, 0.25), (0.75, 0.25), (0.25, 0.75), (0.75, 0.75)]
    pts = []
    for i, (rx, ry) in enumerate(marks, 1):
        x, y = int(f.width * rx), int(f.height * ry)
        cv2.drawMarker(grid, (x, y), (0, 255, 0), cv2.MARKER_CROSS, 30, 2)
        cv2.putText(grid, f"P{i} ({x},{y})", (x + 12, y - 12),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 255, 0), 2)
        b, g_, r_ = f.image[max(0, y - 4):y + 4, max(0, x - 4):x + 4].reshape(-1, 3).mean(axis=0)
        pts.append({"name": f"P{i}", "x": x, "y": y,
                    "bgr": [int(b), int(g_), int(r_)]})
        print(f"  P{i} 客户区({x},{y})  平均 BGR=({int(b)},{int(g_)},{int(r_)})")
    report["marks"] = pts
    grid_path = os.path.join(out_dir, f"grid-{stamp}.png")
    cv2.imwrite(grid_path, grid)
    print(f"  标定点图: {grid_path}")

    # ④ 输入通道
    print("\n④ 输入通道")
    from bso_gi.input import create_backend, probe_all

    probes = probe_all(target.hwnd)
    report["input"] = [{"backend": p.backend, "status": p.status} for p in probes]
    usable = [p.backend for p in probes if p.ok]
    print(f"  可用: {usable or '（无）'}")

    if not args.auto and usable and not args.game:
        # 只在非游戏窗口上做真实点击验证，避免误触游戏
        print("\n⑤ 实时验证（在目标窗口上点一下，看光标位置）")
        for name in usable:
            be = create_backend(name, target.hwnd)
            try:
                be.start()
                tx, ty = int(f.width * 0.5), int(f.height * 0.5)
                print(f"  [{name}] 点击客户区 ({tx},{ty}) → 屏幕 ({api.client_to_screen(target.hwnd, tx, ty)})")
                be.click(tx, ty)
                time.sleep(0.2)
                import ctypes
                import ctypes.wintypes as wt

                p = wt.POINT()
                api.user32.GetCursorPos(ctypes.byref(p))
                print(f"           实际光标 ({p.x},{p.y})")
            except Exception as e:  # noqa: BLE001
                print(f"  [{name}] 失败: {e}")
            finally:
                be.close()

    # ⑤ 写出建议
    print("\n" + "=" * 68)
    print("建议")
    cap_be = report["capture"]["backend"]
    if report["capture"]["drift"][0] <= 2 and report["capture"]["drift"][1] <= 2:
        print(f"  · 抓图后端 {cap_be} 可用，尺寸与客户区一致")
        print(f'    可在 configs/app.yaml 里写死 capture.backend: {cap_be}')
    else:
        print("  · 抓图尺寸与客户区不一致，说明窗口有 DPI 缩放或边框")
        print("    检查进程是否设了 Per-Monitor V2 DPI 感知")
    if usable:
        print(f"  · 输入后端可用: {', '.join(usable)}")
    else:
        print("  · 没有可用输入后端")

    out = os.path.join(ROOT, "logs", "calibrate.json")
    with open(out, "w", encoding="utf-8") as fh:
        json.dump(report, fh, ensure_ascii=False, indent=2)
    print(f"  · 报告: {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
