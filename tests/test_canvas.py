"""测试：识别参考画布（bso_gi/vision/canvas.py）。

纯 numpy、合成帧，不碰游戏、不需要 cv2。覆盖：
1. 几何类型（Point / Region）：中心、包含、交集、钳制、像素取整
2. 参考 1920x1080 -> 不同分辨率：1600x900 / 1280x720 / 3840x2160 / 4:3
3. 锚定：stretch / top-left / top-right / bottom-left / bottom-right / center / auto
   的偏移与 0.4/0.6 分区（含边界值）
4. DPI：from_client_size(dpi_scale=...) 与 dpi_scale_for_window
5. 搜索区扩展：expand（1/2/4 个数）与 expand_percent（按帧宽高、优先于 expand）
6. 边界：clamp、越界、完全在帧外、crop 返回 None / 形状正确
7. 反向换算：stretch / 固定锚 / auto 往返
8. 帧辅助函数：reference_point_to_frame / reference_region_to_frame /
   crop_reference_region

用法::

    python tests/test_canvas.py
"""
from __future__ import annotations

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import numpy as np  # noqa: E402

from bso_gi.vision.canvas import (  # noqa: E402
    AUTO_LEFT_BAND,
    AUTO_RIGHT_BAND,
    REFERENCE_HEIGHT,
    REFERENCE_SIZE,
    REFERENCE_WIDTH,
    AnchorMode,
    Canvas,
    Point,
    Region,
    as_point,
    as_region,
    crop_reference_region,
    dpi_scale_for_window,
    normalize_anchor,
    reference_point_to_frame,
    reference_region_to_frame,
)

fails = 0


def check(name, cond, detail=""):
    global fails
    if cond:
        print(f"  ok    {name}")
    else:
        fails += 1
        print(f"  FAIL  {name}  {detail}")


def close(a, b, tol=1e-6):
    return abs(float(a) - float(b)) <= tol


def raises(exc, fn, *args, **kwargs):
    try:
        fn(*args, **kwargs)
    except exc:
        return True
    except Exception:  # noqa: BLE001
        return False
    return False


def region_close(r, expected, tol=1e-6):
    """Region（或 4 元组）与期望的 (x, y, w, h) 逐项比较。"""
    rr = as_region(r)
    er = as_region(expected)
    return (close(rr.x, er.x, tol) and close(rr.y, er.y, tol)
            and close(rr.w, er.w, tol) and close(rr.h, er.h, tol))


def region_eq(r, x, y, w, h):
    return region_close(r, (x, y, w, h), 1e-9)


# ════════════════════════════════════════════════════════════════════════
print("几何类型 / 锚定名")
print("-" * 56)

check("参考画布常量 1920x1080",
      REFERENCE_WIDTH == 1920 and REFERENCE_HEIGHT == 1080 and REFERENCE_SIZE == (1920, 1080))
check("auto 分区阈值 0.4 / 0.6", close(AUTO_LEFT_BAND, 0.4) and close(AUTO_RIGHT_BAND, 0.6))

p = Point(10, 20)
check("Point 取整", p.to_pixel() == (10, 20) and Point(10.4, 20.6).to_pixel() == (10, 21))
check("Point 偏移 / as_tuple", p.offset(5, -5) == Point(15, 15) and p.as_tuple() == (10.0, 20.0))
check("Point 拒绝非数字", raises(TypeError, Point, "a", 1) and raises(TypeError, Point, True, 1))
check("Point 拒绝 NaN / inf", raises(ValueError, Point, float("nan"), 0) and raises(ValueError, Point, 0, float("inf")))
check("as_point 接受元组 / 拒绝坏格式",
      as_point((1, 2)) == Point(1, 2) and as_point(p) is p
      and raises(TypeError, as_point, (1, 2, 3)) and raises(TypeError, as_point, 5))

r = Region(100, 200, 300, 40)
check("Region 基本量（left/top/right/bottom/center）",
      r.left == 100 and r.top == 200 and r.right == 400 and r.bottom == 240
      and r.center == Point(250, 220) and close(r.area, 12000.0))
check("Region xyxy 往返",
      Region.from_xyxy(*r.to_xyxy()) == r and Region.from_xyxy(400, 240, 100, 200) == r)
check("Region contains（左闭右开）",
      r.contains((100, 200)) and r.contains((399.9, 239.9))
      and not r.contains((400, 220)) and not r.contains((250, 240)))
check("空 Region 不含任何点",
      not Region(0, 0, 0, 10).contains((0, 5)) and Region(0, 0, 0, 10).is_empty
      and Region(0, 0, 10, 0).is_empty and not r.is_empty)
check("Region offset / expand",
      r.offset(5, 6) == Region(105, 206, 300, 40)
      and r.expand(10, 20, 30, 40) == Region(90, 180, 340, 100))
check("Region intersect",
      r.intersect(Region(300, 220, 200, 100)) == Region(300, 220, 100, 20)
      and r.intersect(Region(500, 500, 10, 10)).is_empty)
check("Region clamp（交集语义）",
      r.clamp(1920, 1080) == r
      and Region(1900, 1000, 100, 100).clamp(1920, 1080) == Region(1900, 1000, 20, 80)
      and Region(-50, -30, 100, 100).clamp(1920, 1080) == Region(0, 0, 50, 70)
      and Region(2000, 2000, 100, 100).clamp(1920, 1080) == Region(1920, 1080, 0, 0))
check("Region to_pixel_rect（先舍入边再算宽高）",
      Region(10.6, 20.4, 100.2, 50.6).to_pixel_rect() == (11, 20, 100, 51),
      str(Region(10.6, 20.4, 100.2, 50.6).to_pixel_rect()))
check("as_region 接受元组 / 拒绝坏格式",
      as_region((1, 2, 3, 4)) == Region(1, 2, 3, 4) and as_region(r) is r
      and raises(TypeError, as_region, (1, 2, 3)) and raises(TypeError, as_region, "x"))

check("AnchorMode 取值齐全",
      {m.value for m in AnchorMode}
      == {"stretch", "auto", "top-left", "top-right", "bottom-left", "bottom-right", "center"})
check("normalize_anchor 兼容别名",
      normalize_anchor("AUTO") is AnchorMode.AUTO
      and normalize_anchor("top_left") is AnchorMode.TOP_LEFT
      and normalize_anchor("bottomRight") is AnchorMode.BOTTOM_RIGHT
      and normalize_anchor("centre") is AnchorMode.CENTER
      and normalize_anchor("fill") is AnchorMode.STRETCH
      and normalize_anchor(AnchorMode.STRETCH) is AnchorMode.STRETCH)
check("normalize_anchor 拒绝未知值", raises(ValueError, normalize_anchor, "nope"))

check("Canvas 拒绝非法尺寸",
      raises(ValueError, Canvas, 0, 1080) and raises(ValueError, Canvas, 1920, -1)
      and raises(ValueError, Canvas, 1920, 1080, 0)
      and raises(ValueError, Canvas, 1920, 1080, 1920, 1080, 0)
      and raises((TypeError, ValueError), Canvas, True, 1080))
check("from_frame 拒绝坏帧",
      raises(TypeError, Canvas.from_frame, [1, 2, 3])
      and raises(TypeError, Canvas.from_frame, 123)
      and raises(ValueError, Canvas.from_frame, np.zeros((0, 10), dtype=np.uint8)))

# ════════════════════════════════════════════════════════════════════════
print()
print("分辨率比例（stretch：参考坐标 x 实际/参考）")
print("-" * 56)

c_id = Canvas(1920, 1080)
check("1920x1080：比例为 1",
      close(c_id.scale_x, 1.0) and close(c_id.scale_y, 1.0) and close(c_id.contain_scale, 1.0))
check("1920x1080：stretch 原样返回",
      c_id.to_actual_region((100, 200, 300, 40)) == Region(100, 200, 300, 40)
      and c_id.to_actual_point((960, 540)) == Point(960, 540))
check("1920x1080：auto 也原样返回（宽高比一致）",
      c_id.to_actual_region((100, 200, 300, 40), anchor="auto") == Region(100, 200, 300, 40))

c_1600 = Canvas(1600, 900)
check("1600x900：scale = 5/6", close(c_1600.scale_x, 5 / 6) and close(c_1600.scale_y, 5 / 6))
check("1600x900：点缩放 (960,540) -> (800,450)", c_1600.to_actual_point((960, 540)) == Point(800, 450))
check("1600x900：区域缩放 (600,900,300,60) -> (500,750,250,50)",
      region_eq(c_1600.to_actual_region((600, 900, 300, 60)), 500, 750, 250, 50))
check("1600x900：全画布映射到全帧",
      region_eq(c_1600.to_actual_region((0, 0, 1920, 1080)), 0, 0, 1600, 900))

c_1280 = Canvas(1280, 720)
check("1280x720：比例 2/3（右下角 -> 右下角）",
      c_1280.to_actual_point((1920, 1080)) == Point(1280, 720)
      and region_eq(c_1280.to_actual_region((1920, 1080, 0, 0)), 1280, 720, 0, 0))

c_3840 = Canvas(3840, 2160)
check("3840x2160：翻倍",
      c_3840.to_actual_point((960, 540)) == Point(1920, 1080)
      and region_eq(c_3840.to_actual_region((100, 100, 200, 100)), 200, 200, 400, 200))

c_43 = Canvas(1024, 768)
check("1024x768（4:3）stretch：横竖各自按比例",
      region_close(c_43.to_actual_region((300, 200, 600, 100)),
                   (300 * 1024 / 1920, 200 * 768 / 1080,
                    600 * 1024 / 1920, 100 * 768 / 1080)))
check("1024x768：点 (960,540) -> 帧中心 (512,384)", c_43.to_actual_point((960, 540)) == Point(512, 384))

# ════════════════════════════════════════════════════════════════════════
print()
print("锚定（宽高比不同：等比缩放后贴边，余量留在另一侧）")
print("-" * 56)

R = (100, 100, 200, 100)

# 21:9 → 横向多 640（s=1，参考画布 1920x1080）
c_wide = Canvas(2560, 1080)
check("2560x1080：contain 缩放 = 1、缩放后画布 1920x1080",
      close(c_wide.contain_scale, 1.0) and c_wide.scaled_reference_size() == (1920.0, 1080.0))
check("2560x1080：贴左上", region_eq(c_wide.to_actual_region(R, anchor="top-left"), 100, 100, 200, 100))
check("2560x1080：贴右上（x + 640）",
      region_eq(c_wide.to_actual_region(R, anchor="top-right"), 740, 100, 200, 100))
check("2560x1080：贴左下（无纵向余量）",
      region_eq(c_wide.to_actual_region(R, anchor="bottom-left"), 100, 100, 200, 100))
check("2560x1080：贴右下",
      region_eq(c_wide.to_actual_region(R, anchor="bottom-right"), 740, 100, 200, 100))
check("2560x1080：居中（x + 320）",
      region_eq(c_wide.to_actual_region(R, anchor="center"), 420, 100, 200, 100))
check("2560x1080：stretch 仍是横竖拉伸（x 乘 4/3）",
      region_close(c_wide.to_actual_region(R),
                   (100 * 2560 / 1920, 100, 200 * 2560 / 1920, 100)))

# 16:10 → 纵向多 120（s=1）
c_tall = Canvas(1920, 1200)
check("1920x1200：贴左上", region_eq(c_tall.to_actual_region(R, anchor="top-left"), 100, 100, 200, 100))
check("1920x1200：贴左下（y + 120）",
      region_eq(c_tall.to_actual_region(R, anchor="bottom-left"), 100, 220, 200, 100))
check("1920x1200：贴右上（无横向余量）",
      region_eq(c_tall.to_actual_region(R, anchor="top-right"), 100, 100, 200, 100))
check("1920x1200：贴右下",
      region_eq(c_tall.to_actual_region(R, anchor="bottom-right"), 100, 220, 200, 100))
check("1920x1200：居中（y + 60）",
      region_eq(c_tall.to_actual_region(R, anchor="center"), 100, 160, 200, 100))

# 2560x1200：等比 s=10/9，缩完 2133.33x1200，横向余 426.67
c_mix = Canvas(2560, 1200)
s_mix = min(2560 / 1920, 1200 / 1080)
off_x = 2560 - 1920 * s_mix
check("2560x1200：contain 缩放 = 10/9、横向余 426.67",
      close(c_mix.contain_scale, s_mix) and close(off_x, 426.66666666666663, 1e-6))
check("2560x1200：auto 居中区域按公式换算",
      region_close(c_mix.to_actual_region((860, 490, 200, 100), anchor="auto"),
                   (860 * s_mix + off_x / 2, 490 * s_mix, 200 * s_mix, 100 * s_mix)))

# auto：按参考中心在 0.4/0.6 分区里选边
left_r = (334, 100, 100, 100)     # 中心 x=384 = 0.2 * 1920
mid_r = (910, 100, 100, 100)      # 中心 x=960 = 0.5 * 1920
right_r = (1686, 100, 100, 100)   # 中心 x=1736 = 0.904 * 1920
check("auto：左侧区域贴左（x 不变）",
      region_eq(c_wide.to_actual_region(left_r, anchor="auto"), 334, 100, 100, 100))
check("auto：中间区域居中（x + 320）",
      region_eq(c_wide.to_actual_region(mid_r, anchor="auto"), 1230, 100, 100, 100))
check("auto：右侧区域贴右（x + 640）",
      region_eq(c_wide.to_actual_region(right_r, anchor="auto"), 2326, 100, 100, 100))
check("auto：中心 x = 0.4 算居中边界",
      region_eq(c_wide.to_actual_region((718, 100, 100, 100), anchor="auto"), 1038, 100, 100, 100))
check("auto：中心 x = 0.6 算居中边界",
      region_eq(c_wide.to_actual_region((1102, 100, 100, 100), anchor="auto"), 1422, 100, 100, 100))
check("auto：中心 x 略小于 0.4 算贴左",
      region_eq(c_wide.to_actual_region((717, 100, 100, 100), anchor="auto"), 717, 100, 100, 100))
check("auto 与 stretch 在 16:9 下结果相同",
      region_close(Canvas(1600, 900).to_actual_region(R, anchor="auto"),
                   Canvas(1600, 900).to_actual_region(R)))

check("auto：上方区域贴上（y 不变）",
      region_eq(c_tall.to_actual_region((100, 166, 100, 100), anchor="auto"), 100, 166, 100, 100))
check("auto：中间区域垂直居中（y + 60）",
      region_eq(c_tall.to_actual_region((100, 490, 100, 100), anchor="auto"), 100, 550, 100, 100))
check("auto：下方区域贴下（y + 120）",
      region_eq(c_tall.to_actual_region((100, 922, 100, 100), anchor="auto"), 100, 1042, 100, 100))

check("auto 点：0.5 处居中", c_wide.to_actual_point((960, 540), anchor="auto") == Point(1280, 540))
check("auto 点：左侧贴左", c_wide.to_actual_point((100, 100), anchor="auto") == Point(100, 100))
check("auto 点：右侧贴右", c_wide.to_actual_point((1800, 100), anchor="auto") == Point(2440, 100))
check("未知锚定模式抛 ValueError", raises(ValueError, c_wide.to_actual_region, R, anchor="weird"))

# ════════════════════════════════════════════════════════════════════════
print()
print("DPI")
print("-" * 56)

c_dpi15 = Canvas.from_client_size(1280, 720, dpi_scale=1.5)
check("DPI 1.5：1280x720 逻辑尺寸 -> 1920x1080 物理像素",
      (c_dpi15.width, c_dpi15.height, c_dpi15.dpi_scale) == (1920, 1080, 1.5))
check("DPI 1.5：换算回到 1:1",
      c_dpi15.to_actual_region((100, 200, 300, 40)) == Region(100, 200, 300, 40))
c_dpi125 = Canvas.from_client_size(1280, 720, dpi_scale=1.25)
check("DPI 1.25：1280x720 -> 1600x900", (c_dpi125.width, c_dpi125.height) == (1600, 900))
check("DPI 1.25：点 (960,540) -> (800,450)", c_dpi125.to_actual_point((960, 540)) == Point(800, 450))
check("DPI 默认 1.0", Canvas.from_client_size(1920, 1080).width == 1920
      and Canvas.from_client_size(1920, 1080).dpi_scale == 1.0)
check("DPI 参数非法抛 ValueError",
      raises(ValueError, Canvas.from_client_size, 1280, 720, dpi_scale=0.0)
      and raises(ValueError, Canvas.from_client_size, 0, 720)
      and raises(ValueError, Canvas.from_client_size, 1280, -1))
dpi_now = dpi_scale_for_window()
check("dpi_scale_for_window 返回正数（查不到退回 1.0）",
      isinstance(dpi_now, float) and dpi_now > 0
      and dpi_scale_for_window(0) == 1.0 and dpi_scale_for_window(999999999) > 0)

# ════════════════════════════════════════════════════════════════════════
print()
print("搜索区扩展（expand / expand_percent）")
print("-" * 56)

c1 = Canvas(1920, 1080)
base = (100, 100, 200, 100)
check("expand=10：四边各扩 10", region_eq(c1.to_actual_region(base, expand=10), 90, 90, 220, 120))
check("expand=(5,7)：左右 5、上下 7",
      region_eq(c1.to_actual_region(base, expand=(5, 7)), 95, 93, 210, 114))
check("expand=(1,2,3,4)：左 / 上 / 右 / 下",
      region_eq(c1.to_actual_region(base, expand=(1, 2, 3, 4)), 99, 98, 204, 106))
check("expand 非负数 / 个数校验",
      raises(ValueError, c1.to_actual_region, base, expand=-1)
      and raises(ValueError, c1.to_actual_region, base, expand=(1, 2, 3))
      and raises(TypeError, c1.to_actual_region, base, expand="10"))
check("expand_percent=0.05：左右按帧宽、上下按帧高",
      region_close(c1.to_actual_region(base, expand_percent=0.05), (4, 46, 392, 208)))
check("expand_percent=(0.01,0.02)：左右按宽、上下按高",
      region_close(c1.to_actual_region(base, expand_percent=(0.01, 0.02)), (80.8, 78.4, 238.4, 143.2)))
check("expand_percent=0 覆盖 expand（不扩展）",
      region_eq(c1.to_actual_region(base, expand=10, expand_percent=0.0), 100, 100, 200, 100))
check("expand_percent 负数抛 ValueError", raises(ValueError, c1.to_actual_region, base, expand_percent=-0.1))
check("expand 在缩放之后按实际像素扩（1600x900）",
      region_eq(Canvas(1600, 900).to_actual_region((600, 900, 300, 60), expand=10),
                490, 740, 270, 70))

# ════════════════════════════════════════════════════════════════════════
print()
print("边界 / 钳制")
print("-" * 56)

check("clamp=True：裁到帧内",
      region_eq(c1.to_actual_region((1900, 1000, 100, 100)), 1900, 1000, 20, 80))
check("clamp=False：不裁",
      region_eq(c1.to_actual_region((1900, 1000, 100, 100), clamp=False), 1900, 1000, 100, 100))
check("左上越界裁到 (0,0)",
      region_eq(c1.to_actual_region((-50, -30, 100, 100)), 0, 0, 50, 70))
out_r = c1.to_actual_region((2000, 2000, 100, 100))
check("完全在帧外 -> 空区域", out_r.is_empty and close(out_r.w, 0.0) and close(out_r.h, 0.0))
check("边缘扩展后被裁", region_eq(c1.to_actual_region((0, 0, 10, 10), expand=10), 0, 0, 20, 20))
check("锚定 + 扩展 + 钳制（右侧被裁）",
      region_eq(c_wide.to_actual_region((1860, 100, 100, 100), anchor="auto", expand=10),
                2490, 90, 70, 120),
      str(c_wide.to_actual_region((1860, 100, 100, 100), anchor="auto", expand=10)))
check("锚定 + 扩展（右侧未到边）",
      region_eq(c_wide.to_actual_region((1686, 100, 100, 100), anchor="auto", expand=10),
                2316, 90, 120, 120))

# ════════════════════════════════════════════════════════════════════════
print()
print("crop / 帧辅助函数")
print("-" * 56)

frame = np.arange(1080 * 1920, dtype=np.int64).reshape(1080, 1920)
patch = c1.crop(frame, (100, 200, 300, 40))
check("crop 1920x1080：形状与内容一致",
      patch is not None and patch.shape == (40, 300)
      and np.array_equal(patch, frame[200:240, 100:400]))
check("crop 边缘区域（被钳制后裁）",
      np.array_equal(c1.crop(frame, (1900, 1000, 100, 100)), frame[1000:1080, 1900:1920]))
check("crop 完全在帧外返回 None", c1.crop(frame, (2000, 2000, 10, 10)) is None)
check("crop 帧尺寸不匹配抛 ValueError",
      raises(ValueError, c1.crop, frame[:900, :1600], (0, 0, 10, 10)))
check("crop 非数组抛 TypeError", raises(TypeError, c1.crop, [[1, 2], [3, 4]], (0, 0, 1, 1)))

frame_1600 = np.arange(900 * 1600, dtype=np.int64).reshape(900, 1600)
c1600 = Canvas.from_frame(frame_1600)
check("from_frame：尺寸 1600x900", (c1600.width, c1600.height) == (1600, 900))
patch16 = c1600.crop(frame_1600, (600, 900, 300, 60))
check("crop 1600x900：映射到 (500,750,250,50)",
      patch16 is not None and patch16.shape == (50, 250)
      and np.array_equal(patch16, frame_1600[750:800, 500:750]))

frame_wide = np.arange(1080 * 2560, dtype=np.int64).reshape(1080, 2560)
cwide_f = Canvas.from_frame(frame_wide)
patch_w = cwide_f.crop(frame_wide, (1686, 100, 100, 100), anchor="auto", expand=10)
check("crop 2560x1080 + auto + expand=10：裁 (2316,90,120,120)",
      patch_w is not None and patch_w.shape == (120, 120)
      and np.array_equal(patch_w, frame_wide[90:210, 2316:2436]))

frame_1280 = np.zeros((720, 1280, 3), dtype=np.uint8)
check("Canvas.from_frame 支持 3 通道帧", Canvas.from_frame(frame_1280).width == 1280)
check("reference_point_to_frame(1280x720)",
      reference_point_to_frame(frame_1280, (960, 540)) == Point(640, 360))
check("reference_region_to_frame(1280x720)",
      reference_region_to_frame(frame_1280, (0, 0, 1920, 1080)) == Region(0, 0, 1280, 720))
check("reference_region_to_frame 支持 auto + expand",
      region_eq(reference_region_to_frame(frame_wide, (1686, 100, 100, 100), anchor="auto", expand=10),
                2316, 90, 120, 120))
p1280 = crop_reference_region(frame_1280, (600, 900, 300, 60))
check("crop_reference_region(1280x720) 形状 (40,200[,3])",
      p1280 is not None and p1280.shape[:2] == (40, 200))
check("crop_reference_region 帧外返回 None",
      crop_reference_region(frame_1280, (5000, 5000, 10, 10)) is None)
check("crop_reference_region 支持自定义参考尺寸",
      crop_reference_region(frame_1280, (0, 0, 1280, 720),
                            ref_width=1280, ref_height=720).shape[:2] == (720, 1280))

# ════════════════════════════════════════════════════════════════════════
print()
print("反向换算（实际 -> 参考）")
print("-" * 56)

ok_rt = True
for reg in [(600, 900, 300, 60), (10.5, 20.25, 33.3, 44.4), (0, 0, 1920, 1080)]:
    back = c1600.to_reference_region(c1600.to_actual_region(reg))
    if not region_close(back, reg, 1e-9):
        ok_rt = False
        print("    mismatch", reg, back)
check("stretch 区域往返（1600x900）", ok_rt)
check("stretch 点往返",
      c1600.to_reference_point(c1600.to_actual_point((123.4, 567.8))) == Point(123.4, 567.8))

ok_fixed = True
fixed_bad = []
for frame_size in [(2560, 1080), (1920, 1200), (1600, 1200), (1280, 720)]:
    c = Canvas(*frame_size)
    for anchor in ("top-left", "top-right", "bottom-left", "bottom-right", "center"):
        for reg in [(100, 100, 200, 100), (1700, 950, 100, 80)]:
            back = c.to_reference_region(c.to_actual_region(reg, anchor=anchor), anchor=anchor)
            if not region_close(back, reg, 1e-6):
                ok_fixed = False
                fixed_bad.append((frame_size, anchor, reg, back.as_tuple()))
check("固定锚定区域往返（4 种帧 x 5 种锚）", ok_fixed, str(fixed_bad[:2]))

ok_auto = True
auto_bad = []
for frame_size in [(2560, 1080), (1920, 1200), (1600, 1200), (1280, 720), (2560, 1200)]:
    c = Canvas(*frame_size)
    for rx in (0.2, 0.5, 0.8):
        for ry in (0.2, 0.5, 0.8):
            reg = (rx * 1920 - 50, ry * 1080 - 50, 100, 100)
            actual = c.to_actual_region(reg, anchor="auto")
            back = c.to_reference_region(actual, anchor="auto")
            if not region_close(back, reg, 1e-6):
                ok_auto = False
                auto_bad.append(("region", frame_size, reg, back.as_tuple()))
    for rx, ry in ((0.2, 0.2), (0.5, 0.5), (0.8, 0.8), (0.3, 0.7)):
        pt = (rx * 1920, ry * 1080)
        back_pt = c.to_reference_point(c.to_actual_point(pt, anchor="auto"), anchor="auto")
        if not (close(back_pt.x, pt[0], 1e-6) and close(back_pt.y, pt[1], 1e-6)):
            ok_auto = False
            auto_bad.append(("point", frame_size, pt, back_pt.as_tuple()))
check("auto 区域 / 点往返（5 种帧 x 多个位置）", ok_auto, str(auto_bad[:2]))

print("-" * 56)
print("全部通过" if fails == 0 else f"{fails} 个失败")
sys.exit(0 if fails == 0 else 1)
