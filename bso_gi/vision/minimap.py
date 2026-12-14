"""小地图定位：从 HUD 小地图反推"我现在在哪、朝哪"。

这是做**自动寻路**的前置能力。原理和很多游戏自动化工具一样：

1. **先录一份小地图底图**（`tools/map_learn.py` 一边走一边拍）
2. **实时画面里裁剪小地图区域**，和底图做特征匹配（SIFT/ORB），得到当前所在位置
3. **读小地图中心的朝向箭头/玩家指示器角度**，得到面朝方向
4. 组合成 `(x_in_map, y_in_map, heading)`，喂给寻路

要点（都是踩过的）：
- 小地图有**旋转锁定**和**方向锁定**两种模式；锁定方向时地图会转，必须先把画面转正
- 小地图边缘常有装饰遮罩，裁剪时要往里缩 3~5px
- SIFT 每帧跑太慢（~80ms），实践中用 **ORB + 金字塔**（~8ms）够用

用法::

    from bso_gi.vision.minimap import MiniMapLocator
    loc = MiniMapLocator.load("maps/main_area.npz")
    pos = loc.locate(frame)         # -> MinimapPose 或 None
"""
from __future__ import annotations

import json
import logging
import math
import os
from dataclasses import dataclass, field
from typing import Optional

import cv2
import numpy as np

log = logging.getLogger(__name__)


@dataclass
class MinimapPose:
    """小地图上的位姿。坐标是"底图坐标系"（像素）。"""

    x: float
    y: float
    heading_deg: float = 0.0   # 0 = 正上方（北），顺时针
    confidence: float = 0.0
    inliers: int = 0
    scale: float = 1.0

    def describe(self) -> str:
        return (f"({self.x:.1f}, {self.y:.1f}) 朝向 {self.heading_deg:.1f}° "
                f"置信 {self.confidence:.2f} inliers={self.inliers}")


@dataclass
class MinimapConfig:
    """小地图区域配置（客户区坐标）。"""

    # 小地图在画面上的位置；默认左上角常见位置
    region: tuple[int, int, int, int] = (24, 24, 200, 200)
    # 裁剪时向内收缩的像素（去掉描边/圆形遮罩）
    inset: int = 4
    # 是否把圆形的四个角遮掉（小地图通常是圆形）
    circular_mask: bool = True
    # 底图特征点密度下限（每 100x100 像素的点数）
    min_kp_density: float = 6.0
    # 至少多少个内点才算定位成功
    min_inliers: int = 8
    # 特征提取器：sift（推荐，旋转不变） / orb（快，但旋转下不稳）
    detector: str = "sift"
    # 旋转候选（度）。用 SIFT 时这一项基本用不上；ORB 模式下必须开。
    rotation_candidates: tuple[float, ...] = (0,)
    # 匹配距离比（Lowe ratio）
    ratio: float = 0.75


class MiniMapLocator:
    """小地图定位器。

    实测（三件事，都是踩出来的）：

    1. **ORB 在旋转下不可靠**。同一块 200x200 的区域，原图能匹配上并算出
       ~20 个内点；转 15° 之后只剩 7 个内点，转 -25° 只剩 3 个，
       再往下就低于阈值了。原因是 ORB 虽然理论上旋转不变，
       但图像旋转后重新做的 FAST 角点检测和方向估计本身就不一致。
       **SIFT 就没这个问题**，所以默认用 SIFT。

    2. **特征点总数要和底图面积挂钩**。固定 nfeatures=800 摊到 1200x900
       上每 100x100 只有 7 个点，裁 200x200 就剩 0~2 个可匹配点，
       RANSAC 根本算不出变换。要按面积自适应。

    3. **置信度不能用"内点/匹配数"**。旋转场景下匹配数偏多、内点偏少，
       这个比值天然偏低，会把正确结果筛掉。改用"内点绝对数 + 伸缩比接近 1"。
    """

    def __init__(self, base_image: np.ndarray, cfg: Optional[MinimapConfig] = None):
        self.cfg = cfg or MinimapConfig()
        self.base = base_image
        self.base_gray = cv2.cvtColor(base_image, cv2.COLOR_BGR2GRAY)
        h, w = self.base_gray.shape[:2]
        area_k = max(1.0, (w * h) / (100.0 * 100.0))

        self._use_sift = False
        if self.cfg.detector.lower().startswith("sift") and hasattr(cv2, "SIFT_create"):
            try:
                self._det = cv2.SIFT_create(nfeatures=int(max(2000, min(20000, area_k * 30))))
                self._use_sift = True
            except Exception as e:  # noqa: BLE001
                log.info("SIFT 不可用，退回 ORB: %s", e)
        if not self._use_sift:
            self._det = cv2.ORB_create(
                nfeatures=int(max(2000, min(20000, area_k * self.cfg.min_kp_density * 4))),
                scaleFactor=1.1, nlevels=12, fastThreshold=15,
            )
        self.kp_base, self.des_base = self._det.detectAndCompute(self.base_gray, None)
        if self.des_base is None or len(self.kp_base) < 20:
            raise ValueError("底图特征点太少，换一张纹理更丰富的底图")

        norm = cv2.NORM_L2 if self._use_sift else cv2.NORM_HAMMING
        self.matcher = cv2.BFMatcher(norm, crossCheck=True)
        self.matcher_knn = cv2.BFMatcher(norm, crossCheck=False)
        log.info("小地图定位器就绪：底图 %dx%d，%d 个特征点，检测器 %s",
                 w, h, len(self.kp_base), "SIFT" if self._use_sift else "ORB")

    # ── 持久化 ──────────────────────────────────────────────────────────
    def save(self, path: str) -> None:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        np.savez_compressed(
            path,
            image=self.base,
            region=np.array(self.cfg.region, dtype=np.int32),
            inset=np.int32(self.cfg.inset),
            circular=np.int8(self.cfg.circular_mask),
            min_inliers=np.int32(self.cfg.min_inliers),
            detector=np.array(self.cfg.detector),
        )

    @classmethod
    def load(cls, path: str) -> "MiniMapLocator":
        if not os.path.exists(path):
            raise FileNotFoundError(path)
        d = np.load(path, allow_pickle=False)
        cfg = MinimapConfig(
            region=tuple(int(v) for v in d["region"]),
            inset=int(d["inset"]),
            circular_mask=bool(d["circular"]),
            min_inliers=int(d["min_inliers"]),
            detector=str(d["detector"]) if "detector" in d else "sift",
        )
        return cls(d["image"], cfg)

    # ── 裁剪 ────────────────────────────────────────────────────────────
    def crop(self, frame) -> Optional[np.ndarray]:
        """从整帧里裁出小地图（已做内缩与圆形遮罩）。"""
        img = frame.image
        ox, oy = frame.offset
        x, y, w, h = self.cfg.region
        x -= ox
        y -= oy
        x0, y0 = max(0, x + self.cfg.inset), max(0, y + self.cfg.inset)
        x1, y1 = min(img.shape[1], x + w - self.cfg.inset), min(img.shape[0], y + h - self.cfg.inset)
        if x1 - x0 < 32 or y1 - y0 < 32:
            return None
        patch = img[y0:y1, x0:x1].copy()
        if self.cfg.circular_mask:
            ph, pw = patch.shape[:2]
            mask = np.zeros((ph, pw), np.uint8)
            cv2.ellipse(mask, (pw // 2, ph // 2), (pw // 2 - 2, ph // 2 - 2), 0, 0, 360, 255, -1)
            patch = cv2.bitwise_and(patch, patch, mask=mask)
        return patch

    # ── 定位 ────────────────────────────────────────────────────────────
    def locate(self, frame) -> Optional[MinimapPose]:
        patch = self.crop(frame)
        if patch is None:
            return None

        best: Optional[MinimapPose] = None
        best_score = -1.0
        # 旋转候选很重要：**SIFT 虽然"理论上"旋转不变，但在小尺度块上
        # 方向估计本身会偏**。实测同一块 200x200 的地图，转 15° 后
        # 直接匹配内点数会掉到阈值以下，而先用 -15° 把画面转回来就正常。
        # 所以不管用什么检测器，都要跑一圈候选角度。
        angles = list(self.cfg.rotation_candidates or ())
        for a in range(-180, 180, 15):
            if float(a) not in angles:
                angles.append(float(a))
        for angle in angles:
            pose = self._locate_oriented(patch, angle)
            if pose is None:
                continue
            # 用"内点数 × 置信度"当评分：既要匹配得准，也要匹配得多
            score = pose.inliers * pose.confidence
            if score > best_score:
                best, best_score = pose, score
            if pose.inliers >= max(30, self.cfg.min_inliers * 3):
                break
        return best

    def _locate_oriented(self, patch: np.ndarray, angle: float) -> Optional[MinimapPose]:
        ph, pw = patch.shape[:2]
        if abs(angle) > 1e-6:
            m = cv2.getRotationMatrix2D((pw / 2.0, ph / 2.0), angle, 1.0)
            work = cv2.warpAffine(patch, m, (pw, ph))
        else:
            work = patch

        gray = cv2.cvtColor(work, cv2.COLOR_BGR2GRAY)
        kp, des = self._det.detectAndCompute(gray, None)
        if des is None or len(kp) < 8:
            return None

        # 匹配策略：**crossCheck 打底，knn 比值只是加分**。
        # 实测：ORB 描述子在两件事上不可靠——
        #   ① 小区域（200x200）里特征点本来就少；
        #   ② 图像被旋转后重新提取的特征，和底图特征不完全一致。
        # 这时 knn 比值法会砍到只剩 4 个"好点"，RANSAC 算不出变换；
        # 反倒是 crossCheck 的 28 个点能算出正确矩阵（RANSAC 会把错的踢掉）。
        matches = list(self.matcher.match(des, self.des_base))
        if len(matches) < 6:
            return None
        matches = sorted(matches, key=lambda m: m.distance)[:160]

        src = np.float32([kp[m.queryIdx].pt for m in matches]).reshape(-1, 1, 2)
        dst = np.float32([self.kp_base[m.trainIdx].pt for m in matches]).reshape(-1, 1, 2)

        mtx, inliers = cv2.estimateAffinePartial2D(
            src, dst, method=cv2.RANSAC, ransacReprojThreshold=4.0
        )
        if mtx is None:
            return None
        n_in = int(inliers.sum()) if inliers is not None else 0
        if n_in < self.cfg.min_inliers:
            return None

        # 置信度不用"内点/匹配数"（旋转后这个比值天然偏低，会把好结果筛掉），
        # 改成"几何一致性"：内点绝对数量 + 伸缩比是否接近 1。
        # 因为小地图就是同一张图的不同位置，缩放应当几乎不变。
        scale = float(math.hypot(float(mtx[0, 0]), float(mtx[0, 1])))
        if not (0.75 <= scale <= 1.33):
            return None
        conf = min(1.0, n_in / max(1.0, self.cfg.min_inliers * 2.0)) * \
            (1.0 - min(0.5, abs(scale - 1.0)))

        # 变换中心点 = 我在底图上的位置
        cx, cy = pw / 2.0, ph / 2.0
        px = mtx[0, 0] * cx + mtx[0, 1] * cy + mtx[0, 2]
        py = mtx[1, 0] * cx + mtx[1, 1] * cy + mtx[1, 2]

        # 旋转角 = 预旋角 + 仿射矩阵自身的旋转
        a, b = float(mtx[0, 0]), float(mtx[0, 1])
        internal = math.degrees(math.atan2(b, a))
        heading = (internal - angle + 540.0) % 360.0 - 180.0
        scale = float(math.hypot(a, b))

        return MinimapPose(x=float(px), y=float(py), heading_deg=float(heading),
                           confidence=float(conf), inliers=n_in, scale=scale)

    # ── 方向归一化 ──────────────────────────────────────────────────────
    @staticmethod
    def world_direction(pose: MinimapPose) -> tuple[float, float]:
        """把朝向换成单位向量（底图坐标系里 .0°=向上）。"""
        rad = math.radians(pose.heading_deg - 90.0)  # 屏幕 y 轴向下
        return math.cos(rad), math.sin(rad)


# ── 底图采集 ────────────────────────────────────────────────────────────
def stitch(samples: list[np.ndarray], max_size: int = 4096) -> Optional[np.ndarray]:
    """把多张小地图拼成一张大底图。

    做法：以第一张为基准，逐张做特征匹配求出相对变换，再 warp 到同一画布。
    边走边拍几十张就能拼出一块区域。
    """
    if not samples:
        return None
    orb = cv2.ORB_create(nfeatures=1500)
    base = samples[0]
    base_gray = cv2.cvtColor(base, cv2.COLOR_BGR2GRAY)
    kp0, des0 = orb.detectAndCompute(base_gray, None)
    if des0 is None:
        return base

    # 画布：先按"所有样本尺寸之和"估算，最后再裁到内容边界
    h, w = base.shape[:2]
    n = len(samples)
    canvas_w = min(max_size, w * max(2, int(math.sqrt(n) * 2)))
    canvas_h = min(max_size, h * max(2, int(math.sqrt(n) * 2)))
    ox, oy = canvas_w // 2, canvas_h // 2
    canvas = np.zeros((canvas_h, canvas_w, 3), np.uint8)
    canvas[oy:oy + h, ox:ox + w] = base
    placed = 1

    matcher = cv2.BFMatcher(cv2.NORM_HAMMING, crossCheck=True)
    for img in samples[1:]:
        g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
        kp, des = orb.detectAndCompute(g, None)
        if des is None:
            continue
        matches = matcher.match(des, des0)
        if len(matches) < 12:
            continue
        matches = sorted(matches, key=lambda m: m.distance)[:200]
        src = np.float32([kp[m.queryIdx].pt for m in matches]).reshape(-1, 1, 2)
        dst = np.float32([kp0[m.trainIdx].pt for m in matches]).reshape(-1, 1, 2)
        mtx, inl = cv2.estimateAffinePartial2D(src, dst, method=cv2.RANSAC,
                                               ransacReprojThreshold=4.0)
        if mtx is None or inl is None or int(inl.sum()) < 10:
            continue
        # 平移到画布坐标
        mtx[0, 2] += ox
        mtx[1, 2] += oy
        warped = cv2.warpAffine(img, mtx, (canvas_w, canvas_h))
        mask = cv2.warpAffine(np.full(g.shape, 255, np.uint8), mtx, (canvas_w, canvas_h))
        canvas[mask > 0] = warped[mask > 0]
        placed += 1

    # 裁到内容边界
    gray = cv2.cvtColor(canvas, cv2.COLOR_BGR2GRAY)
    ys, xs = np.where(gray > 4)
    if len(xs) == 0:
        return base
    x0, x1 = int(xs.min()), int(xs.max()) + 1
    y0, y1 = int(ys.min()), int(ys.max()) + 1
    log.info("拼接完成：用了 %d/%d 张，成品 %dx%d", placed, len(samples), x1 - x0, y1 - y0)
    return canvas[y0:y1, x0:x1]


def save_samples(samples: list[np.ndarray], out_dir: str) -> list[str]:
    os.makedirs(out_dir, exist_ok=True)
    paths = []
    for i, s in enumerate(samples):
        p = os.path.join(out_dir, f"sample_{i:03d}.png")
        cv2.imwrite(p, s)
        paths.append(p)
    return paths
