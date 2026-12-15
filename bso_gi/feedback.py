"""全局操作反馈钩子：任务点击时通知 UI 在屏幕上做点击动效。

任务线程（TaskContext.click / click_match）只调 ``click_feedback(x, y)``，
真正的绘制由 GUI 注册的回调（tools/gui_clickfx.py 的 ClickFX.flash）完成；
没注册或 GUI 不在时静默忽略。
"""
from __future__ import annotations

_cb = None


def set_click_feedback(cb) -> None:
    """注册点击动效回调（GUI 创建 ClickFX 后调用；传 None 取消）。"""
    global _cb
    _cb = cb


def get_click_feedback():
    return _cb


def click_feedback(x: int, y: int) -> None:
    """在游戏窗口客户区坐标 (x, y) 处闪一下点击动效（线程安全，异常吞掉）。"""
    cb = _cb
    if cb is None:
        return
    try:
        cb(int(x), int(y))
    except Exception:  # noqa: BLE001
        pass
