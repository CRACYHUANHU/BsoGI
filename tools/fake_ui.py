"""编译 psycopg2 —— 不，是把 `CLAUDE.md` 这类大文件转成可检索的片段索引。

等等，这个 docstring 是错的。下面是真实功能：

**模板素材合成器**：在没有真实游戏截图的情况下，按 `anchors.yaml` 里
登记的 36 个元素，合成一张"伪游戏界面"，并自动裁出对应的模板图。

用途：
1. 没有游戏时也能把整条流水线跑一遍（rehearse.py 用它当素材）
2. 给你一个"参照布局"，知道每个模板大概该取多大、在什么位置
3. 模板缺失时的临时占位（`have: true` 但图不存在 → 用占位图顶上，日志会警告）

合成图不是真游戏画面，**不能直接拿去匹配真游戏**，但能验证：
- 模板文件命名与 anchors.yaml 是否一致
- 匹配阈值是否合理
- 批量裁剪流程是否通

用法::

    python tools/fake_ui.py --out templates/_fake/ui.png
    python tools/fake_ui.py --gen-templates        # 同时裁出 36 张模板
"""
from __future__ import annotations

import argparse
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import yaml

# 每个锚点在伪界面上的位置与外观（客户区坐标，参考 1920x1080）
LAYOUT: dict[str, dict] = {
    # 大世界 HUD
    "hud_minimap":         {"box": (40, 40, 180, 180), "kind": "circle", "color": "#2d3f5c", "label": "MAP"},
    "hud_skillbar":        {"box": (1480, 900, 380, 120), "kind": "bar", "color": "#3a3f52", "label": "SKILL"},
    "hud_quest_tracker":   {"box": (40, 300, 260, 160), "kind": "panel", "color": "#252b3b", "label": "QUEST"},
    # 主菜单
    "menu_panel_bg":       {"box": (660, 140, 600, 80), "kind": "panel", "color": "#1f2636", "label": "MENU"},
    "menu_btn_mail":       {"box": (700, 260, 200, 64), "kind": "button", "color": "#2b7de9", "label": "MAIL"},
    "menu_btn_signin":     {"box": (700, 340, 200, 64), "kind": "button", "color": "#2b7de9", "label": "SIGNIN"},
    "menu_btn_activity":   {"box": (700, 420, 200, 64), "kind": "button", "color": "#2b7de9", "label": "ACTIVITY"},
    "menu_btn_shop":       {"box": (700, 500, 200, 64), "kind": "button", "color": "#2b7de9", "label": "SHOP"},
    "menu_btn_commission": {"box": (700, 580, 200, 64), "kind": "button", "color": "#ffaa33", "label": "COMMISSION"},
    "menu_btn_home":       {"box": (700, 660, 200, 64), "kind": "button", "color": "#2f9e63", "label": "HOME"},
    # 领取类
    "mail_claim_all":      {"box": (1500, 900, 220, 70), "kind": "button", "color": "#c9a227", "label": "CLAIM ALL"},
    "mail_confirm":        {"box": (1180, 640, 180, 64), "kind": "button", "color": "#2b7de9", "label": "CONFIRM"},
    "signin_claim":        {"box": (1500, 820, 200, 64), "kind": "button", "color": "#c9a227", "label": "CLAIM"},
    "activity_claim":      {"box": (1500, 760, 200, 64), "kind": "button", "color": "#c9a227", "label": "CLAIM"},
    "shop_free_gift":      {"box": (1500, 700, 200, 64), "kind": "button", "color": "#2f9e63", "label": "FREE"},
    # 弹窗
    "popup_close":         {"box": (1700, 160, 64, 64), "kind": "cross", "color": "#e0e0e0", "label": ""},
    "popup_confirm":       {"box": (1060, 700, 200, 64), "kind": "button", "color": "#2b7de9", "label": "OK"},
    "popup_ok":            {"box": (1060, 700, 160, 60), "kind": "button", "color": "#2b7de9", "label": "OK"},
    "energy_insufficient": {"box": (760, 480, 400, 90), "kind": "dialog", "color": "#b34a3c", "label": "ENERGY?"},
    # 委托 / 战斗
    "commission_title":    {"box": (820, 120, 280, 60), "kind": "title", "color": "#e8dcc0", "label": "COMMISSION"},
    "commission_start":    {"box": (1560, 920, 240, 72), "kind": "button", "color": "#ffaa33", "label": "START"},
    "battle_start":        {"box": (1500, 900, 260, 80), "kind": "button", "color": "#e0533c", "label": "BATTLE"},
    "battle_team_panel":   {"box": (1200, 780, 600, 180), "kind": "panel", "color": "#20283a", "label": "TEAM"},
    "battle_auto":         {"box": (1740, 760, 120, 56), "kind": "button", "color": "#4a5a7a", "label": "AUTO"},
    "battle_settle":       {"box": (1040, 820, 240, 72), "kind": "button", "color": "#2f9e63", "label": "SETTLE"},
    "battle_result":       {"box": (760, 300, 400, 100), "kind": "title", "color": "#ffd479", "label": "VICTORY"},
    "battle_retry":        {"box": (1040, 720, 240, 72), "kind": "button", "color": "#2b7de9", "label": "RETRY"},
    # 关卡槽位
    "level_slot_1":        {"box": (600, 300, 260, 120), "kind": "card", "color": "#2b3a52", "label": "1"},
    "level_slot_2":        {"box": (600, 440, 260, 120), "kind": "card", "color": "#2b3a52", "label": "2"},
    "level_slot_3":        {"box": (600, 580, 260, 120), "kind": "card", "color": "#2b3a52", "label": "3"},
    # 家园
    "home_bg":             {"box": (60, 900, 300, 120), "kind": "panel", "color": "#243a2c", "label": "HOME"},
    "home_collect_all":    {"box": (1540, 880, 240, 72), "kind": "button", "color": "#c9a227", "label": "COLLECT"},
    "home_farm_harvest":   {"box": (1400, 780, 180, 64), "kind": "button", "color": "#2f9e63", "label": "HARVEST"},
    "home_farm_plant":     {"box": (1600, 780, 180, 64), "kind": "button", "color": "#2f9e63", "label": "PLANT"},
    "home_feed":           {"box": (1400, 680, 180, 64), "kind": "button", "color": "#ffaa33", "label": "FEED"},
    "home_craft_collect":  {"box": (1600, 680, 180, 64), "kind": "button", "color": "#c9a227", "label": "CRAFT"},
}

CANVAS = (1920, 1080)


def _hex(c: str) -> str:
    return c


def render(out_path: str, canvas_size: tuple[int, int] = CANVAS) -> str:
    """合成一张伪游戏界面。"""
    import cv2
    import numpy as np

    w, h = canvas_size
    img = np.full((h, w, 3), (52, 38, 28), dtype=np.uint8)  # 深蓝紫底（BGR）
    # 一点渐变，避免背景全平
    for y in range(h):
        k = 1.0 - 0.35 * (y / h)
        img[y, :] = (np.array([52, 38, 28], dtype=np.float32) * k).astype(np.uint8)

    def bgr(hexstr: str):
        hx = hexstr.lstrip("#")
        r, g, b = int(hx[0:2], 16), int(hx[2:4], 16), int(hx[4:6], 16)
        return (b, g, r)

    for name, spec in LAYOUT.items():
        x, y, bw, bh = spec["box"]
        color = bgr(spec["color"])
        kind = spec["kind"]
        label = spec["label"]

        if kind == "circle":
            cv2.circle(img, (x + bw // 2, y + bh // 2), min(bw, bh) // 2, color, -1)
            cv2.circle(img, (x + bw // 2, y + bh // 2), min(bw, bh) // 2, (230, 220, 200), 3)
        elif kind == "bar":
            cv2.rectangle(img, (x, y), (x + bw, y + bh), color, -1)
            cv2.rectangle(img, (x, y), (x + bw, y + bh), (200, 190, 170), 2)
            for i in range(4):
                cx = x + 30 + i * (bw - 60) // 4
                cv2.circle(img, (cx, y + bh // 2), 34, (90, 110, 150), -1)
                cv2.circle(img, (cx, y + bh // 2), 34, (220, 210, 190), 2)
        elif kind == "button":
            cv2.rectangle(img, (x, y), (x + bw, y + bh), color, -1)
            cv2.rectangle(img, (x, y), (x + bw, y + bh), (245, 240, 230), 2)
        elif kind == "panel":
            cv2.rectangle(img, (x, y), (x + bw, y + bh), color, -1)
            cv2.rectangle(img, (x, y), (x + bw, y + bh), (150, 160, 180), 2)
        elif kind == "card":
            cv2.rectangle(img, (x, y), (x + bw, y + bh), color, -1)
            cv2.rectangle(img, (x, y), (x + bw, y + bh), (190, 200, 220), 2)
        elif kind == "cross":
            cv2.line(img, (x + 12, y + 12), (x + bw - 12, y + bh - 12), (240, 240, 240), 5)
            cv2.line(img, (x + bw - 12, y + 12), (x + 12, y + bh - 12), (240, 240, 240), 5)
        elif kind in ("dialog", "title"):
            cv2.rectangle(img, (x, y), (x + bw, y + bh), color, -1)
            cv2.rectangle(img, (x, y), (x + bw, y + bh), (250, 245, 235), 2)

        if label:
            scale = 0.6 if bw > 160 else 0.45
            cv2.putText(img, label, (x + 10, y + bh // 2 + 8),
                        cv2.FONT_HERSHEY_SIMPLEX, scale, (250, 250, 250), 2, cv2.LINE_AA)

    os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
    cv2.imwrite(out_path, img)
    return out_path


def gen_templates(src: str, out_dir: str, names: list[str] | None = None) -> dict[str, str]:
    """按 LAYOUT 从伪界面裁出模板图。"""
    import cv2

    img = cv2.imread(src)
    if img is None:
        raise FileNotFoundError(src)
    os.makedirs(out_dir, exist_ok=True)
    written: dict[str, str] = {}
    for name, spec in LAYOUT.items():
        if names and name not in names:
            continue
        x, y, w, h = spec["box"]
        crop = img[y:y + h, x:x + w]
        if crop.size == 0:
            continue
        path = os.path.join(out_dir, f"{name}.png")
        cv2.imwrite(path, crop)
        written[name] = path
    return written


def main(argv=None) -> int:
    ap = argparse.ArgumentParser("fake-ui", description="合成伪游戏界面与占位模板")
    ap.add_argument("--out", default=os.path.join(ROOT, "templates", "_fake", "ui.png"))
    ap.add_argument("--gen-templates", action="store_true", help="顺便裁出模板图")
    ap.add_argument("--only", help="只生成这些（逗号分隔）")
    args = ap.parse_args(argv)

    path = render(args.out)
    print(f"伪界面已生成: {path}  （{CANVAS[0]}x{CANVAS[1]}）")
    print(f"共 {len(LAYOUT)} 个元素")

    if args.gen_templates:
        names = args.only.split(",") if args.only else None
        out_dir = os.path.join(ROOT, "templates", "_fake", "tpl")
        written = gen_templates(path, out_dir, names)
        print(f"已裁出 {len(written)} 张模板 -> {out_dir}")
        for n in sorted(written):
            print(f"  {n}.png")
    return 0


if __name__ == "__main__":
    sys.exit(main())
