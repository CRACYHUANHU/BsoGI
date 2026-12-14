"""测试：小地图定位（合成地图 + 已知真值）。

做法：程序生成一张有纹理的"大地图"，从中裁出很多小块当"小地图画面"，
再让定位器反推每块在底图上的位置和旋转。因为位置是我们裁的，所以能算真实误差。

用法::

    python tests/test_minimap.py
"""
from __future__ import annotations

import math
import os
import sys
import tempfile

import tempdir as _td  # noqa: E402  统一清理

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import cv2
import numpy as np

from bso_gi.capture.frame import Frame
from bso_gi.vision.minimap import MinimapConfig, MiniMapLocator


def make_textured_map(w=1200, h=900) -> np.ndarray:
    """造一张"像地图"的纹理图。

    关键：**特征点密度要够**。早期的版本只画稀疏的圆和线，
    切 200x200 的小块只剩 28~37 个特征点，旋转 15° 后匹配对太少，
    RANSAC 根本算不出变换——那是合成图的问题，不是算法的。
    真实游戏小地图里有道路、建筑边缘、文字，密度高得多。
    """
    rng = np.random.RandomState(7)
    img = np.full((h, w, 3), 34, np.uint8)

    # 道路：一组随机折线
    for _ in range(40):
        pts = np.array([[int(rng.randint(0, w)), int(rng.randint(0, h))] for _ in range(5)],
                       np.int32)
        cv2.polylines(img, [pts], False, (70 + int(rng.randint(0, 60)),) * 3, 3)

    # 建筑/地块：大量小矩形与圆
    for _ in range(900):
        cx, cy = int(rng.randint(0, w)), int(rng.randint(0, h))
        rw, rh = int(rng.randint(4, 18)), int(rng.randint(4, 18))
        color = (int(rng.randint(50, 220)), int(rng.randint(50, 220)), int(rng.randint(50, 220)))
        if rng.rand() < 0.5:
            cv2.circle(img, (cx, cy), max(2, rw // 2), color, -1)
        else:
            cv2.rectangle(img, (cx, cy), (cx + rw, cy + rh), color, -1)

    # 网格 + 噪声，进一步增加可匹配的角点
    for x in range(0, w, 24):
        cv2.line(img, (x, 0), (x, h), (46, 44, 42), 1)
    for y in range(0, h, 24):
        cv2.line(img, (0, y), (w, y), (46, 44, 42), 1)
    noise = rng.randint(0, 26, (h, w, 3), dtype=np.uint8)
    return cv2.add(img, noise)


def main() -> int:
    fails = 0

    def check(name, cond, detail=""):
        nonlocal fails
        if cond:
            print(f"  ok    {name}")
        else:
            fails += 1
            print(f"  FAIL  {name}  {detail}")

    print("小地图定位")
    print("-" * 56)

    big = make_textured_map()
    BH, BW = big.shape[:2]
    print(f"底图 {BW}x{BH}")

    W = 200
    cfg = MinimapConfig(region=(0, 0, W, W), inset=0, circular_mask=False,
                        min_inliers=8, detector="sift")
    loc = MiniMapLocator(big, cfg)
    check("底图特征点足够", len(loc.kp_base) > 800, f"{len(loc.kp_base)}")

    # ── 1. 平移定位 ─────────────────────────────────────────────────────
    print("\n平移定位")
    for (tx, ty) in [(200, 150), (600, 400), (900, 650)]:
        patch = big[ty:ty + W, tx:tx + W]
        if patch.shape[0] != W or patch.shape[1] != W:
            continue
        frame_img = np.zeros((400, 400, 3), np.uint8)
        frame_img[0:W, 0:W] = patch
        pose = loc.locate(Frame(image=frame_img))
        if pose is None:
            check(f"定位 ({tx},{ty})", False, "返回 None")
            continue
        ex, ey = tx + W / 2, ty + W / 2
        err = math.hypot(pose.x - ex, pose.y - ey)
        check(f"定位 ({tx},{ty}) 误差 {err:.1f}px", err < 14,
              f"期望 ({ex:.0f},{ey:.0f}) 得到 ({pose.x:.0f},{pose.y:.0f})")

    # ── 2. 旋转定位 ─────────────────────────────────────────────────────
    print("\n旋转定位（模拟「锁定方向」模式下地图会转）")
    base_patch = big[300:300 + W, 400:400 + W]
    for angle in (15, -25, 40, 90):
        m = cv2.getRotationMatrix2D((W / 2, W / 2), angle, 1.0)
        rotated = cv2.warpAffine(base_patch, m, (W, W))
        pose = loc.locate(Frame(image=rotated))
        if pose is None:
            check(f"旋转 {angle}°", False, "返回 None")
            continue
        ex, ey = 400 + W / 2, 300 + W / 2
        err = math.hypot(pose.x - ex, pose.y - ey)
        check(f"旋转 {angle}° 定位（误差 {err:.1f}px）", err < 18,
              f"期望 ({ex:.0f},{ey:.0f}) 得到 ({pose.x:.0f},{pose.y:.0f})")

    # ── 3. 持久化 ───────────────────────────────────────────────────────
    print("\n持久化")
    tmp = _td.tempdir()
    p = os.path.join(tmp, "map.npz")
    loc.save(p)
    check("保存成功", os.path.exists(p))
    back = MiniMapLocator.load(p)
    check("载入成功", back.base.shape == big.shape)
    check("配置保留", tuple(back.cfg.region) == (0, 0, W, W), str(back.cfg.region))

    patch = big[500:500 + W, 300:300 + W]
    pose = back.locate(Frame(image=patch))
    check("载入后仍能定位", pose is not None, str(pose))
    if pose:
        err = math.hypot(pose.x - (300 + W / 2), pose.y - (500 + W / 2))
        check(f"载入后误差 {err:.1f}px", err < 14, f"({pose.x:.0f},{pose.y:.0f})")

    # ── 4. 负例 ─────────────────────────────────────────────────────────
    print("\n负例")
    noise = np.random.randint(0, 255, (W, W, 3), dtype=np.uint8)
    r = back.locate(Frame(image=noise))
    check("纯噪声不误报", r is None or r.inliers < 20, str(r))
    check("纯黑返回 None", back.locate(Frame(image=np.zeros((W, W, 3), np.uint8))) is None)

    # ── 5. 裁剪 ─────────────────────────────────────────────────────────
    print("\n裁剪")
    img = np.zeros((100, 400, 3), np.uint8)
    img[0:100, 0:200] = big[0:100, 0:200]

    rect_cfg = MinimapConfig(region=(10, 10, 180, 180), inset=4, circular_mask=False)
    loc3 = MiniMapLocator(big, rect_cfg)
    patch3 = loc3.crop(Frame(image=img))
    check("裁剪成功", patch3 is not None, str(getattr(patch3, "shape", None)))
    if patch3 is not None:
        check("裁剪尺寸正确（含边界截断）",
              abs(patch3.shape[0] - 86) <= 2 and abs(patch3.shape[1] - 172) <= 2,
              str(patch3.shape))
        check("矩形模式不遮角", int(patch3[0, 0].sum()) > 0, str(patch3[0, 0]))

    circ_cfg = MinimapConfig(region=(10, 10, 180, 180), inset=4, circular_mask=True)
    loc5 = MiniMapLocator(big, circ_cfg)
    patch5 = loc5.crop(Frame(image=img))
    check("圆形遮罩生效", patch5 is not None and int(patch5[0, 0].sum()) == 0,
          str(getattr(patch5, "shape", None)))

    loc6 = MiniMapLocator(big, MinimapConfig(region=(5000, 5000, 100, 100)))
    check("区域越界返回 None", loc6.crop(Frame(image=img)) is None)

    print("-" * 56)
    print("全部通过" if fails == 0 else f"{fails} 个失败")
    return 0 if fails == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
