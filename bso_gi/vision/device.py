"""推理设备选择：只在真的能用时才用 GPU，否则老实走 CPU。

背景：`onnxruntime-gpu` 和 `onnxruntime` **包名相同**，装了 GPU 版会覆盖
CPU 版。GPU 版在没有 cuDNN 9 / CUDA 12 的机器上会：

1. `get_available_providers()` 里**照样列出** `CUDAExecutionProvider`（骗人）
2. 创建 session 时才发现加载不了，往 stderr 刷一整屏红字
3. 自动退回 CPU —— 能跑，但日志被污染、包体积从 40MB 涨到 390MB

所以这里做一次**真实探测**：真建一个 session 看最终 provider 是什么，
而不是信 `get_available_providers()`。

本机实测（RTX 4060，无 cuDNN）：
    get_available_providers -> 含 CUDAExecutionProvider
    实际创建 session      -> 只剩 CPUExecutionProvider
    stderr                  -> "cudnn64_9.dll is missing" ×N

结论：**这台机器该用 CPU 版**。OCR 的实际瓶颈不在算力——
区域识别 4ms、rec 单条 10ms，换 GPU 省不了什么，反而会和游戏抢 8GB 显存。

用法::

    from bso_gi.vision.device import pick_providers, describe
    providers = pick_providers()   # ['CPUExecutionProvider'] 或 [CUDA, CPU]
"""
from __future__ import annotations

import logging
import os
from typing import Optional

log = logging.getLogger(__name__)

# 缓存探测结果，避免每次都建 session
_PROBE_CACHE: Optional[tuple[str, list[str]]] = None


def _try_cuda() -> tuple[bool, str]:
    """真建一个最小 session，看 CUDA provider 到底能不能用。"""
    try:
        import numpy as np
        import onnxruntime as ort
    except ImportError:
        return False, "没有 onnxruntime"

    if "CUDAExecutionProvider" not in ort.get_available_providers():
        return False, "ort 未编译 CUDA 支持"

    # 找一个最小可用的模型来探测；没有模型就直接看 DLL 能否加载
    model = _find_probe_model()
    if model is None:
        # 没模型可试，只能看 DLL 是否存在
        import onnxruntime as _o

        pkg_dir = os.path.dirname(_o.__file__)
        dll = os.path.join(pkg_dir, "capi", "onnxruntime_providers_cuda.dll")
        return os.path.exists(dll), "有 CUDA provider DLL" if os.path.exists(dll) else "缺 CUDA provider DLL"

    try:
        sess = ort.InferenceSession(model, providers=["CUDAExecutionProvider", "CPUExecutionProvider"])
        got = sess.get_providers()
        if "CUDAExecutionProvider" in got:
            return True, f"CUDA 可用（{os.path.basename(model)}）"
        return False, f"创建 session 后退回 {got[0]}（通常是缺 cuDNN/CUDA 运行库）"
    except Exception as e:  # noqa: BLE001
        return False, f"创建 session 失败: {str(e)[:80]}"


def _find_probe_model() -> Optional[str]:
    """找一个用于探测的小 onnx 模型。"""
    try:
        from .ocr import find_ppocr_model
    except ImportError:  # pragma: no cover
        return None
    d = find_ppocr_model()
    if not d:
        return None
    p = os.path.join(d, "cls", "cls.onnx")
    if os.path.exists(p):
        return p
    p = os.path.join(d, "rec", "rec.onnx")
    return p if os.path.exists(p) else None


def pick_providers(prefer_gpu: Optional[bool] = None) -> list[str]:
    """返回该用的 provider 列表。

    Args:
        prefer_gpu: True 强制优先 CUDA；False 强制 CPU；None 自动探测
    """
    global _PROBE_CACHE
    if prefer_gpu is False:
        return ["CPUExecutionProvider"]

    if _PROBE_CACHE is None:
        ok, why = _try_cuda()
        _PROBE_CACHE = ("cuda" if ok else "cpu", [why] if not ok else [])
        if ok:
            log.info("推理设备: GPU（%s）", why)
        else:
            log.info("推理设备: CPU（%s）", why)
    kind, notes = _PROBE_CACHE

    if prefer_gpu is True:
        return ["CUDAExecutionProvider", "CPUExecutionProvider"]
    if kind == "cuda":
        return ["CUDAExecutionProvider", "CPUExecutionProvider"]
    return ["CPUExecutionProvider"]


def describe() -> str:
    """给体检/能力矩阵用的一行说明。"""
    import onnxruntime as ort

    listed = ort.get_available_providers()
    usable = pick_providers()
    return f"列出={listed}  实际使用={usable[0]}"


def reset_cache() -> None:
    global _PROBE_CACHE
    _PROBE_CACHE = None
