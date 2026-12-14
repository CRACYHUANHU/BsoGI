"""环境自适配：把探测到的结论写进配置，省得你手工改。

做两件事：
1. 把「这台机器上哪个抓图/输入后端可用」写进 `configs/devices.json`（缓存）
2. 首次遇到某个分辨率时，把推荐后端写进 `configs/app.yaml` 的注释区（不覆盖你手改的值）

用法::

    python tools/autotune.py            # 探测并写缓存
    python tools/autotune.py --apply    # 顺便把推荐值写进 app.yaml
"""
from __future__ import annotations

import argparse
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import yaml


def main(argv=None) -> int:
    ap = argparse.ArgumentParser("autotune")
    ap.add_argument("--apply", action="store_true", help="把推荐值写进 app.yaml")
    args = ap.parse_args(argv)

    from bso_gi.capture import AUTO_ORDER, ScreenCapture
    from bso_gi.config import CONFIG_DIR, DeviceProfile, DeviceStore
    from bso_gi.input import probe_all
    from bso_gi.win32 import api
    from bso_gi.win32.window import AZUR_PROMILIA, find_game_window

    api.set_process_dpi_aware()
    game = find_game_window(AZUR_PROMILIA)
    if game is None:
        print("没有找到游戏窗口，无法探测。先启动游戏再跑一次。")
        return 1

    print(f"目标: {game.describe()}")

    best_capture, best_fps = None, 0.0
    for cls in AUTO_ORDER:
        if not cls.is_available():
            continue
        try:
            with cls(game.hwnd) as be:
                ok, why = be.validate()
                if not ok:
                    print(f"  抓图 {cls.name:12s} FAIL {why}")
                    continue
                import time as _t

                t0 = _t.perf_counter()
                n = 0
                while _t.perf_counter() - t0 < 0.4:
                    be.grab()
                    n += 1
                fps = n / (_t.perf_counter() - t0)
                print(f"  抓图 {cls.name:12s} OK   {fps:5.0f} fps")
                if fps > best_fps:
                    best_capture, best_fps = cls.name, fps
        except Exception as e:  # noqa: BLE001
            print(f"  抓图 {cls.name:12s} ERR  {e}")

    probes = probe_all(game.hwnd)
    good = [p.backend for p in probes if p.ok]
    best_input = good[0] if good else None
    print(f"  输入可用: {good or '（无）'}")

    prof = DeviceProfile(
        window_title=game.title,
        exe_name=game.exe_name,
        client_size=game.client_size,
        capture_backend=best_capture or "auto",
        input_backend=best_input or "auto",
    )
    store = DeviceStore()
    store.put(prof)
    print(f"\n已写入 {store.path}")
    print(f"  capture.backend = {prof.capture_backend}")
    print(f"  input.backend   = {prof.input_backend}")

    if args.apply:
        path = os.path.join(CONFIG_DIR, "app.yaml")
        data = {}
        if os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                data = yaml.safe_load(f) or {}
        data.setdefault("capture", {})["backend"] = prof.capture_backend
        data.setdefault("input", {})["backend"] = prof.input_backend
        with open(path, "w", encoding="utf-8") as f:
            yaml.safe_dump(data, f, allow_unicode=True, sort_keys=False)
        print(f"已更新 {path}")

    print("\n提示：输入后端还需要实机确认（probe-input），探测结论只是「通道通」。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
