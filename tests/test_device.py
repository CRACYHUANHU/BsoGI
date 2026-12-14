"""测试：推理设备选择（CPU / GPU 探测逻辑）。

重点验证 `pick_providers()` **不信** `get_available_providers()`，
而是真建一次 session 看结果。

背景：`onnxruntime-gpu` 与 `onnxruntime` 包名相同，装了 GPU 版之后
`get_available_providers()` 会列出 `CUDAExecutionProvider`，
但机器上没有 cuDNN 9 / CUDA 12 时，建 session 会失败并退回 CPU。
如果代码信了那个列表，就会在运行时被一屏红字打脸。

用法::

    python tests/test_device.py
"""
from __future__ import annotations

import os
import sys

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


print("推理设备选择")
print("-" * 56)

try:
    import onnxruntime as ort
except ImportError:
    print("  没装 onnxruntime，跳过")
    sys.exit(0)

from bso_gi.vision.device import describe, pick_providers, reset_cache

check("onnxruntime 可导入", True, ort.__version__)

listed = ort.get_available_providers()
print(f"  列出: {listed}")

reset_cache()
prov = pick_providers()
check("返回非空列表", bool(prov), str(prov))
check("末尾一定有 CPU 兜底", prov[-1] == "CPUExecutionProvider", str(prov))
check("返回值都是真实 provider", all(p in listed or p == "CPUExecutionProvider" for p in prov),
      str(prov))

# 强制 CPU
reset_cache()
check("prefer_gpu=False 只给 CPU",
      pick_providers(prefer_gpu=False) == ["CPUExecutionProvider"])

# 强制 GPU：允许列出来，但要带 CPU 兜底
reset_cache()
forced = pick_providers(prefer_gpu=True)
check("prefer_gpu=True 带 CPU 兜底",
      forced[-1] == "CPUExecutionProvider" and len(forced) == 2, str(forced))

# describe 不抛异常
check("describe 可用", "实际使用" in describe(), describe())

# 缓存生效：连续调用结果一致
reset_cache()
a = pick_providers()
b = pick_providers()
check("缓存后结果一致", a == b)

# 真跑一次推理确认当前设备能出结果
try:
    import numpy as np

    from bso_gi.vision.ocr import find_ppocr_model

    model_dir = find_ppocr_model()
    if model_dir:
        rec = os.path.join(model_dir, "rec", "rec.onnx")
        if os.path.exists(rec):
            sess = ort.InferenceSession(rec, providers=pick_providers())
            out = sess.run(None, {"x": np.random.rand(1, 3, 48, 320).astype(np.float32)})
            check("当前设备能推理", out is not None,
                  f"实际 provider={sess.get_providers()[0]}")
            check("输出形状正常", len(np.asarray(out[0]).shape) == 3, str(np.asarray(out[0]).shape))
        else:
            print("  没有 rec 模型，跳过推理验证")
    else:
        print("  没有 OCR 模型，跳过推理验证")
except Exception as e:  # noqa: BLE001
    check("当前设备能推理", False, str(e)[:80])

print("-" * 56)
print("全部通过" if fails == 0 else f"{fails} 个失败")
sys.exit(0 if fails == 0 else 1)
