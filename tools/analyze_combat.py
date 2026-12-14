"""战斗界面自动分析：从一张战斗截图里**反推**技能栏和血条的位置。

`combat_calib.py` 是把当前配置画在图上让你肉眼调；
这个更进一步——**让程序去找**，给出建议的 `CombatConfig` 参数。

思路（不依赖任何游戏知识，只靠"游戏 UI 的通用规律"）：

1. **技能栏**通常在屏幕**底部或右下**，是一组"圆形/方形图标沿弧线排开"。
   检测特征：局部圆形结构（HoughCircles）+ 相对均匀的间距 + 聚集在同一区域。
2. **血条**通常是**细长的水平条**，颜色高饱和（绿/红/蓝）。
   检测特征：宽高比 > 6:1、面积占比小、同色相连。
3. **终结技**一般是技能栏里**最大的那个圆**。
4. **闪避键**一般在技能栏附近、偏下或偏右的空位。

输出：把建议参数写进 `configs/tasks/combat.yaml` 的注释块，并且**不覆盖你手调过的值**
（除非加 `--apply`）。

用法::

    python tools/analyze_combat.py --src battle.png
    python tools/analyze_combat.py                 # 抓当前游戏窗口
    python tools/analyze_combat.py --src b.png --apply
"""
from __future__ import annotations

import argparse
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)


def _clusters(points: list[tuple[float, float]], radius: float = 120.0) -> list[list]:
    """把点按距离聚成簇（简单欧氏距离，够用）。"""
    clusters: list[list[tuple[float, float]]] = []
    for p in points:
        placed = False
        for c in clusters:
            cx = sum(q[0] for q in c) / len(c)
            cy = sum(q[1] for q in c) / len(c)
            if (p[0] - cx) ** 2 + (p[1] - cy) ** 2 <= radius ** 2:
                c.append(p)
                placed = True
                break
        if not placed:
            clusters.append([p])
    return clusters


def _pick_main_cluster(icons: list[dict], w: int, h: int) -> list[dict]:
    """挑出"技能栏那一簇"。

    贪心聚类在圆间距 120px 时会把斜排的 4 个圆拆成 2+1+1，不能直接取最大簇。
    这里换个思路：**先看它们是不是本来就在同一块区域**——
    以"半径最大的圆"为锚点，把周边 1.8 倍屏高范围内的圆都算进来，
    再过滤掉明显孤立的（离锚点超过阈值）。
    """
    if not icons:
        return []
    anchor = max(icons, key=lambda i: i["r"])
    # 技能栏的物理范围一般不超过屏高的 25%
    span = h * 0.25
    group = [i for i in icons
             if abs(i["y"] - anchor["y"]) <= span and abs(i["x"] - anchor["x"]) <= span * 1.6]
    if len(group) < 2:
        # 锚点周围没有别的圆，退化成"下半屏所有圆"
        group = [i for i in icons if i["y"] >= h * 0.6]
    return group or list(icons)


def find_skill_icons(img) -> list[dict]:
    """找"圆形图标"候选：技能按键。

    用 HoughCircles，半径范围按图宽估算（游戏 UI 的技能键直径一般是屏宽的 2%~5%）。
    参数逐个试，取"检出的圆数量最合理"的那一组——不同的 UI 风格
    （亮圈 / 暗圈 / 半透明）对 param2 很敏感，固定值一定会漏。
    """
    import cv2

    h, w = img.shape[:2]
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    gray = cv2.medianBlur(gray, 5)

    min_r = max(12, int(w * 0.018))
    max_r = max(24, int(w * 0.055))

    best: list = []
    # param2 越大越严格；从松到紧试，取第一个"圆都在下半屏、数量 3~12"的结果
    for param2 in (26, 30, 34, 40, 48):
        circles = cv2.HoughCircles(
            gray, cv2.HOUGH_GRADIENT, dp=1.2, minDist=min_r * 1.5,
            param1=100, param2=param2, minRadius=min_r, maxRadius=max_r,
        )
        if circles is None:
            continue
        cand = [c for c in circles[0][:100]]
        cand = [c for c in cand if c[1] >= h * 0.45 and c[0] >= w * 0.25]
        if 3 <= len(cand) <= 12:
            best = cand
            break
        if len(cand) > len(best):
            best = cand

    out: list[dict] = []
    for c in best:
        x, y, r = float(c[0]), float(c[1]), float(c[2])
        out.append({"x": x, "y": y, "r": r,
                    "rx": round(x / w, 4), "ry": round(y / h, 4)})
    return out


def find_bars(img) -> list[dict]:
    """找"细长条"候选：血条 / 体力条 / 进度条。"""
    import numpy as np

    from bso_gi.capture.frame import Frame
    from bso_gi.vision.colors import (
        HSV_GREEN, HSV_ORANGE, HSV_RED_HIGH, HSV_RED_LOW, HSV_YELLOW, find_color_blobs,
    )

    frame = Frame(image=img)
    h, w = img.shape[:2]
    ranges = {
        "green": HSV_GREEN,
        "red_low": HSV_RED_LOW,
        "red_high": HSV_RED_HIGH,
        "orange": HSV_ORANGE,
        "yellow": HSV_YELLOW,
    }
    out: list[dict] = []
    for name, (lo, hi) in ranges.items():
        blobs = find_color_blobs(frame, lo, hi, min_area=int(w * h * 0.0004))
        for (x, y, bw, bh, fill) in blobs:
            if bh <= 0:
                continue
            ratio = bw / bh
            if ratio < 6:            # 不像条
                continue
            if bw < w * 0.06:        # 太短
                continue
            out.append({
                "color": name, "x": x, "y": y, "w": bw, "h": bh,
                "ratio": round(ratio, 1), "fill": round(fill, 2),
                "rel": [round(x / w, 4), round(y / h, 4),
                        round(bw / w, 4), round(bh / h, 4)],
            })
    out.sort(key=lambda b: b["w"] * b["h"], reverse=True)
    return out


def propose(img) -> dict:
    """综合判断，给出 CombatConfig 建议值。"""
    h, w = img.shape[:2]
    icons = find_skill_icons(img)
    bars = find_bars(img)

    proposal: dict = {"size": [w, h], "icons": len(icons), "bars": len(bars)}

    # ── 技能栏 ──────────────────────────────────────────────────────────
    if icons:
        main = _pick_main_cluster(icons, w, h)
        biggest = max(main, key=lambda i: i["r"])
        slots = [i for i in main if i is not biggest]
        slots.sort(key=lambda i: (-i["x"], i["y"]))
        proposal["skill_slots"] = [[round(i["rx"], 4), round(i["ry"], 4)] for i in slots[:3]]
        proposal["ultimate"] = [round(biggest["rx"], 4), round(biggest["ry"], 4)]

        if slots:
            low = sorted(slots, key=lambda i: (-i["y"], i["x"]))[0]
            proposal["dodge"] = [round(low["rx"], 4),
                                 min(0.99, round(low["ry"] + 0.035, 4))]
        proposal["cluster_center"] = [round(sum(i["rx"] for i in main) / len(main), 4),
                                      round(sum(i["ry"] for i in main) / len(main), 4)]
        proposal["icons_found"] = [
            {"rx": round(i["rx"], 4), "ry": round(i["ry"], 4), "r": round(i["r"], 1)}
            for i in sorted(main, key=lambda i: -i["r"])
        ]
        if len(main) < 3:
            proposal["note_icons"] = (
                f"只找到 {len(main)} 个圆，可能漏检。标注图里核对一下，"
                "必要时手动补 skill_slots"
            )
    else:
        proposal["note_icons"] = "没找到圆形技能图标；可能图标不是圆的，或画质/缩放不对"

    # ── 血条 ────────────────────────────────────────────────────────────
    if bars:
        # 最靠上的细长条 → 可能是敌人血条；最靠下的 → 自己血条
        by_y = sorted(bars, key=lambda b: b["y"])
        if len(by_y) == 1:
            # 只有一条时不好判断是己方还是敌方，按位置猜：
            # 在屏幕下 1/3 当作自己的，否则当作敌方的
            only = by_y[0]
            if only["y"] > h * 0.66:
                proposal["self_hp_bar"] = only["rel"]
                proposal["note_bars"] = "只找到 1 条，按位置判为「自身血条」"
            else:
                proposal["enemy_hp_bar"] = only["rel"]
                proposal["note_bars"] = "只找到 1 条，按位置判为「敌方血条」"
        else:
            proposal["enemy_hp_bar"] = by_y[0]["rel"]
            proposal["self_hp_bar"] = by_y[-1]["rel"]
        proposal["bar_candidates"] = bars[:5]
    else:
        proposal["note_bars"] = "没找到细长条；血条可能不是纯色，或用了渐变/贴图"

    return proposal


def render_marked(img, prop: dict) -> "os.PathLike | str":
    """把建议值画在图上，肉眼核对。"""
    import cv2

    out = img.copy()
    h, w = img.shape[:2]

    def cross(rel, label, color):
        x, y = int(rel[0] * w), int(rel[1] * h)
        cv2.drawMarker(out, (x, y), color, cv2.MARKER_CROSS, 36, 2)
        cv2.putText(out, label, (x + 16, max(18, y - 8)),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.6, color, 2)

    for i, s in enumerate(prop.get("skill_slots", []), 1):
        cross(s, f"skill{i}", (0, 255, 0))
    if "ultimate" in prop:
        cross(prop["ultimate"], "ultimate", (0, 215, 255))
    if "dodge" in prop:
        cross(prop["dodge"], "dodge", (255, 128, 0))

    for key, color, label in (("self_hp_bar", (0, 0, 255), "self_hp"),
                              ("enemy_hp_bar", (255, 0, 255), "enemy_hp")):
        rel = prop.get(key)
        if not rel:
            continue
        x, y = int(rel[0] * w), int(rel[1] * h)
        bw, bh = int(rel[2] * w), max(2, int(rel[3] * h))
        cv2.rectangle(out, (x, y), (x + bw, y + bh), color, 2)
        cv2.putText(out, label, (x, max(16, y - 6)),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.55, color, 2)

    path = os.path.join(ROOT, "logs", "combat-analyzed.png")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    cv2.imwrite(path, out)
    return path


def apply_to_config(prop: dict) -> str:
    """把建议值写进 configs/tasks/combat.yaml（只改"没手调过"的项）。

    判定"没手调过"：当前值等于默认值（说明是初始占位）。
    """
    import yaml

    path = os.path.join(ROOT, "configs", "tasks", "combat.yaml")
    if not os.path.exists(path):
        return "没有 configs/tasks/combat.yaml"
    with open(path, encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}

    defaults = {
        "skill_slots": [[0.86, 0.78], [0.92, 0.70], [0.80, 0.86]],
        "ultimate": [0.94, 0.86],
        "dodge": [0.90, 0.90],
        "self_hp_bar": [0.30, 0.90, 0.40, 0.012],
        "enemy_hp_bar": [0.38, 0.06, 0.24, 0.012],
    }

    changed = []
    for key, value in prop.items():
        if key not in defaults or not value:
            continue
        current = data.get(key)
        if current != defaults[key]:
            continue  # 用户改过了，不动
        data[key] = value
        changed.append(key)
    if changed:
        with open(path, "w", encoding="utf-8") as f:
            yaml.safe_dump(data, f, allow_unicode=True, sort_keys=False)
    return "已更新: " + ", ".join(changed) if changed else "没有可更新的项（要么已手调过，要么没识别到）"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser("analyze-combat", description="从截图反推战斗 UI 位置")
    ap.add_argument("--src", help="战斗截图；不给就抓游戏窗口")
    ap.add_argument("--apply", action="store_true", help="把建议写进 combat.yaml")
    ap.add_argument("--out", help="JSON 输出路径")
    args = ap.parse_args(argv)

    import cv2

    if args.src:
        img = cv2.imread(args.src)
        if img is None:
            print(f"读不了 {args.src}")
            return 1
        source = args.src
    else:
        from bso_gi.capture import ScreenCapture
        from bso_gi.win32 import api
        from bso_gi.win32.window import AZUR_PROMILIA, find_game_window

        api.set_process_dpi_aware()
        game = find_game_window(AZUR_PROMILIA)
        if game is None:
            print("找不到游戏窗口。用 --src 指定一张战斗截图。")
            return 1
        with ScreenCapture(game.hwnd) as cap:
            img = cap.grab().image
            print(f"抓图后端: {cap.backend.name if cap.backend else '?'}")
        source = "游戏窗口"

    print(f"分析 {source}  {img.shape[1]}x{img.shape[0]}")
    prop = propose(img)
    print(f"\n找到 {prop['icons']} 个圆形图标候选，{prop['bars']} 条细长条")

    if prop.get("note_icons"):
        print(f"  ! {prop['note_icons']}")
    if prop.get("note_bars"):
        print(f"  ! {prop['note_bars']}")

    print("\n建议参数：")
    for k in ("skill_slots", "ultimate", "dodge", "self_hp_bar", "enemy_hp_bar"):
        if k in prop:
            print(f"  {k}: {prop[k]}")
    if prop.get("cluster_center"):
        print(f"  技能栏中心: {prop['cluster_center']}")

    marked = render_marked(img, prop)
    print(f"\n标注图: {marked}  （打开对照游戏画面）")

    out = args.out or os.path.join(ROOT, "logs", "combat-analysis.json")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, "w", encoding="utf-8") as f:
        json.dump(prop, f, ensure_ascii=False, indent=2)
    print(f"JSON: {out}")

    if args.apply:
        print("\n" + apply_to_config(prop))
    else:
        print("\n确认无误后加 --apply 写入 configs/tasks/combat.yaml")
    return 0


if __name__ == "__main__":
    sys.exit(main())
