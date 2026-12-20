"""小地图底图采集：一边走一边拍，拼成一张大底图。

用法::

    python tools/map_learn.py                   # 抓游戏窗口，边走边自动采样
    python tools/map_learn.py --interval 0.5    # 采样间隔
    python tools/map_learn.py --out maps/main_area.npz

流程：
1. 每 `interval` 秒抓一帧，按 `region` 裁出小地图
2. 和已有的样本做比对：**画面变化够大**（说明走到了新地方）才存
3. 按 Esc 或到时停止，自动拼图、保存底图 + 配置

为什么"要变化才存"：同一条街上站着不动拍 100 张，拼图时全是重复帧，
对特征匹配没有帮助，还拖慢加载。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)


def _diff(a, b) -> float:
    import numpy as np

    if a is None or b is None or a.shape != b.shape:
        return 255.0
    return float(np.abs(a.astype(np.int16) - b.astype(np.int16)).mean())


def main(argv=None) -> int:
    ap = argparse.ArgumentParser("map-learn", description="采集小地图底图")
    ap.add_argument("--region", default="24,24,200,200",
                    help="小地图区域 x,y,w,h（客户区坐标）")
    ap.add_argument("--interval", type=float, default=0.6, help="采样间隔秒")
    ap.add_argument("--seconds", type=float, default=180, help="最长采集时长")
    ap.add_argument("--change", type=float, default=6.0,
                    help="画面变化超过这个值才存（0 = 每帧都存）")
    ap.add_argument("--max-samples", type=int, default=120)
    ap.add_argument("--out", default=os.path.join(ROOT, "maps", "main_area.npz"))
    ap.add_argument("--raw-dir", default=os.path.join(ROOT, "maps", "_samples"))
    ap.add_argument("--circular", action="store_true", help="小地图是圆形时加遮罩")
    ap.add_argument("--name", default="", help="底图/路线引用的名字（默认取 --out 文件名）")
    ap.add_argument("--map-dir", default="", help="WorldMap 目录（默认 maps/<name>）")
    ap.add_argument("--origin-x", type=float, default=0.0,
                    help="底图像素 (0,0) 对应的世界坐标 X（米）")
    ap.add_argument("--origin-y", type=float, default=0.0,
                    help="底图像素 (0,0) 对应的世界坐标 Y（米）")
    ap.add_argument("--meters-per-pixel", type=float, default=1.0,
                    help="底图 1 像素 = 多少米")
    ap.add_argument("--rotation", type=float, default=0.0,
                    help="底图相对世界坐标的旋转（顺时针，度；建网格要求 0）")
    args = ap.parse_args(argv)

    import cv2

    from bso_gi.capture import ScreenCapture
    from bso_gi.navigation.worldmap import MapCalibration, WorldMap
    from bso_gi.vision.minimap import MinimapConfig, MiniMapLocator, save_samples, stitch
    from bso_gi.win32 import api
    from bso_gi.win32.window import AZUR_PROMILIA, find_game_window

    api.set_process_dpi_aware()
    game = find_game_window(AZUR_PROMILIA)
    if game is None:
        print("找不到游戏窗口。先启动游戏。")
        return 1

    region = tuple(int(v) for v in args.region.split(","))
    if len(region) != 4:
        print("--region 要 4 个数：x,y,w,h")
        return 1

    cfg = MinimapConfig(region=region, circular_mask=args.circular)
    samples = []
    last = None
    print(f"开始采集：每 {args.interval}s 抓一次，变化 > {args.change} 才存。按 Esc 停止。")
    print("（现在切到游戏窗口，走过去、绕一圈，让地图覆盖你要自动化的区域）")

    with ScreenCapture(game.hwnd) as cap:
        print(f"抓图后端: {cap.backend.name if cap.backend else '?'}")
        # 用定位器的 crop 逻辑（临时构造一个不需要底图的伪对象）
        class _Cropper:
            pass

        cropper = _Cropper()
        cropper.cfg = cfg
        cropper.crop = MiniMapLocator.crop.__get__(cropper, _Cropper)

        t0 = time.time()
        while time.time() - t0 < args.seconds:
            if api.user32.GetAsyncKeyState(0x1B) & 0x8000:  # Esc
                print("\n收到 Esc，停止。")
                break
            frame = cap.grab()
            patch = cropper.crop(frame)
            if patch is None:
                time.sleep(args.interval)
                continue
            d = _diff(last, patch)
            if d >= args.change:
                samples.append(copy_patch(patch))
                last = patch
                print(f"  [{len(samples):3d}] 变化 {d:5.2f}  已存")
                if len(samples) >= args.max_samples:
                    print("达到采样上限，停止。")
                    break
            time.sleep(max(0.0, args.interval - 0.05))

    if not samples:
        print("没采到样本。可能小地图区域不对（--region），或画面一直没变化。")
        return 1

    print(f"\n共 {len(samples)} 张样本，开始拼图……")
    save_samples(samples, args.raw_dir)
    big = stitch(samples)
    if big is None:
        print("拼接失败。")
        return 1

    cfg2 = MinimapConfig(region=region, circular_mask=args.circular)
    loc = MiniMapLocator(big, cfg2)
    os.makedirs(os.path.dirname(args.out) or ".", exist_ok=True)
    loc.save(args.out)
    cv2.imwrite(os.path.join(os.path.dirname(args.out), "map_preview.png"), big)

    name = args.name or os.path.splitext(os.path.basename(args.out))[0]
    map_dir = args.map_dir or os.path.join(ROOT, "maps", name)
    cal = MapCalibration(origin_x=args.origin_x, origin_y=args.origin_y,
                         meters_per_pixel=args.meters_per_pixel,
                         rotation_deg=args.rotation)
    WorldMap(name, big, cfg2, calibration=cal).save(map_dir)

    meta = {
        "region": region,
        "samples": len(samples),
        "map_size": [big.shape[1], big.shape[0]],
        "features": len(loc.kp_base),
        "detector": "SIFT" if loc._use_sift else "ORB",
        "out": args.out,
        "name": name,
        "map_dir": map_dir,
        "calibration": cal.to_dict(),
    }
    with open(os.path.splitext(args.out)[0] + ".json", "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=2)

    print(f"底图: {args.out}  {big.shape[1]}x{big.shape[0]}")
    print(f"特征点: {len(loc.kp_base)}（{'SIFT' if loc._use_sift else 'ORB'}）")
    print(f"预览: {os.path.join(os.path.dirname(args.out), 'map_preview.png')}")
    print(f"样本: {args.raw_dir}")
    print(f"WorldMap 目录: {map_dir}（标定 origin=({cal.origin_x}, {cal.origin_y}) "
          f"米/像素={cal.meters_per_pixel} 旋转={cal.rotation_deg}°）")
    print("\n之后在任务里可以这样定位：")
    print(f'  loc = MiniMapLocator.load(r"{args.out}")')
    print("  pose = loc.locate(frame)")
    print(f'  # 或走 WorldMap：wmap = WorldMap.load(r"{map_dir}"); wmap.locate(frame)')
    return 0


def copy_patch(patch):
    return patch.copy()


if __name__ == "__main__":
    sys.exit(main())
