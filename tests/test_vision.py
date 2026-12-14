"""视觉层自测：造图、匹配、多倍率、区域限定、颜色。

不需要游戏，全部用合成图，所以本机没装 opencv 也能先跑逻辑校验
（没装就 skip）。
"""
from __future__ import annotations

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

np = pytest.importorskip("numpy")
cv2 = pytest.importorskip("cv2")
pytest.importorskip("bso_gi.vision.match")

from bso_gi.capture.frame import Frame
from bso_gi.vision.colors import bar_fill_ratio, find_color_blobs, ratio_of_color
from bso_gi.vision.match import (
    Match,
    TemplateSpec,
    _non_max_suppress,
    find_all,
    find_one,
    make_scale_range,
    match_template,
)


def _canvas(w=800, h=600, color=(30, 30, 30)):
    return np.full((h, w, 3), color, dtype=np.uint8)


def _paste(img, tpl, x, y):
    img[y:y + tpl.shape[0], x:x + tpl.shape[1]] = tpl
    return img


@pytest.fixture
def button():
    tpl = _canvas(120, 40, (60, 120, 220))
    cv2.rectangle(tpl, (2, 2), (117, 37), (255, 255, 255), 2)
    cv2.putText(tpl, "GO", (40, 28), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 255, 255), 2)
    return tpl


def test_exact_match_found(button):
    img = _canvas()
    _paste(img, button, 300, 200)
    frame = Frame(image=img)
    res = match_template(frame, button, threshold=0.9)
    assert len(res) == 1
    m = res[0]
    assert abs(m.x - 300) <= 2 and abs(m.y - 200) <= 2
    assert m.score > 0.95


def test_match_not_found_on_blank(button):
    img = _canvas()
    frame = Frame(image=img)
    assert match_template(frame, button, threshold=0.9) == []


def test_region_limits_search(button):
    img = _canvas()
    _paste(img, button, 300, 200)
    _paste(img, button, 600, 400)
    frame = Frame(image=img)
    # 只在右下找
    res = match_template(frame, button, threshold=0.9, region=(560, 360, 240, 200))
    assert len(res) == 1
    assert res[0].x > 500
    # 只在左上找：应该找不到
    assert match_template(frame, button, threshold=0.9, region=(0, 0, 200, 200)) == []


def test_scaled_match(button):
    big = cv2.resize(button, None, fx=1.25, fy=1.25, interpolation=cv2.INTER_LINEAR)
    img = _canvas()
    _paste(img, big, 400, 300)
    frame = Frame(image=img)
    res = match_template(frame, button, scales=make_scale_range(0.8, 1.3, 6), threshold=0.8)
    assert res, "缩放后的模板没找到"
    assert abs(res[0].x - 400) <= 6


def test_offset_coordinates_translated(button):
    """Frame 带 offset 时，结果要换算成客户区坐标。"""
    img = _canvas()
    _paste(img, button, 100, 80)
    frame = Frame(image=img, offset=(50, 40))
    res = match_template(frame, button, threshold=0.9)
    assert res
    assert abs(res[0].x - 150) <= 2
    assert abs(res[0].y - 120) <= 2


def test_nms_keeps_best():
    boxes = [(0.9, 10, 10, 20, 20), (0.8, 11, 11, 20, 20), (0.7, 200, 200, 20, 20)]
    kept = _non_max_suppress(boxes)
    assert len(kept) == 2
    assert kept[0][0] == 0.9


def test_find_all_multiple(button):
    img = _canvas(900, 700)
    for x, y in ((50, 50), (400, 300), (700, 600)):
        _paste(img, button, x, y)
    frame = Frame(image=img)
    spec = TemplateSpec.from_array("btn", button, threshold=0.9)
    res = find_all(frame, spec, limit=5)
    assert len(res) >= 3


def test_find_one_returns_named_match(button, tmp_path):
    img = _canvas()
    _paste(img, button, 222, 111)
    p = tmp_path / "b.png"
    cv2.imwrite(str(p), button)
    spec = TemplateSpec(name="mybtn", path=str(p), threshold=0.9)
    m = find_one(Frame(image=img), spec)
    assert isinstance(m, Match) and m.name == "mybtn"
    assert m.center[0] == pytest.approx(m.x + m.w // 2)


def test_color_blob_detection():
    img = _canvas(400, 300)
    cv2.rectangle(img, (100, 100), (180, 140), (0, 0, 255), -1)  # 纯红
    frame = Frame(image=img)
    blobs = find_color_blobs(frame, (0, 200, 200), (10, 255, 255), min_area=200)
    assert blobs, "没检测到红色块"
    x, y, w, h, fill = blobs[0]
    assert abs(x - 100) <= 3 and abs(w - 80) <= 5


def test_bar_fill_ratio():
    img = np.zeros((20, 200, 3), dtype=np.uint8)
    cv2.rectangle(img, (0, 4), (100, 15), (0, 255, 0), -1)  # 左半绿
    frame = Frame(image=img)
    r = bar_fill_ratio(frame, (0, 0, 200, 20), (40, 90, 80), (85, 255, 255))
    assert 0.4 < r < 0.6, r


def test_ratio_of_color_zero():
    img = np.zeros((50, 50, 3), dtype=np.uint8)
    frame = Frame(image=img)
    assert ratio_of_color(frame, (0, 0, 50, 50), (40, 90, 80), (85, 255, 255)) == 0.0


def test_tiny_region_no_crash(button):
    frame = Frame(image=_canvas(100, 100))
    assert match_template(frame, button, threshold=0.9) == []


def test_blank_frame_detection():
    assert Frame(image=np.zeros((100, 100, 3), np.uint8)).is_blank()
    noise = np.random.randint(0, 255, (100, 100, 3), dtype=np.uint8)
    assert not Frame(image=noise).is_blank()
