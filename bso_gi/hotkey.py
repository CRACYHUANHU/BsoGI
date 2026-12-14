"""全局热键：注册系统级快捷键，不用切窗口就能启停。

实现用 `RegisterHotKey` + 消息循环（不装任何库）。

用法::

    hk = HotkeyManager()
    hk.register("ctrl+alt+f9", on_start)
    hk.register("ctrl+alt+f10", on_stop)
    hk.start()          # 后台线程跑消息循环
    ...
    hk.stop()

注意：热键注册是**进程级独占**的。如果注册失败（返回 0），
多半是别的程序占用了这个组合，换一个即可。
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import logging
import threading
from typing import Callable

log = logging.getLogger(__name__)

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000

WM_HOTKEY = 0x0312
WM_QUIT = 0x0012

user32.RegisterHotKey.argtypes = [wt.HWND, ctypes.c_int, wt.UINT, wt.UINT]
user32.RegisterHotKey.restype = wt.BOOL
user32.UnregisterHotKey.argtypes = [wt.HWND, ctypes.c_int]
user32.UnregisterHotKey.restype = wt.BOOL
user32.GetMessageW.argtypes = [ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT]
user32.GetMessageW.restype = ctypes.c_int
user32.TranslateMessage.argtypes = [ctypes.POINTER(wt.MSG)]
user32.TranslateMessage.restype = wt.BOOL
user32.DispatchMessageW.argtypes = [ctypes.POINTER(wt.MSG)]
user32.DispatchMessageW.restype = ctypes.c_long
user32.PostThreadMessageW.argtypes = [wt.DWORD, wt.UINT, wt.WPARAM, wt.LPARAM]
user32.PostThreadMessageW.restype = wt.BOOL

_MODS = {"alt": MOD_ALT, "ctrl": MOD_CONTROL, "control": MOD_CONTROL,
         "shift": MOD_SHIFT, "win": MOD_WIN}

_KEYS = {
    **{f"f{i}": 0x70 + i - 1 for i in range(1, 25)},
    **{c: ord(c.upper()) for c in "abcdefghijklmnopqrstuvwxyz"},
    **{str(d): 0x30 + d for d in range(10)},
    "space": 0x20, "enter": 0x0D, "esc": 0x1B, "escape": 0x1B,
    "tab": 0x09, "backspace": 0x08, "insert": 0x2D, "delete": 0x2E,
    "home": 0x24, "end": 0x23, "pageup": 0x21, "pagedown": 0x22,
    "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28,
    "num0": 0x60, "num1": 0x61, "num2": 0x62, "num3": 0x63, "num4": 0x64,
    "num5": 0x65, "num6": 0x66, "num7": 0x67, "num8": 0x68, "num9": 0x69,
    "pause": 0x13, "scrolllock": 0x91,
}


def parse_hotkey(spec: str) -> tuple[int, int]:
    """'ctrl+alt+f9' -> (mods, vk)。认不出来抛 ValueError。"""
    parts = [p.strip().lower() for p in spec.replace(" ", "").split("+") if p.strip()]
    if not parts:
        raise ValueError(f"空的热键表达式: {spec!r}")
    mods = 0
    vk = None
    for p in parts:
        if p in _MODS:
            mods |= _MODS[p]
        elif p in _KEYS:
            vk = _KEYS[p]
        else:
            raise ValueError(f"认不出的键 {p!r}（表达式 {spec!r}）")
    if vk is None:
        raise ValueError(f"热键里没有主键: {spec!r}")
    return mods, vk


class HotkeyManager:
    def __init__(self, on_error: Callable[[str], None] | None = None):
        self._reg: dict[int, tuple[str, Callable[[], None]]] = {}
        self._next_id = 1
        self._thread: threading.Thread | None = None
        self._thread_id: int | None = None
        self._ready = threading.Event()
        self._running = False
        self.on_error = on_error or (lambda msg: log.warning("%s", msg))

    # ── 注册 ────────────────────────────────────────────────────────────
    def register(self, spec: str, callback: Callable[[], None]) -> bool:
        try:
            mods, vk = parse_hotkey(spec)
        except ValueError as e:
            self.on_error(str(e))
            return False
        hid = self._next_id
        self._next_id += 1
        if not user32.RegisterHotKey(None, hid, mods | MOD_NOREPEAT, vk):
            err = ctypes.get_last_error()
            self.on_error(f"注册热键 {spec} 失败（错误码 {err}，可能被别的程序占用）")
            return False
        self._reg[hid] = (spec, callback)
        log.info("已注册热键: %s (id=%d)", spec, hid)
        return True

    def unregister_all(self) -> None:
        for hid in list(self._reg):
            user32.UnregisterHotKey(None, hid)
        self._reg.clear()

    # ── 消息循环 ────────────────────────────────────────────────────────
    def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._thread = threading.Thread(target=self._loop, daemon=True, name="hotkey-loop")
        self._thread.start()
        self._ready.wait(timeout=2.0)

    def _loop(self) -> None:
        self._thread_id = kernel32.GetCurrentThreadId()
        self._ready.set()
        msg = wt.MSG()
        while self._running:
            ret = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
            if ret in (0, -1):
                break
            if msg.message == WM_HOTKEY:
                entry = self._reg.get(int(msg.wParam))
                if entry:
                    spec, cb = entry
                    log.debug("热键触发: %s", spec)
                    try:
                        cb()
                    except Exception:  # noqa: BLE001
                        log.exception("热键回调异常 (%s)", spec)
            else:
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))

    def stop(self) -> None:
        self._running = False
        if self._thread_id:
            user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)
        if self._thread:
            self._thread.join(timeout=2.0)
        self.unregister_all()
        self._thread = None
        self._thread_id = None

    # ── 查询 ────────────────────────────────────────────────────────────
    @property
    def registered(self) -> list[str]:
        return [spec for spec, _ in self._reg.values()]
