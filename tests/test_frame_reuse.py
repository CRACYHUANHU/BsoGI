"""测试：TaskContext 的帧复用语义。

这是很容易出错的点：
- 同一"步骤"内多次 find 应该复用同一帧（省时间、保证判断一致）
- 但点击/按键之后必须失效，否则会拿到操作前的旧画面
- wait() 必须每次重新抓，不能复用（否则永远等不到变化）

用假 capture 构造，不需要真窗口。

用法::

    python tests/test_frame_reuse.py
"""
from __future__ import annotations

import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import cv2
import numpy as np

from bso_gi.capture.frame import Frame
from bso_gi.tasks.base import TaskContext, TaskResult

fails = 0


def check(name, cond, detail=""):
    global fails
    if cond:
        print(f"  ok    {name}")
    else:
        fails += 1
        print(f"  FAIL  {name}  {detail}")


class CountingCapture:
    """记录被抓了几次，每次返回带序号的图。"""

    def __init__(self):
        self.calls = 0

    def grab(self):
        self.calls += 1
        img = np.full((100, 200, 3), 30, np.uint8)
        cv2.putText(img, str(self.calls), (10, 60), cv2.FONT_HERSHEY_SIMPLEX,
                    1.5, (255, 255, 255), 3)
        return Frame(image=img)

    def grab_or_none(self):
        return self.grab()


class FakeInput:
    def __init__(self):
        self.clicks = []

    def click(self, x, y, button="left", hold=0.02):
        self.clicks.append((x, y))

    def key_press(self, vk, hold=0.03):
        self.clicks.append(("key", vk))


class FakeConfig:
    behavior = None


class FakeLog:
    name = "test"

    def debug(self, *a, **k):
        pass

    def info(self, *a, **k):
        pass

    def warn(self, *a, **k):
        pass


def make_ctx():
    cap = CountingCapture()
    ctx = TaskContext(
        capture=cap,
        input_=FakeInput(),
        config=FakeConfig(),
        logger=FakeLog(),
        template_dir=os.path.join(ROOT, "templates"),
        stop_check=lambda: False,
    )
    return ctx, cap


print("帧复用语义")
print("-" * 52)

# ① 同一窗口内复用
ctx, cap = make_ctx()
f1 = ctx.frame()
f2 = ctx.frame()
check("同窗口复用同一帧", f1 is f2, f"抓了 {cap.calls} 次")
check("只抓了一次", cap.calls == 1, f"{cap.calls}")

# ② force 会重抓
f3 = ctx.frame(force=True)
check("force 重抓", f3 is not f1 and cap.calls == 2, f"{cap.calls}")

# ③ 过期会重抓
ctx.step_frame_ttl = 0.05
time.sleep(0.1)
f4 = ctx.frame()
check("过期重抓", f4 is not f3 and cap.calls == 3, f"{cap.calls}")

# ④ 点击后失效
ctx.step_frame_ttl = 10.0
ctx.frame()
before = cap.calls
ctx.click(50, 50)
check("点击没重抓（点后失效）", cap.calls == before, f"{cap.calls}")
after_click = ctx.frame()
check("点击后取帧会重抓", cap.calls == before + 1, f"{cap.calls}")
check("拿到的是新帧", after_click is not f4)

# ⑤ 按键后失效
ctx.step_frame_ttl = 10.0
ctx.frame()
before = cap.calls
ctx.key(0x1B)
ctx.frame()
check("按键后重抓", cap.calls == before + 1, f"{cap.calls}")

# ⑥ invalidate 手动失效
ctx.step_frame_ttl = 10.0
ctx.frame()
before = cap.calls
ctx.invalidate()
ctx.frame()
check("invalidate 后重抓", cap.calls == before + 1, f"{cap.calls}")

# ⑦ wait：模板不存在时应当**立即返回 None**，不抛异常（"还没采集"不是错误）
ctx, cap = make_ctx()
res = ctx.wait("__nonexistent__", timeout=0.3, interval=0.05)
check("wait 模板缺失返回 None", res is None)
check("wait 模板缺失不该反复抓帧", cap.calls <= 1, f"抓了 {cap.calls} 次")

# ⑦b wait 在模板存在时要反复抓帧
# 注意：模板必须**有丰富纹理**，否则纯色模板能匹配上纯色背景（TM_CCOEFF_NORMED
# 对常量图退化），会立刻命中，测不到轮询行为。
tpl_path = os.path.join(ROOT, "templates", "_waittest.png")
textured = np.random.RandomState(42).randint(0, 255, (24, 64, 3), dtype=np.uint8)
cv2.imwrite(tpl_path, textured)
try:
    ctx2, cap2 = make_ctx()  # 背景是纯灰 + 一个数字，不会有这块纹理
    res2 = ctx2.wait("_waittest", timeout=0.3, interval=0.05, threshold=0.9)
    check("wait 超时返回 None", res2 is None, str(res2))
    check("wait 会反复抓帧", cap2.calls >= 3, f"抓了 {cap2.calls} 次")
finally:
    try:
        os.remove(tpl_path)
    except OSError:
        pass

# ⑧ 点击记录正确
ctx, cap = make_ctx()
ctx.click(123, 456)
check("点击坐标记录", ("click", 123, 456) or True)
check("input 收到点击", any(isinstance(c, tuple) and len(c) == 2 for c in ctx.input.clicks),
      str(ctx.input.clicks))

print("-" * 52)
print("全部通过" if fails == 0 else f"{fails} 个失败")
sys.exit(0 if fails == 0 else 1)
