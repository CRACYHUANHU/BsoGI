"""管理员权限检查与自提权（自动提权到管理员）。

为什么需要：
    游戏（AzurPromilia.exe）是由管理员权限的启动器（launcher.exe，manifest
    highestAvailable）拉起的，所以它自己也是管理员权限。
    如果本工具是普通权限，Windows 的 UIPI 会**静默丢弃**我们发给游戏的一切输入
    （SendInput / PostMessage 都返回 ACCESS_DENIED），表现就是"点了没反应"。

    开源小助手（燕云、三月七）的解决办法就是 **整个程序用管理员跑**
    —— 它们的 manifest 写着 requireAdministrator。

用法（在入口处调用）::

    from bso_gi.elevation import ensure_admin
    ensure_admin()          # 不是管理员就问要不要提权重开

命令行::

    python -m bso_gi admin       # 只检查
"""
from __future__ import annotations

import os
import sys


def is_admin() -> bool:
    """当前进程是否管理员。"""
    try:
        import ctypes

        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:  # noqa: BLE001
        return False


def process_elevated(pid: int) -> bool | None:
    """查询某个进程是否管理员。查不到返回 None（对方权限更高时会被拒）。"""
    try:
        import ctypes

        h = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)  # QUERY_LIMITED
        if not h:
            return None
        try:
            tok = ctypes.c_void_p()
            if not ctypes.windll.advapi32.OpenProcessToken(
                    h, 0x0008, ctypes.byref(tok)):
                return None
            try:
                elev = ctypes.c_uint(0)
                n = ctypes.c_ulong()
                ctypes.windll.advapi32.GetTokenInformation(
                    tok, 20, ctypes.byref(elev), 4, ctypes.byref(n))
                return bool(elev.value)
            finally:
                ctypes.windll.kernel32.CloseHandle(tok)
        finally:
            ctypes.windll.kernel32.CloseHandle(h)
    except Exception:  # noqa: BLE001
        return None


def target_elevated(hwnd: int) -> bool | None:
    """目标窗口所属进程是否管理员。"""
    try:
        from .win32 import api

        pid = api.get_window_process_id(hwnd)
        return process_elevated(pid)
    except Exception:  # noqa: BLE001
        return None


def can_send_input_to(hwnd: int) -> tuple[bool, str]:
    """能不能给这个窗口发输入（权限对等检查）。

    返回 (能不能, 原因)。这比"点了才发现没反应"好得多——UIPI 拦截是**静默**的。
    """
    tgt = target_elevated(hwnd)
    me = is_admin()
    if tgt is None:
        return True, "查不到目标权限，按能发处理"
    if tgt and not me:
        return False, ("目标窗口是管理员权限，本进程不是 —— "
                       "Windows UIPI 会静默拦截所有输入（点了没反应）。"
                       "请以管理员身份运行本工具")
    return True, "权限对等" if me == tgt else "目标权限较低，可以发"


def relaunch_as_admin(wait: bool = False) -> bool:
    """用管理员权限重新启动自己（会弹 UAC）。

    Args:
        wait: True 时等待提权后的进程结束（适合命令行一次性任务）
    Returns:
        True = 已经拉起（或已在管理员）
    """
    if is_admin():
        return True
    try:
        import ctypes

        # ShellExecuteW 的 "runas" 动词会触发 UAC
        r = ctypes.windll.shell32.ShellExecuteW(
            None, "runas", sys.executable,
            " ".join(f'"{a}"' for a in sys.argv[1:]) if len(sys.argv) > 1 else "",
            os.getcwd(), 1)
        # 返回值 > 32 表示成功
        return int(r) > 32
    except Exception:  # noqa: BLE001
        return False


def ensure_admin(auto: bool = False) -> int:
    """入口检查：不是管理员就提示（或自动提权重开）。

    Returns:
        0 = 已是管理员（继续跑）
        1 = 已拉起提权进程（当前进程应退出）
        2 = 用户拒绝 / 失败
    """
    if is_admin():
        return 0

    if auto:
        if relaunch_as_admin():
            return 1
        return 2

    print("=" * 62)
    print(" 需要管理员权限")
    print("=" * 62)
    print(" 游戏是以管理员权限运行的（启动器 highestAvailable），")
    print(" Windows 的 UIPI 会静默拦截普通进程发给它的所有输入 ——")
    print(" 所以本工具也必须是管理员，否则「点了没反应」。")
    print()
    print(" 两条路：")
    print("   1) 右键 start.bat -> 以管理员身份运行")
    print("   2) 现在提权（会弹 UAC）")
    print("=" * 62)

    try:
        ans = input(" 现在提权? (Y/n): ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        return 2
    if ans in ("", "y", "yes", "是"):
        if relaunch_as_admin():
            print(" 已请求提权，请看 UAC 弹窗……")
            return 1
        print(" 提权失败")
        return 2
    return 2
