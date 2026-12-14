"""测试：FrameBuffer 缓存、FrameDiff 变化检测、带重试抓图。

需要一个能抓的窗口（用记事本 / 当前前台窗口），不需要游戏。

用法::

    python tests/test_buffer.py
"""
from __future__ import annotations

import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import cv2
import numpy as np

from bso_gi.capture.base import CaptureError
from bso_gi.capture.buffer import FrameBuffer, FrameDiff, grab_with_retry
from bso_gi.capture.frame import Frame

fails = 0


def check(name, cond, detail=""):
    global fails
    if cond:
        print(f"  ok    {name}")
    else:
        fails += 1
        print(f"  FAIL  {name}  {detail}")


print("抓图缓冲用例")
print("-" * 52)

# ── FrameDiff：纯逻辑，不需要窗口 ───────────────────────────────────────
print("[FrameDiff]")
d = FrameDiff(downsample=2)
a = Frame(image=np.zeros((100, 100, 3), np.uint8))
check("首帧差异为 0", d.update(a) == 0.0)

b = Frame(image=np.full((100, 100, 3), 255, np.uint8))
diff = d.update(b)
check("全黑→全白 差异很大", diff > 200, f"{diff:.1f}")

same = Frame(image=np.full((100, 100, 3), 255, np.uint8))
check("同图差异为 0", abs(d.update(same)) < 0.01)

# changed() 需要"上一帧"作对照，所以先喂一帧
d3 = FrameDiff()
d3.update(a)  # 全黑打底
check("changed() 判定（黑→白）", d3.changed(b, 1.0))
d4 = FrameDiff()
d4.update(b)  # 白色打底
check("changed() 同色不判定", not d4.changed(b, 1.0))
d.reset()
check("reset 后首帧为 0", d.update(a) == 0.0)

# 细小噪声不应该被判为变化
noise = np.full((100, 100, 3), 255, np.uint8)
noise[::10, ::10] = 250
d2 = FrameDiff(downsample=4)
d2.update(same)
small = d2.update(Frame(image=noise))
check("降采样后小噪声差异低", small < 5, f"{small:.2f}")

# ── 需要真实窗口 ────────────────────────────────────────────────────────
print("\n[FrameBuffer]（用当前前台窗口）")
import ctypes

from bso_gi.capture import ScreenCapture

hwnd = ctypes.windll.user32.GetForegroundWindow()
if not hwnd:
    print("  没有前台窗口，跳过")
else:
    try:
        cap = ScreenCapture(hwnd)
        cap.start()
    except CaptureError as e:
        print(f"  抓图不可用（{e}），跳过")
        cap = None

    if cap is not None:
        with FrameBuffer(cap, max_age=0.3, background=False) as buf:
            f1 = buf.get()
            check("能取到帧", f1 is not None, str(f1.shape if f1 else None))
            check("缓存有效", buf.latest is f1)
            t0 = time.perf_counter()
            f2 = buf.get()
            dt = (time.perf_counter() - t0) * 1000
            check("缓存命中很快(<5ms)", dt < 5, f"{dt:.1f}ms")
            check("缓存命中返回同一对象", f2 is f1)

            time.sleep(0.4)
            t0 = time.perf_counter()
            f3 = buf.get()  # 超过 max_age，应重抓
            dt = (time.perf_counter() - t0) * 1000
            check("过期会重抓", f3 is not f1 or dt > 3, f"{dt:.1f}ms")

            f4 = buf.get(force=True)
            check("force 强制重抓", f4 is not None)

            # 后台线程模式
        with FrameBuffer(cap, max_age=0.2, background=True, interval=0.05) as buf2:
            time.sleep(0.4)
            check("后台线程有在抓", buf2.latest is not None)
            check("后台帧是新的", buf2.age < 0.5, f"age={buf2.age:.3f}s")

        g = grab_with_retry(cap, retries=2)
        check("grab_with_retry 可用", g is not None)
        cap.stop()


# ── 重试逻辑（用假 capture 验证）─────────────────────────────────────────
print("\n[重试逻辑]")


class FlakyCapture:
    def __init__(self, fail_times: int):
        self.fail_times = fail_times
        self.calls = 0

    def grab(self):
        self.calls += 1
        if self.calls <= self.fail_times:
            raise CaptureError("假装失败")
        return Frame(image=np.zeros((10, 10, 3), np.uint8))


fc = FlakyCapture(2)
out = grab_with_retry(fc, retries=3, delay=0.01)
check("前两次失败第三次成功", out is not None and fc.calls == 3, f"调了 {fc.calls} 次")

fc2 = FlakyCapture(5)
out2 = grab_with_retry(fc2, retries=2, delay=0.01)
check("一直失败返回 None", out2 is None and fc2.calls == 2, f"调了 {fc2.calls} 次")

print("-" * 52)
print("全部通过" if fails == 0 else f"{fails} 个失败")
sys.exit(0 if fails == 0 else 1)
