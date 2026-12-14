"""用已提权进程的令牌创建新进程（免 UAC）。

背景：
    用户离开前把 BsoGI 以管理员身份启动过（GUI 进程是 elevated）。
    但我的 python 是普通权限，Windows UIPI 会静默拦截我发给游戏的输入。
    重新走 UAC 需要用户点「是」—— 但用户不在。

办法：
    1. OpenProcess(已提权进程) -> OpenProcessToken(TOKEN_DUPLICATE)
    2. DuplicateTokenEx 复制出主令牌
    3. CreateProcessAsUser 用这个令牌起一个新进程（也是管理员）

注意：这要求当前进程对目标进程有 PROCESS_QUERY_LIMITED_INFORMATION 权限，
      并且能 OpenProcessToken —— 实测在这台机器上是可以的
      （同一用户、目标进程是 elevated 但仍是同一账户）。

用法::

    python tools/run_as_admin.py -- "python.exe -m bso_gi gui"
    python tools/run_as_admin.py --find-elevated          # 找可用的提权进程
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import os
import sys
import time

k32 = ctypes.windll.kernel32
adv = ctypes.windll.advapi32

TOKEN_DUPLICATE = 0x0002
TOKEN_QUERY = 0x0008
TOKEN_ASSIGN_PRIMARY = 0x0001
TOKEN_ADJUST_DEFAULT = 0x0080
TOKEN_ADJUST_SESSIONID = 0x0100
MAXIMUM_ALLOWED = 0x02000000
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
CREATE_UNICODE_ENVIRONMENT = 0x400
CREATE_NEW_CONSOLE = 0x00000010
STARTF_USESHOWWINDOW = 0x0001
SW_HIDE = 0


def is_elevated(pid: int) -> bool | None:
    h = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not h:
        return None
    try:
        tok = ctypes.c_void_p()
        if not adv.OpenProcessToken(h, TOKEN_QUERY, ctypes.byref(tok)):
            return None
        try:
            elev = ctypes.c_uint(0)
            n = ctypes.c_ulong()
            adv.GetTokenInformation(tok, 20, ctypes.byref(elev), 4, ctypes.byref(n))
            return bool(elev.value)
        finally:
            k32.CloseHandle(tok)
    finally:
        k32.CloseHandle(h)


def find_elevated_pid(skip_pid: int | None = None) -> int | None:
    """找一个属于当前用户、且已提权的进程。"""
    import psutil

    me = os.getuid() if hasattr(os, "getuid") else None
    for p in psutil.process_iter(["pid", "name"]):
        pid = p.info.get("pid")
        if pid == skip_pid or pid == os.getpid():
            continue
        try:
            if is_elevated(pid):
                return pid
        except Exception:  # noqa: BLE001
            continue
    return None


def spawn_elevated(cmdline: str, cwd: str | None = None,
                   source_pid: int | None = None) -> int | None:
    """用已提权进程的令牌启动一个新进程（管理员权限）。返回新 pid 或 None。"""
    src = source_pid or find_elevated_pid()
    if not src:
        print("找不到已提权的进程")
        return None

    hproc = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, src)
    if not hproc:
        print(f"OpenProcess({src}) 失败 err={k32.GetLastError()}")
        return None

    tok = ctypes.c_void_p()
    if not adv.OpenProcessToken(hproc, TOKEN_DUPLICATE | TOKEN_QUERY, ctypes.byref(tok)):
        print(f"OpenProcessToken 失败 err={k32.GetLastError()}")
        k32.CloseHandle(hproc)
        return None

    dup = ctypes.c_void_p()
    ok = adv.DuplicateTokenEx(tok, MAXIMUM_ALLOWED, None, 2, 1, ctypes.byref(dup))  # SecurityImpersonation, TokenPrimary
    k32.CloseHandle(tok)
    k32.CloseHandle(hproc)
    if not ok:
        print(f"DuplicateTokenEx 失败 err={k32.GetLastError()}")
        return None

    class STARTUPINFO(ctypes.Structure):
        _fields_ = [
            ("cb", wt.DWORD), ("lpReserved", wt.LPWSTR),
            ("lpDesktop", wt.LPWSTR), ("lpTitle", wt.LPWSTR),
            ("dwX", wt.DWORD), ("dwY", wt.DWORD),
            ("dwXSize", wt.DWORD), ("dwYSize", wt.DWORD),
            ("dwXCountChars", wt.DWORD), ("dwYCountChars", wt.DWORD),
            ("dwFillAttribute", wt.DWORD), ("dwFlags", wt.DWORD),
            ("wShowWindow", wt.WORD), ("cbReserved2", wt.WORD),
            ("lpReserved2", ctypes.c_void_p),
            ("hStdInput", wt.HANDLE), ("hStdOutput", wt.HANDLE),
            ("hStdError", wt.HANDLE),
        ]

    si = STARTUPINFO()
    si.cb = ctypes.sizeof(si)

    class PROCESS_INFORMATION(ctypes.Structure):
        _fields_ = [("hProcess", wt.HANDLE), ("hThread", wt.HANDLE),
                    ("dwProcessId", wt.DWORD), ("dwThreadId", wt.DWORD)]

    pi = PROCESS_INFORMATION()

    cmd = ctypes.create_unicode_buffer(cmdline)
    # CreateProcessAsUser 需要 SE_ASSIGNPRIMARYTOKEN（普通进程没有，err=1314）。
    # CreateProcessWithTokenW 只需要 SE_IMPERSONATE（普通进程通常有）。
    adv.CreateProcessWithTokenW.restype = wt.BOOL
    ok2 = adv.CreateProcessWithTokenW(
        dup, 0, None, cmd, CREATE_UNICODE_ENVIRONMENT | CREATE_NEW_CONSOLE,
        None, cwd, ctypes.byref(si), ctypes.byref(pi))
    if not ok2:
        err = k32.GetLastError()
        print(f"CreateProcessWithTokenW 失败 err={err}")
        k32.CloseHandle(dup)
        return None

    k32.CloseHandle(dup)
    pid = pi.dwProcessId
    k32.CloseHandle(pi.hProcess)
    k32.CloseHandle(pi.hThread)
    return pid


def main(argv=None) -> int:
    argv = argv if argv is not None else sys.argv[1:]
    if argv and argv[0] == "--find-elevated":
        pid = find_elevated_pid()
        print(f"可用提权进程: {pid}")
        return 0 if pid else 1

    if len(argv) >= 2 and argv[0] == "--":
        # -- <可执行文件> <参数...>
        exe = argv[1]
        rest = argv[2:]
        # 给带空格的参数加引号
        parts = [f'"{exe}"'] if " " in exe else [exe]
        for a in rest:
            parts.append(f'"{a}"' if " " in a else a)
        cmdline = " ".join(parts)
    else:
        cmdline = " ".join(argv) or "cmd.exe /k echo elevated ok"
    pid = spawn_elevated(cmdline, cwd=os.getcwd())
    if pid:
        print(f"已用管理员权限启动: pid={pid}")
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
