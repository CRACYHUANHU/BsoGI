"""战斗标定：从一张战斗截图里量出技能栏、血条、终结技的真实位置。

`CombatConfig` 里的默认值全是猜的（技能栏在右下之类），必须实测。
这个工具把"猜"变成"量"：

1. 抓一张战斗中的截图
2. 用 `capture_set.py --measure` 量出各个按钮的框
3. 把框填进 `configs/tasks/combat.yaml` 的 slots 里

也可以直接跑这个脚本，它会打印出当前配置换算成像素后的坐标，
并在截图上标出来，你一眼就能看出偏了多少。

用法::

    python tools/combat_calib.py                 # 用游戏窗口实时截图
    python tools/combat_calib.py --src a.png     # 用已有截图
"""
from __future__ import annotations

import argparse
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import yaml


def _cfg_path() -> str:
    return os.path.join(ROOT, "configs", "tasks", "combat.yaml")


def _load_cfg() -> dict:
    p = _cfg_path()
    if not os.path.exists(p):
        return {}
    with open(p, encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser("combat-calib")
    ap.add_argument("--src", help="已有的战斗截图")
    ap.add_argument("--out", help="标注图输出路径")
    args = ap.parse_args(argv)

    import cv2

    from bso_gi.tasks.combat import CombatConfig

    cfg = CombatConfig()

    if args.src:
        img = cv2.imread(args.src)
        if img is None:
            print(f"读不了 {args.src}")
            return 1
    else:
        from bso_gi.capture import ScreenCapture
        from bso_gi.win32 import api
        from bso_gi.win32.window import AZUR_PROMILIA, find_game_window

        api.set_process_dpi_aware()
        game = find_game_window(AZUR_PROMILIA)
        if game is None:
            print("找不到游戏窗口。可以先用 --src 指定一张现成截图。")
            return 1
        with ScreenCapture(game.hwnd) as cap:
            frame = cap.grab()
            img = frame.image
            print(f"抓图后端: {cap.backend.name if cap.backend else '?'}")
        out = args.out or os.path.join(ROOT, "logs", "combat-raw.png")
        os.makedirs(os.path.dirname(out), exist_ok=True)
        cv2.imwrite(out, img)
        print(f"原图: {out}")

    h, w = img.shape[:2]
    print(f"图尺寸: {w}x{h}")

    marked = img.copy()

    def draw(rel, label, color):
        x, y = cfg.px((w, h), rel)
        cv2.drawMarker(marked, (x, y), color, cv2.MARKER_CROSS, 34, 2)
        cv2.putText(marked, f"{label} ({x},{y})", (x + 14, max(16, y - 10)),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.55, color, 2)
        print(f"  {label:12s} rel={rel}  ->  ({x},{y})")

    print("\n技能槽（CombatConfig.skill_slots）:")
    for i, slot in enumerate(cfg.skill_slots, 1):
        draw(slot, f"skill{i}", (0, 255, 0))
    print("终结技:")
    draw(cfg.ultimate, "ultimate", (0, 215, 255))
    print("闪避:")
    draw(cfg.dodge, "dodge", (255, 128, 0))

    print("\n血条区域:")
    for name, rel in (("自己", cfg.self_hp_bar), ("敌人", cfg.enemy_hp_bar)):
        x, y, ww, hh = cfg.rect((w, h), rel)
        cv2.rectangle(marked, (x, y), (x + ww, y + hh), (0, 0, 255), 2)
        print(f"  {name:4s} rel={rel}  ->  ({x},{y},{ww},{hh})")

    out2 = args.out or os.path.join(ROOT, "logs", "combat-calib.png")
    os.makedirs(os.path.dirname(out2) or ".", exist_ok=True)
    cv2.imwrite(out2, marked)
    print(f"\n标注图: {out2}")
    print("打开它对照游戏画面：十字准星如果没落在技能图标上，就改")
    print(f"  {_cfg_path()}  里的 slots / ultimate / dodge（相对坐标 0~1）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
