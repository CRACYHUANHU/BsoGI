"""一次性整备脚本：按顺序给一个界面拍一堆样板，供模板匹配使用。

用法（先把游戏切到要采集的界面，然后运行）::

    python -m bso_gi.collect --set main_hud --count 3

它会做的事：
1. 找到游戏窗口
2. 建好抓图
3. 连续抓 ``count`` 帧，存成 ``templates/_raw/main_hud_0.png`` 等
4. 打印每帧的尺寸与后端信息，方便判断抓图是否正常

采集完之后用 ``python -m bso_gi.collect --crop`` 打开一个简易裁剪器，
从原始截图里框选出要当模板的小图。——但裁剪器是 GUI 的活，
这里先提供命令行裁剪（给定框坐标即可）。
"""
from __future__ import annotations

import argparse
import os
import sys
import time

from .capture import ScreenCapture
from .config import ROOT, ensure_dirs
from .logger import setup_logging
from .win32 import api
from .win32.window import AZUR_PROMILIA, find_game_window, list_candidate_windows


def _report_windows() -> int:
    print("=" * 78)
    print("候选窗口（按可信度排序）：")
    wins = list_candidate_windows(AZUR_PROMILIA)
    if not wins:
        print("  （没有找到任何可能的游戏窗口）")
        print("  提示：确认游戏已经启动并处于窗口化 / 无边框窗口模式")
        return 1
    for w in wins:
        print(f"  [{w.score:5.1f}] {w.describe()}")
        print(f"          匹配原因: {w.reason}")
    return 0


def _grab_set(hwnd: int, name: str, count: int, interval: float, out_dir: str) -> int:
    import cv2

    os.makedirs(out_dir, exist_ok=True)
    with ScreenCapture(hwnd) as cap:
        be = cap.backend
        print(f"抓图后端: {be.name if be else '?'}")
        fps = cap.measure_fps(0.5)
        print(f"抓图速度: {fps:.1f} fps")
        frames = []
        for i in range(count):
            f = cap.grab()
            path = os.path.join(out_dir, f"{name}_{i}.png")
            cv2.imwrite(path, f.image)
            frames.append(f)
            print(f"  已保存 {path}  ({f.width}x{f.height}, 空白={f.is_blank()})")
            if f.is_blank():
                print("  !! 这一帧是空白的，抓图后端可能不适用于当前游戏设置")
            if i < count - 1:
                time.sleep(interval)
        if len(frames) >= 2:
            import numpy as np

            diffs = [
                float(np.abs(frames[i].image.astype(np.int16) - frames[i - 1].image.astype(np.int16)).mean())
                for i in range(1, len(frames))
            ]
            print(f"帧间平均差异: {[round(d, 2) for d in diffs]}"
                  "（接近 0 说明画面没变化，正常；异常大说明画面在动）")
    return 0


def _crop(src: str, box: str, out: str) -> int:
    import cv2

    img = cv2.imread(src)
    if img is None:
        print(f"读不到 {src}")
        return 1
    x, y, w, h = (int(v) for v in box.split(","))
    crop = img[y:y + h, x:x + w]
    if crop.size == 0:
        print(f"裁剪区域越界: 图像 {img.shape[1]}x{img.shape[0]}，请求 ({x},{y},{w},{h})")
        return 1
    cv2.imwrite(out, crop)
    print(f"已保存 {out}  ({w}x{h})")
    return 0


def main(argv: list[str] | None = None) -> int:
    ensure_dirs()
    setup_logging(level="INFO", log_dir=os.path.join(ROOT, "logs"), prefix="collect")
    api.set_process_dpi_aware()

    ap = argparse.ArgumentParser("BsoGI-collect", description="模板采集工具")
    ap.add_argument("--list", action="store_true", help="只列出候选窗口")
    ap.add_argument("--hwnd", type=lambda s: int(s, 0), help="直接指定窗口句柄")
    ap.add_argument("--set", dest="set_name", help="采集批次名，如 main_hud")
    ap.add_argument("--count", type=int, default=3, help="采集张数")
    ap.add_argument("--interval", type=float, default=0.4, help="采集间隔秒")
    ap.add_argument("--out", default=os.path.join(ROOT, "templates", "_raw"), help="输出目录")
    ap.add_argument("--crop", help="裁剪模式：源图路径")
    ap.add_argument("--box", help="裁剪框 x,y,w,h")
    ap.add_argument("--to", help="裁剪输出路径")
    args = ap.parse_args(argv)

    if args.crop:
        if not args.box or not args.to:
            ap.error("--crop 需要同时给 --box 和 --to")
        return _crop(args.crop, args.box, args.to)

    rc = _report_windows()
    hwnd = args.hwnd
    if hwnd is None:
        w = find_game_window()
        if w is None:
            print("\n没有找到游戏窗口，无法采集。")
            return 1
        hwnd = w.hwnd
    print(f"\n使用窗口 hwnd=0x{hwnd:X}")

    if args.set_name:
        return _grab_set(hwnd, args.set_name, args.count, args.interval, args.out)
    return rc


if __name__ == "__main__":
    sys.exit(main())
