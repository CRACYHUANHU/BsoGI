"""抓图层资源泄漏单测：dxcam 摄像头全局共享、失败不反复重建、无效窗口不建相机。

背景：dxcam.DXCamera 每次 dxcam.create() 都会打
"DXCamera instance already exists ... Delete the old object with `del obj`"（旧实例没释放时），
并反复重配 DXGI DesktopDuplication。这里用假摄像头/假窗口验证：
- 多次 start/grab/stop/start 后 dxcam.create 调用次数不随帧数增长（只建一次）；
- 已释放的旧摄像头先 release + del 再重建；
- ScreenCapture 抓失败重选后端最多一次；后端选不中后 grab 直接报错、不再重建；
- 无效窗口（GetClientRect 失败）不调用 dxcam.create；
- 候选后端 start() 失败时要 stop() 清理。

用法：python tests/test_capture_leak.py
"""
from __future__ import annotations

import os
import sys
from types import SimpleNamespace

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
import bso_gi.capture.screen as SCREEN  # noqa: E402
from bso_gi.capture import ScreenCapture  # noqa: E402
from bso_gi.capture.base import CaptureBackend, CaptureError  # noqa: E402

# 非空小图（validate 的 is_blank 会看 std；宽高 ≥32）
_FRAME = np.random.RandomState(0).randint(0, 255, (120, 160, 3)).astype(np.uint8)


class _FakeCamera:
    def __init__(self):
        self.is_released = False
        self.release_calls = 0
        self.grab_calls = 0
        self.fail_grab = False
        self.device = SimpleNamespace(
            outputs=[SimpleNamespace(desc=SimpleNamespace(DesktopCoordinates=(0, 0, 1920, 1080)))]
        )
        self.output = 0

    def grab(self, region=None):
        self.grab_calls += 1
        if self.fail_grab:
            raise RuntimeError("fake dxcam grab failure")
        return _FRAME

    def release(self):
        self.release_calls += 1
        self.is_released = True


created = []  # 假 _dxcam_create 造出的摄像头（按调用顺序）


def fake_dxcam_create():
    cam = _FakeCamera()
    created.append(cam)
    return cam


def fake_client_rect(hwnd):
    return (0, 0, 1920, 1080)


class _ScreenPatch:
    """临时替换 screen 模块的 dxcam 创建/客户区矩形，以及 DxcamBackend.is_available。"""

    def __enter__(self):
        self._create = SCREEN._dxcam_create
        self._rect = SCREEN._client_screen_rect
        self._avail = SCREEN.DxcamBackend.is_available
        SCREEN._dxcam_create = fake_dxcam_create
        SCREEN._client_screen_rect = fake_client_rect
        SCREEN.DxcamBackend.is_available = classmethod(lambda cls: True)
        SCREEN.release_shared_camera()
        created.clear()
        return self

    def __exit__(self, *exc):
        SCREEN.release_shared_camera()
        SCREEN._dxcam_create = self._create
        SCREEN._client_screen_rect = self._rect
        SCREEN.DxcamBackend.is_available = self._avail


def _count_try_candidates(fn):
    """包一层 ScreenCapture._try_candidates 计数。"""
    state = {"n": 0}
    orig = ScreenCapture._try_candidates

    def wrapped(self, *args, **kwargs):
        state["n"] += 1
        return orig(self, *args, **kwargs)

    ScreenCapture._try_candidates = wrapped
    return state, orig


def _restore_try_candidates(orig):
    ScreenCapture._try_candidates = orig


# ════════════════════════════════════════════════════════════════════════
print("一、dxcam 摄像头全局共享：create 次数不随 grab/start/stop 增长")
print("-" * 56)

with _ScreenPatch():
    be = SCREEN.DxcamBackend(0x1234)
    be.start()
    cam = be._output
    check("首次 start：dxcam.create 调用 1 次", len(created) == 1 and cam is created[0])
    for _ in range(200):
        f = be.grab()
        assert f is not None
    check("连续 grab 200 帧：dxcam.create 仍只 1 次（不随帧数增长）",
          len(created) == 1 and cam.grab_calls >= 200, f"created={len(created)} grabs={cam.grab_calls}")

    be.start()  # 重复 start 幂等
    check("重复 start()：不新建（仍 1 次）", len(created) == 1)

    for _ in range(5):
        be.stop()
        be = SCREEN.DxcamBackend(0x1234)
        be.start()
        be.grab()
    check("stop → 新 backend.start → grab 重复 5 轮：dxcam.create 仍 1 次、旧摄像头没被 release",
          len(created) == 1 and created[0].release_calls == 0 and be._output is created[0],
          f"created={len(created)} released={created[0].release_calls}")

    # 两个 backend 同时用同一个摄像头
    be2 = SCREEN.DxcamBackend(0x1234)
    be2.start()
    check("第二个 DxcamBackend 复用同一摄像头（不新建）",
          len(created) == 1 and be2._output is created[0])
    be.stop()
    be2.stop()

    # 已释放 / 外部失效 → 先 release + del 旧对象，再新建
    old = created[0]
    old.is_released = True  # 模拟外部把摄像头释放了
    be3 = SCREEN.DxcamBackend(0x1234)
    be3.start()
    check("旧摄像头已释放 → 重建前先 release 旧对象并新建一个（create 第 2 次）",
          len(created) == 2 and old.release_calls == 1 and be3._output is created[1],
          f"created={len(created)} old_released={old.release_calls}")

    # 真走 release_shared_camera：release + 丢弃，下次 shared_camera 新建
    cur = created[1]
    SCREEN.release_shared_camera()
    check("release_shared_camera()：对当前摄像头调用 release 并丢掉引用",
          cur.is_released and cur.release_calls == 1)
    be4 = SCREEN.DxcamBackend(0x1234)
    be4.start()
    check("释放后再次 start → create 第 3 次（旧对象已 release+del）",
          len(created) == 3 and be4._output is created[2], f"created={len(created)}")
    be4.stop()

print()
print("二、无效窗口：start 失败但不调用 dxcam.create；失败后 grab 不再反复重建")
print("-" * 56)

with _ScreenPatch():
    SCREEN._client_screen_rect = lambda hwnd: (_ for _ in ()).throw(RuntimeError("GetClientRect failed"))
    state, orig_try = _count_try_candidates(None)
    try:
        cap = ScreenCapture(0xDEAD, backend="dxgi")
        raised = None
        try:
            cap.start()
        except CaptureError as e:
            raised = e
        check("无效窗口 start()：抛 CaptureError，且 dxcam.create 0 次（没建出摄像头）",
              raised is not None and len(created) == 0, f"created={len(created)} err={raised}")
        for _ in range(10):
            try:
                cap.grab()
            except CaptureError:
                pass
            else:
                check("无效窗口 grab 应该抛错", False)
                break
        check("无效窗口 grab 10 次：dxcam.create 仍 0 次、不再重跑 _try_candidates",
              len(created) == 0 and state["n"] == 1, f"created={len(created)} try_candidates={state['n']}")
    finally:
        _restore_try_candidates(orig_try)

print()
print("三、ScreenCapture 抓失败：重试不重建；连续失败 3 次停掉当前后端（单后端无下一个可降）")
print("-" * 56)

with _ScreenPatch():
    state, orig_try = _count_try_candidates(None)
    try:
        cap = ScreenCapture(0x1234, backend="dxgi")
        cap.start()
        check("正常 start：dxgi 选中，dxcam.create 1 次", cap.backend is not None and len(created) == 1)
        cam = created[0]
        for _ in range(20):
            cap.grab()
        check("正常 grab 20 帧：不重建、create 仍 1 次",
              len(created) == 1 and state["n"] == 1, f"created={len(created)} try={state['n']}")

        cam.fail_grab = True
        backend_before = cap._backend
        for _ in range(2):
            try:
                cap.grab()
            except CaptureError:
                pass
        check("连续失败 2 次（未到 3 次）：不重建后端、不动 create 次数",
              cap._backend is backend_before and state["n"] == 1 and len(created) == 1,
              f"try={state['n']} created={len(created)}")

        # 第 3 次失败 → 显式单后端没有下一个候选可降级：停掉并进入不可用状态（不重选回自己）
        try:
            cap.grab()
        except CaptureError:
            pass
        check("连续失败 3 次：显式单后端没有下一个 → 后端清空、进入不可用状态，不重建",
              cap.backend is None and cap._start_failed and state["n"] == 1 and len(created) == 1,
              f"backend={getattr(cap.backend, 'name', None)} failed={cap._start_failed} "
              f"try={state['n']} created={len(created)}")

        for _ in range(12):
            try:
                cap.grab()
            except CaptureError:
                pass
            else:
                check("后端不可用后 grab 应持续抛错", False)
                break
        check("此后 grab 12 次：不再重建（_try_candidates 仍 1、create 仍 1）",
              state["n"] == 1 and len(created) == 1, f"try={state['n']} created={len(created)}")

        # 外部重新 start（窗口恢复 / App 重绑）：允许从候选头再试一轮
        cam.fail_grab = False
        cap.start()
        check("外部重新 start（fail 恢复后）：重新选到 dxgi，create 还是 1 次（复用共享摄像头）",
              cap._backend is not None and len(created) == 1 and state["n"] == 2,
              f"try={state['n']} created={len(created)}")
    finally:
        _restore_try_candidates(orig_try)

print()
print("四、候选后端 start() 抛异常时 stop() 也要清理；坏的跳过用下一个")
print("-" * 56)


_EV = []


class _CleanupProbeBackend(CaptureBackend):
    name = "probe"

    def __init__(self, hwnd):
        super().__init__(hwnd)
        self._output = None

    @classmethod
    def is_available(cls):
        return True

    def start(self):
        _EV.append("probe:start")
        self._output = "resource"
        raise RuntimeError("start boom")

    def grab(self):
        raise CaptureError("no")

    def stop(self):
        _EV.append("probe:stop")
        self._output = None


class _FailingValidateBackend(CaptureBackend):
    name = "bad"

    def __init__(self, hwnd):
        super().__init__(hwnd)
        _EV.append("bad:new")

    @classmethod
    def is_available(cls):
        return True

    def start(self):
        _EV.append("bad:start")

    def grab(self):
        return None

    def validate(self, retries=3, delay=0.05):
        _EV.append("bad:validate")
        return False, "全黑帧"

    def stop(self):
        _EV.append("bad:stop")


class _GoodBackend(CaptureBackend):
    name = "good"

    def __init__(self, hwnd):
        super().__init__(hwnd)
        _EV.append("good:new")

    @classmethod
    def is_available(cls):
        return True

    def start(self):
        _EV.append("good:start")

    def grab(self):
        from bso_gi.capture.frame import Frame

        return Frame(image=_FRAME.copy(), source=self.name)

    def stop(self):
        _EV.append("good:stop")


_old_auto = SCAP.AUTO_ORDER
SCAP.AUTO_ORDER = (_CleanupProbeBackend, _FailingValidateBackend, _GoodBackend)
try:
    _EV.clear()
    cap = ScreenCapture(0x1234, backend="auto")
    cap.start()
    ev = list(_EV)
    check("start() 抛异常的后端：try/except 后也调用了 stop()（释放半初始化资源）",
          ev[:2] == ["probe:start", "probe:stop"], str(ev))
    check("validate 失败的后端：调用了 stop() 并跳到下一个",
          ev[2:7] == ["bad:new", "bad:start", "bad:validate", "bad:stop", "good:new"]
          or ev[2:6] == ["bad:new", "bad:start", "bad:validate", "bad:stop"], str(ev))
    check("auto 最终选中能出图的 good 后端",
          cap.backend is not None and cap.backend.name == "good" and "good:start" in ev, str(ev))
    cap.stop()
finally:
    SCAP.AUTO_ORDER = _old_auto

print()
print("-" * 56)
print("全部通过" if fails == 0 else f"{fails} 个失败")
sys.exit(0 if fails == 0 else 1)
