"""脚本录制回放：把手动操作录下来，生成可回放的步骤文件。

用途：**采集阶段的好帮手**。你手动走一遍流程（进菜单 → 点邮件 → 领取 → 返回），
工具把每一步的点击位置 + 当时的画面特征记下来，之后就能原样回放。

两种录制方式：

1. **钩子录制**（推荐）：`pynput` 监听真实鼠标键盘，全局记录。
   `pip install pynput` 后可自动开启；没装就退到方式 2。
2. **轮询录制**（零依赖兜底）：每 50ms 读一次鼠标位置和按键状态，
   靠"位置变化"判断有没有点击。精度低但一定能用。

产物格式（可以直接当任务蓝图用）::

    [
      {"t": 0.0, "kind": "click", "x": 800, "y": 400, "button": "left"},
      {"t": 1.2, "kind": "key", "vk": 27},
      {"t": 2.0, "kind": "wait", "seconds": 1.5}
    ]

用法::

    python tools/record.py                 # 开始录制（Esc 停止）
    python tools/record.py --out logs/flow.json
    python tools/replay.py logs/flow.json  # 回放
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

VK_ESC = 0x1B


def _has_pynput() -> bool:
    try:
        import pynput  # noqa: F401
        return True
    except ImportError:
        return False


def record_pynput(out_path: str, hwnd: int, duration: float = 300.0) -> list[dict]:
    """用 pynput 全局监听录制。坐标会换算成窗口客户区坐标。"""
    from pynput import keyboard, mouse

    from bso_gi.win32 import api

    steps: list[dict] = []
    t0 = time.time()
    stopped = threading.Event()

    def add(step: dict) -> None:
        step["t"] = round(time.time() - t0, 3)
        steps.append(step)
        print(f"  [{step['t']:6.2f}s] {step['kind']:<8} "
              f"{step.get('x', '')} {step.get('y', '')} {step.get('vk', '')}".rstrip())

    def on_click(x, y, button, pressed):
        if not pressed:
            return
        cx, cy = api.screen_to_client(hwnd, int(x), int(y))
        add({"kind": "click", "x": cx, "y": cy, "button": str(button).split(".")[-1]})

    def on_scroll(x, y, dx, dy):
        add({"kind": "scroll", "clicks": int(dy), "x": int(x), "y": int(y)})

    def on_press(key):
        if key == keyboard.Key.esc:
            stopped.set()
            return False
        vk = getattr(key, "vk", None)
        if vk is None:
            # 字母/数字键用 char 推 VK
            from bso_gi.win32 import api as _api

            ch = getattr(key, "char", None)
            if ch:
                vk = _api.user32.VkKeyScanW(ch) & 0xFF
        if vk:
            add({"kind": "key", "vk": int(vk)})

    print(f"录制中（pynput）。按 Esc 停止；最长 {duration:.0f} 秒。")
    ml = mouse.Listener(on_click=on_click, on_scroll=on_scroll)
    kl = keyboard.Listener(on_press=on_press)
    ml.start()
    kl.start()
    deadline = time.time() + duration
    while not stopped.is_set() and time.time() < deadline:
        time.sleep(0.05)
    ml.stop()
    kl.stop()
    _save(steps, out_path)
    return steps


def record_poll(out_path: str, hwnd: int, duration: float = 300.0) -> list[dict]:
    """零依赖兜底：轮询鼠标位置 + 按键状态。"""
    import ctypes
    import ctypes.wintypes as wt

    from bso_gi.win32 import api

    user32 = api.user32
    steps: list[dict] = []
    t0 = time.time()
    last_pos = None
    last_moved = 0.0
    was_down = False
    held: set[int] = set()

    print(f"录制中（轮询，无 pynput）。按 Esc 停止；最长 {duration:.0f} 秒。")
    while time.time() - t0 < duration:
        if user32.GetAsyncKeyState(VK_ESC) & 0x8000:
            break
        p = wt.POINT()
        user32.GetCursorPos(ctypes.byref(p))
        pos = (p.x, p.y)
        now = time.time()

        if pos != last_pos:
            last_pos = pos
            last_moved = now

        down = bool(user32.GetAsyncKeyState(0x01) & 0x8000)  # 左键
        if down and not was_down:
            cx, cy = api.screen_to_client(hwnd, p.x, p.y)
            step = {"kind": "click", "x": cx, "y": cy, "button": "left",
                    "t": round(now - t0, 3)}
            steps.append(step)
            print(f"  [{step['t']:6.2f}s] click    {cx} {cy}")
        was_down = down

        # 常见按键
        for vk, name in ((0x0D, "enter"), (0x1B, "esc"),  (0x20, "space"),
                         (0x45, "E"), (0x51, "Q"), (0x10, "shift"), (0x11, "ctrl")):
            if user32.GetAsyncKeyState(vk) & 0x8000:
                if vk not in held:
                    held.add(vk)
                    step = {"kind": "key", "vk": vk, "t": round(now - t0, 3)}
                    steps.append(step)
                    print(f"  [{step['t']:6.2f}s] key      {name} (0x{vk:02X})")
            else:
                held.discard(vk)

        time.sleep(0.05)

    _save(steps, out_path)
    return steps


def _save(steps: list[dict], out_path: str) -> None:
    os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(steps, f, ensure_ascii=False, indent=2)
    print(f"\n共 {len(steps)} 步，已保存 {out_path}")


def load(path: str) -> list[dict]:
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser("record", description="录制手动操作")
    ap.add_argument("--out", default=os.path.join(ROOT, "logs", "flow.json"))
    ap.add_argument("--seconds", type=float, default=300.0, help="最长录制时长")
    ap.add_argument("--hwnd", type=lambda s: int(s, 0), help="目标窗口句柄")
    ap.add_argument("--poll", action="store_true", help="强制用轮询模式（不装 pynput）")
    args = ap.parse_args(argv)

    from bso_gi.win32 import api
    from bso_gi.win32.window import AZUR_PROMILIA, find_game_window

    api.set_process_dpi_aware()
    hwnd = args.hwnd
    if hwnd is None:
        game = find_game_window(AZUR_PROMILIA)
        if game is None:
            print("没找到游戏窗口。可以用 --hwnd 指定，或先启动游戏。")
            return 1
        hwnd = game.hwnd
        print(f"目标窗口: {game.describe()}")

    use_pynput = _has_pynput() and not args.poll
    print(f"录制方式: {'pynput 全局钩子' if use_pynput else '轮询（精度较低）'}")
    try:
        if use_pynput:
            steps = record_pynput(args.out, hwnd, args.seconds)
        else:
            steps = record_poll(args.out, hwnd, args.seconds)
    except KeyboardInterrupt:
        print("\n已中断")
        return 1
    if not steps:
        print("没录到任何操作。")
        return 1
    print(f"回放：python tools\\replay.py \"{args.out}\"")
    return 0


if __name__ == "__main__":
    sys.exit(main())
