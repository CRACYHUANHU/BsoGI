"""测试：战斗界面的自动分析（合成图 + 已知真值）。

用程序画出"标准战斗界面"，然后验证分析器能不能反推出正确的位置。
这是**可验证**的——因为合成图里的坐标是我们自己定的。

用法::

    python tests/test_combat_analyze.py
"""
from __future__ import annotations

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))

import cv2
import numpy as np

from analyze_combat import _pick_main_cluster, find_bars, find_skill_icons, propose

fails = 0


def check(name, cond, detail=""):
    global fails
    if cond:
        print(f"  ok    {name}")
    else:
        fails += 1
        print(f"  FAIL  {name}  {detail}")


def make_battle(w=1920, h=1080):
    """画一张"标准"战斗界面，返回 (图, 真值字典)。"""
    img = np.full((h, w, 3), (45, 30, 25), np.uint8)
    truth = {"skills": [], "ultimate": None, "self_hp": None, "enemy_hp": None}

    # 右下角：三个小技能 + 一个大的终结技
    for (cx, cy, r) in [(1560, 880, 44), (1680, 800, 44), (1480, 940, 40)]:
        cv2.circle(img, (cx, cy), r, (90, 120, 160), -1)
        cv2.circle(img, (cx, cy), r, (220, 210, 190), 3)
        truth["skills"].append((cx / w, cy / h))
    cv2.circle(img, (1770, 930), 58, (80, 110, 150), -1)
    cv2.circle(img, (1770, 930), 58, (240, 220, 180), 4)
    truth["ultimate"] = (1770 / w, 930 / h)

    # 底部自身血条（绿）+ 顶部敌人血条（红）
    cv2.rectangle(img, (560, 975), (1370, 993), (60, 180, 70), -1)
    cv2.rectangle(img, (560, 975), (1370, 993), (200, 220, 200), 2)
    truth["self_hp"] = (560 / w, 975 / h, (1370 - 560) / w, 18 / h)

    cv2.rectangle(img, (720, 60), (1200, 78), (50, 50, 200), -1)
    cv2.rectangle(img, (720, 60), (1200, 78), (220, 220, 220), 2)
    truth["enemy_hp"] = (720 / w, 60 / h, (1200 - 720) / w, 18 / h)

    return img, truth


def close(a, b, tol=0.02):
    return abs(a - b) <= tol


print("战斗界面自动分析")
print("-" * 56)

img, truth = make_battle()
print(f"合成图 {img.shape[1]}x{img.shape[0]}")

# ── 圆形图标检测 ────────────────────────────────────────────────────────
icons = find_skill_icons(img)
check("检出了圆形图标", len(icons) >= 3, f"只检出 {len(icons)} 个")

# ── 主簇挑选 ────────────────────────────────────────────────────────────
main = _pick_main_cluster(icons, img.shape[1], img.shape[0])
check("主簇包含 4 个元素", len(main) == 4, f"{len(main)} 个")

# ── 完整推断 ────────────────────────────────────────────────────────────
prop = propose(img)
check("有 skill_slots", len(prop.get("skill_slots", [])) == 3,
      str(prop.get("skill_slots")))
check("有 ultimate", "ultimate" in prop)
check("有 self_hp_bar", "self_hp_bar" in prop)
check("有 enemy_hp_bar", "enemy_hp_bar" in prop)

# ── 坐标精度 ────────────────────────────────────────────────────────────
if "ultimate" in prop:
    ex, ey = truth["ultimate"]
    gx, gy = prop["ultimate"]
    check("终结技位置准确", close(gx, ex) and close(gy, ey),
          f"期望 ({ex:.3f},{ey:.3f}) 得到 ({gx:.3f},{gy:.3f})")

if prop.get("skill_slots"):
    # 每个真值技能都应当有一个建议槽位在 ±3% 内
    matched = 0
    for (tx, ty) in truth["skills"]:
        if any(close(sx, tx, 0.03) and close(sy, ty, 0.03) for sx, sy in prop["skill_slots"]):
            matched += 1
    check("三个技能槽都对上了", matched == 3, f"对上 {matched}/3")

if prop.get("self_hp_bar"):
    tx, ty = truth["self_hp"][0], truth["self_hp"][1]
    gx, gy = prop["self_hp_bar"][0], prop["self_hp_bar"][1]
    check("自身血条位置准确", close(gx, tx, 0.03) and close(gy, ty, 0.03),
          f"期望 ({tx:.3f},{ty:.3f}) 得到 ({gx:.3f},{gy:.3f})")

if prop.get("enemy_hp_bar"):
    tx, ty = truth["enemy_hp"][0], truth["enemy_hp"][1]
    gx, gy = prop["enemy_hp_bar"][0], prop["enemy_hp_bar"][1]
    check("敌方血条位置准确", close(gx, tx, 0.03) and close(gy, ty, 0.03),
          f"期望 ({tx:.3f},{ty:.3f}) 得到 ({gx:.3f},{gy:.3f})")

# ── 边界：纯色图不该崩 ─────────────────────────────────────────────────
blank = np.zeros((720, 1280, 3), np.uint8)
p2 = propose(blank)
check("纯黑图不崩", isinstance(p2, dict))
check("纯黑图给出说明", "note_icons" in p2 or "note_bars" in p2, str(p2.keys()))

# ── 边界：只有血条没有图标 ─────────────────────────────────────────────
bar_only = np.full((720, 1280, 3), (40, 40, 40), np.uint8)
cv2.rectangle(bar_only, (300, 650), (900, 664), (60, 180, 70), -1)
p3 = propose(bar_only)
check("只有血条也能给出结果", "self_hp_bar" in p3 or "note_bars" in p3, str(p3.keys()))

# ── 血条检测器单独测 ───────────────────────────────────────────────────
bars = find_bars(img)
check("血条检出 ≥2 条", len(bars) >= 2, f"{len(bars)} 条")
check("血条都是细长条", all(b["ratio"] >= 6 for b in bars), str([b["ratio"] for b in bars]))

print("-" * 56)
print("全部通过" if fails == 0 else f"{fails} 个失败")
sys.exit(0 if fails == 0 else 1)
