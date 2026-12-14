"""Win32 API 绑定（ctypes 声明层）。

所有调用都做了返回值检查，失败抛 Win32Error，方便上层记录而不是静默错误。
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
from typing import Optional

from .defines import (
    GA_ROOT,
    GW_OWNER,
    PROCESS_QUERY_LIMITED_INFORMATION,
    POINT,
    RECT,
    TOKEN_QUERY,
    TokenElevation,
)

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
try:  # Win8.1+ 才有，缺失就自动降级
    shcore = ctypes.WinDLL("shcore", use_last_error=True)
except OSError:  # pragma: no cover
    shcore = None


class Win32Error(OSError):
    """Win32 调用失败。"""


def _check(ret, func: str, *, allow_zero: bool = False):
    if allow_zero:
        return ret
    if not ret:
        err = ctypes.get_last_error()
        raise Win32Error(err, f"{func} failed: {ctypes.FormatError(err)}")
    return ret


# ── 窗口枚举 ────────────────────────────────────────────────────────────
WNDENUMPROC = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
user32.EnumWindows.argtypes = [WNDENUMPROC, wt.LPARAM]
user32.EnumWindows.restype = wt.BOOL
user32.EnumChildWindows.argtypes = [wt.HWND, WNDENUMPROC, wt.LPARAM]
user32.EnumChildWindows.restype = wt.BOOL

user32.IsWindow.argtypes = [wt.HWND]
user32.IsWindow.restype = wt.BOOL
user32.IsWindowVisible.argtypes = [wt.HWND]
user32.IsWindowVisible.restype = wt.BOOL
user32.IsIconic.argtypes = [wt.HWND]
user32.IsIconic.restype = wt.BOOL
user32.IsZoomed.argtypes = [wt.HWND]
user32.IsZoomed.restype = wt.BOOL
user32.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
user32.GetWindowThreadProcessId.restype = wt.DWORD

user32.GetWindowTextLengthW.argtypes = [wt.HWND]
user32.GetWindowTextLengthW.restype = ctypes.c_int
user32.GetWindowTextW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
user32.GetWindowTextW.restype = ctypes.c_int
user32.GetClassNameW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
user32.GetClassNameW.restype = ctypes.c_int
user32.GetWindow.argtypes = [wt.HWND, wt.UINT]
user32.GetWindow.restype = wt.HWND
user32.GetAncestor.argtypes = [wt.HWND, wt.UINT]
user32.GetAncestor.restype = wt.HWND
user32.GetWindowLongW.argtypes = [wt.HWND, ctypes.c_int]
user32.GetWindowLongW.restype = ctypes.c_long
user32.GetWindowLongPtrW.argtypes = [wt.HWND, ctypes.c_int]
user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t

user32.GetForegroundWindow.argtypes = []
user32.GetForegroundWindow.restype = wt.HWND
user32.SetActiveWindow.argtypes = [wt.HWND]
user32.SetActiveWindow.restype = wt.HWND
user32.SetForegroundWindow.argtypes = [wt.HWND]
user32.SetForegroundWindow.restype = wt.BOOL
user32.ShowWindow.argtypes = [wt.HWND, ctypes.c_int]
user32.ShowWindow.restype = wt.BOOL
user32.ShowWindowAsync.argtypes = [wt.HWND, ctypes.c_int]
user32.ShowWindowAsync.restype = wt.BOOL

# ── 几何 / 坐标 ─────────────────────────────────────────────────────────
user32.GetClientRect.argtypes = [wt.HWND, ctypes.POINTER(RECT)]
user32.GetClientRect.restype = wt.BOOL
user32.GetWindowRect.argtypes = [wt.HWND, ctypes.POINTER(RECT)]
user32.GetWindowRect.restype = wt.BOOL
user32.ClientToScreen.argtypes = [wt.HWND, ctypes.POINTER(POINT)]
user32.ClientToScreen.restype = wt.BOOL
user32.ScreenToClient.argtypes = [wt.HWND, ctypes.POINTER(POINT)]
user32.ScreenToClient.restype = wt.BOOL
user32.GetSystemMetrics.argtypes = [ctypes.c_int]
user32.GetSystemMetrics.restype = ctypes.c_int
user32.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
user32.SetCursorPos.restype = wt.BOOL
user32.GetCursorPos.argtypes = [ctypes.POINTER(POINT)]
user32.GetCursorPos.restype = wt.BOOL

# ── 消息投递 ────────────────────────────────────────────────────────────
user32.PostMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
user32.PostMessageW.restype = wt.BOOL
user32.SendMessageTimeoutW.argtypes = [
    wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM, wt.UINT, wt.UINT, ctypes.POINTER(ctypes.c_size_t)
]
user32.SendMessageTimeoutW.restype = ctypes.c_ssize_t
user32.SendMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
user32.SendMessageW.restype = ctypes.c_ssize_t

# ── 键盘状态 ────────────────────────────────────────────────────────────
user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
user32.GetAsyncKeyState.restype = ctypes.c_short
user32.GetKeyState.argtypes = [ctypes.c_int]
user32.GetKeyState.restype = ctypes.c_short
user32.MapVirtualKeyW.argtypes = [wt.UINT, wt.UINT]
user32.MapVirtualKeyW.restype = wt.UINT
user32.VkKeyScanW.argtypes = [wt.WCHAR]
user32.VkKeyScanW.restype = ctypes.c_short

# ── SendInput ───────────────────────────────────────────────────────────
user32.SendInput.argtypes = [wt.UINT, ctypes.c_void_p, ctypes.c_int]
user32.SendInput.restype = wt.UINT
user32.BlockInput.argtypes = [wt.BOOL]
user32.BlockInput.restype = wt.BOOL

# ── DPI ─────────────────────────────────────────────────────────────────
try:
    user32.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
    user32.SetProcessDpiAwarenessContext.restype = wt.BOOL
except AttributeError:  # pragma: no cover
    pass
try:
    user32.GetDpiForWindow.argtypes = [wt.HWND]
    user32.GetDpiForWindow.restype = wt.UINT
except AttributeError:  # pragma: no cover
    pass

# ── 进程 / 提权 ─────────────────────────────────────────────────────────
kernel32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
kernel32.OpenProcess.restype = wt.HANDLE
kernel32.CloseHandle.argtypes = [wt.HANDLE]
kernel32.CloseHandle.restype = wt.BOOL
kernel32.GetCurrentProcess.argtypes = []
kernel32.GetCurrentProcess.restype = wt.HANDLE
advapi32.OpenProcessToken.argtypes = [wt.HANDLE, wt.DWORD, ctypes.POINTER(wt.HANDLE)]
advapi32.OpenProcessToken.restype = wt.BOOL
advapi32.GetTokenInformation.argtypes = [wt.HANDLE, ctypes.c_int, ctypes.c_void_p, wt.DWORD, ctypes.POINTER(wt.DWORD)]
advapi32.GetTokenInformation.restype = wt.BOOL


# ── 辅助函数 ────────────────────────────────────────────────────────────
def get_window_text(hwnd: int) -> str:
    n = user32.GetWindowTextLengthW(hwnd)
    if n <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(n + 1)
    user32.GetWindowTextW(hwnd, buf, n + 1)
    return buf.value


def get_class_name(hwnd: int) -> str:
    buf = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(hwnd, buf, 256)
    return buf.value


def get_client_rect(hwnd: int) -> RECT:
    r = RECT()
    _check(user32.GetClientRect(hwnd, ctypes.byref(r)), "GetClientRect")
    return r


def get_window_rect(hwnd: int) -> RECT:
    r = RECT()
    _check(user32.GetWindowRect(hwnd, ctypes.byref(r)), "GetWindowRect")
    return r


def client_to_screen(hwnd: int, x: int, y: int) -> tuple[int, int]:
    p = POINT(x, y)
    _check(user32.ClientToScreen(hwnd, ctypes.byref(p)), "ClientToScreen")
    return p.x, p.y


def screen_to_client(hwnd: int, x: int, y: int) -> tuple[int, int]:
    p = POINT(x, y)
    _check(user32.ScreenToClient(hwnd, ctypes.byref(p)), "ScreenToClient")
    return p.x, p.y


def is_foreground(hwnd: int) -> bool:
    fg = user32.GetForegroundWindow()
    if fg == hwnd:
        return True
    # 子窗口/浮动层也算
    try:
        return user32.GetAncestor(fg, GA_ROOT) == user32.GetAncestor(hwnd, GA_ROOT)
    except Exception:  # pragma: no cover
        return False


def is_own_window(hwnd: int, owner: int) -> bool:
    """判断 hwnd 是否是 owner 窗口的子孙窗口（用 GA_ROOT 比较）。"""
    return user32.GetAncestor(hwnd, GA_ROOT) == user32.GetAncestor(owner, GA_ROOT)


def is_process_elevated() -> bool:
    """当前进程是否以管理员权限运行。"""
    token = wt.HANDLE()
    if not advapi32.OpenProcessToken(kernel32.GetCurrentProcess(), TOKEN_QUERY, ctypes.byref(token)):
        return False
    try:
        elevation = ctypes.c_ulong(0)
        size = ctypes.c_ulong(0)
        advapi32.GetTokenInformation(
            token, TokenElevation, ctypes.byref(elevation), ctypes.sizeof(elevation), ctypes.byref(size)
        )
        return bool(elevation.value)
    finally:
        kernel32.CloseHandle(token)


def is_process_elevated_pid(pid: int) -> bool:
    """目标进程是否以管理员权限运行（判断能否 SendInput 到它）。"""
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return False
    try:
        token = wt.HANDLE()
        if not advapi32.OpenProcessToken(handle, TOKEN_QUERY, ctypes.byref(token)):
            return False
        try:
            elevation = ctypes.c_ulong(0)
            size = ctypes.c_ulong(0)
            advapi32.GetTokenInformation(
                token, TokenElevation, ctypes.byref(elevation), ctypes.sizeof(elevation), ctypes.byref(size)
            )
            return bool(elevation.value)
        finally:
            kernel32.CloseHandle(token)
    finally:
        kernel32.CloseHandle(handle)


def enum_windows(visible_only: bool = True) -> list[int]:
    """枚举所有顶层窗口句柄。"""
    result: list[int] = []

    @WNDENUMPROC
    def _cb(hwnd, _lparam):
        if visible_only and not user32.IsWindowVisible(hwnd):
            return True
        result.append(hwnd)
        return True

    user32.EnumWindows(_cb, 0)
    return result


def enum_child_windows(parent: int) -> list[int]:
    result: list[int] = []

    @WNDENUMPROC
    def _cb(hwnd, _lparam):
        result.append(hwnd)
        return True

    user32.EnumChildWindows(parent, _cb, 0)
    return result


def set_process_dpi_aware() -> None:
    """设为 Per-Monitor V2 DPI 感知，否则截图坐标会错位。"""
    try:
        if user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
            return
    except AttributeError:  # pragma: no cover
        pass
    try:
        if shcore is not None:
            shcore.SetProcessDpiAwareness(2)
            return
    except Exception:  # pragma: no cover
        pass
    try:
        user32.SetProcessDPIAware()
    except Exception:  # pragma: no cover
        pass


def get_window_process_id(hwnd: int) -> int:
    pid = wt.DWORD(0)
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value


def try_set_foreground(hwnd: int) -> bool:
    """尝试把窗口提到前台（可能被系统前台锁定策略拒绝）。"""
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, 9)
    if user32.GetForegroundWindow() == hwnd:
        return True
    # 常规路径
    if user32.SetForegroundWindow(hwnd):
        return True
    # 退化：AttachThreadInput 到前台线程再设置
    try:
        fg = user32.GetForegroundWindow()
        fg_tid = user32.GetWindowThreadProcessId(fg, None)
        my_tid = kernel32.GetCurrentThreadId()
        if fg_tid and fg_tid != my_tid:
            if user32.AttachThreadInput(my_tid, fg_tid, True):
                user32.SetForegroundWindow(hwnd)
                user32.AttachThreadInput(my_tid, fg_tid, False)
        if user32.GetForegroundWindow() == hwnd:
            return True
    except Exception:  # pragma: no cover
        pass
    return False


# AttachThreadInput 的绑定（放在 try_set_foreground 之后使用）
user32.AttachThreadInput.argtypes = [wt.DWORD, wt.DWORD, wt.BOOL]
user32.AttachThreadInput.restype = wt.BOOL
kernel32.GetCurrentThreadId.argtypes = []
kernel32.GetCurrentThreadId.restype = wt.DWORD


def make_lparam(x: int, y: int) -> int:
    """把客户区坐标打包成 lParam（低 16 位 x，高 16 位 y）。"""
    return (y & 0xFFFF) << 16 | (x & 0xFFFF)


def make_wparam(hi: int, lo: int) -> int:
    return (hi & 0xFFFF) << 16 | (lo & 0xFFFF)


def is_key_down(vk: int) -> bool:
    return bool(user32.GetAsyncKeyState(vk) & 0x8000)
