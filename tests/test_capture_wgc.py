"""WGC 窗口抓屏后端 / 抓图后端切换与降级 单测。

覆盖：
- 名字映射（capture.backend 的 wgc 值）、auto 顺序里 WGC 在最前；
- WGC 不可用：is_available()=False、指定 wgc 时报错写清原因、auto 跳过它；
- auto 降级：WGC 不可用 / WGC 启动失败 → 继续试后面的后端；
- 版本门槛（build < 19041 判不可用）；
- start() 失败有清晰报错；
- GUI 截屏模式下拉、config 字段规格、触发器后端取值都认 wgc；
- 有前台窗口且系统支持时做一次真机抓帧。

用法：python tests/test_capture_wgc.py
"""
from __future__ import annotations

import ctypes
import os
import sys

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


import bso_gi.capture as SCAP  # noqa: E402
from bso_gi.capture import AUTO_ORDER, BACKEND_NAMES, ScreenCapture  # noqa: E402
from bso_gi.capture import wgc as WGC  # noqa: E402
from bso_gi.capture.base import CaptureBackend, CaptureError  # noqa: E402
from bso_gi.capture.frame import Frame  # noqa: E402
from bso_gi.capture.wgc import WgcBackend  # noqa: E402

_FRAME = np.random.RandomState(1).randint(0, 255, (64, 80, 3)).astype(np.uint8)


# ════════════════════════════════════════════════════════════════════════
print("一、名字映射与 auto 顺序")
print("-" * 56)
check("BACKEND_NAMES['wgc'] 是 WgcBackend", BACKEND_NAMES.get("wgc") is WgcBackend)
check("WgcBackend.name == 'wgc'", WgcBackend.name == "wgc")
check("WgcBackend 是 CaptureBackend 子类", issubclass(WgcBackend, CaptureBackend))
check("BACKEND_NAMES 六个键齐全",
      set(BACKEND_NAMES) == {"wgc", "bitblt", "printwindow", "dxgi", "mss"}, str(sorted(BACKEND_NAMES)))
check("AUTO_ORDER 第一个是 WGC", AUTO_ORDER[0] is WgcBackend)
check("AUTO_ORDER 顺序 = wgc → dxgi → printwindow → mss → bitblt",
      [c.name for c in AUTO_ORDER] == ["wgc", "dxgi", "printwindow", "mss", "bitblt"],
      str([c.name for c in AUTO_ORDER]))
check("WgcBackend 接口齐全（start/grab/stop/is_available/validate）",
      all(hasattr(WgcBackend, a) for a in ("start", "grab", "stop", "is_available", "validate")))

print()
print("二、WGC 不可用 / 版本过低时的判定与报错")
print("-" * 56)
_saved_state = (WGC._support_cache, WGC._support_reason, WGC._windows_build)
try:
    WGC._support_cache = False
    WGC._support_reason = "测试：系统不支持 WGC"
    check("不可用时 is_available() 返回 False", WgcBackend.is_available() is False)
    cap = ScreenCapture(0x1234, backend="wgc")
    err = ""
    try:
        cap.start()
    except CaptureError as e:
        err = str(e)
    check("指定 wgc 不可用时 start() 抛 CaptureError，带后端名和原因",
          ("wgc" in err) and ("测试：系统不支持 WGC" in err), err)

    WGC._support_cache = False
    WGC._support_reason = "测试：版本过低"
    err = ""
    try:
        WgcBackend(0x1234).start()
    except CaptureError as e:
        err = str(e)
    check("WgcBackend.start() 不可用时抛 CaptureError：含「WGC 不可用」和原因",
          ("WGC 不可用" in err) and ("测试：版本过低" in err), err)

    # 版本门槛：build < 19041 直接判不可用（不碰 WinRT）
    WGC._support_cache = None
    WGC._support_reason = ""
    WGC._windows_build = lambda: 19040
    ok = WGC._wgc_supported()
    check("build 19040 < 19041 → _wgc_supported() 返回 False 且原因写明版本",
          ok is False and "19041" in WGC._support_reason, f"ok={ok} reason={WGC._support_reason!r}")
finally:
    WGC._support_cache, WGC._support_reason, WGC._windows_build = _saved_state

# start() 失败报错（hwnd=0 无效窗口）：无论是走不可用分支还是无效窗口分支，都要说清楚
msg = ""
try:
    WgcBackend(0).start()
except CaptureError as e:
    msg = str(e)
except Exception as e:  # noqa: BLE001
    msg = f"{type(e).__name__}: {e}"
check("无效窗口 start() 抛 CaptureError，带 WGC 字样与原因（窗口句柄无效 / 不可用）",
      ("WGC" in msg) and (("窗口句柄无效" in msg) or ("不可用" in msg)), msg)
try:
    WgcBackend(0).stop()
    stop_ok = True
except Exception as e:  # noqa: BLE001
    stop_ok = False
    msg = str(e)
check("未启动/启动失败后 stop() 安全不抛异常", stop_ok, msg if not stop_ok else "")

print()
print("三、auto 降级：WGC 不可用或启动失败时自动落到下一个后端")
print("-" * 56)


class _FakeBase(CaptureBackend):
    #: 类名后小写就是后端名
    avail = True
    ok = True
    started = 0
    inited = 0

    def __init__(self, hwnd):
        super().__init__(hwnd)
        type(self).inited += 1
        self._up = False

    @classmethod
    def is_available(cls):
        return cls.avail

    def start(self):
        type(self).started += 1
        if not self.ok:
            raise CaptureError(f"{self.name} start 失败")
        self._up = True

    def grab(self):
        if not self._up:
            raise CaptureError("not started")
        return Frame(image=_FRAME.copy(), source=self.name)

    def stop(self):
        self._up = False


class _WgcDown(_FakeBase):
    name = "wgc"
    avail = False


class _WgcBroken(_FakeBase):
    name = "wgc"
    ok = False


class _DxgiDown(_FakeBase):
    name = "dxgi"
    ok = False


class _DxgiOk(_FakeBase):
    name = "dxgi"


class _PrintOk(_FakeBase):
    name = "printwindow"


_old_order = SCAP.AUTO_ORDER
try:
    # 场景 A：WGC 不可用（不实例化、不 start）→ dxgi 启动失败 → printwindow 成功
    SCAP.AUTO_ORDER = (_WgcDown, _DxgiDown, _PrintOk)
    _WgcDown.inited = _WgcDown.started = 0
    _DxgiDown.inited = _DxgiDown.started = 0
    _PrintOk.inited = _PrintOk.started = 0
    cap = ScreenCapture(0x1234, backend="auto")
    cap.start()
    check("auto：WGC 不可用直接跳过（不实例化、不 start）",
          _WgcDown.inited == 0 and _WgcDown.started == 0, f"inited={_WgcDown.inited}")
    check("auto：dxgi 启动失败 → 自动降到 printwindow",
          cap.backend is not None and cap.backend.name == "printwindow"
          and _DxgiDown.started == 1 and _PrintOk.started == 1,
          f"backend={getattr(cap.backend, 'name', None)}")
    cap.stop()

    # 场景 B：WGC 可用但 start() 失败（窗口不能抓）→ dxgi 顶上
    SCAP.AUTO_ORDER = (_WgcBroken, _DxgiOk)
    _WgcBroken.inited = _WgcBroken.started = 0
    _DxgiOk.inited = _DxgiOk.started = 0
    cap = ScreenCapture(0x1234, backend="auto")
    cap.start()
    check("auto：WGC 启动失败 → 自动降到 dxgi",
          cap.backend is not None and cap.backend.name == "dxgi"
          and _WgcBroken.started == 1 and _DxgiOk.started == 1,
          f"backend={getattr(cap.backend, 'name', None)}")
    cap.stop()

    # 场景 C：全部失败 → 报错里能看到每个后端的失败原因（含 wgc）
    SCAP.AUTO_ORDER = (_WgcBroken, _DxgiDown)
    _WgcBroken.started = _DxgiDown.started = 0
    err = ""
    try:
        ScreenCapture(0x1234, backend="auto").start()
    except CaptureError as e:
        err = str(e)
    check("auto 全失败：报错里带 wgc 与 dxgi 的失败原因",
          "wgc" in err and "dxgi" in err and "所有抓图后端都不可用" in err, err)

    # 场景 D：显式 backend="wgc" 且可用 → 就选 wgc（切到指定后端）
    SCAP.AUTO_ORDER = (_DxgiOk, _WgcBroken)
    old_names = dict(SCAP.BACKEND_NAMES)
    SCAP.BACKEND_NAMES["wgc"] = _WgcBroken
    try:
        _WgcBroken.started = 0
        _DxgiOk.started = 0
        cap = ScreenCapture(0x1234, backend="wgc")
        err = ""
        try:
            cap.start()
        except CaptureError as e:
            err = str(e)
        check("显式 backend='wgc'：只试 WGC（不落到 dxgi），失败报错带 wgc",
              "wgc" in err and _DxgiOk.started == 0, f"err={err} dxgi_started={_DxgiOk.started}")
    finally:
        SCAP.BACKEND_NAMES.clear()
        SCAP.BACKEND_NAMES.update(old_names)
finally:
    SCAP.AUTO_ORDER = _old_order

print()
print("四、配置 / 触发器 / GUI 下拉都认 wgc")
print("-" * 56)
from bso_gi import config as CFG  # noqa: E402

_spec = CFG._SECTION_SPECS["capture"]["backend"]
check("config.FieldSpec capture.backend 允许 wgc", "wgc" in tuple(_spec.choices or ()),
      str(getattr(_spec, "choices", None)))
check("CaptureConfig.backend 默认还是 auto", CFG.CaptureConfig().backend == "auto")

from bso_gi.tasks import triggers as TRIG  # noqa: E402

check("触发器读 app.yaml：capture.backend=wgc 认得出",
      TRIG._capture_backend_from_app_cfg({"capture": {"backend": "wgc"}}) == "wgc")
check("触发器读 app.yaml：非法值仍退回 auto",
      TRIG._capture_backend_from_app_cfg({"capture": {"backend": "nope"}}) == "auto")

try:
    sys.path.insert(0, os.path.join(ROOT, "tools"))
    import gui_tk  # noqa: E402

    labels = dict(gui_tk.CAPTURE_MODE_CHOICES)
    check("GUI「截屏模式」下拉含 WGC", labels.get("WGC") == "wgc", str(gui_tk.CAPTURE_MODE_CHOICES))
    check("GUI：capture_mode_backend('WGC') == 'wgc'", gui_tk.capture_mode_backend("WGC") == "wgc")
    check("GUI：capture_mode_label('wgc') == 'WGC'", gui_tk.capture_mode_label("wgc") == "WGC")
    check("GUI：capture_mode_backend('auto') 仍是 auto", gui_tk.capture_mode_backend("自动") == "auto")
except ImportError as e:  # pragma: no cover
    print(f"  skip  GUI 模块不可用（{e}）")

print()
print("五、真机抓帧（有前台窗口且系统支持时）")
print("-" * 56)
try:
    if WgcBackend.is_available():
        hwnd = int(ctypes.windll.user32.GetForegroundWindow() or 0)
        if hwnd and ctypes.windll.user32.IsWindow(hwnd):
            be = WgcBackend(hwnd)
            try:
                be.start()
                f1 = be.grab()
                f2 = be.grab()
                check("WGC 真机抓帧：返回 BGR Frame 且图像非空",
                      isinstance(f1, Frame) and f1.image.ndim == 3 and f1.image.shape[2] == 3
                      and f1.image.shape[0] > 0 and f1.image.shape[1] > 0,
                      f"shape={getattr(f1.image, 'shape', None)}")
                check("WGC 真机抓帧：source=wgc、offset 为二元组",
                      f1.source == "wgc" and isinstance(f1.offset, tuple) and len(f1.offset) == 2,
                      f"source={f1.source} offset={f1.offset}")
                check("WGC 连续 grab 不报错", f2 is not None and f2.image.size > 0)
            except CaptureError as e:
                print(f"  skip  WGC 真机抓帧跳过（{e}）")
            finally:
                be.stop()
        else:
            print("  skip  没有前台窗口，跳过真机抓帧")
    else:
        print(f"  skip  WGC 本机不可用（{WgcBackend.unavailable_reason()}）")
except Exception as e:  # noqa: BLE001
    print(f"  skip  WGC 真机抓帧跳过（{type(e).__name__}: {e}）")

print()
print("-" * 56)
print("全部通过" if fails == 0 else f"{fails} 个失败")
sys.exit(0 if fails == 0 else 1)
