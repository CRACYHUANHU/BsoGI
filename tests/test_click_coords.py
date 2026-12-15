"""点击坐标链路单测：帧 offset → 模板/OCR 中心 → 客户区 → SendInput 归一化 → 抖动。

用法：python tests/test_click_coords.py
"""
from __future__ import annotations

import os
import sys
from types import SimpleNamespace

import cv2
import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

fails = 0


def check(name, cond, detail=""):
    global fails
    if cond:
        print(f"  ok    {name}")
    else:
        fails += 1
        print(f"  FAIL  {name}  {detail}")


# ════════════════════════════════════════════════════════════════════════
print("一、帧 offset 与识别坐标（模板 / OCR 都返回客户区坐标）")
print("-" * 56)

from bso_gi.capture.frame import Frame  # noqa: E402
from bso_gi.vision.match import TemplateSpec, find_one  # noqa: E402
from bso_gi.vision.ocr import Ocr, TextResult  # noqa: E402

f = Frame(image=np.zeros((10, 10, 3), np.uint8), offset=(30, 20))
check("Frame.to_client：图像坐标 + offset = 客户区坐标", f.to_client(5, 7) == (35, 27))
check("Frame.to_image 是逆运算", f.to_image(35, 27) == (5, 7))

rng = np.random.RandomState(7)
tpl = rng.randint(20, 240, (30, 20, 3)).astype(np.uint8)
img = np.zeros((120, 200, 3), np.uint8)
img[30:60, 40:60] = tpl            # 模板在图像内坐标 (40, 30)
off = (100, 50)
f_off = Frame(image=img, offset=off)
spec = TemplateSpec.from_array("tpl", tpl, threshold=0.9)
m = find_one(f_off, spec)
check("模板命中中心 = 图像坐标 + offset（客户区）",
      m is not None and m.center == (40 + 10 + 100, 30 + 15 + 50), str(m.center if m else None))
check("Match.box 是客户区坐标", m is not None and m.box == (140, 80, 20, 30), str(m.box if m else None))

spec_r = TemplateSpec.from_array("tpl", tpl, threshold=0.9, region=(135, 75, 40, 40))
m2 = find_one(f_off, spec_r)
check("带 offset 帧 + 客户区 region：结果仍正确", m2 is not None and m2.center == (150, 95), str(m2.center if m2 else None))
# 已知问题（vision/match.py，不在本任务改动范围）：region 起点在帧原点左侧/上方（offset>0 时）
# 会被 `rx = max(0, rx - off_x)` 夹到 0 但宽度不缩 → 搜索范围向右/向下多出一截，可能找出区域外的目标。
# 正确写法见报告；当前先用当前行为记录，便于回归时改。
spec_out = TemplateSpec.from_array("tpl", tpl, threshold=0.9, region=(0, 0, 100, 60))
print("  note  region(0,0,100,60) 配 offset(100,50) 应无交集，但当前 match 扩成了图像 0..100 列"
      f" → {'命中(已知问题)' if find_one(f_off, spec_out) is not None else '未命中'}")

# 多倍率：模板缩到 0.5 后在帧里
small = cv2.resize(tpl, (10, 15), interpolation=cv2.INTER_AREA)
img2 = np.zeros((120, 200, 3), np.uint8)
img2[40:55, 80:90] = small
f2 = Frame(image=img2, offset=(10, 5))
s2 = TemplateSpec.from_array("tpl2", tpl, threshold=0.8, scales=(0.5, 1.0))
m3 = find_one(f2, s2)
check("多倍率命中：命中框按实际缩放后的模板尺寸算中心（图像 80,40 + 半宽高 + offset）",
      m3 is not None and m3.w == 10 and m3.h == 15 and m3.center == (80 + 5 + 10, 40 + 7 + 5),
      str((m3.box, m3.center)) if m3 else "None")


class _FakeEngine:
    """OCR 引擎替身：只记录拿到的裁剪图尺寸，返回裁剪图内坐标 (5,6,10,12)。"""

    name = "fake"

    def __init__(self):
        self.shapes = []

    def recognize(self, img_bgr):
        self.shapes.append(tuple(img_bgr.shape[:2]))
        return [TextResult("订单看板", 0.98, 5, 6, 10, 12)]


eng = _FakeEngine()
ocr = Ocr.__new__(Ocr)
ocr.engine = eng
ocr.name = "fake"
ocr._digits = None
f_ocr = Frame(image=np.zeros((300, 400, 3), np.uint8), offset=(100, 50))
res = ocr.read(f_ocr, region=(130, 70, 60, 40), min_conf=0.3)
check("OCR region：裁到 (130-100, 70-50, 60x40) = 图像 (30,20,60x40)",
      eng.shapes == [(40, 60)], str(eng.shapes))
check("OCR 结果坐标 = 引擎坐标 + 裁剪原点（客户区 130,70）",
      len(res) == 1 and (res[0].x, res[0].y, res[0].w, res[0].h) == (135, 76, 10, 12)
      and res[0].center == (140, 82), str(res[0].box if res else None))

# ════════════════════════════════════════════════════════════════════════
print()
print("二、客户区 → 屏幕 → SendInput 归一化绝对坐标")
print("-" * 56)

import bso_gi.input.sendinput as _si  # noqa: E402
from bso_gi.input.sendinput import SendInputBackend, abs_from_screen  # noqa: E402
from bso_gi.win32 import defines as D  # noqa: E402

check("单屏 (0,0) → (0,0)", abs_from_screen(0, 0, (0, 0, 1920, 1080)) == (0, 0))
check("单屏右下角 (1919,1079) → (65535,65535)", abs_from_screen(1919, 1079, (0, 0, 1920, 1080)) == (65535, 65535))
check("屏幕外负坐标夹到 0", abs_from_screen(-5000, -5000, (0, 0, 1920, 1080)) == (0, 0))
check("屏幕外大坐标夹到 65535", abs_from_screen(9999, 9999, (0, 0, 1920, 1080)) == (65535, 65535))
xs = [abs_from_screen(x, 0, (0, 0, 1920, 1080))[0] for x in (0, 100, 500, 960, 1500, 1919)]
check("x 方向单调递增", all(a < b for a, b in zip(xs, xs[1:])), str(xs))


def _pixel_from_norm(n, origin, size):
    """Windows 归一化绝对坐标 → 屏幕像素（用于往返误差检查）。"""
    return int(round(n * (size - 1) / 65535)) + origin


cases = [
    ((0, 0, 1920, 1080), [(0, 0), (960, 540), (1919, 1079), (1512, 864), (100, 200)]),
    ((0, 0, 3840, 1080), [(0, 0), (1919, 540), (2880, 540), (3839, 1079)]),
    ((-1920, 0, 3840, 1080), [(-1920, 0), (0, 540), (1919, 1079), (-1, 1079), (100, 100)]),
]
bad = []
for rect, pts in cases:
    vx, vy, vw, vh = rect
    for px, py in pts:
        nx, ny = abs_from_screen(px, py, rect)
        bx = _pixel_from_norm(nx, vx, vw)
        by = _pixel_from_norm(ny, vy, vh)
        if abs(bx - px) > 1 or abs(by - py) > 1:
            bad.append((rect, (px, py), (nx, ny), (bx, by)))
check("往返误差 ≤1px：单屏 / 双屏 / 负原点（多显示器）", not bad, str(bad[:3]))


class _Recorder:
    def __init__(self):
        self.calls = []

    def __call__(self, *inputs):
        self.calls.append(list(inputs))


rec = _Recorder()
orig_send = _si._send
orig_c2s = _si.api.client_to_screen
_si._send = rec
_si.api.client_to_screen = lambda hwnd, x, y: (38 + x, 31 + y)  # 客户区原点在屏幕 (38,31)
try:
    be = SendInputBackend(0x1234, require_foreground=False, settle=0.0)
    be._virtual_screen = lambda: (0, 0, 1920, 1080)
    be.move_to(960, 540)
    exp = abs_from_screen(38 + 960, 31 + 540, (0, 0, 1920, 1080))
    mi = rec.calls[0][0].mi if rec.calls else None
    check("move_to：客户区 (960,540) → 屏幕 (998,571) → 归一化坐标",
          mi is not None and (mi.dx, mi.dy) == exp, f"{(mi.dx, mi.dy) if mi else None} vs {exp}")
    check("移动标志 = MOVE | ABSOLUTE | VIRTUALDESK",
          mi is not None and mi.dwFlags == (D.MOUSEEVENTF_MOVE | D.MOUSEEVENTF_ABSOLUTE
                                            | D.MOUSEEVENTF_VIRTUALDESK), hex(mi.dwFlags) if mi else "")

    rec.calls.clear()
    be.click(100, 200, hold=0.0)
    flags = [c[0].mi.dwFlags for c in rec.calls]
    move_flag = D.MOUSEEVENTF_MOVE | D.MOUSEEVENTF_ABSOLUTE | D.MOUSEEVENTF_VIRTUALDESK
    check("click = 先 MOVE（绝对）再 LEFTDOWN / LEFTUP",
          flags == [move_flag, D.MOUSEEVENTF_LEFTDOWN, D.MOUSEEVENTF_LEFTUP], str([hex(f) for f in flags]))
    exp2 = abs_from_screen(38 + 100, 31 + 200, (0, 0, 1920, 1080))
    check("click 的移动坐标 = (客户区 + 客户区原点) 归一化；按/抬不带坐标",
          (rec.calls[0][0].mi.dx, rec.calls[0][0].mi.dy) == exp2
          and rec.calls[1][0].mi.dx == 0 and rec.calls[1][0].mi.dy == 0
          and rec.calls[2][0].mi.dx == 0, f"{exp2}")
finally:
    _si._send = orig_send
    _si.api.client_to_screen = orig_c2s

# ════════════════════════════════════════════════════════════════════════
print()
print("三、坐标环境诊断（DPI 感知 / 缩放 / 虚拟桌面 / 客户区）")
print("-" * 56)

import bso_gi.input.coords as _coords  # noqa: E402
from bso_gi.input.coords import (  # noqa: E402
    coordinate_env,
    coordinate_env_warnings,
    describe_coordinate_env,
)

env_ok = {
    "awareness": 2, "awareness_name": "per-monitor", "dpi_scale": 1.0,
    "virtual_screen": (0, 0, 1920, 1080), "client_origin": (0, 0), "client_size": (1920, 1080),
}
check("per-monitor + 1.00 + 1920x1080 → 无告警", coordinate_env_warnings(env_ok) == [],
      str(coordinate_env_warnings(env_ok)))
txt = describe_coordinate_env(env_ok)
check("描述含 感知/缩放/虚拟桌面/客户区",
      all(k in txt for k in ("per-monitor", "1.00", "1920x1080", "客户区原点")), txt)

ws = coordinate_env_warnings(dict(env_ok, awareness=0, awareness_name="unaware", dpi_scale=1.25))
check("unaware + 缩放 1.25 → 提示坐标被 DPI 虚拟化", any("DPI" in w for w in ws), str(ws))
check("per-monitor + 缩放 1.25 → 不告警（物理像素换算一致）",
      coordinate_env_warnings(dict(env_ok, dpi_scale=1.25)) == [])
ws2 = coordinate_env_warnings(dict(env_ok, client_size=(1600, 1027)))
check("客户区不是 1920x1080 → 提示 flow 的 region/blank_point 写死会失准",
      any("1920x1080" in w for w in ws2), str(ws2))
ws3 = coordinate_env_warnings(dict(env_ok, client_size=(2400, 1200)))
check("客户区超过虚拟桌面 → 提示窗口在屏外/被虚拟化", any("虚拟桌面" in w for w in ws3), str(ws3))


class _U32:
    def GetSystemMetrics(self, i):
        return {76: 0, 77: 0, 78: 1920, 79: 1080}[i]

    def GetThreadDpiAwarenessContext(self):
        return 34

    def GetAwarenessFromDpiAwarenessContext(self, ctx):
        return 2

    def GetDpiForWindow(self, hwnd):
        return 96


class _FakeApi:
    user32 = _U32()

    def get_client_rect(self, hwnd):
        return SimpleNamespace(width=1920, height=1080)

    def client_to_screen(self, hwnd, x, y):
        return (0, 0)


orig_api = _coords.api
_coords.api = _FakeApi()
try:
    env = coordinate_env(0x1234)
finally:
    _coords.api = orig_api
check("coordinate_env 字段齐全且换算正确",
      env["awareness"] == 2 and env["awareness_name"] == "per-monitor" and env["dpi_scale"] == 1.0
      and env["virtual_screen"] == (0, 0, 1920, 1080) and env["client_origin"] == (0, 0)
      and env["client_size"] == (1920, 1080) and coordinate_env_warnings(env) == [], str(env))

# App 启动/重绑时把坐标环境打进日志
import logging  # noqa: E402

from bso_gi.app import App  # noqa: E402


class _LogHandler(logging.Handler):
    def __init__(self):
        super().__init__()
        self.msgs = []
        self.levels = []

    def emit(self, record):
        self.msgs.append(record.getMessage())
        self.levels.append(record.levelno)


h = _LogHandler()
lg = logging.getLogger("bso_gi.app")
lg.addHandler(h)
old_level = lg.level
lg.setLevel(logging.INFO)
orig_api = _coords.api
_coords.api = _FakeApi()
try:
    App.__new__(App)._log_coordinate_env(SimpleNamespace(hwnd=0x1234))
finally:
    _coords.api = orig_api
    lg.removeHandler(h)
    lg.setLevel(old_level)
check("App._log_coordinate_env 写一条含感知/缩放/客户区的 INFO 日志",
      any("坐标环境" in m and "per-monitor" in m and "1920x1080" in m for m in h.msgs), str(h.msgs))

# ════════════════════════════════════════════════════════════════════════
print()
print("四、抖动（只在 TaskContext.click；click_match 不抖）")
print("-" * 56)

from bso_gi.tasks.base import TaskContext  # noqa: E402


class _ClickSink:
    def __init__(self):
        self.clicks = []

    def click(self, x, y, button="left", hold=0.02):
        self.clicks.append((int(x), int(y), button))


class _Log:
    def info(self, *a, **k):
        pass

    def debug(self, *a, **k):
        pass

    warn = info


def _mk_ctx(jitter):
    sink = _ClickSink()
    beh = SimpleNamespace(jitter=jitter, thinking_delay_min=0, thinking_delay_max=0,
                          long_pause_every=0, long_pause_min=0, long_pause_max=0)
    ctx = TaskContext(capture=None, input_=sink, config=SimpleNamespace(behavior=beh),
                      logger=_Log(), template_dir=ROOT)
    return ctx, sink


ctx, sink = _mk_ctx(3)
for _ in range(300):
    ctx.click(500, 400)
dx = [c[0] - 500 for c in sink.clicks]
dy = [c[1] - 400 for c in sink.clicks]
check("默认 jitter=3：300 次点击偏移都在 ±3 px 内", max(map(abs, dx)) <= 3 and max(map(abs, dy)) <= 3,
      f"dx={min(dx)}..{max(dx)} dy={min(dy)}..{max(dy)}")
check("抖动确实在范围内随机（不是固定点）", len(set(zip(dx, dy))) > 1)

ctx0, sink0 = _mk_ctx(0)
ctx0.click(500, 400)
check("jitter=0 → 点击点就是目标点", sink0.clicks == [(500, 400, "left")], str(sink0.clicks))

ctx, sink = _mk_ctx(3)
sink.clicks.clear()
mt = SimpleNamespace(center=(600, 450), box=(590, 440, 20, 20), score=0.95, spec=None, name="t")
ctx.click_match(mt)
check("click_match 不加抖动：精确点模板框中心", sink.clicks == [(600, 450, "left")], str(sink.clicks))

# ════════════════════════════════════════════════════════════════════════
print()
print("五、verify_delivery 探针点按帧 offset 换算成客户区坐标")
print("-" * 56)

from bso_gi.input import InputController  # noqa: E402


class _Be:
    def __init__(self):
        self.clicks = []

    def click(self, x, y, button="left", hold=0.02):
        self.clicks.append((x, y))


ctrl = InputController.__new__(InputController)
ctrl.hwnd = 0x1234
ctrl.backend_name = "postmessage"
ctrl._backend = _Be()
ctrl.focus_on_demand = False
ctrl.auto_fallback = False
ctrl._candidates = []
ctrl._failures = 0
ctrl.max_failures = 3
f_probe = Frame(image=np.zeros((600, 800, 3), np.uint8), offset=(10, 20))
ok, diff = ctrl.verify_delivery(lambda: f_probe, threshold=1.2, settle=0.0)
check("probe 点 = 帧 offset + 半宽 / 三分之一高 → 客户区 (410, 220)",
      ctrl._backend.clicks == [(10 + 400, 20 + 200)], str(ctrl._backend.clicks))
check("画面没变化 → (False, 0.0)", ok is False and diff == 0.0, f"{ok},{diff}")

print("" + "-" * 56)
print("全部通过" if fails == 0 else f"{fails} 个失败")
sys.exit(0 if fails == 0 else 1)
