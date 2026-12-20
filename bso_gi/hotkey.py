"""全局热键：注册系统级快捷键，不用切窗口就能启停。

实现用 ``RegisterHotKey`` + 消息循环（ctypes，不装任何库）。
注意：``RegisterHotKey(None, ...)`` 把 ``WM_HOTKEY`` 投递到**调用线程**的消息队列，
所以真正的注册放在跑 ``GetMessageW`` 的那个后台线程里做；在 ``start()`` 之前
``register()`` 的条目会先记下，等线程起来后在线程内注册。冲突（被别的程序占用）
只通过 ``on_error`` / 日志报告，不抛异常、不影响其它热键。

用法::

    hk = HotkeyManager()
    hk.register("f9", on_toggle)          # 默认 F9 = 开始/停止一条龙
    hk.register("ctrl+alt+f10", on_stop)
    hk.start()                            # 后台线程注册 + 跑消息循环
    ...
    hk.stop()
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import logging
import threading
from typing import Any, Callable, Optional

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
WM_APP_REGISTER = 0x8001

try:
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
except Exception:  # pragma: no cover - 非 Windows 环境
    pass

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
    """'ctrl+alt+f9' / 'f9' -> (mods, vk)。认不出来抛 ValueError。"""
    parts = [p.strip().lower() for p in str(spec or "").replace(" ", "").split("+") if p.strip()]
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
    def __init__(self, on_error: Optional[Callable[[str], None]] = None, *,
                 api: Any = None):
        self._api = api or user32
        self._kernel = kernel32
        self._lock = threading.RLock()
        self._desired: dict[int, tuple[int, int, str, Callable[[], None]]] = {}
        self._os_registered: set[int] = set()
        self._next_id = 1
        self._thread: Optional[threading.Thread] = None
        self._thread_id: Optional[int] = None
        self._ready = threading.Event()
        self._running = False
        self.conflicts: list[str] = []
        self.on_error = on_error or (lambda msg: log.warning("%s", msg))

    # ── 注册 ────────────────────────────────────────────────────────────
    def register(self, spec: str, callback: Callable[[], None]) -> bool:
        try:
            mods, vk = parse_hotkey(spec)
        except ValueError as e:
            self.on_error(str(e))
            return False
        with self._lock:
            for hid, (m, v, sp, _cb) in list(self._desired.items()):
                if m == mods and v == vk:
                    self._desired[hid] = (mods, vk, str(spec), callback)
                    return True
            hid = self._next_id
            self._next_id += 1
            self._desired[hid] = (mods, vk, str(spec), callback)
            running = self._running and self._thread_id is not None
        if running:
            try:
                self._api.PostThreadMessageW(int(self._thread_id), WM_APP_REGISTER, hid, 0)
            except Exception as e:  # noqa: BLE001
                self.on_error(f"热键 {spec} 投递注册消息失败：{e}")
                return False
        return True

    def _register_pending(self) -> None:
        """在消息循环线程里注册所有尚未注册的条目（失败只记日志不抛）。"""
        with self._lock:
            pending = [(hid, v) for hid, v in self._desired.items() if hid not in self._os_registered]
        for hid, (mods, vk, spec, _cb) in pending:
            try:
                ok = bool(self._api.RegisterHotKey(None, hid, mods | MOD_NOREPEAT, vk))
                err = ctypes.get_last_error() if not ok else 0
            except Exception as e:  # noqa: BLE001
                ok, err = False, repr(e)
            if ok:
                with self._lock:
                    self._os_registered.add(hid)
                log.info("已注册热键: %s (id=%d)", spec, hid)
            else:
                with self._lock:
                    self._desired.pop(hid, None)
                    self._os_registered.discard(hid)
                    if spec not in self.conflicts:
                        self.conflicts.append(spec)
                try:
                    self.on_error(f"注册热键 {spec} 失败（错误码 {err}，可能被别的程序占用）")
                except Exception:  # noqa: BLE001
                    pass

    def unregister_all(self) -> None:
        with self._lock:
            ids = list(self._os_registered)
            self._desired.clear()
            self._os_registered.clear()
        for hid in ids:
            try:
                self._api.UnregisterHotKey(None, hid)
            except Exception:  # noqa: BLE001
                pass

    # ── 消息循环 ────────────────────────────────────────────────────────
    def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._ready.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True, name="hotkey-loop")
        self._thread.start()
        self._ready.wait(timeout=2.0)

    def _loop(self) -> None:
        try:
            self._thread_id = int(self._kernel.GetCurrentThreadId())
        except Exception:  # noqa: BLE001
            self._thread_id = None
        self._register_pending()
        self._ready.set()
        msg = wt.MSG()
        while self._running:
            try:
                ret = int(self._api.GetMessageW(ctypes.byref(msg), None, 0, 0))
            except Exception:  # noqa: BLE001
                break
            if ret in (0, -1):
                break
            if msg.message == WM_HOTKEY:
                with self._lock:
                    entry = self._desired.get(int(msg.wParam))
                if entry:
                    spec, cb = entry[2], entry[3]
                    log.debug("热键触发: %s", spec)
                    try:
                        cb()
                    except Exception:  # noqa: BLE001
                        log.exception("热键回调异常 (%s)", spec)
            elif msg.message == WM_APP_REGISTER:
                self._register_pending()
            else:
                try:
                    self._api.TranslateMessage(ctypes.byref(msg))
                    self._api.DispatchMessageW(ctypes.byref(msg))
                except Exception:  # noqa: BLE001
                    pass
        # 线程退出前注销自己注册的热键
        with self._lock:
            ids = list(self._os_registered)
            self._os_registered.clear()
        for hid in ids:
            try:
                self._api.UnregisterHotKey(None, hid)
            except Exception:  # noqa: BLE001
                pass

    def stop(self) -> None:
        self._running = False
        tid = self._thread_id
        if tid:
            try:
                self._api.PostThreadMessageW(int(tid), WM_QUIT, 0, 0)
            except Exception:  # noqa: BLE001
                pass
        if self._thread is not None:
            self._thread.join(timeout=2.0)
        self.unregister_all()
        self._thread = None
        self._thread_id = None
        self._ready.clear()

    # ── 查询 ────────────────────────────────────────────────────────────
    @property
    def registered(self) -> list[str]:
        with self._lock:
            return [sp for _m, _v, sp, _cb in self._desired.values()]

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "running": bool(self._running),
                "registered": [sp for _m, _v, sp, _cb in self._desired.values()],
                "conflicts": list(self.conflicts),
            }
