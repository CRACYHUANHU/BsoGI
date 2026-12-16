"""纯颜色/形状定位（bso_gi.vision.shapes）单测：合成图 + logs/real 真实快照。

- find_close_x：logs/real/harvest_popup.png、harvest_popup2.png（收获物品弹窗：深色圆底+白叉，
  实测中心 (1856,265)）；负例 activity_daily100 / seed_warehouse / home_farm / b_esc_menu。
- find_bright_targets：activity_weekly80 底部 4 个亮盒（中心约 797/1007/1218/1428 @987）；
  activity_daily100 底部 0 个（全灰）；seed_warehouse 一键添加黄圆 (1696,968)；
  home_farm 一键收取宝箱 / EXP 圆徽 / 种子管理绿标。
- find_envelope：logs/b_esc_menu.png 顶部邮件信封（实测中心 (281,116)）。
- 另测 Frame.offset 换算、region 裁剪、to_match、空输入。
阈值/尺寸的实测来源见 bso_gi/vision/shapes.py 模块 docstring。

用法：python tests/test_shapes.py
"""
from __future__ import annotations

import os
import sys

import cv2
import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from bso_gi.capture.frame import Frame  # noqa: E402
from bso_gi.vision import shapes as S  # noqa: E402
from bso_gi.vision.match import Match  # noqa: E402

fails = 0


def check(name, cond, detail=""):
    global fails
    if cond:
        print(f"  ok    {name}")
    else:
        fails += 1
        print(f"  FAIL  {name}  {detail}")


def near(pt, target, tol):
    return pt is not None and abs(pt[0] - target[0]) <= tol and abs(pt[1] - target[1]) <= tol


def load(rel):
    p = os.path.join(ROOT, "logs", rel.replace("/", os.sep))
    if not os.path.exists(p):
        return None
    return cv2.imread(p)


# ════════════════════════════════════════════════════════════════════════
print("一、合成图（不依赖 logs）")
print("-" * 56)

# 关闭 X：灰底 100 + 深色圆底 60 + 白色叉 250 → 命中；缺白叉 / 缺圆底不命中
syn = np.full((200, 200, 3), 100, np.uint8)
cv2.circle(syn, (100, 100), 24, (60, 60, 60), -1)
for dx, dy in ((-16, -16), (16, -16), (-16, 16), (16, 16)):
    cv2.line(syn, (100, 100), (100 + dx, 100 + dy), (250, 250, 250), 2)
h = S.find_close_x(syn)
check("合成：深色圆底+白叉 → 命中且中心对准",
      h is not None and near(h.center, (100, 100), 4) and h.confidence >= 0.6,
      h.describe() if h else "None")

syn2 = np.full((200, 200, 3), 100, np.uint8)
cv2.circle(syn2, (100, 100), 24, (60, 60, 60), -1)
check("合成：只有深色圆、没有白叉 → 不命中", S.find_close_x(syn2) is None)
syn3 = np.full((200, 200, 3), 200, np.uint8)
for dx, dy in ((-16, -16), (16, -16), (-16, 16), (16, 16)):
    cv2.line(syn3, (100, 100), (100 + dx, 100 + dy), (250, 250, 250), 2)
check("合成：白叉但没有深色圆底 → 不命中", S.find_close_x(syn3) is None)

# 亮色目标：暗底（低饱和）+ 亮黄圆 → 命中；灰圆不算
synb = np.full((200, 200, 3), 40, np.uint8)
cv2.circle(synb, (100, 100), 30, (40, 200, 235), -1)  # BGR 黄，S/V 高
hb = S.find_bright_targets(synb)
check("合成：亮黄圆 → 命中且中心对准",
      len(hb) >= 1 and near(hb[0].center, (100, 100), 4) and hb[0].kind == "bright",
      str([x.describe() for x in hb[:2]]))
check("合成：亮黄圆置信度与特征（S/V 高、area 约圆面积）",
      hb and hb[0].confidence >= 0.5 and hb[0].features.get("mean_val", 0) >= 180
      and hb[0].features.get("mean_sat", 0) >= 100, str(hb[0].features if hb else None))

synb2 = np.full((200, 200, 3), 30, np.uint8)
cv2.circle(synb2, (100, 100), 30, (120, 120, 120), -1)  # 灰圆：S=0
check("合成：灰圆（低饱和）→ 不算亮色目标", S.find_bright_targets(synb2) == [])

# 环形：黄色圆环（中间空）→ hole_ratio 高
synr = np.full((200, 200, 3), 30, np.uint8)
cv2.circle(synr, (100, 100), 30, (40, 200, 235), 6)
hr = S.find_bright_targets(synr)
check("合成：亮色圆环 → 命中且 hole_ratio 明显 > 0（环形可点物）",
      len(hr) >= 1 and hr[0].features.get("hole_ratio", 0) >= 0.25,
      str(hr[0].features if hr else None))

# Frame.offset：合成帧带 offset → 返回客户区坐标
off = (300, 200)
h_off = S.find_close_x(Frame(image=syn, offset=off))
check("Frame.offset：close_x 结果加 offset（客户区）",
      h_off is not None and near(h_off.center, (400, 300), 4), h_off.describe() if h_off else "None")
hb_off = S.find_bright_targets(Frame(image=synb, offset=off))
check("Frame.offset：bright 结果加 offset",
      len(hb_off) >= 1 and near(hb_off[0].center, (400, 300), 4),
      str(hb_off[0].describe() if hb_off else None))

# 空输入 / 越界 region
check("空输入：close_x → None", S.find_close_x(None) is None and S.find_close_x(np.zeros((0, 0, 3), np.uint8)) is None)
check("空输入：bright → []", S.find_bright_targets(None) == [] and S.find_bright_targets(np.zeros((0, 0, 3), np.uint8)) == [])
check("空输入：envelope → None", S.find_envelope(None) is None)
check("region 完全在画面外 → None / []",
      S.find_close_x(syn, (5000, 5000, 100, 100)) is None
      and S.find_bright_targets(synb, (5000, 5000, 100, 100)) == [])

# near 距离上限：只收参考点附近的亮块（默认 120px），并按距离排序
syn2p = np.full((200, 300, 3), 30, np.uint8)
cv2.circle(syn2p, (50, 100), 14, (40, 200, 235), -1)    # 距 (90,100) = 40
cv2.circle(syn2p, (230, 100), 14, (40, 200, 235), -1)   # 距 (90,100) = 140 > 120
h2 = S.find_bright_targets(syn2p, near=(90, 100))
check("near：半径 120 内只收 (50,100)（40px），140px 外的不收",
      len(h2) == 1 and near(h2[0].center, (50, 100), 3)
      and 35 <= h2[0].features.get("near_dist", -1) <= 45, str([x.describe() for x in h2]))
h2w = S.find_bright_targets(syn2p, near=(90, 100), max_dist=200)
check("near：max_dist=200 两个都收，按距离近→远排序",
      len(h2w) == 2 and near(h2w[0].center, (50, 100), 3) and near(h2w[1].center, (230, 100), 3)
      and h2w[0].features["near_dist"] < h2w[1].features["near_dist"],
      str([(x.center, x.features.get("near_dist")) for x in h2w]))
h2n = S.find_bright_targets(syn2p, near=(90, 100), max_dist=30)
check("near：半径 30 → 最近 40px 也超出 → 空", h2n == [])

# 大面积亮背景不算「亮块」：默认 max_area=60000 挡掉；显式 max_area=0 才放行
synbig = np.full((400, 400, 3), 30, np.uint8)
synbig[50:350, 50:350] = (40, 200, 235)   # 300x300 = 90000px 亮块
check("默认 max_area 60000：300x300 的大亮块不返回（整片亮背景）",
      S.find_bright_targets(synbig, max_results=1) == [])
hb_big = S.find_bright_targets(synbig, max_area=0, max_results=1)
check("max_area=0（不限）：大亮块才返回", len(hb_big) == 1 and hb_big[0].features["area"] >= 80000)

# ════════════════════════════════════════════════════════════════════════
print()
print("二、真实帧：find_close_x（logs/real 收获物品弹窗）")
print("-" * 56)

hp = load("real/harvest_popup.png")
hp2 = load("real/harvest_popup2.png")
if hp is None or hp2 is None:
    print("  跳过（缺少 logs/real/harvest_popup*.png）")
else:
    for nm, im in (("harvest_popup", hp), ("harvest_popup2", hp2)):
        h = S.find_close_x(im)
        check(f"{nm}：命中深色圆底+白叉（中心约 (1856,265)，48x48，置信度≥0.8）",
              h is not None and near(h.center, (1856, 265), 4) and 44 <= h.w <= 52 and 44 <= h.h <= 52
              and h.confidence >= 0.8, h.describe() if h else "None")
        check(f"{nm}：白叉像素 / 四象限均衡（特征）",
              h is not None and h.features.get("white_px", 0) >= 80 and min(h.features.get("quads", [0])) >= 15,
              str(h.features if h else None))
    # 负例：没有「深色圆底 + 白叉」的页面
    for rel in ("real/activity_daily100.png", "real/seed_warehouse.png", "real/home_farm.png", "b_esc_menu.png"):
        im = load(rel)
        if im is None:
            print(f"  跳过负例 {rel}（文件不在）")
            continue
        check(f"{rel}：不误报 close_x", S.find_close_x(im) is None)

    # region 限定：只搜弹窗右上角
    h_reg = S.find_close_x(hp, (1750, 200, 169, 120))
    check("harvest_popup + region 右上角 → 仍命中同一点",
          h_reg is not None and near(h_reg.center, (1856, 265), 4), h_reg.describe() if h_reg else "None")

    # Frame 裁剪 + offset：结果仍是客户区坐标
    sub = Frame(image=hp[200:400, 1700:1919].copy(), offset=(1700, 200))
    h_sub = S.find_close_x(sub)
    check("harvest_popup 裁剪帧 offset=(1700,200) → 中心回到 (1856,265)",
          h_sub is not None and near(h_sub.center, (1856, 265), 4), h_sub.describe() if h_sub else "None")
    mt = h_sub.to_match("popup_close") if h_sub else None
    check("to_match()：返回 Match（kind=shape，中心一致）",
          isinstance(mt, Match) and mt.kind == "shape" and mt.center == h_sub.center and mt.name == "popup_close")

# ════════════════════════════════════════════════════════════════════════
print()
print("三、真实帧：find_bright_targets（宝箱亮盒 / 亮色圆标）")
print("-" * 56)

w80 = load("real/activity_weekly80.png")
d100 = load("real/activity_daily100.png")
seed = load("real/seed_warehouse.png")
hfarm = load("real/home_farm.png")
REG_MILE = (700, 940, 1050, 120)  # 活跃页底部 20/40/60/80/100 盒子一条

if w80 is None or d100 is None:
    print("  跳过（缺少 logs/real/activity_weekly80.png / activity_daily100.png）")
else:
    hits = S.find_bright_targets(w80, REG_MILE)
    check("activity_weekly80 底部：正好 4 个亮盒（20/40/60/80，灰盒 100 不算）", len(hits) == 4,
          str([x.describe() for x in hits]))
    cx = sorted(x.center[0] for x in hits)
    expect_x = [797, 1007, 1218, 1428]
    check("activity_weekly80：4 个亮盒中心 x 对准 797/1007/1218/1428（±6px）",
          len(cx) == 4 and all(abs(a - b) <= 6 for a, b in zip(cx, expect_x)), str(cx))
    check("activity_weekly80：4 个亮盒中心 y 都在 987±6、置信度 ≥0.6",
          len(hits) == 4 and all(abs(x.center[1] - 987) <= 6 and x.confidence >= 0.6 for x in hits),
          str([(x.center, x.confidence) for x in hits]))
    check("activity_weekly80：亮盒是环形/空心特征（hole_ratio > 0.2）",
          len(hits) == 4 and all(x.features.get("hole_ratio", 0) > 0.2 for x in hits),
          str([x.features.get("hole_ratio") for x in hits]))

    hits_grey = S.find_bright_targets(d100, REG_MILE)
    check("activity_daily100 底部（全灰盒）→ 0 个亮块", hits_grey == [],
          str([x.describe() for x in hits_grey[:3]]))

if seed is not None:
    hs = S.find_bright_targets(seed, (1550, 900, 369, 179))
    check("seed_warehouse 右下：一键添加黄圆命中（中心约 (1696,968)，79x80，置信度 ≥0.55）",
          len(hs) >= 1 and near(hs[0].center, (1696, 968), 5) and hs[0].confidence >= 0.55
          and 70 <= hs[0].w <= 90, hs[0].describe() if hs else "None")
    check("seed_warehouse 黄圆特征：S 均值 ≥120、V 均值 ≥200（HSV 阈值依据）",
          hs and hs[0].features.get("mean_sat", 0) >= 120 and hs[0].features.get("mean_val", 0) >= 200,
          str(hs[0].features if hs else None))
else:
    print("  跳过 seed_warehouse（文件不在）")

if hfarm is not None:
    hh = S.find_bright_targets(hfarm, (1300, 900, 619, 170))
    centers = [x.center for x in hh]
    check("home_farm 右下：种子管理绿标 (1582,955)、一键收取宝箱 (1390,981)、EXP 圆徽 (1467,932) 都找到",
          any(near(c, (1582, 955), 8) for c in centers)
          and any(near(c, (1390, 981), 10) for c in centers)
          and any(near(c, (1467, 932), 8) for c in centers), str(centers))
    check("home_farm 右下：命中置信度 ≥0.5、面积都 ≥300（无碎点）",
          len(hh) >= 3 and all(x.confidence >= 0.5 and x.features.get("area", 0) >= 300 for x in hh),
          str([(x.confidence, x.features.get("area")) for x in hh]))
else:
    print("  跳过 home_farm（文件不在）")

# ════════════════════════════════════════════════════════════════════════
print()
print("三点五、真实帧：find_bright_targets 的 near 距离上限（lead_home_center_1 篮 1）")
print("-" * 56)

lead_home = load("lead_home_center_1.png")
if lead_home is None:
    print("  跳过（缺少 logs/lead_home_center_1.png）")
else:
    import math

    BASKET1 = (385, 730)
    all_hits = S.find_bright_targets(lead_home)
    dmin = min(math.hypot(h.center[0] - BASKET1[0], h.center[1] - BASKET1[1]) for h in all_hits)
    check("lead_home_center_1 全图：离篮 1 (385,730) 最近的亮块在 234px 外（(152,752)）",
          abs(dmin - 234.0) <= 2.0 and any(near(h.center, (152, 752), 6) for h in all_hits),
          f"dmin={dmin:.1f} hits={[h.center for h in all_hits]}")
    check("默认 max_area：整片亮背景（906571px 的连通块）不在结果里",
          all(h.features.get("area", 0) <= 60000 for h in all_hits),
          str([h.features.get("area") for h in all_hits]))
    near_default = S.find_bright_targets(lead_home, near=BASKET1)
    check("near=(385,730) + 默认半径 120px：234px 外的亮块被拒绝 → 空列表", near_default == [],
          str([(h.center, h.features.get("near_dist")) for h in near_default]))
    near_wide = S.find_bright_targets(lead_home, near=BASKET1, max_dist=250)
    check("near=(385,730) + max_dist=250：234px 的 (152,752) 被接受（near_dist≈234）；"
          "按距离排序时 209.8px 的 (226,867) 排第一",
          len(near_wide) >= 2
          and near(near_wide[0].center, (226, 867), 8)
          and 205 <= near_wide[0].features.get("near_dist", 0) <= 215
          and any(near(h.center, (152, 752), 6) and 228 <= h.features.get("near_dist", 0) <= 240
                  for h in near_wide),
          str([(h.center, h.features.get("near_dist")) for h in near_wide[:4]]))
    check("给 near 时结果按距离近→远排序",
          all((near_wide[i].features["near_dist"] <= near_wide[i + 1].features["near_dist"])
              for i in range(len(near_wide) - 1)))
    near_far = S.find_bright_targets(lead_home, near=(960, 540))
    check("near=(960,540) + 默认半径：只收附近的亮块、且都带 near_dist ≤120",
          all(h.features.get("near_dist", 999) <= 120.0 for h in near_far))

# ════════════════════════════════════════════════════════════════════════
print()
print("四、真实帧：find_envelope / find_icon_shape（b_esc_menu 顶部图标行）")
print("-" * 56)

menu = load("b_esc_menu.png")
if menu is None:
    print("  跳过（缺少 logs/b_esc_menu.png）")
else:
    env_full = S.find_envelope(menu)
    check("b_esc_menu 全图：找到邮件信封（中心约 (281,116)，31x24，置信度 ≥0.8）",
          env_full is not None and near(env_full.center, (281, 116), 4) and 28 <= env_full.w <= 34
          and 21 <= env_full.h <= 27 and env_full.confidence >= 0.8,
          env_full.describe() if env_full else "None")
    check("信封特征：顶左/顶中/顶右亮、底部中段暗（V 形折痕）",
          env_full is not None and env_full.features.get("top_left", 0) >= 0.5
          and env_full.features.get("top_mid", 0) >= 0.8 and env_full.features.get("bot_mid", 1) <= 0.5,
          str(env_full.features if env_full else None))
    env_reg = S.find_envelope(menu, (200, 75, 420, 80))
    check("b_esc_menu + region 图标行 → 仍命中信封 (281,116)",
          env_reg is not None and near(env_reg.center, (281, 116), 4), env_reg.describe() if env_reg else "None")

    icons = S.find_icon_shape(menu, (200, 75, 420, 80))
    check("find_icon_shape：图标行候选里含信封位置的块（且不止 1 个：铃铛/相机等同排）",
          len(icons) >= 3 and any(near(x.center, (281, 116), 4) for x in icons),
          str([x.describe() for x in icons]))
    check("find_icon_shape：候选特征带 fill/aspect/区域亮占比",
          icons and all(k in icons[0].features for k in ("fill", "aspect", "top_mid", "bot_mid")))

    # 负例：其他页面没有信封
    for rel in ("real/activity_daily100.png", "real/activity_weekly80.png", "real/home_farm.png", "b_f5.png"):
        im = load(rel)
        if im is None:
            print(f"  跳过负例 {rel}（文件不在）")
            continue
        check(f"{rel}：不误报信封", S.find_envelope(im) is None)

    # Frame offset：裁剪菜单左上角
    sub_env = Frame(image=menu[60:180, 150:500].copy(), offset=(150, 60))
    e_sub = S.find_envelope(sub_env)
    check("b_esc_menu 裁剪帧 offset=(150,60) → 信封中心回到 (281,116)",
          e_sub is not None and near(e_sub.center, (281, 116), 4), e_sub.describe() if e_sub else "None")

# ════════════════════════════════════════════════════════════════════════
print()
print("五、真实帧：find_tab_icon（带文字的图标 tab → 点文字上方的图标，不点文字）")
print("-" * 56)

sell_fail = load("frames/scheduler-flow-fail-home_base-sell_orders-120642.png")
if sell_fail is None:
    print("  跳过（缺少 logs/frames/scheduler-flow-fail-home_base-sell_orders-120642.png）")
else:
    h = S.find_tab_icon(sell_fail, (45, 1025, 98, 29))
    check("120642 出售页：订单看板文字框 (45,1025,98,29) → 上方图标中心≈(91,956)，不是文字中心 (94,1039)",
          h is not None and h.kind == "tab_icon" and near(h.center, (91, 956), 6)
          and abs(h.center[1] - 1039) > 40, h.describe() if h else "None")
    check("tab_icon 特征带 area/fill/gap",
          h is not None and all(k in h.features for k in ("area", "fill", "gap")),
          str(h.features if h else None))
    h2 = S.find_tab_icon(sell_fail, (37, 838, 105, 40))
    check("120642 出售页：行商手记文字框 → 上方图标中心≈(97,813)",
          h2 is not None and near(h2.center, (97, 813), 8), h2.describe() if h2 else "None")
    h3 = S.find_tab_icon(sell_fail, (666, 184, 140, 51))
    check("120642：「我的背包」是面板标题、上方没有 tab 图标 → None（不误点）",
          h3 is None, h3.describe() if h3 else "None")
    # 合成图：文字上方画亮色图标 → 找到；不画 → None
    syn_tab = np.full((300, 300, 3), 40, np.uint8)
    cv2.circle(syn_tab, (150, 220), 25, (228, 232, 236), -1)
    ht = S.find_tab_icon(syn_tab, (120, 270, 60, 20))
    check("合成：文字上方亮色图标 → 中心 (150,220)",
          ht is not None and near(ht.center, (150, 220), 4), ht.describe() if ht else "None")
    check("合成：文字上方没有图标 → None", S.find_tab_icon(np.full((300, 300, 3), 40, np.uint8),
                                                          (120, 270, 60, 20)) is None)

print()
print("-" * 56)
print("全部通过" if fails == 0 else f"{fails} 个失败")
sys.exit(0 if fails == 0 else 1)
