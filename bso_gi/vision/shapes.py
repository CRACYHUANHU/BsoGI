"""纯颜色 / 形状定位（不依赖模板图片）：弹窗关闭 X、亮色/环形可点物、菜单图标。

三个入口都接受 ``Frame`` 或 BGR ndarray；``region`` 用**客户区坐标**（与 ``vision.match`` 一致），
Frame 带 ``offset`` 时结果自动换算回客户区。结果 :class:`ShapeHit` 带 box / center / confidence，
``to_match()`` 可转成 ``vision.match.Match`` 复用现有识别/点击流水线。

阈值与尺寸来自本机 1920×1080 客户区真实帧（2026-12-16 实测；尺寸按图像短边/1080 等比缩放）：

- ``find_close_x``（``logs/real/harvest_popup.png``、``harvest_popup2.png`` 的「收获物品」弹窗）：
  深色圆底灰度 58–60（所在标题条背景 99–101）、白叉灰度 254；圆底 48×48（fill 0.79）、
  白叉 142 px（占框 6.2%，质心在框中心 0.49/0.49，四象限 34/34/37/37；
  对角臂集中度 mean|sin(2θ)|=0.95，平均半径 0.36 半边长）。判据：灰度<88 的近圆
  暗斑（30–80px、fill≥0.55）+ 内部白像素（>175）占 3%–20%、质心近中心、四象限都有白叉臂、
  对角臂集中度 ≥0.84、平均半径 0.2–0.6。
  活动页/种子仓库那种「无圆底白 X」不命中（实测 activity_daily100、seed_warehouse 为 0）。
- ``find_bright_targets``（HSV S≥90 且 V≥150；闭运算 9）：周常页 ``activity_weekly80`` 底部
  4 个亮盒子实测 S 中位 49–57、V 203–231（灰盒 100：S 37、V 178）→ 4 个 48×37 块，中心约
  (797,987)/(1007,987)/(1218,987)/(1428,988)；全灰的 ``activity_daily100`` 底部 0 个。
  ``home_farm`` 右下：一键收取宝箱 (1346,929,88,105)、EXP 圆徽 (1437,905,60,54)、
  种子管理绿标 (1558,933,48,45)；``seed_warehouse`` 一键添加黄圆 (1657,928,79,80)
  （黄圆 H 21–26、S 中位 139、V 243）。面积上限 60000：``lead_home_center_1`` 里整片亮背景
  连成 906571px 一块，不设上限会被当成"亮块"；``near`` 参考点半径默认 120px（按帧高缩放）：
  该帧篮 1 (385,730) 附近的亮块都在 210px 外（按距离排：(226,867) 209.8、(152,752) 234.0；
  默认按置信度取前 12 时最近的是 234.0）→ 全部被挡掉。
- ``find_envelope``（``logs/b_esc_menu.png`` 顶部图标行）：白色信封 31×24、fill 0.62、ar 1.29；
  顶部三块都白（topL 0.67 / topM 0.93 / topR 0.81）、底部中段暗（botM 0.34，V 形折痕）、
  顶边整条白（top_edge 0.97）、左右中段白边（0.57 / 0.40）；旁边铃铛 topL 0.27，相机样图标
  topM 0.72 / botM 0.65，场景里其它同形白块 top_edge≤0.92 或 left_mid≤0.25 或 right_mid=0
  → 用这组区域亮占比签名区分。esc 菜单实测中心 (281,116)（模板 ``menu_btn_mail`` 命中点
  (286,116) 附近）。

全库扫描（logs/ + logs/real + logs/frames，约 200 帧）：find_close_x 命中 28 帧，除 X 自身
裁剪图外全部是「收获物品」弹窗 (1856,265)；find_envelope 收紧后命中仅剩菜单帧/菜单裁剪图
（(281,116) 一带）。非菜单画面若仍有个别同形图标，调用时传菜单图标行 region 或配合
screen_state 的 menu 状态。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional

import cv2
import numpy as np

from .match import Match

# ── 阈值常量（来源见模块 docstring；尺寸按 1080p 参考，传入图像按短边/1080 缩放）──
CLOSE_X_DARK_MAX = 88          # 圆底暗像素上限（实测 58–60；标题条底色 99–101）
CLOSE_X_WHITE_MIN = 175        # 白叉像素下限（实测 254）
CLOSE_X_SIZE = (30, 80)        # 圆底边长范围（实测 48）
CLOSE_X_FILL_MIN = 0.55        # 圆底连通域填充率（圆≈0.785，实测 0.79）
CLOSE_X_WHITE_RATIO = (0.03, 0.20)  # 白叉像素 / 框面积（实测 0.062）
CLOSE_X_CENTER_TOL = 0.15      # 白叉质心相对框中心的偏移容差（实测 0.01）
CLOSE_X_ARM_MIN = 0.84         # 白叉沿对角方向的集中度 mean|sin(2θ)|（实测 0.95；圆点/星形 0.57–0.82）
CLOSE_X_RADIAL = (0.2, 0.6)    # 白像素平均半径 / 半边长（实测 0.36；整块高光 0.7+）

BRIGHT_SAT_MIN = 90            # 亮色目标 HSV 饱和度下限
BRIGHT_VAL_MIN = 150           # 亮色目标 HSV 亮度下限
BRIGHT_CLOSE_KERNEL = 9        # 闭运算核（把盒子描边/高光连成一块）
BRIGHT_MIN_AREA = 300          # 最小连通域面积（1080p 下；滤掉数字/小数点碎块）
BRIGHT_MAX_AREA = 60000        # 最大连通域面积（1080p 下；滤掉整片场景高亮/背景，如 lead_home_center_1 那块 906571px）
BRIGHT_NEAR_MAX_DIST = 120.0   # 给了参考点时的默认半径（px，按 1080p；按帧高缩放）

ENVELOPE_WHITE_MIN = 150       # 白色图标灰度下限
ENVELOPE_SAT_MAX = 110         # 白色图标饱和度上限（挡掉彩色高亮）
ENVELOPE_SIZE = (20, 60, 15, 45)   # w / h 范围（实测 31×24）
ENVELOPE_ASPECT = (1.1, 1.6)   # w/h（实测 1.29）
ENVELOPE_FILL = (0.45, 0.78)   # 连通域填充率（实测 0.62）
ENVELOPE_MIN_AREA = 180        # 面积下限（1080p）
ENVELOPE_MAX_AREA = 1400


@dataclass
class ShapeHit:
    """一个形状定位结果。box 为客户区坐标（x, y, w, h）。"""

    kind: str
    x: int
    y: int
    w: int
    h: int
    confidence: float = 0.0
    features: dict = field(default_factory=dict)

    @property
    def center(self) -> tuple[int, int]:
        return self.x + self.w // 2, self.y + self.h // 2

    @property
    def box(self) -> tuple[int, int, int, int]:
        return self.x, self.y, self.w, self.h

    @property
    def area(self) -> int:
        return self.w * self.h

    def to_match(self, name: str = "") -> Match:
        """转成 Match（kind="shape"），方便直接接现有识别/点击代码。"""
        return Match(name=name or self.kind, x=self.x, y=self.y, w=self.w, h=self.h,
                     score=float(self.confidence), kind="shape")

    def describe(self) -> str:
        return (f"{self.kind} center=({self.center[0]},{self.center[1]}) "
                f"box={self.box} conf={self.confidence:.2f}")


# ── 输入 / 区域小工具 ─────────────────────────────────────────────────────
def _as_bgr(image: Any) -> tuple[Optional[np.ndarray], int, int]:
    """Frame / ndarray → (BGR 图, offset_x, offset_y)；空图返回 (None, 0, 0)。"""
    img = getattr(image, "image", image)
    if img is None:
        return None, 0, 0
    if not isinstance(img, np.ndarray):
        try:
            img = np.asarray(img)
        except Exception:  # noqa: BLE001
            return None, 0, 0
    if img.size == 0 or img.ndim < 2:
        return None, 0, 0
    if img.ndim == 2:
        img = cv2.cvtColor(img, cv2.COLOR_GRAY2BGR)
    elif img.ndim == 3 and img.shape[2] == 4:
        img = cv2.cvtColor(img, cv2.COLOR_BGRA2BGR)
    off = getattr(image, "offset", (0, 0)) or (0, 0)
    return img, int(off[0]), int(off[1])


def _crop_region(img: np.ndarray, off_x: int, off_y: int,
                 region: Optional[tuple[int, int, int, int]]
                 ) -> tuple[Optional[np.ndarray], int, int]:
    """按客户区坐标 region 裁出子图，并返回子图在客户区里的原点 (off_x, off_y)。"""
    if region is None:
        return img, off_x, off_y
    rx, ry, rw, rh = [int(v) for v in region]
    h, w = img.shape[:2]
    x0 = max(0, rx - off_x)
    y0 = max(0, ry - off_y)
    x1 = min(w, rx - off_x + rw)
    y1 = min(h, ry - off_y + rh)
    if x1 <= x0 or y1 <= y0:
        return None, 0, 0
    return img[y0:y1, x0:x1], off_x + x0, off_y + y0


def _scale(img: np.ndarray) -> float:
    """尺寸系数：全尺寸帧按 高/1080 缩放（1080p=1.0）；小图（裁剪块 / 合成图，高<540）按 1:1 像素。"""
    try:
        h = int(img.shape[0])
    except Exception:  # noqa: BLE001
        return 1.0
    if h < 540:
        return 1.0
    return max(0.5, min(3.0, h / 1080.0))


def _clamp01(v: float) -> float:
    return 0.0 if v < 0 else (1.0 if v > 1.0 else float(v))


def _ellipse(k: int) -> np.ndarray:
    k = max(1, int(k))
    return cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k))


# ── 1) 弹窗右上角关闭 X（深色圆底 + 白色叉）──────────────────────────────
def find_close_x(image: Any, region: Optional[tuple[int, int, int, int]] = None, *,
                 dark_max: int = CLOSE_X_DARK_MAX,
                 white_min: int = CLOSE_X_WHITE_MIN,
                 min_confidence: float = 0.5) -> Optional[ShapeHit]:
    """定位「深色圆底 + 白色 X」的弹窗关闭按钮，返回置信度最高的一个（None=没有）。"""
    img, off_x, off_y = _as_bgr(image)
    if img is None:
        return None
    s = _scale(img)
    sub, off_x, off_y = _crop_region(img, off_x, off_y, region)
    if sub is None:
        return None
    gray = cv2.cvtColor(sub, cv2.COLOR_BGR2GRAY)
    dark = (gray < int(dark_max)).astype(np.uint8) * 255
    # 闭运算把被白叉/亮边切开的圆底连回一整块
    closed = cv2.morphologyEx(dark, cv2.MORPH_CLOSE, _ellipse(max(3, int(round(7 * s)))))
    n, _labels, stats, _cent = cv2.connectedComponentsWithStats(closed, connectivity=8)
    lo, hi = int(CLOSE_X_SIZE[0] * s), int(CLOSE_X_SIZE[1] * s)
    wr_lo, wr_hi = CLOSE_X_WHITE_RATIO
    q_min_px = max(6, int(round(12 * s * s)))
    best: Optional[ShapeHit] = None
    for i in range(1, n):
        x, y, w, h, area = [int(v) for v in stats[i]]
        if not (lo <= w <= hi and lo <= h <= hi):
            continue
        if w / float(h) < 0.72 or w / float(h) > 1.38:
            continue
        fill = area / float(w * h)
        if fill < CLOSE_X_FILL_MIN:
            continue
        sub_gray = gray[y:y + h, x:x + w]
        white = sub_gray > int(white_min)
        white_count = int(white.sum())
        white_ratio = white_count / float(w * h)
        if not (wr_lo <= white_ratio <= wr_hi):
            continue
        ys, xs = np.nonzero(white)
        if len(xs) == 0:
            continue
        cx_rel = float(xs.mean()) / w
        cy_rel = float(ys.mean()) / h
        off_center = abs(cx_rel - 0.5) + abs(cy_rel - 0.5)
        if off_center > CLOSE_X_CENTER_TOL:
            continue
        quads = [
            int(white[:h // 2, :w // 2].sum()),
            int(white[:h // 2, w // 2:].sum()),
            int(white[h // 2:, :w // 2].sum()),
            int(white[h // 2:, w // 2:].sum()),
        ]
        q_min, q_max = min(quads), max(quads)
        if q_min < q_min_px:
            continue
        # 白叉是四条对角臂：白像素应集中在 ±45°/±135° 方向、平均半径约 0.36 半边长
        xs_f = xs.astype(np.float64) - w / 2.0
        ys_f = ys.astype(np.float64) - h / 2.0
        ang = np.arctan2(ys_f, xs_f)
        arm = float(np.abs(np.sin(2.0 * ang)).mean()) if len(xs) else 0.0
        mean_r = float(np.hypot(xs_f, ys_f).mean() / max(1.0, w / 2.0)) if len(xs) else 0.0
        if arm < CLOSE_X_ARM_MIN:
            continue
        if mean_r < CLOSE_X_RADIAL[0] or mean_r > CLOSE_X_RADIAL[1]:
            continue
        roundness = _clamp01(1.0 - abs(fill - 0.79) / 0.79)
        white_score = _clamp01(1.0 - abs(white_ratio - 0.06) / 0.06)
        balance = _clamp01(q_min / max(1, q_max))
        arm_score = _clamp01((arm - 0.6) / 0.35)
        conf = _clamp01(0.25 + 0.20 * roundness + 0.20 * white_score
                        + 0.15 * balance + 0.20 * arm_score - 0.5 * off_center)
        if conf < min_confidence:
            continue
        hit = ShapeHit("close_x", x + off_x, y + off_y, w, h, round(conf, 3),
                       {"white_px": white_count, "white_ratio": round(white_ratio, 3),
                        "fill": round(fill, 2), "quads": quads,
                        "arm": round(arm, 3), "mean_r": round(mean_r, 3)})
        if best is None or hit.confidence > best.confidence:
            best = hit
    return best


# ── 2) 亮色 / 环形可点物（宝箱亮块、亮起的按钮、亮色圆标）────────────────
def find_bright_targets(image: Any, region: Optional[tuple[int, int, int, int]] = None, *,
                        sat_min: int = BRIGHT_SAT_MIN, val_min: int = BRIGHT_VAL_MIN,
                        close_kernel: int = BRIGHT_CLOSE_KERNEL,
                        min_area: int = BRIGHT_MIN_AREA,
                        max_area: int = BRIGHT_MAX_AREA,
                        near: Optional[tuple[int, int]] = None,
                        max_dist: float = BRIGHT_NEAR_MAX_DIST,
                        max_results: int = 12,
                        min_confidence: float = 0.0) -> list[ShapeHit]:
    """找亮色 / 环形可点物（HSV 高饱和高亮连通域）。坐标是客户区。

    - 活跃页宝箱「亮盒 / 灰盒」：亮盒 S 49-57 / V 203-231，灰盒 S 37 / V 178 → 只亮盒过阈。
    - 家园「一键收取」宝箱（杂色亮块）、种子管理绿标、一键添加黄圆（S 139 / V 243）。
    - 环形（中心有洞）得分更高：``features["hole_ratio"]`` 是内孔面积 / 外轮廓面积。
    - ``near=(x, y)``（客户区参考点，例如刚识别到的篮子中心）：只保留中心距它
      ≤ ``max_dist``（默认 120px，按帧高缩放）的亮块，并按距离从近到远排序；
      ``features["near_dist"]`` 记距离。用来挡掉画面里别处（>200px 外）的亮块。
    - 不给 ``near`` 时按置信度从高到低返回。``max_area`` 默认 60000（1080p）挡掉整片亮背景。
    """
    img, off_x, off_y = _as_bgr(image)
    if img is None:
        return []
    s = _scale(img)
    sub, off_x, off_y = _crop_region(img, off_x, off_y, region)
    if sub is None:
        return []
    hsv = cv2.cvtColor(sub, cv2.COLOR_BGR2HSV)
    sat, val = hsv[:, :, 1], hsv[:, :, 2]
    mask = (((sat >= int(sat_min)) & (val >= int(val_min))).astype(np.uint8)) * 255
    if close_kernel and int(close_kernel) > 1:
        mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, _ellipse(int(close_kernel)))
    n, labels, stats, _cent = cv2.connectedComponentsWithStats(mask, connectivity=8)
    area_lo = max(8, int(round(float(min_area) * s * s)))
    area_hi = int(round(float(max_area) * s * s)) if max_area else 0
    radius = float(max_dist) * s if near is not None else 0.0
    hits: list[ShapeHit] = []
    for i in range(1, n):
        x, y, w, h, area = [int(v) for v in stats[i]]
        if area < area_lo or (area_hi and area > area_hi):
            continue
        comp = (labels[y:y + h, x:x + w] == i).astype(np.uint8) * 255
        fill = area / float(w * h)
        # 内孔（环形）：外轮廓面积 vs 子轮廓面积
        hole_ratio = 0.0
        circularity = 0.0
        try:
            res = cv2.findContours(comp, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_SIMPLE)
            contours, hier = (res[0], res[1]) if len(res) == 2 else (res[1], res[2])
            hp = hier[0] if hier is not None else []
            outer_area = 0.0
            hole_area = 0.0
            outer_cnt = None
            for ci, cnt in enumerate(contours or []):
                a = float(cv2.contourArea(cnt))
                parent = int(hp[ci][3]) if len(hp) > ci and len(hp[ci]) > 3 else -1
                if parent == -1:
                    outer_area += a
                    if outer_cnt is None or a > cv2.contourArea(outer_cnt):
                        outer_cnt = cnt
                else:
                    hole_area += a
            if outer_area > 0:
                hole_ratio = _clamp01(hole_area / outer_area)
            if outer_cnt is not None:
                per = float(cv2.arcLength(outer_cnt, True))
                if per > 0:
                    circularity = _clamp01(4.0 * np.pi * area / (per * per))
        except Exception:  # noqa: BLE001
            pass
        comp_sat = sat[y:y + h, x:x + w][comp > 0]
        comp_val = val[y:y + h, x:x + w][comp > 0]
        mean_sat = float(comp_sat.mean()) if comp_sat.size else 0.0
        mean_val = float(comp_val.mean()) if comp_val.size else 0.0
        sat_score = _clamp01((mean_sat - sat_min) / max(1.0, 255.0 - sat_min))
        val_score = _clamp01((mean_val - val_min) / max(1.0, 255.0 - val_min))
        compact = _clamp01(fill / 0.6)
        ring = _clamp01(hole_ratio / 0.4)
        conf = _clamp01(0.30 + 0.20 * sat_score + 0.20 * val_score + 0.15 * compact + 0.15 * ring)
        if conf < float(min_confidence):
            continue
        feats = {"area": area, "fill": round(fill, 2),
                 "mean_sat": round(mean_sat, 1), "mean_val": round(mean_val, 1),
                 "hole_ratio": round(hole_ratio, 3),
                 "circularity": round(circularity, 2)}
        dist = None
        if near is not None:
            cx = x + off_x + w / 2.0
            cy = y + off_y + h / 2.0
            dist = float(np.hypot(cx - float(near[0]), cy - float(near[1])))
            if dist > radius:
                continue
            feats["near_dist"] = round(dist, 1)
        hits.append(ShapeHit("bright", x + off_x, y + off_y, w, h, round(conf, 3), feats))
    if near is not None:
        # 有参考点：最近的优先（同距离按置信度）
        hits.sort(key=lambda hh: (hh.features.get("near_dist", 1e9), -hh.confidence))
    else:
        hits.sort(key=lambda hh: (-hh.confidence, -hh.area))
    return hits[:max(1, int(max_results))]


# ── 3) 白色图标形状（菜单图标行）→ 具体：邮件信封 ─────────────────────────
def _icon_signature(gray: np.ndarray, x: int, y: int, w: int, h: int) -> dict:
    """图标内部亮区占比签名：顶左 / 顶中 / 顶右 / 中中 / 底中。"""
    sub = gray[y:y + h, x:x + w]

    def bright(ys: slice, xs: slice) -> float:
        part = sub[ys, xs]
        return float((part >= ENVELOPE_WHITE_MIN).mean()) if part.size else 0.0

    top_edge = bright(slice(0, max(1, int(h * 0.08))), slice(0, w))
    left_mid = bright(slice(int(h * 0.35), max(int(h * 0.35) + 1, int(h * 0.65))), slice(0, max(1, int(w * 0.15))))
    right_mid = bright(slice(int(h * 0.35), max(int(h * 0.35) + 1, int(h * 0.65))),
                       slice(max(0, int(w * 0.85)), w))
    return {
        "top_left": bright(slice(0, h // 2), slice(0, max(1, w // 3))),
        "top_mid": bright(slice(0, h // 2), slice(w // 3, max(w // 3 + 1, 2 * w // 3))),
        "top_right": bright(slice(0, h // 2), slice(2 * w // 3, w)),
        "mid_mid": bright(slice(h // 3, max(h // 3 + 1, 2 * h // 3)), slice(w // 3, max(w // 3 + 1, 2 * w // 3))),
        "bot_mid": bright(slice(h // 2, h), slice(w // 3, max(w // 3 + 1, 2 * w // 3))),
        "top_edge": top_edge,     # 顶部细边整条白（实测信封 0.97）
        "left_mid": left_mid,     # 左边缘中段白（信封 0.57；同形白块多为 0.0–0.2）
        "right_mid": right_mid,   # 右边缘中段白（信封 0.40）
    }


def _white_icon_blobs(img: np.ndarray, off_x: int, off_y: int, s: float,
                      min_area: int, max_area: int, aspect: tuple[float, float],
                      fill: tuple[float, float]) -> list[dict]:
    """白色（低饱和高亮）连通域 → 候选图标框（客户区坐标）。"""
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    sat = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)[:, :, 1]
    white = ((gray >= ENVELOPE_WHITE_MIN) & (sat <= ENVELOPE_SAT_MAX)).astype(np.uint8) * 255
    n, _labels, stats, _cent = cv2.connectedComponentsWithStats(white, connectivity=8)
    wlo, whi, hlo, hhi = [int(v * s) for v in ENVELOPE_SIZE]
    area_lo = max(16, int(round(float(min_area) * s * s)))
    area_hi = int(round(float(max_area) * s * s))
    out: list[dict] = []
    for i in range(1, n):
        x, y, w, h, area = [int(v) for v in stats[i]]
        if area < area_lo or area > area_hi:
            continue
        if not (wlo <= w <= whi and hlo <= h <= hhi):
            continue
        ar = w / float(h)
        if ar < float(aspect[0]) or ar > float(aspect[1]):
            continue
        f = area / float(w * h)
        if f < float(fill[0]) or f > float(fill[1]):
            continue
        out.append({"x": x, "y": y, "w": w, "h": h, "area": area, "fill": f, "aspect": ar,
                    "sig": _icon_signature(gray, x, y, w, h)})
    return out


def find_icon_shape(image: Any, region: Optional[tuple[int, int, int, int]] = None, *,
                    min_area: int = ENVELOPE_MIN_AREA, max_area: int = ENVELOPE_MAX_AREA,
                    aspect: tuple[float, float] = ENVELOPE_ASPECT,
                    fill: tuple[float, float] = ENVELOPE_FILL,
                    max_results: int = 10) -> list[ShapeHit]:
    """通用：找「白色小图标」形状块（菜单图标行这类），返回候选（不含具体图标语义）。"""
    img, off_x, off_y = _as_bgr(image)
    if img is None:
        return []
    s = _scale(img)
    sub, off_x, off_y = _crop_region(img, off_x, off_y, region)
    if sub is None:
        return []
    blobs = _white_icon_blobs(sub, off_x, off_y, s, min_area, max_area, aspect, fill)
    blobs.sort(key=lambda b: -b["area"])
    out = []
    for b in blobs[:max(1, int(max_results))]:
        out.append(ShapeHit("icon", b["x"] + off_x, b["y"] + off_y, b["w"], b["h"],
                            round(_clamp01(0.4 + 0.3 * b["fill"] + 0.3 * _clamp01((b["aspect"] - 1.0) / 0.6)), 3),
                            {"area": b["area"], "fill": round(b["fill"], 2),
                             "aspect": round(b["aspect"], 2), **b["sig"]}))
    return out


def _envelope_signature_ok(blob: dict) -> bool:
    """信封硬条件：顶左/顶右/顶中都白、底中段暗（V 形折痕）、顶边整条白、左右中段有白边。

    实测信封：top_left .69 / top_mid .93 / top_right .81 / bot_mid .34 / top_edge .97 /
    left_mid .57 / right_mid .40。铃铛 top_left .27；其它同形白块 top_edge≤.92 或
    left_mid≤.25 或 right_mid=0 → 都被挡掉。
    """
    sig = blob["sig"]
    return (sig["top_left"] >= 0.5 and sig["top_right"] >= 0.5
            and sig["top_mid"] >= 0.8 and sig["bot_mid"] <= 0.55
            and sig.get("top_edge", 0.0) >= 0.85
            and sig.get("left_mid", 0.0) >= 0.35
            and sig.get("right_mid", 0.0) >= 0.2)


def _envelope_score(blob: dict) -> float:
    """信封图标签名：顶左/顶右/顶中都白 + 底部中段暗（V 形折痕）+ 宽扁比例。"""
    if not _envelope_signature_ok(blob):
        return 0.0
    sig = blob["sig"]
    score = 0.0
    if 1.15 <= blob["aspect"] <= 1.55:
        score += 0.20
    if sig["top_left"] >= 0.5 and sig["top_right"] >= 0.5:
        score += 0.25
    if sig["top_mid"] >= 0.8:
        score += 0.20
    if sig["bot_mid"] <= 0.5:
        score += 0.25
    if 0.55 <= sig["mid_mid"] <= 0.85:
        score += 0.10
    return round(min(1.0, score), 3)


def find_envelope(image: Any, region: Optional[tuple[int, int, int, int]] = None, *,
                  min_confidence: float = 0.7) -> Optional[ShapeHit]:
    """找 ESC 菜单里的邮件信封图标（白色宽信封、底部 V 形折痕），返回最像的一个。

    在 b_esc_menu 全图/图标行 region 上都命中 (281,116)；其它画面（家园/活跃页）实测为
    None。它按「白色圆角块 + 顶三块亮 + 底中段暗」判形，非菜单画面里偶尔会有同形白色
    图标命中（全库扫描约 66 帧里有若干）→ 调用时尽量传菜单图标行 region，或配合
    screen_state 的 menu 状态一起用。
    """
    img, off_x, off_y = _as_bgr(image)
    if img is None:
        return None
    s = _scale(img)
    sub, off_x, off_y = _crop_region(img, off_x, off_y, region)
    if sub is None:
        return None
    blobs = _white_icon_blobs(sub, off_x, off_y, s, ENVELOPE_MIN_AREA, ENVELOPE_MAX_AREA,
                              ENVELOPE_ASPECT, ENVELOPE_FILL)
    best: Optional[ShapeHit] = None
    best_score = -1.0
    for b in blobs:
        if not _envelope_signature_ok(b):
            continue
        score = _envelope_score(b)
        if score < float(min_confidence) or score <= best_score:
            continue
        best_score = score
        best = ShapeHit("envelope", b["x"] + off_x, b["y"] + off_y, b["w"], b["h"], score,
                        {"area": b["area"], "fill": round(b["fill"], 2),
                         "aspect": round(b["aspect"], 2), **{k: round(v, 2) for k, v in b["sig"].items()}})
    return best


# ── 4) 带文字的图标 tab：文字框 → 上方/旁边的图标中心 ───────────────────────
TAB_ICON_UP = 150              # 文字框上方搜索高度（1080p px）
TAB_ICON_SIDE = 150            # 上方找不到时，文字左右两侧搜索宽度
TAB_ICON_V_MIN = 160           # 图标亮像素下限（HSV V）
TAB_ICON_S_MAX = 90            # 图标低饱和上限（挡住彩色背景）
TAB_ICON_MIN_AREA = 250        # 图标块最小面积（1080p）
TAB_ICON_MAX_GAP = 80          # 图标底边到文字框顶边的最大间距（1080p）
TAB_ICON_CLOSE_KERNEL = 5


def _tab_icon_candidates(mask: np.ndarray, x0: int, y0: int, min_area: float,
                         s: float) -> list[dict]:
    """在 mask 的子区域里找图标块（bbox + 面积）；x0/y0 是子区域在整图里的原点。"""
    closed = cv2.morphologyEx(mask, cv2.MORPH_CLOSE,
                              _ellipse(max(3, int(round(TAB_ICON_CLOSE_KERNEL * s)))))
    n, _labels, stats, _cent = cv2.connectedComponentsWithStats(closed, connectivity=8)
    out: list[dict] = []
    for i in range(1, n):
        x, y, w, h, area = [int(v) for v in stats[i]]
        if area < min_area:
            continue
        ar = w / float(max(1, h))
        if ar < 0.4 or ar > 2.5:
            continue
        out.append({"x": x0 + x, "y": y0 + y, "w": w, "h": h, "area": area})
    return out


def find_tab_icon(image: Any, text_box: tuple[int, int, int, int], *,
                  v_min: int = TAB_ICON_V_MIN, s_max: int = TAB_ICON_S_MAX,
                  up: int = TAB_ICON_UP, side: int = TAB_ICON_SIDE,
                  min_area: int = TAB_ICON_MIN_AREA,
                  max_gap: int = TAB_ICON_MAX_GAP) -> Optional[ShapeHit]:
    """找文字标签对应的 tab 图标中心（点图标，不点文字）。

    ``text_box`` 是 OCR 文字框（客户区坐标 x,y,w,h）。先在文字框**上方**找最近的亮色
    图标块；上方没有再看左右两侧。返回 ``ShapeHit(kind="tab_icon")``，None 表示没找到。

    实测（logs/frames/scheduler-flow-fail-home_base-sell_orders-120642.png，出售页底部 tab）：
    订单看板文字框 (45,1025,98,29) → 图标 bbox (30,895,122,123) 中心 (91,956)；
    行商手记文字框 (37,838,105,40) → 白图标 (80,798,34,30) 中心 (97,813)。

    图标可点区域是圆形图标本身，文字中心 (94,1039) 点了不切页，所以点击必须用这里的中心。
    """
    img, off_x, off_y = _as_bgr(image)
    if img is None or text_box is None:
        return None
    try:
        bx, by, bw, bh = [int(v) for v in text_box]
    except (TypeError, ValueError):
        return None
    if bw <= 0 or bh <= 0:
        return None
    s = _scale(img)
    h_img, w_img = img.shape[:2]
    # 客户区 → 图像坐标
    tx, ty = bx - off_x, by - off_y
    if tx >= w_img or ty >= h_img or tx + bw <= 0 or ty + bh <= 0:
        return None
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    sat, val = hsv[:, :, 1], hsv[:, :, 2]
    mask = (((val >= int(v_min)) & (sat <= int(s_max))).astype(np.uint8)) * 255
    area_lo = max(40.0, float(min_area) * s * s)
    gap_max = max(8, int(round(float(max_gap) * s)))
    cx = tx + bw / 2.0

    def _best(cands: list[dict], gap_fn) -> Optional[ShapeHit]:
        best, best_key = None, None
        for c in cands:
            gap = gap_fn(c)
            if gap < -int(4 * s) or gap > gap_max:
                continue
            bbox_cx = c["x"] + c["w"] / 2.0
            key = (gap, -c["area"], abs(bbox_cx - cx))
            if best_key is None or key < best_key:
                best, best_key = c, key
        if best is None:
            return None
        fill = best["area"] / float(max(1, best["w"] * best["h"]))
        conf = _clamp01(0.5 + 0.3 * _clamp01(best["area"] / (4000.0 * s * s)) + 0.2 * fill)
        return ShapeHit("tab_icon", best["x"] + off_x, best["y"] + off_y,
                        best["w"], best["h"], round(conf, 3),
                        {"area": best["area"], "fill": round(fill, 2),
                         "gap": round(gap_fn(best), 1)})

    # 1) 上方：以文字框中心线为轴，向上 up 像素
    half = int(max(max(bw, 60 * s) * 1.6, 120 * s))
    ax0, ax1 = max(0, int(cx - half)), min(w_img, int(cx + half))
    ay0, ay1 = max(0, ty - int(round(up * s))), max(0, ty - 2)
    if ax1 > ax0 and ay1 > ay0:
        sub = mask[ay0:ay1, ax0:ax1]
        cands = _tab_icon_candidates(sub, ax0, ay0, area_lo, s)
        hit = _best(cands, lambda c: ty - (c["y"] + c["h"]))
        if hit is not None:
            return hit
    # 2) 左右两侧（若某页 tab 是图标在文字旁边）
    sx0, sx1 = max(0, tx - int(round(side * s))), min(w_img, tx + bw + int(round(side * s)))
    sy0, sy1 = max(0, ty - int(round(bh * 0.8))), min(h_img, ty + bh + int(round(bh * 0.8)))
    if sx1 > sx0 and sy1 > sy0:
        sub = mask[sy0:sy1, sx0:sx1]
        cands = _tab_icon_candidates(sub, sx0, sy0, area_lo, s)
        # 排除压在文字框身上的块
        side_c = [c for c in cands
                  if c["x"] + c["w"] <= tx + 2 or c["x"] >= tx + bw - 2]
        def _side_gap(c: dict) -> float:
            if c["x"] + c["w"] <= tx + 2:
                return float(tx - (c["x"] + c["w"]))
            return float(c["x"] - (tx + bw))
        return _best(side_c, _side_gap)
    return None


__all__ = [
    "ShapeHit",
    "find_close_x",
    "find_bright_targets",
    "find_icon_shape",
    "find_envelope",
    "find_tab_icon",
]
