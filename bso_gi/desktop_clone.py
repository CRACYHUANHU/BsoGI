"""桌面分身：RDP 子会话（child session）+ 会话内 agent。

路线（与 BetterGI 同）：``WTSEnableChildSessions(TRUE)`` → RDP ActiveX（AxHost）壳
``bso_gi/desktop_clone_rdp/RdpCloneHost.exe`` 以 ConnectToChildSession 连本机子会话
（需要用户在弹框里输一次 Windows 密码；明文密码可 --user/--password 传入）→ 用任务计划程序
COM 的临时任务（InteractiveToken + RunEx TASK_RUN_USE_SESSION_ID）把
``bso_gi/desktop_clone_agent.py`` 送进子会话 → 宿主用文件 JSON IPC（logs/clone_ipc）指挥
agent 截图（GDI）/ 发 SendInput（会话内键鼠，不占宿主鼠标）。

用法::

    python -m bso_gi.desktop_clone status   # 子会话开关/id、RDP 壳 pid、agent 信息
    python -m bso_gi.desktop_clone start [--hold 600] [--user ..] [--password ..]  # 起一次 RDP 壳（不自动重连）
    python -m bso_gi.desktop_clone stop     # 让 agent 退出 + 关 RDP 壳（子会话随之断开）

代码：``child_session_status()`` / ``start_rdp_host()`` / ``run_task_in_session()`` /
``agent_call(cmd, **kw)``（ping/windows/shot/click/key/exit）/ ``stop_agent()``。

限制：子会话只在 RDP 壳进程存活期间连着（壳到 --hold 秒会自己关 → 断开；重开要重新输密码）；
宿主的 WGC/SendInput 不进子会话，截图/输入都在子会话内由 agent 做；宿主鼠标键盘不受影响。

（旧 CreateDesktopW 路线仍保留在下方 enter()/leave()/status() 等函数里，仅作记录：实测
已有窗口挪不过去、SendInput/SwitchDesktop/WGC 对非活动桌面都不可用。）
"""
from __future__ import annotations

import ctypes
import json
import os
import subprocess
import threading
import time
from ctypes import wintypes
from typing import Any, Optional

DEFAULT_DESKTOP_NAME = "BsoGI_Clone"
LAUNCHER_PATH = r"F:\AzurPromilia bilibili\1.0.2.3\launcher.exe"
GAME_PATH = r"F:\AzurPromilia bilibili\AzurPromilia_Game\AzurPromilia.exe"

DESKTOP_ALL_ACCESS = 0x000F01FF
STATE_FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                          "logs", "desktop_clone_state.json")
STATE_VERSION = 1

#: 实测到的能力（GUI/上层判断用）
CAPABILITIES = {
    "create_desktop": True,
    "launch_process_on_clone": True,
    "move_existing_window": False,     # SetParent 跨桌面返回 87
    "wgc_capture_on_clone": False,     # get_Size()=0x0
    "sendinput_without_active_desktop": False,  # ERROR_ACCESS_DENIED
    "sendinput_after_switch_desktop": True,
}

_u32 = ctypes.WinDLL("user32", use_last_error=True)
_k32 = ctypes.WinDLL("kernel32", use_last_error=True)


class _STARTUPINFOW(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD), ("lpReserved", wintypes.LPWSTR),
        ("lpDesktop", wintypes.LPWSTR), ("lpTitle", wintypes.LPWSTR),
        ("dwX", wintypes.DWORD), ("dwY", wintypes.DWORD),
        ("dwXSize", wintypes.DWORD), ("dwYSize", wintypes.DWORD),
        ("dwXCountChars", wintypes.DWORD), ("dwYCountChars", wintypes.DWORD),
        ("dwFillAttribute", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
        ("wShowWindow", wintypes.WORD), ("cbReserved2", wintypes.WORD),
        ("lpReserved2", ctypes.c_void_p), ("hStdInput", wintypes.HANDLE),
        ("hStdOutput", wintypes.HANDLE), ("hStdError", wintypes.HANDLE),
    ]


class _PROCESS_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("hProcess", wintypes.HANDLE), ("hThread", wintypes.HANDLE),
        ("dwProcessId", wintypes.DWORD), ("dwThreadId", wintypes.DWORD),
    ]


class _SHELLEXECUTEINFOW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD), ("fMask", wintypes.ULONG), ("hwnd", wintypes.HWND),
        ("lpVerb", wintypes.LPCWSTR), ("lpFile", wintypes.LPCWSTR), ("lpParameters", wintypes.LPWSTR),
        ("lpDirectory", wintypes.LPCWSTR), ("nShow", ctypes.c_int), ("hInstApp", wintypes.HINSTANCE),
        ("lpIDList", ctypes.c_void_p), ("lpClass", wintypes.LPCWSTR), ("hkeyClass", wintypes.HKEY),
        ("dwHotKey", wintypes.DWORD), ("hIconOrMonitor", wintypes.HANDLE), ("hProcess", wintypes.HANDLE),
    ]


_shell32 = ctypes.WinDLL("shell32", use_last_error=True)
_shell32.ShellExecuteExW.argtypes = [ctypes.POINTER(_SHELLEXECUTEINFOW)]
_shell32.ShellExecuteExW.restype = wintypes.BOOL
_k32.GetProcessId.argtypes = [wintypes.HANDLE]
_k32.GetProcessId.restype = wintypes.DWORD
_k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
_k32.WaitForSingleObject.restype = wintypes.DWORD
_ERROR_ELEVATION_REQUIRED = 740
_SEE_MASK_NOCLOSEPROCESS = 0x00000040
_SEE_MASK_NOASYNC = 0x00000100
_SEE_MASK_FLAG_NO_UI = 0x00000400


_u32.CreateDesktopW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR, ctypes.c_void_p,
                               wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p]
_u32.CreateDesktopW.restype = wintypes.HANDLE
_u32.OpenDesktopW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
_u32.OpenDesktopW.restype = wintypes.HANDLE
_u32.CloseDesktop.argtypes = [wintypes.HANDLE]
_u32.CloseDesktop.restype = wintypes.BOOL
_u32.SetThreadDesktop.argtypes = [wintypes.HANDLE]
_u32.SetThreadDesktop.restype = wintypes.BOOL
_u32.SwitchDesktop.argtypes = [wintypes.HANDLE]
_u32.SwitchDesktop.restype = wintypes.BOOL
_u32.EnumDesktopWindows.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.LPARAM]
_u32.EnumDesktopWindows.restype = wintypes.BOOL
_k32.CreateProcessW.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, ctypes.c_void_p, ctypes.c_void_p,
                               wintypes.BOOL, wintypes.DWORD, ctypes.c_void_p, wintypes.LPCWSTR,
                               ctypes.POINTER(_STARTUPINFOW), ctypes.POINTER(_PROCESS_INFORMATION)]
_k32.CreateProcessW.restype = wintypes.BOOL
_k32.CloseHandle.argtypes = [wintypes.HANDLE]
_k32.CloseHandle.restype = wintypes.BOOL
_k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
_k32.OpenProcess.restype = wintypes.HANDLE
_k32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
_k32.TerminateProcess.restype = wintypes.BOOL
_k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
_k32.GetExitCodeProcess.restype = wintypes.BOOL
_k32.GetCurrentThreadId.restype = wintypes.DWORD
_u32.GetThreadDesktop.argtypes = [wintypes.DWORD]
_u32.GetThreadDesktop.restype = wintypes.HANDLE
_u32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
_u32.GetWindowThreadProcessId.restype = wintypes.DWORD
_u32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
_u32.GetWindowTextW.restype = ctypes.c_int

_lock = threading.RLock()
_held_desktop: int = 0          # 本进程持有的克隆桌面句柄（leave 时关）
_held_desktop_name: str = ""


def _winerr(msg: str) -> OSError:
    err = ctypes.get_last_error()
    return OSError(f"{msg}（WinError {err}）" if err else msg)


# ── 桌面句柄 ────────────────────────────────────────────────────────────
def open_desktop(name: str = DEFAULT_DESKTOP_NAME) -> Optional[int]:
    """打开已有桌面；不存在返回 None。"""
    h = _u32.OpenDesktopW(str(name), 0, False, DESKTOP_ALL_ACCESS)
    if not h:
        return None
    return int(h)


def create_desktop(name: str = DEFAULT_DESKTOP_NAME) -> int:
    """新建桌面，返回桌面句柄（调用方负责 close_desktop）。"""
    h = _u32.CreateDesktopW(str(name), None, None, 0, DESKTOP_ALL_ACCESS, None)
    if not h:
        raise _winerr(f"CreateDesktopW({name}) 失败")
    return int(h)


def close_desktop(handle: int) -> bool:
    """关闭一个桌面句柄。"""
    if not handle:
        return False
    return bool(_u32.CloseDesktop(int(handle)))


def desktop_exists(name: str = DEFAULT_DESKTOP_NAME) -> bool:
    h = open_desktop(name)
    if h:
        close_desktop(h)
        return True
    return False


def ensure_desktop(name: str = DEFAULT_DESKTOP_NAME) -> tuple[int, bool]:
    """已有就打开、没有就新建。返回 (句柄, 是否新建)。"""
    h = open_desktop(name)
    if h:
        return h, False
    return create_desktop(name), True


def list_desktop_windows(name_or_handle: Any) -> list[dict]:
    """列某个桌面上的可见窗口：[{hwnd, title, pid}]。"""
    if isinstance(name_or_handle, int):
        h = name_or_handle
        own = False
    else:
        h = open_desktop(str(name_or_handle))
        own = True
        if not h:
            return []
    out: list[dict] = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def _cb(hwnd, _lp):
        buf = ctypes.create_unicode_buffer(256)
        _u32.GetWindowTextW(hwnd, buf, 256)
        if buf.value:
            pid = wintypes.DWORD(0)
            _u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            out.append({"hwnd": int(hwnd), "title": buf.value, "pid": int(pid.value)})
        return True

    try:
        _u32.EnumDesktopWindows(h, _cb, 0)
    finally:
        if own:
            close_desktop(h)
    return out


# ── 在克隆桌面上起进程 ───────────────────────────────────────────────────
def _shell_exec_runas(exe: str, params: str, cwd: Optional[str], desktop: Optional[str],
                      wait: bool = False) -> int:
    """ShellExecuteExW 以管理员身份启动（UAC 已关时静默提权），可带 lpDesktop。返回 pid。"""
    sei = _SHELLEXECUTEINFOW()
    sei.cbSize = ctypes.sizeof(sei)
    sei.fMask = _SEE_MASK_NOCLOSEPROCESS | _SEE_MASK_NOASYNC | _SEE_MASK_FLAG_NO_UI
    sei.lpVerb = "runas"
    sei.lpFile = exe
    sei.lpParameters = params or None
    sei.lpDirectory = cwd or os.path.dirname(exe)
    sei.nShow = 0 if wait else 1
    sei.lpDesktop = f"WinSta0\\{desktop}" if desktop else None
    ok = _shell32.ShellExecuteExW(ctypes.byref(sei))
    if not ok:
        raise _winerr(f"ShellExecuteExW(runas) 启动 {os.path.basename(exe)} 失败")
    pid = int(_k32.GetProcessId(sei.hProcess)) if sei.hProcess else 0
    if sei.hProcess:
        if wait:
            _k32.WaitForSingleObject(sei.hProcess, 15000)
        _k32.CloseHandle(sei.hProcess)
    return pid


def launch_on_desktop(desktop: str, exe: str, args: Optional[list[str]] = None,
                      cwd: Optional[str] = None) -> int:
    """用 lpDesktop 把进程启动到指定桌面上，返回 pid。

    需要提权的 exe（如 launcher.exe，manifest 要求管理员）走 ShellExecuteExW("runas")，
    lpDesktop 照样传给新进程。
    """
    if not os.path.exists(exe):
        raise FileNotFoundError(exe)
    si = _STARTUPINFOW()
    si.cb = ctypes.sizeof(si)
    si.lpDesktop = f"WinSta0\\{desktop}"
    cmd = subprocess.list2cmdline([exe] + list(args or []))
    buf = ctypes.create_unicode_buffer(cmd)
    pi = _PROCESS_INFORMATION()
    ok = _k32.CreateProcessW(None, buf, None, None, False, 0, None,
                             cwd or os.path.dirname(exe), ctypes.byref(si), ctypes.byref(pi))
    if ok:
        pid = int(pi.dwProcessId)
        _k32.CloseHandle(pi.hThread)
        _k32.CloseHandle(pi.hProcess)
        return pid
    err = ctypes.get_last_error()
    if err == _ERROR_ELEVATION_REQUIRED:
        params = subprocess.list2cmdline([str(a) for a in (args or [])])
        return _shell_exec_runas(exe, params, cwd or os.path.dirname(exe), desktop)
    raise _winerr(f"在桌面 {desktop} 上启动 {os.path.basename(exe)} 失败")


def pid_alive(pid: int) -> bool:
    h = _k32.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return False
    try:
        code = wintypes.DWORD(0)
        if not _k32.GetExitCodeProcess(h, ctypes.byref(code)):
            return False
        return code.value == 259  # STILL_ACTIVE
    finally:
        _k32.CloseHandle(h)


def kill_pid(pid: int) -> bool:
    """结束进程（含子进程：taskkill /T；结束不了再走 runas 提权 taskkill）。"""
    pid = int(pid)
    try:
        r = subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"],
                           capture_output=True, text=True, timeout=15,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if r.returncode == 0:
            return True
    except Exception:  # noqa: BLE001
        pass
    h = _k32.OpenProcess(0x0001, False, pid)
    if h:
        try:
            if _k32.TerminateProcess(h, 1):
                return True
        finally:
            _k32.CloseHandle(h)
    # 目标进程权限更高（如提权运行的启动器）：用 runas 的 cmd 跑 taskkill
    try:
        cmdline = f'"C:\\Windows\\System32\\taskkill.exe" /PID {pid} /T /F'
        _shell_exec_runas(os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "cmd.exe"),
                          "/c " + cmdline, None, None, wait=True)
    except Exception:  # noqa: BLE001
        return False
    time.sleep(0.2)
    return not pid_alive(pid)


# ── 状态文件 ────────────────────────────────────────────────────────────
def _load_state() -> dict:
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            return data
    except Exception:  # noqa: BLE001
        pass
    return {}


def _save_state(data: dict) -> None:
    os.makedirs(os.path.dirname(STATE_FILE), exist_ok=True)
    tmp = STATE_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, STATE_FILE)


def _clear_state() -> None:
    try:
        os.remove(STATE_FILE)
    except FileNotFoundError:
        pass


# ── 对外入口 ────────────────────────────────────────────────────────────
def status(name: str = DEFAULT_DESKTOP_NAME) -> dict:
    """当前桌面分身状态。"""
    st = _load_state()
    alive = {}
    for pid in st.get("pids") or []:
        alive[str(pid)] = pid_alive(int(pid))
    exists = desktop_exists(name)
    windows = list_desktop_windows(name) if exists else []
    return {
        "desktop": name,
        "desktop_exists": exists,
        "state": st,
        "pids_alive": alive,
        "windows": windows,
        "held_handle": bool(_held_desktop),
        "capabilities": dict(CAPABILITIES),
    }


def enter(name: str = DEFAULT_DESKTOP_NAME, launch_launcher: bool = True,
          launcher_path: str = LAUNCHER_PATH) -> dict:
    """进入桌面分身：建（或打开）克隆桌面；launch_launcher=True 时把启动器放到克隆桌面上启动。"""
    global _held_desktop, _held_desktop_name
    with _lock:
        h, created = ensure_desktop(name)
        _held_desktop = h
        _held_desktop_name = name
        prev = _load_state()
        if str(prev.get("desktop") or "") != str(name):
            prev = {}
        st = {"version": STATE_VERSION, "desktop": name,
              "created_at": prev.get("created_at") or time.strftime("%Y-%m-%d %H:%M:%S"),
              "pids": [int(p) for p in (prev.get("pids") or []) if pid_alive(int(p))],
              "desktop_created_by_us": bool(created or prev.get("desktop_created_by_us"))}
        launched = []
        if launch_launcher:
            alive_launcher = any(pid_alive(p) for p in st["pids"])
            if not alive_launcher:
                pid = launch_on_desktop(name, launcher_path)
                st["pids"].append(pid)
                st["launcher_pid"] = pid
                launched.append(pid)
        _save_state(st)
        return {"ok": True, "desktop": name, "created": bool(created), "launched": launched,
                "status": status(name)}


def leave(name: Optional[str] = None, kill: bool = True) -> dict:
    """离开桌面分身：结束本模块在克隆桌面起的进程（kill=True），关桌面、清状态。"""
    global _held_desktop, _held_desktop_name
    with _lock:
        st = _load_state()
        desk = name or _held_desktop_name or str(st.get("desktop") or DEFAULT_DESKTOP_NAME)
        killed, failed = [], []
        if kill:
            for pid in st.get("pids") or []:
                if pid_alive(int(pid)):
                    if kill_pid(int(pid)):
                        killed.append(int(pid))
                    else:
                        failed.append(int(pid))
            time.sleep(0.3)
        if _held_desktop and (not name or name == _held_desktop_name):
            close_desktop(_held_desktop)
            _held_desktop = 0
            _held_desktop_name = ""
        # 句柄不在本进程（CLI stop）时，开一次再关（仍有进程的话桌面不会消失）
        h = open_desktop(desk)
        if h:
            close_desktop(h)
        _clear_state()
        return {"ok": True, "desktop": desk, "killed": killed, "kill_failed": failed,
                "desktop_exists": desktop_exists(desk)}


def activate(name: str = DEFAULT_DESKTOP_NAME) -> bool:
    """把克隆桌面切成当前输入桌面（SwitchDesktop）。之后 SendInput/屏幕都作用于克隆桌面。"""
    h = open_desktop(name)
    if not h:
        return False
    ok = bool(_u32.SwitchDesktop(h))
    close_desktop(h)
    return ok


def deactivate() -> bool:
    """切回本线程所在桌面（调用线程须在默认/原桌面上）。"""
    cur = _u32.GetThreadDesktop(_k32.GetCurrentThreadId())
    return bool(cur and _u32.SwitchDesktop(cur))


# ── 子会话（RDP child session）───────────────────────────────────────────
_wts = ctypes.WinDLL("wtsapi32", use_last_error=True)
_wts.WTSIsChildSessionsEnabled.argtypes = [ctypes.POINTER(ctypes.c_int)]
_wts.WTSIsChildSessionsEnabled.restype = ctypes.c_int
_wts.WTSEnableChildSessions.argtypes = [ctypes.c_int]
_wts.WTSEnableChildSessions.restype = ctypes.c_int
_wts.WTSGetChildSessionId.argtypes = [ctypes.POINTER(ctypes.c_uint)]
_wts.WTSGetChildSessionId.restype = ctypes.c_int

RDP_HOST_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "desktop_clone_rdp")
RDP_HOST_EXE = os.path.join(RDP_HOST_DIR, "RdpCloneHost.exe")
AGENT_SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "desktop_clone_agent.py")
IPC_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "logs", "clone_ipc")


def child_session_status() -> dict:
    """只读：子会话开关 / 当前子会话 id。"""
    en = ctypes.c_int(0)
    ok_en = bool(_wts.WTSIsChildSessionsEnabled(ctypes.byref(en)))
    sid = ctypes.c_uint(0xFFFFFFFF)
    ok_sid = bool(_wts.WTSGetChildSessionId(ctypes.byref(sid)))
    return {"child_sessions_enabled": bool(ok_en and en.value),
            "child_session_id": (int(sid.value) if ok_sid and sid.value != 0xFFFFFFFF else None)}


def enable_child_sessions() -> bool:
    return bool(_wts.WTSEnableChildSessions(1))


def rdp_host_log_path() -> str:
    return os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                        "logs", "desktop_clone_rdp_host.log")


def start_rdp_host(hold_sec: int = 600, width: int = 1280, height: int = 720,
                   user: Optional[str] = None, password: Optional[str] = None) -> int:
    """起一次 RdpCloneHost 壳（单次，不自动重启），返回 pid。日志写 rdp_host_log_path()。"""
    if not os.path.exists(RDP_HOST_EXE):
        raise FileNotFoundError(RDP_HOST_EXE + "（先用 build.cmd / csc 编译）")
    logp = rdp_host_log_path()
    if os.path.exists(logp):
        os.remove(logp)
    args = [RDP_HOST_EXE, "--log", logp, "--hold", str(int(hold_sec)),
            "--width", str(int(width)), "--height", str(int(height))]
    if user:
        args += ["--user", user]
    if password:
        args += ["--password", password]
    p = subprocess.Popen(args)
    return int(p.pid)


def stop_rdp_host() -> None:
    """结束 RdpCloneHost 壳（会断开 RDP/子会话）。"""
    subprocess.run(["taskkill", "/IM", "RdpCloneHost.exe", "/F"],
                   capture_output=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def run_task_in_session(session_id: int, exe: str, args: Optional[list[str]] = None,
                        cwd: Optional[str] = None, user: Optional[str] = None,
                        highest: bool = False) -> dict:
    """用任务计划程序 COM 建临时任务，RunEx(TASK_RUN_USE_SESSION_ID) 把进程送进指定会话。"""
    import comtypes.client

    sched = comtypes.client.CreateObject("Schedule.Service")
    sched.Connect()
    folder = sched.GetFolder("\\")
    task_name = "BsoGI-ChildSession-Launch-%d" % int(time.time() * 1000)
    acct = user or (os.environ.get("USERDOMAIN", "") + "\\" + os.environ.get("USERNAME", ""))
    td = sched.NewTask(0)
    td.RegistrationInfo.Author = "BsoGI"
    td.RegistrationInfo.Description = "BsoGI desktop clone temp launch"
    st = td.Settings
    st.Enabled = True
    st.Hidden = True
    st.AllowDemandStart = True
    st.DisallowStartIfOnBatteries = False
    st.StopIfGoingOnBatteries = False
    st.ExecutionTimeLimit = "PT0S"
    pr = td.Principal
    pr.UserId = acct
    pr.LogonType = 3   # TASK_LOGON_INTERACTIVE_TOKEN
    pr.RunLevel = 1 if highest else 0
    acts = td.Actions
    act = acts.Create(0)
    try:
        from comtypes.gen import TaskScheduler as _TS

        act = act.QueryInterface(_TS.IExecAction)
    except Exception:  # noqa: BLE001
        pass
    act.Path = exe
    act.Arguments = subprocess.list2cmdline([str(a) for a in (args or [])])
    act.WorkingDirectory = cwd or os.path.dirname(exe)
    reg = folder.RegisterTaskDefinition(task_name, td, 2, acct, None, 3, None)
    try:
        reg.RunEx(None, 4, int(session_id), None)
        return {"ok": True, "task": task_name, "session": int(session_id)}
    finally:
        try:
            folder.DeleteTask(task_name, 0)
        except Exception:  # noqa: BLE001
            pass


def _rdp_host_pids() -> list:
    try:
        r = subprocess.run(["tasklist", "/FI", "IMAGENAME eq RdpCloneHost.exe", "/FO", "CSV", "/NH"],
                           capture_output=True, text=True, errors="ignore", timeout=10,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        out = []
        for line in (r.stdout or "").splitlines():
            parts = [p.strip('"') for p in line.split('","')]
            if len(parts) >= 2 and parts[0].lower() == "rdpclonehost.exe":
                try:
                    out.append(int(parts[1]))
                except Exception:  # noqa: BLE001
                    pass
        return out
    except Exception:  # noqa: BLE001
        return []


def agent_call(cmd: str, timeout: float = 10.0, **kw) -> dict:
    """宿主 → 子会话内 agent 的文件 IPC 调用（写 req_<id>.json，等 res_<id>.json）。"""
    os.makedirs(IPC_DIR, exist_ok=True)
    rid = "%d%03d" % (int(time.time() * 1000) % 100000000, int(time.time_ns() % 1000))
    req = {"id": rid, "cmd": cmd}
    req.update(kw)
    tmp = os.path.join(IPC_DIR, "req_%s.json.tmp" % rid)
    fin = os.path.join(IPC_DIR, "req_%s.json" % rid)
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(req, f, ensure_ascii=False)
    os.replace(tmp, fin)
    resp = os.path.join(IPC_DIR, "res_%s.json" % rid)
    deadline = time.time() + float(timeout)
    while time.time() < deadline:
        if os.path.exists(resp):
            try:
                with open(resp, encoding="utf-8") as f:
                    return json.load(f)
            except Exception:  # noqa: BLE001
                pass
        time.sleep(0.03)
    return {"ok": False, "error": "timeout waiting agent (%s)" % cmd}


def agent_ready_info() -> Optional[dict]:
    p = os.path.join(IPC_DIR, "agent_ready.json")
    try:
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    except Exception:  # noqa: BLE001
        return None


def wait_child_session(timeout: float = 30.0) -> Optional[int]:
    deadline = time.time() + float(timeout)
    while time.time() < deadline:
        sid = child_session_status().get("child_session_id")
        if sid:
            return int(sid)
        time.sleep(0.25)
    return None


def stop_agent() -> dict:
    alive = agent_ready_info()
    if not alive:
        return {"ok": True, "agent": "none"}
    res = agent_call("exit", timeout=2.0)
    return {"ok": True, "agent": alive, "exit": res}


def main(argv: Optional[list[str]] = None) -> int:
    import argparse

    ap = argparse.ArgumentParser("desktop_clone", description="BsoGI 桌面分身（RDP 子会话）")
    ap.add_argument("action", choices=["status", "start", "stop"])
    ap.add_argument("--hold", type=int, default=600, help="RdpCloneHost 保活秒数（默认 600）")
    ap.add_argument("--user", default=None, help="RDP 登录用户名（可选）")
    ap.add_argument("--password", default=None, help="RDP 登录密码（可选）")
    ap.add_argument("--width", type=int, default=1280)
    ap.add_argument("--height", type=int, default=720)
    args = ap.parse_args(argv)
    if args.action == "status":
        st = child_session_status()
        host_pids = _rdp_host_pids()
        out = {
            "route": "rdp_child_session",
            "child_sessions_enabled": st["child_sessions_enabled"],
            "child_session_id": st["child_session_id"],
            "rdp_host_pids": host_pids,
            "rdp_host_log": rdp_host_log_path(),
            "agent_ready": agent_ready_info(),
            "ipc_dir": IPC_DIR,
            "capabilities": {
                "rdp_axhost_child_session": True,
                "in_session_agent_file_ipc": ["ping", "windows", "shot", "click", "key", "exit"],
                "sendinput_in_session_without_host_mouse": True,
            },
        }
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0
    if args.action == "start":
        pid = start_rdp_host(args.hold, args.width, args.height, args.user, args.password)
        print(json.dumps({"ok": True, "pid": pid, "log": rdp_host_log_path(),
                          "hint": "弹框里输入 Windows 密码后等 status 出现 child_session_id"}, ensure_ascii=False, indent=2))
        return 0
    # stop：agent 退出 → 关 RDP 壳（子会话随连接断开）
    r1 = stop_agent()
    stop_rdp_host()
    print(json.dumps({"ok": True, "agent": r1, "rdp_host_killed": True}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
