"""回放录制好的操作序列。

读 `tools/record.py` 产出的 JSON，按时间轴重放点击/按键。
默认带"安全检查"：执行前把步骤列出来，确认后再生效。

用法::

    python tools/replay.py logs/flow.json            # 确认后回放
    python tools/replay.py logs/flow.json --yes      # 不问直接放
    python tools/replay.py logs/flow.json --speed 2  # 2 倍速
    python tools/replay.py logs/flow.json --dry      # 只打印不执行
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)


def load(path: str) -> list[dict]:
    """读步骤文件（给测试和外部脚本复用）。"""
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def describe(steps: list[dict]) -> str:
    lines = [f"{'#':<4} {'时间':>8}  {'动作':<8} 参数"]
    for i, s in enumerate(steps, 1):
        kind = s.get("kind", "?")
        if kind == "click":
            arg = f"({s.get('x')}, {s.get('y')}) {s.get('button', 'left')}"
        elif kind == "key":
            arg = f"VK=0x{int(s.get('vk', 0)):02X}"
        elif kind == "scroll":
            arg = f"{s.get('clicks')} 格"
        elif kind == "wait":
            arg = f"{s.get('seconds')} 秒"
        else:
            arg = json.dumps(s, ensure_ascii=False)
        lines.append(f"{i:<4} {s.get('t', 0):>7.2f}s  {kind:<8} {arg}")
    return "\n".join(lines)


def replay(steps: list[dict], hwnd: int, speed: float = 1.0, dry: bool = False,
           backend: str = "auto") -> int:
    from bso_gi.input import InputController

    if dry:
        for s in steps:
            print(f"  (dry) {s}")
        return 0

    ctrl = InputController(hwnd, backend=backend)
    ctrl.start()
    print(f"输入后端: {ctrl.backend_name}")
    prev_t = 0.0
    n = 0
    try:
        for i, s in enumerate(steps, 1):
            t = float(s.get("t", 0)) / max(0.01, speed)
            delay = max(0.0, t - prev_t)
            if delay:
                time.sleep(min(delay, 30.0))
            prev_t = t
            kind = s.get("kind")
            try:
                if kind == "click":
                    ctrl.click(int(s["x"]), int(s["y"]), s.get("button", "left"))
                elif kind == "key":
                    ctrl.key_press(int(s["vk"]))
                elif kind == "scroll":
                    ctrl.scroll(int(s.get("clicks", 1)),
                                int(s.get("x")) if s.get("x") is not None else None,
                                int(s.get("y")) if s.get("y") is not None else None)
                elif kind == "wait":
                    time.sleep(float(s.get("seconds", 1.0)))
                else:
                    print(f"  [{i}] 跳过未知步骤 {kind}")
                    continue
                n += 1
                print(f"  [{i}/{len(steps)}] {kind} ok")
            except Exception as e:  # noqa: BLE001
                print(f"  [{i}] {kind} 失败: {e}")
    finally:
        ctrl.close()
    print(f"\n回放完成，执行 {n}/{len(steps)} 步")
    return 0 if n else 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser("replay", description="回放录制的操作")
    ap.add_argument("file", help="步骤 JSON")
    ap.add_argument("--yes", action="store_true", help="不问直接执行")
    ap.add_argument("--speed", type=float, default=1.0, help="倍速（2 = 快一倍）")
    ap.add_argument("--dry", action="store_true", help="只打印不执行")
    ap.add_argument("--hwnd", type=lambda s: int(s, 0))
    ap.add_argument("--input", default="auto", help="输入后端")
    args = ap.parse_args(argv)

    if not os.path.exists(args.file):
        print(f"文件不存在: {args.file}")
        return 1
    with open(args.file, encoding="utf-8") as f:
        steps = json.load(f)
    if not steps:
        print("文件里没有步骤。")
        return 1

    print(f"共 {len(steps)} 步：")
    print(describe(steps))
    print()

    from bso_gi.win32 import api
    from bso_gi.win32.window import AZUR_PROMILIA, find_game_window

    api.set_process_dpi_aware()
    hwnd = args.hwnd
    if hwnd is None:
        game = find_game_window(AZUR_PROMILIA)
        if game is None:
            print("没找到游戏窗口。用 --hwnd 指定，或先启动游戏。")
            return 1
        hwnd = game.hwnd
        print(f"目标窗口: {game.describe()}")

    if not args.yes and not args.dry:
        ans = input("确认开始回放？(y/N) ").strip().lower()
        if ans != "y":
            print("已取消。")
            return 0

    return replay(steps, hwnd, speed=args.speed, dry=args.dry, backend=args.input)


if __name__ == "__main__":
    sys.exit(main())
